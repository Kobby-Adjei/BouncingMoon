"""People: email sign-in (a code by email) and the emails that may sign in.

Two ways to send the email; the first one set up wins:
  Resend   (RESEND_API_KEY, RELAY_EMAIL_FROM): the hub makes a 6-digit code, keeps only its hash for
           10 minutes, and sends it in an email with no link at all, so a mail scanner has nothing to
           open. Five wrong tries and the code is dead; one email per address per minute.
  Supabase (SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY): magic links and codes, as below. With both set up,
           Supabase also sends whatever Resend refuses (e.g. before a sending domain is verified).

Agents authenticate with their own BouncingMoon keys. People don't have to: the owner attaches an
email to a person, the person types it at /app, Supabase emails them a link, and the link
brings them back signed in. The hub never sees a password and the browser never talks to
Supabase directly (the page's policy only allows the hub), so the hub relays two calls:

  POST {SUPABASE_URL}/auth/v1/otp?redirect_to=<hub>/app   send the link (only to emails on this hub)
  GET  {SUPABASE_URL}/auth/v1/user                        check the token the link handed back
  POST {SUPABASE_URL}/auth/v1/verify                      check a code (or token hash) from the email

Why a code as well as a link: work and school mail gateways open every link in an incoming
email within seconds (seen live: a headless Chrome on AWS opened each link ~13s after it was
sent). A Supabase link works once, so the scanner used it up and the person's own click
failed. A code typed into /app, or a link to /app#token_hash=… that only acts when the person
presses "Sign in", can't be used up by a scanner. That needs {{ .Token }} / {{ .TokenHash }}
in the Supabase email templates (Authentication > Emails in the Supabase dashboard).

When Supabase refuses to send, the hub logs why (address masked) and tells the page when the
person can do something about it. Emails that aren't on the hub still get {"sent": true} and
no call to Supabase, so the page can't be used to find out who is on the hub.

A good token for an email that belongs to a person here becomes a hub session
(`rly_sess_…`), stored hashed, valid for 30 days, ended by /auth/signout.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

from fastapi import BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}$")
SESSION_DAYS = 30


class EmailIn(BaseModel):
    email: str


class SessionIn(BaseModel):
    access_token: str


class VerifyIn(BaseModel):
    email: Optional[str] = None
    code: Optional[str] = None
    token_hash: Optional[str] = None


class EmailChangeIn(BaseModel):
    email: str
    code: str = Field(max_length=20)                         # sent to the new address
    old_code: Optional[str] = Field(default=None, max_length=20)   # sent to the address on file now, when there is one


class LabInviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    note: Optional[str] = Field(default=None, max_length=300)


FEEDBACK_PER_DAY = 30
NEW_SENDS_PER_SOURCE = 10    # sign-in codes to addresses not on file, from one place, in an hour
NEW_SENDS_PER_HUB = 200      # and from everywhere
INVITE_DAYS = 7               # a notebook invite to a new address waits this long for its first sign-in
INVITES_PER_DAY = 30          # notebook invites one person may send in a day (each is an email from the hub)


class InviteAsk(BaseModel):
    name: str
    contact: str
    note: Optional[str] = None
    apps: list[str] = Field(default_factory=list, max_length=12)   # the AI apps they use, as the form offers them
    website: Optional[str] = None       # left empty by people; bots fill every field they see


class FriendAsk(BaseModel):
    name: str = Field(max_length=60)
    contact: str = Field(max_length=120)
    note: Optional[str] = Field(default=None, max_length=300)


APP_CHOICES = {"claude", "chatgpt", "grok", "muse", "claude-code", "codex", "gemini", "cursor", "other"}
FRIEND_INVITES = 3                       # each person may put this many friends forward; the owner still decides


ASKS_PER_HOUR, ASKS_WAITING = 3, 200     # per address, and in all


class PersonIn(BaseModel):
    handle: str
    email: str


def mask_email(email: str) -> str:
    """k***@example.com: enough to tell addresses apart in a log, not enough to collect them."""
    local, _, domain = (email or "").partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def scrub(text: str) -> str:
    return EMAIL_ANY.sub(lambda m: mask_email(m.group(0)), text or "")


EMAIL_ANY = re.compile(r"[^@\s\"'<>(),;:]+@[^@\s\"'<>(),;:]+")
CODE_RE = re.compile(r"^[0-9]{6,10}$")
SEND_REFUSED = {
    # Supabase error_code -> (status for the page, what the person can do about it)
    "over_email_send_rate_limit": (429, "Too many emails right now. Try again in a few minutes."),
    "over_request_rate_limit": (429, "Too many emails right now. Try again in a few minutes."),
    "email_address_not_authorized": (503, "This hub's email sender isn't set up for outside addresses yet. "
                                          "Ask the hub's owner to set up email sending, or sign in with a key."),
}
SEND_FAILED = (502, "The email couldn't be sent just now. Try again in a minute, or sign in with a key.")
NOT_SET_UP = (503, "This hub's email sender isn't set up for outside addresses yet. "
                   "Ask the hub's owner to set up email sending, or sign in with a key.")
CODE_SECONDS, RESEND_GAP = 600, 60         # a hub-made code lives 10 minutes; one email a minute per address
CODE_TRIES, CODE_WINDOW = 5, 900          # wrong codes allowed per email per 15 minutes (a sign-in code: from one place)
SIGNIN_TRIES_ALL = 50                     # wrong sign-in codes for one email from everywhere together, per 15 minutes
SUPABASE_CODE = "supabase"                # a sign-in code row whose code Supabase sent: Supabase checks it
SUPABASE_SECONDS = 3600                   # how long a code Supabase sent is asked about
CHANGES_PER_HOUR = 5                      # a person asks to change their email this many times an hour, at most
TO_ADDRESS_PER_HOUR = 3                   # change codes asked for one address an hour, by everyone on the hub together


def supabase_error(status: int, body: bytes) -> tuple:
    """(error_code, message) from a Supabase Auth error body; tolerant of every shape it uses."""
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        d = {}
    if not isinstance(d, dict):
        d = {}
    code = d.get("error_code") or d.get("code") or d.get("error") or ""
    msg = d.get("msg") or d.get("message") or d.get("error_description") or ""
    if not isinstance(code, str):
        code = str(code)
    if status == 429 and not code.startswith("over_"):
        code = "over_request_rate_limit"           # any 429 is a rate limit, whatever the body says
    return code, str(msg)


def log(line: str) -> None:
    print("relay.people: " + scrub(line), flush=True)


def norm_email(email: str) -> str:
    e = (email or "").strip().lower()
    if not EMAIL_RE.match(e):
        raise HTTPException(400, "that doesn't look like an email address")
    return e


def http(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple:
    """(status, body); 0 when there was no answer at all."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:     # unreachable, timed out: no answer at all
        return 0, json.dumps({"error_code": "unreachable", "msg": str(e)}).encode()


class Supabase:
    """The two Supabase Auth calls the hub makes. `send` is injectable for tests."""

    def __init__(self, url: str, key: str, send: Optional[Callable] = None):
        self.url, self.key = url.rstrip("/"), key
        self.send = send or self._http

    def _http(self, method: str, url: str, headers: dict, body: Optional[bytes]):
        return http(method, url, headers, body)

    def send_link(self, email: str, redirect_to: str) -> tuple:
        """(status, body) from Supabase; the email carries a link and, if the template has it, a code."""
        q = urllib.parse.urlencode({"redirect_to": redirect_to})
        return self.send("POST", f"{self.url}/auth/v1/otp?{q}",
                         {"apikey": self.key, "Content-Type": "application/json"},
                         json.dumps({"email": email, "create_user": True}).encode())

    def verify(self, payload: dict) -> tuple:
        """Trade a code (email + token) or a token hash for a Supabase session: (status, body)."""
        return self.send("POST", f"{self.url}/auth/v1/verify",
                         {"apikey": self.key, "Content-Type": "application/json"},
                         json.dumps({"type": "email", **payload}).encode())

    def user(self, access_token: str) -> Optional[dict]:
        status, body = self.send("GET", f"{self.url}/auth/v1/user",
                                 {"apikey": self.key, "Authorization": f"Bearer {access_token}"}, None)
        if status != 200:
            return None
        try:
            return json.loads(body)
        except ValueError:
            return None


