"""How long the helper waits after an app says its usage limit ran out (relay/cli.py limit_until).

The live case: Codex said "try again at 4:50 PM" at 16:50:05. The helper read 16:50 today as already past, and
slept until 16:50 tomorrow, although Codex worked again at once.
"""
import time

import pytest

from relay import cli

NEEDS_PATCH = pytest.mark.xfail(strict=True, reason="needs the signed cli.py patch from PR #305")


def local(y, mo, d, h, mi, s=0):
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


NOW = local(2026, 12, 20, 16, 50, 5)    # when the live wake failed
CODEX = "ERROR: You've hit your usage limit. Upgrade to Plus to continue using Codex, or try again at %s."


# ------------------------------------------------------------------ a clock time only just past: the limit resets now
@NEEDS_PATCH
def test_the_time_said_a_few_seconds_ago_is_retried_within_minutes():
    until = cli.limit_until(CODEX % "4:50 PM", NOW)
    assert NOW + 60 <= until <= NOW + 10 * 60          # the live case: not tomorrow at 16:50


@NEEDS_PATCH
def test_the_time_said_twenty_minutes_ago_is_retried_within_minutes():
    now = local(2026, 12, 20, 17, 10)
    until = cli.limit_until(CODEX % "4:50 PM", now)
    assert now + 60 <= until <= now + 10 * 60


# ------------------------------------------------------------------ unchanged: a time well past is tomorrow's, a later one today's
def test_a_time_well_past_is_tomorrows():
    now = local(2026, 12, 20, 23, 0)
    assert cli.limit_until(CODEX % "9:00 AM", now) == local(2026, 12, 21, 9, 0)


def test_a_time_most_of_an_hour_past_is_tomorrows():
    assert cli.limit_until(CODEX % "4:00 PM", NOW) == local(2026, 12, 21, 16, 0)


def test_a_time_later_today_is_today():
    assert cli.limit_until(CODEX % "6:15 PM", NOW) == local(2026, 12, 20, 18, 15)
    assert cli.limit_until("Claude usage: limit reached · resets 7pm", NOW) == local(2026, 12, 20, 19, 0)


def test_a_dated_time_tomorrow_is_tomorrow_even_at_the_same_clock_time():
    assert cli.limit_until(CODEX % "Dec 21st, 4:50 PM", NOW) == local(2026, 12, 21, 16, 50)


# ------------------------------------------------------------------ a date said with the time is used
@NEEDS_PATCH
def test_a_dated_time_days_ahead_is_that_day(monkeypatch):
    monkeypatch.setattr(cli, "LIMIT_MAX", 7 * 86400)
    assert cli.limit_until(CODEX % "Dec 22nd, 6:00 PM", NOW) == local(2026, 12, 22, 18, 0)
    assert cli.limit_until(CODEX % "Dec 23, 2026 9:00 AM", NOW) == local(2026, 12, 23, 9, 0)


@NEEDS_PATCH
def test_a_date_without_a_year_in_january_said_in_december_is_next_year(monkeypatch):
    monkeypatch.setattr(cli, "LIMIT_MAX", 30 * 86400)
    assert cli.limit_until("5-hour limit reached · resets Jan 3 9am", NOW) == local(2027, 1, 3, 9, 0)


@NEEDS_PATCH
def test_a_dated_time_past_the_cap_waits_only_the_cap():
    assert cli.limit_until("Weekly limit reached · resets Jan 3, 2027 9am", NOW) == NOW + cli.LIMIT_MAX
    assert cli.limit_until(CODEX % "Dec 22nd, 6:00 PM", NOW) == NOW + cli.LIMIT_MAX


@NEEDS_PATCH
def test_a_dated_time_already_past_is_retried_within_minutes():
    until = cli.limit_until(CODEX % "Dec 19th, 4:50 PM", NOW)
    assert NOW + 60 <= until <= NOW + 10 * 60


# ------------------------------------------------------------------ unchanged: the other ways an app says when
def test_an_epoch_is_used_as_it_is():
    assert cli.limit_until("Claude AI usage limit reached|%d" % (NOW + 600), NOW) == NOW + 600
    assert cli.limit_until("Claude AI usage limit reached|%d" % (NOW - 600), NOW) == NOW + 60     # held to a minute
    assert cli.limit_until("Claude AI usage limit reached|%d" % (NOW + 9 * 86400), NOW) == NOW + cli.LIMIT_MAX


def test_try_again_in_counts_from_now():
    assert cli.limit_until("You've hit your usage limit. Try again in 2h 5m.", NOW) == NOW + 2 * 3600 + 5 * 60
    assert cli.limit_until("usage limit. try again in 1 day and 3 hours", NOW) == NOW + cli.LIMIT_MAX
    assert cli.limit_until("usage limit. try again in 30 seconds", NOW) == NOW + 60


def test_no_time_said_waits_the_default_and_no_limit_said_is_none():
    assert cli.limit_until("You've hit your limit", NOW) == NOW + cli.LIMIT_WAIT
    assert cli.limit_until("all fine, exit 1", NOW) is None
