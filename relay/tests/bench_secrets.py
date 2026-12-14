"""python -m relay.tests.bench_secrets [folder …]: Keys found and fully taken out: detect-secrets 1.5 alone vs with imports.EXTRA. Fake keys in each provider's format,
each in two lines of code: assigned to a name that says it's a key, and passed bare to a call."""
import os, random, shutil, string, subprocess, sys, tempfile
from relay import imports as IM
r = random.Random(7); A = string.ascii_letters + string.digits
g = lambda n, al=A: "".join(r.choice(al) for _ in range(n))
KEYS = {
 "AWS access key": "AKIA" + g(16, string.ascii_uppercase + string.digits),
 "GitHub token": "ghp_" + g(36), "GitLab token": "glpat-" + g(20), "Slack bot token": "xoxb-" + g(10, string.digits) + "-" + g(12, string.digits) + "-" + g(24),
 "Stripe key": "sk_live_" + g(24), "SendGrid key": "SG." + g(22) + "." + g(43), "npm token": "npm_" + g(36), "PyPI token": "pypi-AgEIcHlwaS5vcmc" + g(80),
 "OpenAI key (old)": "sk-" + g(20) + "T3BlbkFJ" + g(20), "Discord bot token": "MT" + g(24) + "." + g(6) + "." + g(27),
 "Telegram bot token": g(9, string.digits) + ":AA" + g(33), "Twilio key": "SK" + g(32, "0123456789abcdef"), "Mailchimp key": g(32, "0123456789abcdef") + "-us12",
 "JWT": "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + g(43),
 "Hugging Face token": "hf_" + g(34), "Anthropic key": "sk-ant-api03-" + g(40), "OpenAI project key": "sk-proj-" + g(48),
 "Google API key": "AIza" + g(35), "Modal token id": "ak-" + g(22), "Modal token secret": "as-" + g(22), "Replicate token": "r8_" + g(37),
 "Azure storage key": "DefaultEndpointsProtocol=https;AccountName=x;AccountKey=" + g(86) + "==", "Basic auth URL": "https://user:" + g(16) + "@example.com/x",
 "Square OAuth": "sq0csp-" + g(43),
}
def run(extra):
    keep = IM.EXTRA
    IM.EXTRA = IM.EXTRA if extra else []
    try:
        caught = {}
        for ctx in ("named", "call", "bare"):
            d = tempfile.mkdtemp()
            lines = [f'API_TOKEN = "{v}"' if ctx == "named" else f'client = connect("{v}")' if ctx == "call" else f'print(login("{v}"))' for v in KEYS.values()]
            with open(os.path.join(d, "run.py"), "w") as f: f.write("\n".join(lines) + "\n")
            IM.take_out_secrets(d, [("run.py", 1)])
            text = open(os.path.join(d, "run.py")).read()
            caught[ctx] = [k for k, v in KEYS.items() if v not in text]
            shutil.rmtree(d)
        return caught
    finally:
        IM.EXTRA = keep
def stock(path, rel):
    """detect-secrets as it comes: every detector here in one pass, its default filters."""
    from detect_secrets.core.scan import scan_file
    from detect_secrets.settings import transient_settings
    with IM._SCAN, transient_settings({"plugins_used": [{"name": p} for p in IM.PLUGINS]}):
        found = list(scan_file(path))
    lines = open(path).read().split("\n")
    return [(s.line_number, s.type, v) for s in found for v in KEYS.values() if v in lines[s.line_number - 1]]
real = IM.find_secrets
IM.find_secrets = stock
c = run(False)
print("stock detect-secrets (default filters)", {k: f"{len(v)} of {len(KEYS)}" for k, v in c.items()})
IM.find_secrets = real
for extra in (False, True):
    c = run(extra)
    print("plus imports.EXTRA" if extra else "key formats without the indirect-reference filter", {k: f"{len(v)} of {len(KEYS)}" for k, v in c.items()})
    print("  missed:", {k: sorted(set(KEYS) - set(v)) for k, v in c.items()})
# false matches: folders of real work given on the command line (the two reproduction Spaces were measured)
for sp in sys.argv[1:]:
    d = tempfile.mkdtemp(); shutil.copytree(sp, d, dirs_exist_ok=True)
    taken, refused = IM.take_out_secrets(d, IM.tree(d)); shutil.rmtree(d)
    print(os.path.basename(sp.rstrip("/")), "taken out (false matches):", len(taken), taken[:3], "refused:", len(refused))
