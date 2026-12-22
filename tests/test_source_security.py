"""
The gate that runs before a host is used.

Standing instruction, 2026-12-22: every website accessed or about to be
accessed is evaluated for security threats before use. These tests pin
the two judgements in that gate that are easy to get wrong and
dangerous in both directions.

Offline. No network, no database.
"""
from __future__ import annotations

import pytest

pytest.importorskip("requests")

import check_source_security as css   # noqa: E402

UNREACHED = "no TLS connection: [Errno -3] Temporary failure in name resolution"
NO_ROBOTS = ("robots.txt could not be read, so its rules are unknown "
             "and RFC 9309 says assume disallow")


def test_a_host_we_never_reached_gets_no_verdict_about_itself() -> None:
    """Run from a sandbox whose egress proxy answers 403 for everything,
    the first version printed BLOCKED for planet4589.org — a host that
    is perfectly healthy and that this project already uses daily.

    BLOCKED reads as "this host excludes us". The truth was "we never
    got there". The API policy records watch.py making the mirror image
    of this mistake from the same kind of environment."""
    assert css.verdict_for(False, UNREACHED, False, NO_ROBOTS) == "UNREACHABLE"
    assert css.verdict_for(False, "ProxyError", False, NO_ROBOTS) \
        == "UNREACHABLE"


def test_blocked_is_reserved_for_answers_from_the_host() -> None:
    """Both of these are the host speaking: its robots.txt named this
    agent, or its certificate failed to verify. Neither is our network
    having an opinion."""
    # space.skyrocket.de names ClaudeBot, Claude-Web and anthropic-ai.
    assert css.verdict_for(True, "TLSv1.3", False,
                           "robots.txt disallows it") == "BLOCKED"
    assert css.verdict_for(False, "CERTIFICATE DID NOT VERIFY: expired",
                           True, "robots.txt allows it") == "BLOCKED"


def test_the_best_verdict_is_never_permitted() -> None:
    """Terms are a human judgement. A parser deciding that a licence
    permits ingestion is the failure this gate exists to prevent, so
    the top of its scale is READ-FIRST."""
    best = css.verdict_for(True, "TLSv1.3", True, "robots.txt allows it")
    assert best == "READ-FIRST"
    assert "PERMITTED" not in {
        css.verdict_for(a, n, r, w)
        for a, n, r, w in [(True, "TLSv1.3", True, "allows"),
                           (False, UNREACHED, False, NO_ROBOTS),
                           (True, "TLSv1.3", False, "disallows")]}


def test_an_auth_host_is_recognised_rather_than_followed() -> None:
    """agi.com/resources/satdb/ 302s to login.agicom.net — a sign-in
    page on another host, not a data source. A checker that reported
    only the first status would have called it live."""
    for host in ("login.agicom.net", "accounts.google.com",
                 "auth.example.org", "sso.vendor.com",
                 "account.sdo.esoc.esa.int"):
        assert any(h in host for h in css.AUTH_HINTS), host
    for host in ("planet4589.org", "space.oscar.wmo.int", "www.ucs.org"):
        assert not any(h in host for h in css.AUTH_HINTS), host


def test_policy_links_are_listed_not_interpreted() -> None:
    """The gate surfaces what a person must read. It must never decide
    that a licence permits anything."""
    class Resp:
        headers = {"content-type": "text/html; charset=utf-8"}
        text = ('<a href="/about/terms-of-use.htm">Terms of Use</a>'
                '<a href="/about/ai-policy.htm">AI policy</a>'
                '<a href="/data/satcat.tsv">Download</a>'
                '<a href="/legal/copyright">Copyright</a>')
    links = css.policy_links(Resp(), "https://example.org/x")
    assert "https://example.org/about/terms-of-use.htm" in links
    assert "https://example.org/about/ai-policy.htm" in links
    assert "https://example.org/legal/copyright" in links
    assert not any("satcat.tsv" in lk for lk in links)


def test_a_non_html_response_yields_no_policy_links() -> None:
    """A .tsv endpoint has no links to read, and regexing a 15 MB data
    file for href= would be slow and would find nothing."""
    class Resp:
        headers = {"content-type": "text/tab-separated-values"}
        text = "a\\tb\\tc"
    assert css.policy_links(Resp(), "https://example.org/d.tsv") == []
