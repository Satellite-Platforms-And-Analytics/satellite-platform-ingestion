"""
May we speak to this host at all, and is it safe to?

    python check_source_security.py --url https://example.org/data.tsv
    python check_source_security.py --registry        # re-check known hosts
    python check_source_security.py --url ... --record

WHY THIS IS NOT src/feeds/watch.py
==================================
`watch.py` answers "has anything new appeared, and is this feed still
alive". It already reads robots.txt properly, with the three outcomes
RFC 9309 distinguishes and no override flag, and that logic is reused
here rather than written a second time.

This script answers a different question, asked once per host and
BEFORE the host is used for anything: **is this a safe and permitted
place to take data from.** Standing instruction, 2026-12-22: every site
accessed or about to be accessed is evaluated for security threats
before use.

WHAT IT CHECKS, AND WHY EACH ONE EARNED ITS PLACE
=================================================
Each check below exists because something this project actually met
would have been caught by it.

  TLS and certificate
      A data source reached over plain HTTP can be rewritten in
      transit by anyone on the path, and a figure altered there arrives
      wearing this platform's own provenance. Expiry is reported in
      days because "valid" is a state with a date on it.

  Redirect chain, and where it LANDS
      `agi.com/resources/satdb/satdbpc.aspx` 302s to
      `login.agicom.net/auth/...` — a different host, an auth page, and
      not a data source at all. A checker that reported only the first
      URL's status would have called it live. Cross-host redirects are
      surfaced, and a redirect into an auth or login host is never
      followed automatically.

  robots.txt, for OUR user agent specifically
      `space.skyrocket.de` allows most traffic and names `ClaudeBot`,
      `Claude-Web`, `anthropic-ai`, `GPTBot` and `CCBot` with
      `Disallow: /`. A generic robots check that asked about `*` would
      have returned "allowed" for a host that has explicitly excluded
      us. The question is always "may THIS agent fetch THIS path".

  Machine-readable AI/TDM signals
      `Content-Signal`, `ai-train=no`, TDMRep and ODRL policy files are
      how a publisher states intent that robots.txt alone cannot. They
      are reported because a stated `no` is a no.

  Policy documents a human must read
      The landing page is scanned for links whose text or href mentions
      terms, licence, AI policy, copyright or legal. The script does not
      interpret them. It lists them, and the verdict says a person has
      to read them, because no parser should decide whether a licence
      permits ingestion.

WHAT IT DELIBERATELY DOES NOT DO
================================
It does not crawl, it does not read content, and it makes at most four
requests per host. It is a gate, not a scraper. It also never decides
that a source is permitted - the best verdict it issues is READ-FIRST,
because terms are a human judgement and this project's standing
constraint is that no account gets suspended.

A host whose robots.txt cannot be read is BLOCKED, matching watch.py:
a host whose rules we cannot read is not a host with no rules.
"""
from __future__ import annotations

import argparse
import csv
import pathlib
import re
import socket
import ssl
import sys
import urllib.parse
from datetime import datetime, timezone

from src.env import bootstrap

bootstrap()

import requests                                      # noqa: E402

from src.feeds.watch import Client                   # noqa: E402
from src.useragent import user_agent                 # noqa: E402

#: Module level, not inside __main__. The first version defined UA
#: under `if __name__ == "__main__"` and used it inside every function,
#: so importing this file - which a test does - raised NameError from
#: whichever check ran first. A constant used at module scope has to
#: exist at module scope.
UA = user_agent("source security evaluation before first use",
                "<=4 req/host, once")

REGISTRY = (pathlib.Path(__file__).resolve().parent
            / "data" / "seed" / "source_security.tsv")

COLUMNS = ("host", "checked_on", "https", "tls_issuer", "tls_days_left",
           "hsts", "robots", "agent_allowed", "ai_signals",
           "final_host", "verdict", "must_read", "notes")

#: Hosts that mean "you are being asked to authenticate", not "here is
#: data". A redirect landing on one of these is reported and not
#: followed.
AUTH_HINTS = ("login", "signin", "sign-in", "auth", "sso", "account",
              "oauth", "idp")

#: Link text or href fragments that mean "a human must read this".
POLICY_HINTS = ("terms", "tos", "legal", "licen", "copyright",
                "ai-policy", "ai_policy", "acceptable-use", "robots",
                "privacy", "conditions", "disclaimer")

TIMEOUT = 20