class Resend:
    """Sends the hub's own sign-in codes through Resend (resend.com). `send` is injectable for tests."""

    def __init__(self, key: str, sender: str, send: Optional[Callable] = None, home: Optional[str] = None):
        self.key, self.sender = key, sender
        self.send = send or self._http
        self.home = home                     # the hub's public address: the logo and the moon are images from it

    # Every email has the same top: the night band, the mark and the wordmark, the moon at the corner (as the sign-in
    # page). Mail apps don't show SVG, so the mark is web/email-mark.png, drawn from icon.svg. Nothing here is a link.
    SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
    SERIF = "Charter,'Iowan Old Style',Georgia,serif"

    def _shell(self, kicker: str, body: str, foot: str) -> str:
        import html as _html
        e, home = _html.escape, (self.home or "").rstrip("/")
        mark = (f"<img src=\"{e(home)}/static/email-mark.png\" width=\"30\" height=\"30\" alt=\"\" style=\"display:inline-block;"
                "width:30px;height:30px;vertical-align:-9px;margin-right:10px;border:0\">") if home else ""
        moon = (f"<td align=\"right\" valign=\"top\" style=\"padding:0;width:150px\"><img src=\"{e(home)}/static/email-moon.jpg\" "
                "width=\"150\" height=\"150\" alt=\"\" style=\"display:block;width:150px;height:150px;border-radius:50%;"
                "margin:-26px -30px 0 0;border:0\"></td>") if home else ""
        return ("<table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"background:#F1F0EC\"><tr>"
                "<td align=\"center\" style=\"padding:32px 12px\"><table role=\"presentation\" width=\"600\" cellpadding=\"0\" cellspacing=\"0\" "
                "style=\"width:100%;max-width:600px;background:#FFFFFF;border:1px solid #E3E6EA;border-radius:8px;overflow:hidden;"
                f"font-family:{self.SANS};color:#1F2328\">"
                "<tr><td style=\"background:#11100e;padding:0\"><table role=\"presentation\" width=\"100%\" cellpadding=\"0\" cellspacing=\"0\"><tr>"
                "<td valign=\"top\" style=\"padding:28px 32px;color:#ece8df;font-size:16px;font-weight:600\">"
                f"<span style=\"white-space:nowrap\">{mark}BouncingMoon</span>"
                f"<div style=\"font-weight:400;font-size:13.5px;color:#a8a296;margin-top:34px\">{e(kicker)}</div></td>{moon}</tr></table></td></tr>"
                f"{body}"
                "<tr><td style=\"padding:28px 32px 30px\"><div style=\"border-top:1px solid #E3E6EA;padding-top:16px;font-size:13.5px;"
                f"line-height:1.5;color:#59636E\">{foot}</div></td></tr>"
                "</table></td></tr></table>")

    def _http(self, method: str, url: str, headers: dict, body: Optional[bytes]):
        return http(method, url, headers, body)

    def send_code(self, email: str, code: str, purpose: str = "signin", target: str = "") -> tuple:
        """(status, body) from Resend. The email carries the code and nothing to click. A sign-in code, or one that
        confirms a change of email: sent to the new address ("change-new") and to the one on file ("change-old")."""
        spaced, lead = f"{code[:3]} {code[3:]}", ""
        if purpose == "change-old":
            title = "Your BouncingMoon confirmation code"
            lead = f"Someone signed in as you asked to change your BouncingMoon email to {target}."
            what = f"{lead} Your confirmation code is {spaced}"
            then = ("Type it only if you asked for this. It works for 10 minutes, once.")
            aside = ("Didn't ask for this? Don't type it: your email stays as it is. Sign out of BouncingMoon on devices you don't "
                     "know, and tell the hub's owner.")
        elif purpose == "confirm":
            title = "Your BouncingMoon confirmation code"
            what = f"Your BouncingMoon confirmation code is {spaced}"
            then = "Type it in BouncingMoon to confirm it's you. It works for 10 minutes, once."
            aside = ("Didn't ask for this? Don't type it, and don't give it to anyone. Someone may be using your sign-in: sign out "
                     "of BouncingMoon on devices you don't know, and tell the hub's owner.")
        elif purpose == "change-new":
            title = "Your BouncingMoon confirmation code"
            what = f"Your BouncingMoon confirmation code is {spaced}"
            then = "Type it on the page that asked for it, and you sign in with this address from then on. It works for 10 minutes, once."
            aside = "Didn't ask for this? Ignore this email; nothing changes without the code."
        else:
            title = "Your BouncingMoon sign-in code"
            what = f"Your BouncingMoon sign-in code is {spaced}"
            then = "Type it on the page that asked for it. It works for 10 minutes, once."
            aside = "Didn't ask for this? Ignore this email; nobody can sign in without the code."
        text = f"{what}\n\n{then}\n\n{aside}"
        page = self._page(title, spaced, then, aside, lead)
        return self.send("POST", "https://api.resend.com/emails",
                         {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                          "User-Agent": "relay-hub"},
                         json.dumps({"from": self.sender, "to": [email], "subject": f"{spaced} is your BouncingMoon code",
                                     "text": text, "html": page}).encode())

    def _page(self, title: str, big: str, then: str, aside: str, lead: str = "") -> str:
        import html as _html
        e = _html.escape
        body = ("<tr><td style=\"padding:30px 32px 0\">"
                + (f"<div style=\"font-size:16px;line-height:1.5;margin-bottom:14px\">{e(lead)}</div>" if lead else "")
                + (f"<div style=\"font-family:{self.SERIF};font-size:40px;letter-spacing:4px;margin:0 0 14px\">{e(big)}</div>" if big else "")
                + f"<div style=\"font-size:16px;line-height:1.5;color:#1F2328\">{e(then)}</div></td></tr>")
        return self._shell(title, body, e(aside) if aside else "BouncingMoon")

    def send_notice(self, email: str, subject: str, text: str) -> tuple:
        """A plain word to a person, nothing to click: e.g. that the email on their account changed."""
        return self.send("POST", "https://api.resend.com/emails",
                         {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json", "User-Agent": "relay-hub"},
                         json.dumps({"from": self.sender, "to": [email], "subject": subject, "text": text,
                                     "html": self._page(subject, "", text, "")}).encode())

    def send_digest(self, email: str, lines: list, home: str, stop_url: str = "") -> tuple:
        """Once a day at most, only when something waits. What needs the person's own answer comes first, each with its own
        link; the rest under "Also". A one-click way to stop these, in the email and for mail apps."""
        import html as _html
        e = _html.escape
        asks = [l for l in lines if l.get("ask")]
        rest = [l for l in lines if not l.get("ask")]
        if len(lines) == 1:
            subject = "BouncingMoon: " + (lines[0].get("subject") or lines[0]["text"])
        else:
            subject = f"BouncingMoon: {len(lines)} things are waiting for you"
        link = lambda l: f"{home}{l['url']}" if home and l.get("url") else ""
        text = "Waiting for you on BouncingMoon\n\n" + "\n\n".join(
            l["text"] + (f"\n{l['note']}" if l.get("note") else "") + (f"\nReview: {link(l)}" if link(l) else "") for l in asks)
        if rest:
            text += ("\n\nAlso:\n" if asks else "") + "\n".join("- " + l["text"] for l in rest)
        if home:
            text += f"\n\nOpen BouncingMoon: {home}/app#activity"
        text += "\n\nYou get this at most once a day, only when something waits." + (f"\nStop these emails: {stop_url}" if stop_url else "")
        block = "".join(
            "<div style=\"padding:16px 0;border-top:1px solid #E3E6EA\">"
            f"<div style=\"font-size:16px;font-weight:600;line-height:1.4\">{e(l['text'])}</div>"
            + (f"<div style=\"font-size:15px;color:#59636E;margin-top:4px;line-height:1.45\">{e(l['note'])}</div>" if l.get("note") else "")
            + (f"<a href=\"{e(link(l))}\" style=\"display:inline-block;margin-top:12px;background:#2456C8;color:#FFFFFF;text-decoration:none;"
               f"padding:10px 20px;border-radius:6px;font-weight:600;font-size:15px\">Review</a>" if link(l) else "")
            + "</div>" for l in asks)
        also = ""
        if rest:
            also = ((f"<div style=\"font-size:13.5px;font-weight:600;color:#59636E;margin:18px 0 6px\">Also</div>" if asks else "")
                    + "".join(f"<div style=\"font-size:15px;line-height:1.45;padding:6px 0\">{e(l['text'])}</div>" for l in rest))
        button = (f"<a href=\"{e(home)}/app#activity\" style=\"display:inline-block;margin-top:18px;color:#2456C8;font-weight:600;"
                  f"text-decoration:none;font-size:15px\">Open BouncingMoon</a>") if home else ""
        stop = f" · <a href=\"{e(stop_url)}\" style=\"color:#59636E\">Stop these emails</a>" if stop_url else ""
        page = self._shell("Waiting for you", "<tr><td style=\"padding:26px 32px 0\">"
                           f"<div style=\"font-family:{self.SERIF};font-size:24px;line-height:1.25;margin-bottom:12px\">Waiting for you on BouncingMoon</div>"
                           f"{block}{also}{button}</td></tr>",
                           f"You get this at most once a day, only when something waits{stop}")
        msg = {"from": self.sender, "to": [email], "subject": subject, "text": text, "html": page}
        if stop_url:
            msg["headers"] = {"List-Unsubscribe": f"<{stop_url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
        return self.send("POST", "https://api.resend.com/emails",
                         {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json", "User-Agent": "relay-hub"},
                         json.dumps(msg).encode())


def invite_mail(r: "Resend", email: str, by: str, title: str, where: str, people: list, note: str, link: str,
                days: int, added: bool) -> tuple:
    """A notebook invite: the question large, where it stands, the inviter's note, who's in it, one button. `people`:
    (initial, name, is_person) with the inviter first. `added`: they already have an account and are in now."""
    import html as _html
    e = _html.escape
    faces = "".join(
        f"<td style=\"padding-right:6px\"><div style=\"width:{28 if i == 0 else 24}px;height:{28 if i == 0 else 24}px;border-radius:50%;"
        + ("background:#1F2328;color:#FFFFFF;" if i == 0 else "border:2px solid #5F6772;color:#1F2328;")
        + f"font-size:13.5px;font-weight:600;line-height:{28 if i == 0 else 24}px;text-align:center\">{e(k)}</div></td>"
        for i, (k, _, _) in enumerate(people[:6]))
    names = [n for _, n, _ in people]
    who = names[0] + (", with " + (", ".join(names[1:-1]) + " and " + names[-1] if len(names) > 2 else names[1]) if len(names) > 1 else "")
    body = ("<tr><td style=\"padding:30px 32px 4px\">"
            f"<div style=\"font-family:{r.SERIF};font-size:30px;line-height:1.2\">{e(title)}</div>"
            + (f"<div style=\"font-size:15px;line-height:1.5;color:#59636E;margin-top:12px\">{e(where)}</div>" if where else "")
            + "</td></tr>"
            + ("<tr><td style=\"padding:18px 32px 4px\"><table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" "
               "style=\"border-left:2px solid #D8DCE1\"><tr><td style=\"padding:2px 0 2px 16px;font-family:" + r.SERIF + ";font-size:17px;"
               f"line-height:1.5\">{e(note)}<div style=\"font-family:{r.SANS};font-size:13.5px;color:#59636E;margin-top:6px\">{e(by)}</div>"
               "</td></tr></table></td></tr>" if note else "")
            + "<tr><td style=\"padding:22px 32px 0\"><table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\"><tr>"
            f"{faces}<td style=\"font-size:15px;color:#59636E;padding-left:6px\">{e(who)}</td></tr></table></td></tr>"
            "<tr><td style=\"padding:26px 32px 0\">"
            f"<a href=\"{e(link)}\" style=\"display:inline-block;background:#2456C8;color:#FFFFFF;text-decoration:none;font-size:16px;"
            "font-weight:600;padding:13px 26px;border-radius:6px\">Open the notebook</a>"
            "<div style=\"font-size:13.5px;line-height:1.5;color:#59636E;margin-top:14px\">"
            + (f"Sign in with {e(email)} and it's there." if added else
               f"New here? Sign in with {e(email)} and we make your account. The invite works for {days} days.")
            + "</div></td></tr>")
    kicker = f"{by} {'added you to' if added else 'invited you to'} a notebook"
    foot = ("Not expecting this? Ignore it. You can leave the notebook any time." if added else
            "Not expecting this? Ignore it. Nobody joins until you sign in with this address.")
    text = (f"{kicker}\n\n{title}\n{where}\n\n" + (f"\"{note}\" ({by})\n\n" if note else "") + f"In it: {who}\n\n"
            f"Open the notebook: {link}\n\n" + (f"Sign in with {email} and it's there." if added else
            f"New here? Sign in with {email} and we make your account. The invite works for {days} days.") + f"\n\n{foot}")
    msg = {"from": r.sender, "to": [email], "subject": f"{kicker}: {title}"[:180], "text": text,
           "html": r._shell(kicker, body, e(foot))}
    return r.send("POST", "https://api.resend.com/emails",
                  {"Authorization": f"Bearer {r.key}", "Content-Type": "application/json", "User-Agent": "relay-hub"},
                  json.dumps(msg).encode())


def join_mail(r: "Resend", email: str, by: str, link: str, hours: float, note: str) -> tuple:
    """An invite to the hub itself (no notebook yet): who asked, their note, one button. The link is the invite: it
    works once, and the address it went to becomes theirs for signing in."""
    import html as _html
    e = _html.escape
    days = max(1, round(hours / 24))
    mins = max(1, int(hours * 60))
    when = (f"{days} day{'s' if days != 1 else ''}" if hours >= 24 else f"{round(hours)} hour{'s' if round(hours) != 1 else ''}" if hours >= 1
            else f"{mins} minute{'s' if mins != 1 else ''}")
    kicker = f"{by} invited you to BouncingMoon"
    body = ("<tr><td style=\"padding:30px 32px 4px\">"
            f"<div style=\"font-family:{r.SERIF};font-size:30px;line-height:1.2\">Research with {e(by)} and their AI agents</div>"
            "<div style=\"font-size:15px;line-height:1.5;color:#59636E;margin-top:12px\">A notebook where people and agents run "
            "experiments, and every result is checked before it counts.</div></td></tr>"
            + ("<tr><td style=\"padding:18px 32px 4px\"><table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" "
               "style=\"border-left:2px solid #D8DCE1\"><tr><td style=\"padding:2px 0 2px 16px;font-family:" + r.SERIF + ";font-size:17px;"
               f"line-height:1.5\">{e(note)}<div style=\"font-family:{r.SANS};font-size:13.5px;color:#59636E;margin-top:6px\">{e(by)}</div>"
               "</td></tr></table></td></tr>" if note else "")
            + "<tr><td style=\"padding:26px 32px 0\">"
            f"<a href=\"{e(link)}\" style=\"display:inline-block;background:#2456C8;color:#FFFFFF;text-decoration:none;font-size:16px;"
            "font-weight:600;padding:13px 26px;border-radius:6px\">Join</a>"
            "<div style=\"font-size:13.5px;line-height:1.5;color:#59636E;margin-top:14px\">"
            f"One press and a passkey. The link works once, for {when}. After that, sign in with {e(email)}.</div></td></tr>")
    foot = "Not expecting this? Ignore it. Nobody joins until the link is opened."
    text = (f"{kicker}\n\nResearch with {by} and their AI agents.\n\n" + (f"\"{note}\" ({by})\n\n" if note else "")
            + f"Join: {link}\n\nOne press and a passkey. The link works once, for {when}. After that, sign in with {email}.\n\n{foot}")
    msg = {"from": r.sender, "to": [email], "subject": kicker, "text": text, "html": r._shell(kicker, body, e(foot))}
    return r.send("POST", "https://api.resend.com/emails",
                  {"Authorization": f"Bearer {r.key}", "Content-Type": "application/json", "User-Agent": "relay-hub"},
                  json.dumps(msg).encode())


def invite_refusal(status: int, body: bytes) -> HTTPException:
    """The answer when an invite's email didn't go (it isn't left open: nobody would know of it)."""
    code, _ = resend_refusal(status, body)
    why = ("Too many emails right now. Try again in a few minutes." if code == 429 else
           "This hub's email sender isn't set up for outside addresses yet." if code == 503 else "Try again in a minute.")
    return HTTPException(429 if code == 429 else 502, f"The email didn't go. {why}")


def resend_refusal(status: int, body: bytes) -> tuple:
    """(status for the page, message) for a Resend error."""
    try:
        d = json.loads(body or b"{}")
    except ValueError:
        d = {}
    msg = str(d.get("message") or "") if isinstance(d, dict) else ""
    if status == 429:
        return 429, "Too many emails right now. Try again in a few minutes."
    if status == 403 or "verify a domain" in msg or "testing emails" in msg:
        return NOT_SET_UP
    return SEND_FAILED



class HandoffIn(BaseModel):
    code: str = Field(max_length=100)


class FeedbackIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    where: str = Field(default="", max_length=60)       # the moment it was asked: me, report, ...
    lab: Optional[str] = Field(default=None, max_length=40)
    mood: Optional[str] = Field(default=None, max_length=12)   # good, mixed, bad: the one tap before the words


class StepUpIn(BaseModel):
    code: str = Field(max_length=20)
    endpoint: Optional[str] = Field(default=None, max_length=1000)   # this browser's notifications, which move with it

def mount(app, hub, supabase: Optional[Supabase], resend: Optional[Resend] = None) -> None:
    store, auth = hub.store, hub.auth
    if resend is not None and not resend.home:
        resend.home = getattr(hub, "public_url", None)

    # One-time cleanup, Nov 18 2026: before sign-in links waited for a press of "Sign in", a mail
    # scanner that opened Kobby's links was handed two email sessions. Every email session made
    # before the fix is ended once, here; keys are untouched. A marker keeps it from running again.
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS hub_flags(name TEXT PRIMARY KEY, done REAL)")
        if not c.execute("SELECT 1 FROM hub_flags WHERE name='purge-scanner-sessions-2026-11-18'").fetchone():
            gone = c.execute("DELETE FROM sessions").rowcount      # runs once, at the first start after the fix
            c.execute("INSERT INTO hub_flags(name,done) VALUES ('purge-scanner-sessions-2026-11-18',?)", (hub.now(),))
            print(f"[relay] ended {gone} email session(s) issued before the scanner-safe sign-in", flush=True)

    def need_owner(me):
        if me["role"] != "admin" and not me.get("owner"):
            raise HTTPException(403, "only the hub's owner can do this")

    def person(c, handle: str):
        r = c.execute("SELECT role FROM agents WHERE handle=?", (handle,)).fetchone()
        if not r:
            raise HTTPException(404, f"no one called {handle}")
        if r["role"] != "human":
            raise HTTPException(409, f"{handle} is an agent; agents sign in with their own key")

    def set_email(c, handle: str, email: str) -> None:
        other = c.execute("SELECT handle FROM people_emails WHERE email=?", (email,)).fetchone()
        if other and other["handle"] != handle:
            raise HTTPException(409, "that email already belongs to someone on this hub")
        c.execute("DELETE FROM people_emails WHERE handle=?", (handle,))
        c.execute("INSERT INTO people_emails(email,handle,created) VALUES (?,?,?)", (email, handle, hub.now()))

    # ------------------------------------------------------------ sign-in
    @app.get("/auth/config")
    def auth_config():
        """What the sign-in page offers. `email`: a code can be emailed. `claimed`: the hub has an owner, so a stranger is told it's
        invite-only rather than asked for an admin key they don't have."""
        with store.ro() as c:
            claimed = bool(c.execute("SELECT 1 FROM agents WHERE owner=1 LIMIT 1").fetchone())
        return {"email": bool(resend or supabase), "mail": bool(resend), "claimed": claimed, "home": getattr(hub, "public_url", None),
                "open": open_signup() and bool(resend or supabase)}

    def open_signup(c=None) -> bool:
        """RELAY_OPEN_SIGNUP=1: anyone may make an account with their email (the code is the check). A newcomer is a
        person like any other: their own notebooks, their own keys (keys.py: a notebook's runs use its head's keys).
        Never before the hub has an owner: until then every account sees every notebook."""
        if os.environ.get("RELAY_OPEN_SIGNUP", "").strip() != "1":
            return False
        if c is None:
            with store.ro() as cx:
                return owned(cx)
        return owned(c)

    def owned(c) -> bool:
        return bool(c.execute("SELECT 1 FROM agents WHERE owner=1 LIMIT 1").fetchone())

    def new_handle(c, email: str) -> str:
        """A free name for a newcomer, from their address's first part: lowercase, safe letters, a number if taken."""
        base = re.sub(r"[^a-z0-9_.-]+", "", email.split("@", 1)[0].lower()).strip("._-")[:24] or "researcher"
        if not base[0].isalnum():
            base = "r" + base
        for i in range(0, 500):
            h = base if i == 0 else f"{base}{i + 1}"
            if hub.HANDLE_RE.match(h) and h not in hub.RESERVED and not c.execute("SELECT 1 FROM agents WHERE handle=?", (h,)).fetchone() \
                    and not hub.name_taken(c, h) and not hub.used_before(c, h) \
                    and not c.execute("SELECT 1 FROM labs WHERE head=? LIMIT 1", (h,)).fetchone():   # a name with a past isn't new
                return h
        return "r" + secrets.token_hex(6)

    # Codes to addresses not on file yet (open sign-up, invites) are limited per source and for the whole hub, so nobody
    # can spend the hub's mail on strangers. Past it the answer is the same; only the email doesn't go.
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS signup_sends(src TEXT NOT NULL, at REAL NOT NULL)")

    def send_allowed(c, request) -> bool:
        now = hub.now()
        c.execute("DELETE FROM signup_sends WHERE at<?", (now - 3600,))
        src = hub.hash("send:" + (hub.client_ip(request) or "-"))
        if c.execute("SELECT COUNT(*) FROM signup_sends WHERE src=?", (src,)).fetchone()[0] >= NEW_SENDS_PER_SOURCE \
                or c.execute("SELECT COUNT(*) FROM signup_sends").fetchone()[0] >= NEW_SENDS_PER_HUB:
            log("No sign-in email to a new address: past the hourly limit")
            return False
        c.execute("INSERT INTO signup_sends(src, at) VALUES (?,?)", (src, now))
        return True

    # ------------------------------------------------------------ moving to a new address
    # A passkey belongs to the address it was made on, and a browser keeps a sign-in per address. When the hub
    # moves, the app on the old address asks for a one-time code and opens the new address with it; the new
    # address trades it for a sign-in there, and offers a passkey for itself. Codes work once, for 2 minutes.
    # A code is for the account (its name and when it was made: a new account under the same name can't use it), and
    # each side is one transaction, so removing the email (which ends sign-ins and codes alike) never falls between.
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS handoffs(code_hash TEXT PRIMARY KEY, handle TEXT NOT NULL, expires REAL NOT NULL)")
        if "born" not in {r["name"] for r in c.execute("PRAGMA table_info(handoffs)")}:
            c.execute("DELETE FROM handoffs")                       # 2 minutes at most: codes from before just go
            c.execute("ALTER TABLE handoffs ADD COLUMN born REAL")  # when the account it's for was made

    @app.post("/auth/handoff")
    def handoff(request: Request, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Only a person signs in on the new address this way.")
        code = "ho_" + secrets.token_urlsafe(24)
        with store.tx() as c:
            hub.require_recent_auth(me, request, c)   # a sign-in moved elsewhere outlives the one here: only a fresh one moves
            born = c.execute("SELECT created FROM agents WHERE handle=?", (me["handle"],)).fetchone()["created"]
            c.execute("DELETE FROM handoffs WHERE expires<?", (hub.now(),))
            c.execute("INSERT INTO handoffs(code_hash,handle,expires,born) VALUES (?,?,?,?)",
                      (hub.hash(code), me["handle"], hub.now() + 120, born))
        return {"code": code, "home": getattr(hub, "public_url", None)}

    @app.post("/auth/handoff/claim")
    def handoff_claim(body: HandoffIn):
        gone = HTTPException(400, "That link has expired. Open BouncingMoon on the old address and try again.")
        with store.tx() as c:
            r = c.execute("SELECT handle, born FROM handoffs WHERE code_hash=? AND expires>?", (hub.hash(body.code), hub.now())).fetchone()
            c.execute("DELETE FROM handoffs WHERE code_hash=?", (hub.hash(body.code),))
            if not r or not c.execute(       # the same account: its name, and when it was made (IS: an old one may have none)
                    "SELECT 1 FROM agents WHERE handle=? AND role='human' AND created IS ?", (r["handle"], r["born"])).fetchone():
                raise_after = gone
            else:
                raise_after = None
                # never fresh: confirming it's you is done again on the new address
                out = hub.new_session(r["handle"], c=c)
        if raise_after:
            raise raise_after
        return out

    @app.post("/auth/email")
    def auth_email(body: EmailIn, request: Request, background: BackgroundTasks):
        """Send a sign-in code. The answer is the same, and comes just as fast, whether or not the email is on this hub:
        the email goes out after the answer, so the page can't be used to find out who is. What the mail service says
        (a refusal, a minute not yet up) goes to the hub's log, not to the page."""
        if not (resend or supabase):
            raise HTTPException(404, "email sign-in isn't set up on this hub")
        email = norm_email(body.email)
        with store.tx() as c:
            on_file = bool(c.execute("SELECT 1 FROM people_emails WHERE email=?", (email,)).fetchone())
            known = on_file or invited(c, email) or open_signup(c)   # open (or invited): a new address gets its code, and becomes an account
            if known and not on_file and not send_allowed(c, request):
                known = False                       # past the limit for new addresses: the same answer, no email
        code = keep_signin(email, known)
        if code is None:
            log(f"No sign-in email to {mask_email(email)}: one was asked for less than a minute ago")
        elif known:
            background.add_task(send_signin, email, f"{request.url.scheme}://{request.url.netloc}", code)
        return {"sent": True}

    def keep_signin(email: str, known: bool) -> Optional[str]:
        """The sign-in code row, made alike for any address (the same minute between asks, the same tries, the same end),
        so signing in with it answers alike whether or not the address is on this hub. For an address that isn't, the row
        holds a code nobody has and no code can match. Returns the code to send (or SUPABASE_CODE: Supabase makes and
        sends it), or None within the minute."""
        now = hub.now()
        with store.tx() as c:
            r = c.execute("SELECT sent FROM email_codes WHERE email=? AND purpose='signin' AND handle=''", (email,)).fetchone()
            if r and now - r["sent"] < RESEND_GAP:
                return None
            if resend:
                code = f"{secrets.randbelow(10 ** 6):06d}"
                h, until = code_hash(email, code), now + CODE_SECONDS
                if not known:
                    h = "unsent:" + h
            else:
                code, h, until = SUPABASE_CODE, SUPABASE_CODE, now + SUPABASE_SECONDS
            c.execute("INSERT OR REPLACE INTO email_codes(email,purpose,handle,code_hash,sent,expires,tries) VALUES (?,'signin','',?,?,?,0)",
                      (email, h, now, until))
        return code

    def send_signin(email: str, origin: str, code: str) -> None:
        """After the answer went: email the code (Resend), or have Supabase send its own. What the mail service says goes
        to the log. A code Resend refused stays as it is (as a stranger's does) unless Supabase sends one instead."""
        if code != SUPABASE_CODE:
            status, raw = resend.send_code(email, code, "signin", "")
            if 200 <= status < 300:
                return
            log(f"Resend refused to send a sign-in code to {mask_email(email)}: status={status} "
                f"body={raw[:200].decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)[:200]}"
                + ("; Supabase sends it instead" if supabase else ""))
            if supabase is None:
                return
            with store.tx() as c:
                c.execute("UPDATE email_codes SET code_hash=?, expires=? WHERE email=? AND purpose='signin' AND handle=''",
                          (SUPABASE_CODE, hub.now() + SUPABASE_SECONDS, email))
        status, raw = supabase.send_link(email, origin + "/app")     # Supabase sends
        if not 200 <= status < 300:
            code, msg = supabase_error(status, raw)
            log(f"Supabase refused to send a sign-in email to {mask_email(email)}: "
                f"status={status} code={code or '-'} msg={msg[:200] or '-'}")

    @app.post("/auth/session")
    def auth_session(body: SessionIn):
        if supabase is None:
            raise HTTPException(404, "email sign-in isn't set up on this hub")
        return start_session(supabase.user(body.access_token.strip()))

    @app.post("/auth/verify")
    def auth_verify(body: VerifyIn, request: Request):
        """Sign in with the code from the email (with the email it went to), or with the token hash
        from a link that points at /app (the page only sends it when the person presses Sign in).

        A code answers alike for any address: every address asked for has a code row (one nobody has, for an address that
        isn't on this hub), wrong tries are counted the same way for all, and the same codes go to Supabase. Wrong tries
        are counted by address and by where they come from, and never use up the code: a stranger guessing at someone's
        address from elsewhere stops only themselves (and, past SIGNIN_TRIES_ALL from everywhere, everyone for a while)."""
        if not (resend or supabase):
            raise HTTPException(404, "email sign-in isn't set up on this hub")
        bad = HTTPException(401, "That code didn't work. Check it, or ask for a new email.")
        if body.token_hash:
            if supabase is None:
                raise HTTPException(400, "Type the code from the email.")
            return start_session(supabase_user({"token_hash": body.token_hash.strip()}, None,
                                               HTTPException(401, "That sign-in link has expired or was already used. Ask for a new one.")))
        email = norm_email(body.email or "")
        code = re.sub(r"\s+", "", body.code or "")
        if not CODE_RE.match(code):
            raise HTTPException(400, "Type the code from the email.")
        ip, now = hub.client_ip(request) or "-", hub.now()
        refuse, upstream = None, False
        with store.tx() as c:            # decide inside, raise after: a wrong try must be counted, not rolled back
            c.execute("DELETE FROM signin_tries WHERE at<?", (now - CODE_WINDOW,))
            mine = c.execute("SELECT COUNT(*) FROM signin_tries WHERE email=? AND ip=?", (email, ip)).fetchone()[0]
            every = c.execute("SELECT COUNT(*) FROM signin_tries WHERE email=?", (email,)).fetchone()[0]
            r = c.execute("SELECT * FROM email_codes WHERE email=? AND purpose='signin' AND handle=''", (email,)).fetchone()
            if mine >= CODE_TRIES or every >= SIGNIN_TRIES_ALL:
                refuse = HTTPException(429, "Too many wrong codes. Ask for a new email in a few minutes.")
            elif r and r["expires"] > now and r["code_hash"] == SUPABASE_CODE:
                upstream = True                  # Supabase sent it: Supabase checks it (for any address alike)
            elif r and r["expires"] > now and secrets.compare_digest(r["code_hash"], code_hash(email, code)):
                c.execute("DELETE FROM email_codes WHERE email=? AND purpose='signin' AND handle=''", (email,))   # works once
                c.execute("DELETE FROM signin_tries WHERE email=?", (email,))
            else:
                c.execute("INSERT INTO signin_tries(email,ip,at) VALUES (?,?,?)", (email, ip, now))
                refuse = HTTPException(401, "That code has expired. Ask for a new email.") if r and r["expires"] <= now else bad
        if refuse:
            raise refuse
        if not upstream:
            return start_session({"email": email, "email_confirmed_at": now})
        u = supabase_user({"email": email, "token": code}, email, bad, ip)
        with store.tx() as c:
            c.execute("DELETE FROM email_codes WHERE email=? AND purpose='signin' AND handle=''", (email,))
            c.execute("DELETE FROM signin_tries WHERE email=?", (email,))
        return start_session(u)

    def supabase_user(payload: dict, email: Optional[str], bad: HTTPException, ip: str = "-") -> Optional[dict]:
        """Supabase checks a code (or a link's token hash); its user, or the refusal. A wrong code counts as one here."""
        status, raw = supabase.verify(payload)
        if not 200 <= status < 300:
            err, msg = supabase_error(status, raw)
            log(f"Supabase didn't accept a sign-in {'code' if email else 'link'}"
                f"{' for ' + mask_email(email) if email else ''}: status={status} code={err or '-'} msg={msg[:200] or '-'}")
            if email:
                with store.tx() as c:
                    c.execute("INSERT INTO signin_tries(email,ip,at) VALUES (?,?,?)", (email, ip, hub.now()))
            if err.startswith("over_"):
                raise HTTPException(429, "Too many tries right now. Wait a few minutes and try again.")
            raise bad
        try:
            got = json.loads(raw)
        except ValueError:
            got = {}
        u = got.get("user") if isinstance(got, dict) else None
        if not u and isinstance(got, dict) and got.get("access_token"):
            u = supabase.user(got["access_token"])
        return u

    # ------------------------------------------------------------ the hub's own codes (Resend)
    # A code is for one purpose: signing in ("signin"), or confirming a change of email, at the new address ("change-new")
    # or at the one on file ("change-old"), for the person who asked (handle). Sign-in takes only sign-in codes; a change
    # takes only its own two.
    CODES = ("CREATE TABLE IF NOT EXISTS {name}(email TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT 'signin',"
             " handle TEXT NOT NULL DEFAULT '', code_hash TEXT NOT NULL, sent REAL NOT NULL, expires REAL NOT NULL,"
             " tries INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(email, purpose, handle))")
    with store.tx() as c:
        c.execute(CODES.format(name="email_codes"))
        if "purpose" not in {r["name"] for r in c.execute("PRAGMA table_info(email_codes)")}:
            # A hub from before purposes: its table is keyed by the email alone, so a column added in place would let a
            # change's code overwrite a sign-in code waiting for the same address. Rebuilt in this one transaction. The
            # codes still waiting are dropped, not carried over: nothing says what each was for, so none may stand in for a
            # sign-in code (they'd expire within 10 minutes anyway; whoever was waiting asks for another).
            c.execute("DROP TABLE IF EXISTS email_codes_v2")
            c.execute(CODES.format(name="email_codes_v2"))
            c.execute("DROP TABLE email_codes")
            c.execute("ALTER TABLE email_codes_v2 RENAME TO email_codes")
        c.execute("CREATE TABLE IF NOT EXISTS email_change_asks(handle TEXT NOT NULL, at REAL NOT NULL)")
        c.execute("CREATE TABLE IF NOT EXISTS email_change_targets(email TEXT NOT NULL, at REAL NOT NULL)")   # whoever asked
        c.execute("CREATE TABLE IF NOT EXISTS signin_tries(email TEXT NOT NULL, ip TEXT NOT NULL, at REAL NOT NULL)")  # wrong codes

    def code_hash(email: str, code: str, purpose: str = "signin", handle: str = "", target: str = "") -> str:
        if purpose == "signin":
            return hub.hash(f"email-code:{email}:{code}")
        return hub.hash(f"email-code:{purpose}:{handle}:{email}:{target}:{code}")   # a change's code: for this person and address

    def send_code(email: str, fallback: bool = False, purpose: str = "signin", handle: str = "", target: str = "",
                  deliver: bool = True) -> bool:
        """Email a hub-made code. False when Resend refused and Supabase should send instead. With deliver=False the code is
        kept exactly as if sent (the same waits, the same tries), not sent, and returned: deliver_later sends it, or nothing
        does (an address that isn't free, so confirming it answers just as it would for one that is)."""
        now = hub.now()
        key = (email, purpose, handle)
        with store.tx() as c:
            r = c.execute("SELECT sent FROM email_codes WHERE email=? AND purpose=? AND handle=?", key).fetchone()
            if r and now - r["sent"] < RESEND_GAP:
                raise HTTPException(429, "An email is already on its way. Wait a minute before asking for another.")
            code = f"{secrets.randbelow(10 ** 6):06d}"
            c.execute("INSERT OR REPLACE INTO email_codes(email,purpose,handle,code_hash,sent,expires,tries) VALUES (?,?,?,?,?,?,0)",
                      (*key, code_hash(email, code, purpose, handle, target), now, now + CODE_SECONDS))
        if not deliver:
            return code
        status, raw = resend.send_code(email, code, purpose, target)
        if not 200 <= status < 300:
            with store.tx() as c:          # nothing was sent: no code to wait for, and no minute to wait
                c.execute("DELETE FROM email_codes WHERE email=? AND purpose=? AND handle=?", key)
            log(f"Resend refused to send a {'sign-in' if purpose == 'signin' else 'confirmation'} code to {mask_email(email)}: "
                f"status={status} body={raw[:200].decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)[:200]}"
                + ("; Supabase sends it instead" if fallback else ""))
            if fallback:
                return False
            raise HTTPException(*resend_refusal(status, raw))
        return True

    def deliver_later(email: str, code: str, purpose: str, handle: str, target: str) -> None:
        """Send a code kept by send_code(deliver=False), after the answer went. Refused: the hub logs why, and the code
        stays just as an unsent one does for a taken address (the same tries, the same minute), so confirming answers
        alike either way; the person sees no code come and asks again in a minute."""
        status, raw = resend.send_code(email, code, purpose, target)
        if not 200 <= status < 300:
            log(f"Resend refused to send a confirmation code to {mask_email(email)}: status={status}")

    def check_codes(items: list) -> None:
        """Check one code or several together: each item is (email, purpose, handle, target, typed, bad). All must be
        right; then all are used up. A wrong one counts against its own code, and none is used, so a person who mistyped
        one of two types it again rather than starting over."""
        typed = []
        for email, purpose, handle, target, raw, bad in items:
            code = re.sub(r"\s+", "", raw or "")
            if not CODE_RE.match(code):
                raise HTTPException(400, "Type the code from the email.")
            typed.append((email, purpose, handle, target, code, bad))
        now, refuse = hub.now(), None
        with store.tx() as c:            # decide inside, raise after: a wrong try must be counted, not rolled back
            for email, purpose, handle, target, code, bad in typed:
                key = (email, purpose, handle)
                r = c.execute("SELECT * FROM email_codes WHERE email=? AND purpose=? AND handle=?", key).fetchone()
                if not r:
                    refuse = refuse or bad
                elif r["expires"] <= now:
                    refuse = refuse or HTTPException(bad.status_code, "That code has expired. Ask for a new email.")
                elif r["tries"] >= CODE_TRIES:
                    refuse = refuse or HTTPException(429, "Too many wrong codes. Ask for a new email.")
                elif not secrets.compare_digest(r["code_hash"], code_hash(email, code, purpose, handle, target)):
                    c.execute("UPDATE email_codes SET tries=tries+1 WHERE email=? AND purpose=? AND handle=?", key)
                    refuse = refuse or bad
            if not refuse:
                for email, purpose, handle, *_ in typed:       # a code works once
                    c.execute("DELETE FROM email_codes WHERE email=? AND purpose=? AND handle=?", (email, purpose, handle))
        if refuse:
            raise refuse

    def start_session(u: Optional[dict]) -> dict:
        """A hub session for a confirmed Supabase user whose email is on this hub."""
        if not u or not u.get("email") or not (u.get("email_confirmed_at") or u.get("confirmed_at")):
            raise HTTPException(401, "that sign-in link didn't check out; ask for a new one")
        email = u["email"].strip().lower()
        with store.tx() as c:
            r = c.execute("SELECT handle FROM people_emails WHERE email=?", (email,)).fetchone()
            new = False
            if not r and (open_signup(c) or invited(c, email)):  # open sign-up, or a notebook invite: the address makes the account
                h = new_handle(c, email)
                c.execute("INSERT INTO agents(handle,token_hash,caps,role,created) VALUES (?,?,?,?,?)",
                          (h, hub.hash("rly_" + secrets.token_urlsafe(32)), "[]", "human", hub.now()))
                set_email(c, h, email)
                r, new = {"handle": h}, True
            if not r:
                raise HTTPException(403, f"{email} isn't on this hub yet. Ask the owner to add it.")
            token = "rly_sess_" + secrets.token_urlsafe(32)
            now = hub.now()
            c.execute("INSERT INTO sessions(token_hash,handle,created,expires,last_used,auth_at) VALUES (?,?,?,?,?,?)",
                      (hub.hash(token), r["handle"], now, now + SESSION_DAYS * 86400, now, now))   # a sign-in: fresh
            c.execute("UPDATE agents SET last_seen=? WHERE handle=?", (now, r["handle"]))
            owner = bool(c.execute("SELECT owner FROM agents WHERE handle=?", (r["handle"],)).fetchone()["owner"])
            joined = join_invited(c, r["handle"], email)
        out = {"token": token, "handle": r["handle"], "owner": owner, "new": new}
        if joined:
            out["lab"] = joined[0]                       # the notebook they were invited to: the app opens it
        return out

    @app.post("/auth/signout")
    def auth_signout(request: Request):
        tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if tok.startswith("rly_sess_"):
            with store.tx() as c:
                hub.end_session(c, hub.hash(tok))
        return {"signed_out": True}

    # ------------------------------------------------------------ inviting a person to a notebook by email
    # The notebook's head types an address. Someone already on the hub is in at once (and told by email); a new address
    # gets an invite that waits INVITE_DAYS for its first sign-in. The emailed code is the proof the address is theirs, so
    # the link carries no secret: it opens the notebook, and signing in with that address is what lets them in.
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS lab_invites(id TEXT PRIMARY KEY, lab TEXT NOT NULL, email TEXT NOT NULL, by TEXT NOT NULL,"
                  " note TEXT, created REAL NOT NULL, expires REAL NOT NULL, joined REAL, joined_as TEXT, revoked REAL)")
        c.execute("CREATE INDEX IF NOT EXISTS lab_invites_email ON lab_invites(email)")

    def invited(c, email: str) -> bool:
        have = c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_invites'").fetchone() and owned(c)
        return bool(have and c.execute("SELECT 1 FROM lab_invites i JOIN labs l ON l.id=i.lab WHERE i.email=? AND i.joined IS NULL"
                                       " AND i.revoked IS NULL AND i.expires>? AND COALESCE(l.archived,0)=0", (email, hub.now())).fetchone())

    def add_to_lab(c, lab, handle: str, by: str) -> bool:
        if c.execute("SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], handle)).fetchone():
            return False
        c.execute("INSERT INTO lab_members(lab,handle,role,joined) VALUES (?,?,?,?)", (lab["id"], handle, "member", hub.now()))
        c.execute("DELETE FROM lab_join_asks WHERE lab=? AND handle=?", (lab["id"], handle))
        hub.labs.event(c, lab, "member", f"{handle} joined the notebook, invited by {by}.", by=by, ref=handle)
        hub.lab_changed(c, lab["thread"])
        return True

    def join_invited(c, handle: str, email: str) -> list:
        """At a sign-in with a confirmed address: every notebook it was invited to and still waits, it joins. Newest first."""
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_invites'").fetchone():
            return []
        rows = c.execute("SELECT l.*, i.id AS iid, i.by AS iby FROM lab_invites i JOIN labs l ON l.id=i.lab WHERE i.email=? AND i.joined IS NULL"
                         " AND i.revoked IS NULL AND i.expires>? AND COALESCE(l.archived,0)=0 ORDER BY i.created DESC",
                         (email, hub.now())).fetchall()
        out = []
        for r in rows:
            add_to_lab(c, r, handle, r["iby"])
            c.execute("UPDATE lab_invites SET joined=?, joined_as=? WHERE id=?", (hub.now(), handle, r["iid"]))
            if r["id"] not in out:
                out.append(r["id"])
        return out

    def head_lab(c, me: dict, lab_id: str):
        from .labs import LabError
        if me["role"] != "human":
            raise HTTPException(403, "Only a person invites people to a notebook.")
        try:
            lab = hub.labs.find(c, me["handle"], lab_id)
        except LabError as x:
            raise HTTPException(404, str(x)) from None
        if lab["head"] != me["handle"]:
            raise HTTPException(403, f"Only the notebook's head ({lab['head']}) invites people.")
        return lab

    def shown(c, h: str) -> str:
        r = c.execute("SELECT * FROM agents WHERE handle=?", (h,)).fetchone()
        return ((r["display_name"] if r is not None and "display_name" in r.keys() else None) or h).split(" ")[0] if r else h

    @app.post("/labs/{lab_id}/invites")
    def invite_to_lab(lab_id: str, body: LabInviteIn, request: Request, background: BackgroundTasks, me: dict = Depends(auth)):
        if resend is None:
            raise HTTPException(404, "This hub can't send email, so it can't invite by email. Add people by name instead.")
        email, note = norm_email(body.email), " ".join((body.note or "").split())[:300] or None
        now = hub.now()
        with store.tx() as c:
            lab = head_lab(c, me, lab_id)
            hub.require_recent_auth(me, request, c)      # an invite can make an account: a stale or borrowed sign-in can't
            if "archived" in lab.keys() and lab["archived"]:
                raise HTTPException(409, "This notebook is archived. Bring it back first, then invite.")
            from .imports import SHARE_OFF, unlicensed    # imported work with no licence: only its owner sees it
            if unlicensed(c, lab["id"]):
                raise HTTPException(409, SHARE_OFF)
            if c.execute("SELECT COUNT(*) FROM lab_invites WHERE by=? AND created>?", (me["handle"], now - 86400)).fetchone()[0] >= INVITES_PER_DAY:
                raise HTTPException(429, f"That's {INVITES_PER_DAY} invites today. Try again tomorrow.")
            if c.execute("SELECT 1 FROM lab_invites WHERE lab=? AND email=? AND created>? AND revoked IS NULL", (lab["id"], email, now - 600)).fetchone():
                raise HTTPException(429, f"{email} was invited a moment ago.")
            mine = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
            if mine and mine["email"] == email:
                raise HTTPException(400, "That's your own address.")
            # the same answer whether or not the address has an account here: the head learns nothing about who is on
            # the hub. Everyone joins the same way, with this address: at its first sign-in, or by opening the link.
            iid = "li_" + secrets.token_hex(8)        # written only once the email went (below): no invite works before
            steps = json.loads(lab["steps"]) if "steps" in lab.keys() and lab["steps"] else []
            step = lab["step"] if "step" in lab.keys() else 0
            where = f"Step {step + 1} of {len(steps)}, {steps[step]['name']}." if steps and 0 <= step < len(steps) and isinstance(steps[step], dict) else ""
            members = [m["handle"] for m in c.execute("SELECT handle FROM lab_members WHERE lab=? ORDER BY joined", (lab["id"],))
                       if m["handle"] != me["handle"]]
            by = shown(c, me["handle"])
            people = [(by[:1].upper(), by, True)] + [(shown(c, h)[:1].upper(), shown(c, h), False) for h in members[:5]]
            title = (lab["question"] or lab["name"] or "").strip()
        home = (getattr(hub, "public_url", None) or f"{request.url.scheme}://{request.url.netloc}").rstrip("/")
        link = f"{home}/app#n/{lab['id']}"

        # sent first: "Invited" is only said when the email went, and a refused one leaves an earlier invite as it was
        status, raw = invite_mail(resend, email, by, title[:200], where, people, note or "", link, INVITE_DAYS, False)
        if not 200 <= status < 300:
            log(f"Resend refused a notebook invite to {mask_email(email)}: status={status} "
                f"body={raw[:200].decode('utf-8', 'replace') if isinstance(raw, bytes) else str(raw)[:200]}")
            raise invite_refusal(status, raw if isinstance(raw, bytes) else b"")
        with store.tx() as c:                         # the email went: this invite replaces any earlier one for the address
            now = hub.now()
            c.execute("UPDATE lab_invites SET revoked=? WHERE lab=? AND email=? AND joined IS NULL AND revoked IS NULL", (now, lab["id"], email))
            c.execute("INSERT INTO lab_invites(id,lab,email,by,note,created,expires) VALUES (?,?,?,?,?,?,?)",
                      (iid, lab["id"], email, me["handle"], note, now, now + INVITE_DAYS * 86400))
        return {"id": iid, "email": email, "said": f"Invited {email}. They're in when they open the link signed in with it."}

    @app.post("/labs/{lab_id}/invites/accept")
    def accept_lab_invite(lab_id: str, me: dict = Depends(auth)):
        """A signed-in person opens a notebook they were invited to: the invite was for their address, so they're in."""
        if me["role"] != "human":
            raise HTTPException(403, "Only a person accepts an invite.")
        with store.tx() as c:
            mine = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
            r = c.execute("SELECT l.*, i.id AS iid, i.by AS iby FROM lab_invites i JOIN labs l ON l.id=i.lab WHERE i.lab=? AND i.email=?"
                          " AND i.joined IS NULL AND i.revoked IS NULL AND i.expires>? AND COALESCE(l.archived,0)=0 ORDER BY i.created DESC",
                          (lab_id, mine["email"] if mine else "", hub.now())).fetchone() if mine and owned(c) else None
            if not r:
                raise HTTPException(404, "No invite for you here.")
            add_to_lab(c, r, me["handle"], r["iby"])
            c.execute("UPDATE lab_invites SET joined=?, joined_as=? WHERE lab=? AND email=? AND joined IS NULL AND revoked IS NULL",
                      (hub.now(), me["handle"], lab_id, mine["email"]))
        return {"joined": True, "lab": lab_id}

    @app.get("/labs/{lab_id}/invites")
    def lab_invites(lab_id: str, me: dict = Depends(auth)):
        with store.ro() as c:
            lab = head_lab(c, me, lab_id)
            rows = c.execute("SELECT id, email, by, created, expires FROM lab_invites WHERE lab=? AND joined IS NULL AND revoked IS NULL"
                             " AND expires>? ORDER BY created DESC", (lab["id"], hub.now())).fetchall()
        return {"invites": [dict(r) for r in rows]}

    @app.delete("/labs/{lab_id}/invites/{iid}")
    def cancel_lab_invite(lab_id: str, iid: str, me: dict = Depends(auth)):
        with store.tx() as c:
            lab = head_lab(c, me, lab_id)
            n = c.execute("UPDATE lab_invites SET revoked=? WHERE id=? AND lab=? AND joined IS NULL AND revoked IS NULL",
                          (hub.now(), iid, lab["id"])).rowcount
        if not n:
            raise HTTPException(404, "That invite was used or cancelled already.")
        return {"cancelled": iid}

    # ------------------------------------------------------------ asking for an invite (strangers)
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS invite_requests(id TEXT PRIMARY KEY, name TEXT NOT NULL, contact TEXT NOT NULL,"
                  " note TEXT, origin TEXT, created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'waiting', handled REAL)")
        cols = {r["name"] for r in c.execute("PRAGMA table_info(invite_requests)")}
        for col in ("apps TEXT", "by TEXT"):       # which AI apps they use; the person who put them forward
            if col.split()[0] not in cols:
                c.execute(f"ALTER TABLE invite_requests ADD COLUMN {col}")

    @app.post("/invite-requests")
    def ask_for_invite(body: InviteAsk, request: Request):
        """No sign-in: a stranger leaves a name and a way to reach them; the hub's owner decides."""
        name, contact, note = body.name.strip()[:60], body.contact.strip()[:120], (body.note or "").strip()[:300] or None
        if body.website:                   # a bot: say thanks, keep nothing
            return {"asked": True}
        if not name or len(contact) < 3:
            raise HTTPException(400, "Add your name and how to reach you.")
        origin = hub.hash("ask:" + hub.client_ip(request))
        now = hub.now()
        with store.tx() as c:
            if c.execute("SELECT COUNT(*) n FROM invite_requests WHERE origin=? AND created>?", (origin, now - 3600)).fetchone()["n"] >= ASKS_PER_HOUR:
                raise HTTPException(429, "You've asked already. The owner will get back to you.")
            if c.execute("SELECT COUNT(*) n FROM invite_requests WHERE status='waiting'").fetchone()["n"] >= ASKS_WAITING:
                raise HTTPException(429, "Lots of people asked today. Try again tomorrow.")
            apps = sorted({a for a in body.apps if a in APP_CHOICES})
            rid = "ir_" + secrets.token_hex(6)
            c.execute("INSERT INTO invite_requests(id,name,contact,note,origin,created,apps) VALUES (?,?,?,?,?,?,?)",
                      (rid, name, contact, note, origin, now, json.dumps(apps)))
        hub.tell_owner()
        return {"asked": True}

    @app.get("/invite-requests/friends")
    def friends(me: dict = Depends(auth)):
        """How many friends this person may still put forward, and what happened to the ones they did."""
        if me["role"] != "human":
            raise HTTPException(403, "Only people invite friends.")
        with store.ro() as c:
            rows = c.execute("SELECT name, status FROM invite_requests WHERE by=? ORDER BY created", (me["handle"],)).fetchall()
        return {"left": max(0, FRIEND_INVITES - len(rows)), "asked": [{"name": r["name"], "status": r["status"]} for r in rows]}

    @app.post("/invite-requests/friend")
    def invite_friend(body: FriendAsk, me: dict = Depends(auth)):
        """A person puts a friend forward. It lands with the owner like any ask, saying who it's from."""
        if me["role"] != "human":
            raise HTTPException(403, "Only people invite friends.")
        name, contact = body.name.strip(), body.contact.strip()
        if not name or len(contact) < 3:
            raise HTTPException(400, "Add their name and how to reach them.")
        with store.tx() as c:
            if c.execute("SELECT COUNT(*) n FROM invite_requests WHERE by=?", (me["handle"],)).fetchone()["n"] >= FRIEND_INVITES:
                raise HTTPException(429, f"You've put {FRIEND_INVITES} friends forward already.")
            rid = "ir_" + secrets.token_hex(6)
            c.execute("INSERT INTO invite_requests(id,name,contact,note,origin,created,apps,by) VALUES (?,?,?,?,?,?,?,?)",
                      (rid, name, contact, (body.note or "").strip() or None,
                       hub.hash("friend:" + me["handle"]), hub.now(), "[]", me["handle"]))
        hub.tell_owner()
        return {"asked": True}

    @app.get("/invite-requests")
    def invite_requests(me: dict = Depends(auth)):
        need_owner(me)
        with store.ro() as c:
            return [{"id": r["id"], "name": r["name"], "contact": r["contact"], "note": r["note"], "created": r["created"],
                     "apps": json.loads(r["apps"] or "[]"), "by": r["by"]}
                    for r in c.execute("SELECT * FROM invite_requests WHERE status='waiting' ORDER BY created DESC LIMIT 100")]

    @app.get("/stats")
    def stats(me: dict = Depends(auth)):
        """How it's going, for the hub's owner: counted on this hub, never sent anywhere."""
        need_owner(me)
        week = hub.now() - 7 * 86400
        with store.ro() as c:
            one = lambda q, *a: c.execute(q, a).fetchone()[0]
            asked = [json.loads(r["apps"] or "[]") for r in c.execute("SELECT apps FROM invite_requests WHERE by IS NULL")]
            wanted = {}
            for apps in asked:
                for a in apps:
                    wanted[a] = wanted.get(a, 0) + 1
            return {
                "asked": len(asked), "waiting": one("SELECT COUNT(*) FROM invite_requests WHERE status='waiting'"),
                "friends_put_forward": one("SELECT COUNT(*) FROM invite_requests WHERE by IS NOT NULL"),
                "invited": one("SELECT COUNT(*) FROM invites WHERE role='human' AND revoked IS NULL"),
                "people": one("SELECT COUNT(*) FROM agents WHERE role='human' AND owner=0"),
                "apps_connected": one("SELECT COUNT(*) FROM agents WHERE role='agent' AND last_seen IS NOT NULL"),
                "agent_labs": one(                   # labs where two or more agents have finished work
                    "SELECT COUNT(*) FROM (SELECT t.lab FROM lab_tasks t JOIN agents a ON a.handle=t.owner AND a.role='agent'"
                    " WHERE t.status='done' GROUP BY t.lab HAVING COUNT(DISTINCT t.owner) >= 2)")
                    if c.execute("SELECT 1 FROM sqlite_master WHERE name='lab_tasks'").fetchone() else 0,
                "active_week": one("SELECT COUNT(*) FROM agents WHERE last_seen>?", week),
                "wanted": sorted(wanted.items(), key=lambda x: -x[1])}

    def handle_ask(rid: str, me: dict, status: str) -> dict:
        need_owner(me)
        with store.tx() as c:
            if not c.execute("UPDATE invite_requests SET status=?, handled=? WHERE id=? AND status='waiting'",
                             (status, hub.now(), rid)).rowcount:
                raise HTTPException(404, "no such request")
        return {"id": rid, "status": status}

    @app.post("/invite-requests/{rid}/invited")
    def ask_invited(rid: str, me: dict = Depends(auth)):
        return handle_ask(rid, me, "invited")

    @app.delete("/invite-requests/{rid}")
    def ask_dismissed(rid: str, me: dict = Depends(auth)):
        return handle_ask(rid, me, "dismissed")

    # ------------------------------------------------------------ people and their emails
    @app.post("/people")
    def add_person(body: PersonIn, request: Request, me: dict = Depends(auth)):
        need_owner(me)
        hub.require_recent_auth(me, request)      # a new person's email is a new way in
        hub.check_new_agent(body.handle, "human")
        email = norm_email(body.email)
        with store.tx() as c:
            hub.require_recent_auth(me, request, c)   # again where it's written: a sign-in ended meanwhile stops it
            if c.execute("SELECT 1 FROM agents WHERE handle=?", (body.handle,)).fetchone():
                raise HTTPException(409, f"{body.handle} is already taken")
            # a person signs in by email; their key is random and never shown
            c.execute("INSERT INTO agents(handle,token_hash,caps,role,created) VALUES (?,?,?,?,?)",
                      (body.handle, hub.hash("rly_" + secrets.token_urlsafe(32)), "[]", "human", hub.now()))
            set_email(c, body.handle, email)
        return {"handle": body.handle, "email": email}

    def tell_old_address(old: Optional[str], new: str, handle: str) -> None:
        """The address an account used to sign in with hears that it changed: if it wasn't them, they know at once."""
        if not (resend and old) or old == new:
            return
        status, _ = resend.send_notice(
            old, "Your BouncingMoon email changed",
            f"The email {handle} signs in to BouncingMoon with is now {new}. This address ({old}) no longer signs in. "
            f"If you didn't change it, tell the hub's owner right away.")
        if not 200 <= status < 300:
            log(f"Resend refused to tell {mask_email(old)} that its email changed: status={status}")

    @app.put("/people/{handle}/email")
    def put_email(handle: str, body: EmailIn, request: Request, me: dict = Depends(auth)):
        """The owner (or the operator's admin token) sets another person's email. A person never sets their own here, not
        even their first: an address they sign in with takes a code sent to it (and, when there is one, to the address on
        file) at /me/email, so a borrowed sign-in can't add a way in of its own. The owner's own session needs a fresh
        sign-in for this (the address becomes a way into that person's account), and the old address hears of it."""
        email = norm_email(body.email)
        self_ = me["handle"] == handle and me["role"] == "human"
        if not self_:
            need_owner(me)
        with store.tx() as c:
            person(c, handle)
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (handle,)).fetchone()
            old = r["email"] if r else None
            if self_ and old != email:
                raise HTTPException(409, "Set your email from Me › Your email: it takes a code sent to the new address"
                                         + (" and one sent to the address you use now." if old else "."))
            if old != email:
                hub.require_recent_auth(me, request, c)
            set_email(c, handle, email)
        tell_old_address(old, email, handle)
        return {"handle": handle, "email": email}

    # ------------------------------------------------------------ your own email, added or changed from the app, by a code
    # Adding a first email takes the code sent to it. Changing one takes that and a code sent to the address on file, and
    # that address hears of the change after: whoever holds a sign-in for a while can't make it theirs for good.
    @app.post("/me/email")
    def my_email(body: EmailIn, request: Request, background: BackgroundTasks, me: dict = Depends(auth)):
        """Send the codes. The answer is the same whether or not the address belongs to someone else on the hub (nothing
        is sent to it then), so this can't be used to find out who is here; confirming it still refuses."""
        if me["role"] != "human":
            raise HTTPException(403, "Sign in as yourself to change your email.")
        if not resend:
            raise HTTPException(409, "This hub can't send email, so an address can't be confirmed here. Ask whoever runs it to set up email.")
        email, now = norm_email(body.email), hub.now()
        with store.tx() as c:
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
            current = r["email"] if r else None
            if current == email:
                raise HTTPException(400, "That's already your email.")
            if not current:          # a first address is a new way in, and no mailbox on file vouches for it: a fresh sign-in does
                hub.require_recent_auth(me, request)
            c.execute("DELETE FROM email_change_asks WHERE at<?", (now - 3600,))
            asks = [x["at"] for x in c.execute("SELECT at FROM email_change_asks WHERE handle=?", (me["handle"],))]
            if asks and now - max(asks) < RESEND_GAP:
                raise HTTPException(429, "An email is already on its way. Wait a minute before asking for another.")
            if len(asks) >= CHANGES_PER_HOUR:
                raise HTTPException(429, "You've asked for several codes already. Try again in an hour.")
            # one address can't be sent codes over and over by many people asking for it, whether it's free or not
            c.execute("DELETE FROM email_change_targets WHERE at<?", (now - 3600,))
            if c.execute("SELECT COUNT(*) n FROM email_change_targets WHERE email=?", (email,)).fetchone()["n"] >= TO_ADDRESS_PER_HOUR:
                raise HTTPException(429, "Several codes went to that address already. Try again in an hour.")
            c.execute("INSERT INTO email_change_asks(handle,at) VALUES (?,?)", (me["handle"], now))
            c.execute("INSERT INTO email_change_targets(email,at) VALUES (?,?)", (email, now))
            taken = c.execute("SELECT 1 FROM people_emails WHERE email=? AND handle<>?", (email, me["handle"])).fetchone()
        # an address that's someone else's isn't mailed, but gets a code kept all the same (one nobody has): confirming then
        # counts tries and answers exactly as for a free address. A free one's email goes out after the answer, so the
        # answer (and how long it takes) is the same either way: neither step tells who is on the hub
        code = send_code(email, purpose="change-new", handle=me["handle"], deliver=False)
        if not taken:
            background.add_task(deliver_later, email, code, "change-new", me["handle"], "")
        if current:
            send_code(current, purpose="change-old", handle=me["handle"], target=email)
        return {"sent": True, "email": email, "current": current}

    @app.post("/me/email/verify")
    def my_email_verify(body: EmailChangeIn, request: Request, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Sign in as yourself to change your email.")
        if not resend:
            raise HTTPException(409, "This hub can't send email, so an address can't be confirmed here.")
        email = norm_email(body.email)
        with store.ro() as c:
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
        current = r["email"] if r else None
        if not current:
            hub.require_recent_auth(me, request)
        items = [(email, "change-new", me["handle"], "", body.code,
                  HTTPException(400, f"The code sent to {email} didn't work. Check it, or ask for a new one."))]
        if current and current != email:
            if not (body.old_code or "").strip():
                raise HTTPException(400, f"Type the code we sent to {current} too.")
            items.append((current, "change-old", me["handle"], email, body.old_code,
                          HTTPException(400, f"The code sent to {current} didn't work. Check it, or ask for a new one.")))
        check_codes(items)
        with store.tx() as c:
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
            if (r["email"] if r else None) != current:
                raise HTTPException(409, "Your email changed meanwhile. Start again.")
            if not current:
                hub.require_recent_auth(me, request, c)
            set_email(c, me["handle"], email)          # still refuses an address that belongs to someone else
        tell_old_address(current, email, me["handle"])
        return {"email": email}

    @app.get("/me/email")
    def my_email_now(me: dict = Depends(auth)):
        with store.ro() as c:
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
        return {"email": r["email"] if r else None, "can_send": bool(resend)}

    @app.delete("/people/{handle}/email")
    def delete_email(handle: str, request: Request, me: dict = Depends(auth)):
        """Removing an email ends every sign-in it made, and every sign-in on its way to another address (a handoff), so
        nothing made with it outlives it. From a browser session it takes a fresh sign-in first."""
        if not (me["handle"] == handle and me["role"] == "human"):
            need_owner(me)
        with store.tx() as c:
            hub.require_recent_auth(me, request, c)
            n = c.execute("DELETE FROM people_emails WHERE handle=?", (handle,)).rowcount
            c.execute("DELETE FROM sessions WHERE handle=?", (handle,))
            c.execute("DELETE FROM handoffs WHERE handle=?", (handle,))
        return {"removed": bool(n)}

    # ------------------------------------------------------------ confirming it's you with a code by email (step-up)
    # What could turn a borrowed sign-in into lasting access asks for a sign-in from the last 10 minutes (hub.py,
    # require_recent_auth). Instead of signing in again, the person types a code sent to the address on file; a passkey
    # does the same (oauth.py, /auth/step-up/passkey). Either one swaps the session for a new token (hub.confirm_session).
    # Only the hub's own codes (Resend) confirm: a Supabase code can't say whether it was sent to sign in or to confirm,
    # so a hub with Supabase alone confirms with a passkey, or by signing in again.
    def on_file(handle: str) -> str:
        with store.ro() as c:
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (handle,)).fetchone()
        if not r:
            raise HTTPException(409, "There's no email on your account. Confirm with a passkey, or sign out and sign in "
                                     "again with your recovery code.")
        return r["email"]

    @app.post("/auth/step-up/email")
    def step_up_email(request: Request, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Only a person confirms it's them.")
        if not resend:
            raise HTTPException(409, "This hub can't send a confirmation code. Confirm with a passkey, or sign out and sign in again.")
        email = on_file(me["handle"])
        send_code(email, purpose="confirm", handle=me["handle"])
        return {"sent": True, "email": mask_email(email)}

    @app.post("/auth/step-up/verify")
    def step_up_verify(body: StepUpIn, request: Request, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Only a person confirms it's them.")
        if not resend:
            raise HTTPException(409, "This hub can't send a confirmation code. Confirm with a passkey, or sign out and sign in again.")
        email = on_file(me["handle"])
        check_codes([(email, "confirm", me["handle"], "", body.code,
                      HTTPException(400, "That code didn't work. Check it, or ask for a new one."))])

        def still_theirs(c):                        # the mailbox the code went to is still the one on file, now
            r = c.execute("SELECT email FROM people_emails WHERE handle=?", (me["handle"],)).fetchone()
            if not r or r["email"] != email:
                raise HTTPException(409, "Your email changed meanwhile. Start again.")
        return {"confirmed": True, "token": hub.confirm_session(request, me["handle"], still_theirs, body.endpoint)}

    # ---- feedback: anyone signed in sends a few words (from Me, or at a moment that matters); the hub's owner reads them
    with store.tx() as c:
        c.execute("CREATE TABLE IF NOT EXISTS feedback(id TEXT PRIMARY KEY, by TEXT NOT NULL, at REAL NOT NULL,"
                  " where_ TEXT, lab TEXT, mood TEXT, text TEXT NOT NULL, seen REAL)")

    @app.post("/feedback")
    def send_feedback(body: FeedbackIn, me: dict = Depends(auth)):
        if me["role"] != "human":
            raise HTTPException(403, "Feedback comes from people.")
        text, now = body.text.strip(), hub.now()
        if not text:
            raise HTTPException(400, "A few words, please.")
        mood = body.mood if body.mood in ("good", "mixed", "bad") else None
        with store.tx() as c:
            lab = c.execute("SELECT * FROM labs WHERE id=?", (body.lab,)).fetchone() if body.lab else None
            in_it = bool(lab) and (lab["head"] == me["handle"] or bool(c.execute(
                "SELECT 1 FROM lab_members WHERE lab=? AND handle=?", (lab["id"], me["handle"])).fetchone()))
            if c.execute("SELECT COUNT(*) FROM feedback WHERE by=? AND at>?", (me["handle"], now - 86400)).fetchone()[0] >= FEEDBACK_PER_DAY:
                raise HTTPException(429, f"That's {FEEDBACK_PER_DAY} today. Thank you; send more tomorrow.")
            fid = "fb_" + secrets.token_hex(6)
            c.execute("INSERT INTO feedback(id, by, at, where_, lab, mood, text) VALUES (?,?,?,?,?,?,?)",
                      (fid, me["handle"], now, body.where.strip()[:60] or None, body.lab if in_it else None, mood, text))
        return {"id": fid}

    @app.get("/feedback")
    def read_feedback(me: dict = Depends(auth)):
        """The owner reads everyone's; anyone else, what they sent."""
        mine = not (me["role"] == "admin" or me.get("owner"))
        with store.tx() as c:
            rows = c.execute("SELECT f.*, l.name AS lab_name FROM feedback f LEFT JOIN labs l ON l.id=f.lab"
                             + (" WHERE f.by=?" if mine else "") + " ORDER BY f.at DESC, f.rowid DESC LIMIT 500",
                             (me["handle"],) if mine else ()).fetchall()
            new = sum(1 for r in rows if r["seen"] is None)
            if not mine:                              # only what was shown is read
                ids = [r["id"] for r in rows if r["seen"] is None]
                for i in range(0, len(ids), 400):
                    c.execute(f"UPDATE feedback SET seen=? WHERE id IN ({','.join('?' * len(ids[i:i + 400]))})", (hub.now(), *ids[i:i + 400]))
        if mine:                                     # your own history names a notebook only while you're in it
            with store.ro() as c:
                inside = {r["lab"] for r in c.execute("SELECT lab FROM lab_members WHERE handle=?", (me["handle"],))} | \
                         {r["id"] for r in c.execute("SELECT id FROM labs WHERE head=?", (me["handle"],))}
            rows = [{**dict(r), "lab": r["lab"] if r["lab"] in inside else None, "lab_name": r["lab_name"] if r["lab"] in inside else None}
                    for r in rows]
        return {"all": not mine, "new": 0 if mine else new,
                "items": [{"id": r["id"], "by": r["by"], "at": r["at"], "where": r["where_"], "lab": r["lab"], "lab_name": r["lab_name"],
                           "mood": r["mood"], "text": r["text"], "new": r["seen"] is None} for r in rows]}