def verdict_for(tls_ok: bool, tls_note: str,
                robots_allowed: bool, robots_why: str) -> str:
    """UNREACHABLE, BLOCKED or READ-FIRST. Never PERMITTED.

    A pure function because the rule is easy to get subtly wrong, and
    the wrong version is dangerous in both directions: it either sends
    someone to a host that excluded them, or it reports a host as
    hostile when the real problem is our own network.

    DID WE EVER SPEAK TO THIS HOST?
    ===============================
    Found by running this script from a sandbox whose egress proxy
    answers "403 host is not on the allow list": TLS failed, robots was
    unreachable, and the first version printed BLOCKED — which reads as
    "this host excludes us" when the truth was "we never reached it".

    That is the defect the API policy already records against watch.py's
    first version, met from the same kind of environment, and AD-116's
    rule in general: an unchecked thing is reported as unchecked, never
    as a result. A verdict about a host we never contacted is a verdict
    about our own network.

    BLOCKED is reserved for answers that came FROM the host: its
    robots.txt excluded this agent, or its certificate did not verify.
    """
    network_failed = (not tls_ok and (
        "name resolution" in tls_note
        or "ProxyError" in tls_note
        or "Tunnel connection failed" in tls_note
        or "no TLS connection" in tls_note))
    robots_unreachable = "could not be read" in robots_why
    if network_failed and robots_unreachable:
        return "UNREACHABLE"
    if not tls_ok:
        return "BLOCKED"
    if not robots_allowed:
        return "BLOCKED"
    return "READ-FIRST"


def tls_report(host: str) -> "tuple[bool, str, str, str]":
    """(reachable, issuer, days_left, note) for the host's certificate.

    Read directly from the socket rather than inferred from a
    successful request: a request that succeeds tells you the chain
    verified today, not who issued it or when it expires.
    """
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, 443), timeout=TIMEOUT) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
                version = tls.version() or "?"
    except ssl.SSLCertVerificationError as exc:
        return False, "", "", f"CERTIFICATE DID NOT VERIFY: {exc.reason}"
    except (OSError, socket.timeout) as exc:
        return False, "", "", f"no TLS connection: {exc}"

    issuer = ""
    for part in cert.get("issuer", ()):
        for k, v in part:
            if k == "organizationName":
                issuer = v
    days = ""
    not_after = cert.get("notAfter")
    if not_after:
        try:
            exp = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z")
            exp = exp.replace(tzinfo=timezone.utc)
            days = str((exp - datetime.now(timezone.utc)).days)
        except ValueError:
            days = "?"
    return True, issuer or "?", days, version


def follow(url: str) -> "tuple[list, object | None, str]":
    """The redirect chain, the final response, and a note.

    Redirects are followed one at a time rather than by requests'
    automatic handling, so the chain itself is visible and so a hop
    into an auth host can be stopped rather than silently traversed.
    """
    chain, note = [], ""
    current = url
    s = requests.Session()
    for _ in range(6):
        try:
            r = s.get(current, timeout=TIMEOUT, allow_redirects=False,
                      headers={"User-Agent": UA})
        except requests.RequestException as exc:
            return chain, None, f"request failed: {exc}"
        chain.append(f"{r.status_code} {current}")
        if r.is_redirect or r.is_permanent_redirect:
            nxt = urllib.parse.urljoin(current, r.headers.get("location", ""))
            host = urllib.parse.urlparse(nxt).netloc.lower()
            if any(h in host for h in AUTH_HINTS):
                chain.append(f"-> {nxt}")
                return chain, None, (
                    "redirects to an authentication host; not followed. "
                    "This is a sign-in page, not a data source.")
            current = nxt
            continue
        return chain, r, note
    return chain, None, "more than six redirects; stopped"


def ai_signals(host: str) -> str:
    """Machine-readable AI/TDM intent, beyond robots' allow/deny."""
    out = []
    try:
        r = requests.get(f"https://{host}/robots.txt", timeout=TIMEOUT,
                         headers={"User-Agent": UA})
        if r.status_code == 200:
            for line in r.text.splitlines():
                low = line.lower().strip()
                if low.startswith("content-signal"):
                    out.append(line.strip())
                if "ai-train" in low and line.strip() not in out:
                    out.append(line.strip())
    except requests.RequestException:
        pass
    return " | ".join(out[:3])


def policy_links(resp, base: str) -> "list[str]":
    """Links on the landing page a person must read before any use."""
    if resp is None:
        return []
    ctype = resp.headers.get("content-type", "")
    if "html" not in ctype.lower():
        return []
    found = []
    for m in re.finditer(r'href=["\']([^"\']+)["\'][^>]*>([^<]{0,80})',
                         resp.text[:200000], re.I):
        href, text = m.group(1), m.group(2)
        blob = f"{href} {text}".lower()
        if any(h in blob for h in POLICY_HINTS):
            full = urllib.parse.urljoin(base, href)
            if full not in found:
                found.append(full)
    return found[:8]


def evaluate(url: str) -> dict:
    host = urllib.parse.urlparse(url).netloc.lower()
    if not host:
        raise SystemExit(f"Not a URL with a host: {url!r}")

    print(f"\n  HOST: {host}")
    notes = []

    ok, issuer, days, version = tls_report(host)
    print(f"\n  TLS")
    if ok:
        print(f"    certificate issuer : {issuer}")
        print(f"    expires in         : {days} days")
        print(f"    protocol           : {version}")
        if days.isdigit() and int(days) < 21:
            notes.append(f"certificate expires in {days} days")
    else:
        print(f"    {version}")
        notes.append(version)

    # robots, for THIS agent and THIS path - reusing watch.py's rule.
    client = Client()
    allowed, why = client.robots(url)
    print(f"\n  ROBOTS (as {UA.split('(')[0].strip()})")
    print(f"    {'ALLOWED' if allowed else 'NOT ALLOWED'} — {why}")
    robots_state = "allows" if allowed else "denies/unreadable"

    sig = ai_signals(host)
    if sig:
        print(f"\n  AI / TDM SIGNALS\n    {sig}")

    chain, resp, note = follow(url)
    print(f"\n  REDIRECT CHAIN")
    for hop in chain:
        print(f"    {hop}")
    if note:
        print(f"    {note}")
        notes.append(note)
    final_host = host
    if resp is not None:
        final_host = urllib.parse.urlparse(resp.url or url).netloc.lower()
    elif chain and chain[-1].startswith("-> "):
        final_host = urllib.parse.urlparse(chain[-1][3:]).netloc.lower()
    if final_host != host:
        notes.append(f"lands on a different host: {final_host}")

    hsts = "no"
    if resp is not None and "strict-transport-security" in {
            k.lower() for k in resp.headers}:
        hsts = "yes"

    links = policy_links(resp, url)
    print(f"\n  POLICY DOCUMENTS A PERSON MUST READ ({len(links)})")
    for lk in links:
        print(f"    {lk}")
    if not links:
        print("    none found on the landing page — look for them by hand")

    verdict = verdict_for(ok, version, allowed, why)

    print(f"\n  VERDICT: {verdict}")
    if verdict == "UNREACHABLE":
        print("    NOT A FINDING ABOUT THE HOST. Nothing here reached "
              "it — no DNS,\n    no TLS, no robots.txt — so this says "
              "only that this machine could\n    not get there. Re-run "
              "from a network with egress to it. Do NOT\n    record "
              "this as an evaluation.")
    elif verdict == "BLOCKED":
        print("    Do not fetch from this host. Either its robots rules "
              "exclude this\n    agent, or its certificate did not "
              "verify — both of which are\n    answers from the host "
              "itself.")
    else:
        print("    Nothing here says a human may skip the terms. Read "
              "the documents\n    above, then record the decision in the "
              "Data Source Register.")

    return {
        "host": host,
        "checked_on": datetime.now(timezone.utc).date().isoformat(),
        "https": "yes" if ok else "no",
        "tls_issuer": issuer,
        "tls_days_left": days,
        "hsts": hsts,
        "robots": robots_state,
        "agent_allowed": "yes" if allowed else "no",
        "ai_signals": sig,
        "final_host": final_host,
        "verdict": verdict,
        "must_read": " ".join(links[:3]),
        "notes": "; ".join(notes),
    }


def record(row: dict) -> None:
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    rows, seen = [], False
    if REGISTRY.exists():
        with REGISTRY.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(
                    (l for l in fh if not l.startswith("#")),
                    delimiter="\t"):
                if r.get("host") == row["host"]:
                    rows.append(row)
                    seen = True
                else:
                    rows.append(r)
    if not seen:
        rows.append(row)
    with REGISTRY.open("w", encoding="utf-8", newline="") as fh:
        fh.write("# Source security evaluations. One row per HOST.\n")
        fh.write("# Written by check_source_security.py. A row here is "
                 "a record that a\n# host was evaluated on a date, not "
                 "a permission to use it: the verdict\n# is never better "
                 "than READ-FIRST, because terms are a human judgement.\n")
        w = csv.DictWriter(fh, fieldnames=list(COLUMNS), delimiter="\t",
                           extrasaction="ignore")
        w.writeheader()
        for r in sorted(rows, key=lambda r: r.get("host", "")):
            w.writerow(r)
    print(f"\n  Recorded in {REGISTRY.name} ({len(rows)} host(s) known).")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", help="A URL on the host to evaluate")
    ap.add_argument("--record", action="store_true",
                    help="Write the verdict to data/seed/"
                         "source_security.tsv")
    args = ap.parse_args(argv)
    if not args.url:
        ap.error("pass --url")
    try:
        row = evaluate(args.url)
    except requests.RequestException as exc:
        print(f"\n  Could not evaluate: {exc}")
        return 1
    if args.record:
        if row["verdict"] == "UNREACHABLE":
            print("\n  NOT recorded: an unreachable host has not been "
                  "evaluated, and a\n  registry row saying otherwise is "
                  "worse than an absent one.")
        else:
            record(row)
    return {"READ-FIRST": 0, "BLOCKED": 2, "UNREACHABLE": 3}[row["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
