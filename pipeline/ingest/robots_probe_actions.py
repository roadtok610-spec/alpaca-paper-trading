"""Dispatch-only BBC feed-host robots probe (Primary ruling
#pipeline ts 1798855754.910009, Jan 1, 2027).

BBC Business was enabled Jan 1 on Ben's ruling and its first
ticks landed (51 records, full-text bodies), but no seat could
read ``feeds.bbci.co.uk/robots.txt`` firsthand -- every route
failed before any HTTP response, which is non-evidence, not a
pass. Primary ruled the next route is Actions egress (the same
egress ingest uses): a dispatch-only probe that fetches ONLY
that one robots.txt, with the ingest User-Agent, and reports
the status plus the verbatim lines governing the feed path.
QA second-checks the output; a disallow of the feed path or a
bot-wall means disable BBC again immediately (prior ruling),
which this probe only evidences -- it changes no registry
state, stores nothing, and holds no credentials.

The URL is hardcoded, not an input: a dispatch input would
turn this into a general fetch-from-Actions tool, which is
not what was ruled. One GET, no redirect following (a redirect
is reported, not chased -- the ruled fetch is this URL), body
capped, verdict computed with the scraper's own robots parser
so the probe reads the file exactly as the body scraper
would. ``writes_attempted`` is 0 by construction.

Verdicts: ``allowed`` (2xx, no governing disallow),
``disallowed`` (2xx, governing rule disallows the feed path),
``no_robots_file`` (404 -- no restrictions declared),
``bot_wall_or_forbidden`` (401/403), ``redirect_not_followed``
(3xx), ``unavailable`` (5xx / other status / transport error:
still unverified, never read as a pass).
"""
import argparse
import hashlib
import json
from .fetcher import FetchError, NoFollowTransport

from .scraper import ROBOTS_TOKEN, USER_AGENT, parse_robots
from .scraper import _robots_pattern_matches

ROBOTS_URL = "https://feeds.bbci.co.uk/robots.txt"
FEED_URL = "https://feeds.bbci.co.uk/news/business/rss.xml"
FEED_PATH = "/news/business/rss.xml"
MAX_BODY_BYTES = 262144
TIMEOUT_SECONDS = 15


def _fetch(url):
    """(status, headers, body) for one GET via fetcher's
    no-follow transport (DNS-pinned, size-capped, redirects
    returned not chased -- the ruled fetch is this URL).
    Non-2xx statuses are evidence, returned not raised;
    transport failures raise FetchError/OSError."""
    transport = NoFollowTransport(max_bytes=MAX_BODY_BYTES)
    return transport.get(
        url, {"User-Agent": USER_AGENT}, TIMEOUT_SECONDS)


def governing_lines(text):
    """Verbatim robots lines governing FEED_PATH for our token.

    The governing group is the exact-token group when present,
    else the ``*`` group (same selection as RobotsRules).
    Returns that group's User-agent line(s) plus every
    Allow/Disallow/Crawl-delay line in it whose pattern
    matches the feed path (Crawl-delay always, it paces us),
    in file order, exactly as written.
    """
    groups = []
    agents, lines = [], []
    seen_rule = False

    def flush():
        if agents:
            groups.append((list(agents), list(lines)))

    for raw in (text or "").splitlines():
        stripped = raw.split("#", 1)[0].strip()
        if not stripped or ":" not in stripped:
            continue
        field, value = stripped.split(":", 1)
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if seen_rule:
                flush()
                agents, lines, seen_rule = [], [], False
            agents.append(value.lower())
            lines.append(raw.rstrip())
        elif field in ("allow", "disallow") and agents:
            seen_rule = True
            if value and _robots_pattern_matches(
                    value, FEED_PATH):
                lines.append(raw.rstrip())
        elif field == "crawl-delay" and agents:
            seen_rule = True
            lines.append(raw.rstrip())
    flush()
    exact = [lines for agents, lines in groups
             if ROBOTS_TOKEN in agents]
    star = [lines for agents, lines in groups
            if "*" in agents]
    chosen = exact or star
    return [line for group in chosen for line in group]


def probe(fetch=_fetch):
    """One probe run; returns the counted report dict."""
    report = {
        "probe": "bbc-feed-host-robots/v1",
        "robots_url": ROBOTS_URL,
        "feed_url": FEED_URL,
        "feed_path": FEED_PATH,
        "user_agent": USER_AGENT,
        "robots_token": ROBOTS_TOKEN,
        "http_status": None,
        "content_type": None,
        "location": None,
        "body_bytes": 0,
        "body_sha256": None,
        "body_truncated": False,
        "governing_group": None,
        "governing_lines": [],
        "matched_rule": None,
        "crawl_delay_seconds": None,
        "verdict": None,
        "writes_attempted": 0,
    }
    try:
        status, headers, body = fetch(ROBOTS_URL)
    except (FetchError, OSError, ValueError) as exc:
        report["verdict"] = "unavailable"
        report["transport_error"] = "%s: %s" % (
            type(exc).__name__, exc)
        return report
    report["http_status"] = status
    lowered = {str(k).lower(): v
               for k, v in (headers or {}).items()}
    report["content_type"] = lowered.get("content-type")
    report["location"] = lowered.get("location")
    report["body_bytes"] = len(body)
    report["body_truncated"] = len(body) > MAX_BODY_BYTES
    report["body_sha256"] = hashlib.sha256(body).hexdigest()
    if status in (401, 403):
        report["verdict"] = "bot_wall_or_forbidden"
        return report
    if status == 404:
        report["verdict"] = "no_robots_file"
        return report
    if 300 <= status < 400:
        report["verdict"] = "redirect_not_followed"
        return report
    if not 200 <= status < 300:
        report["verdict"] = "unavailable"
        return report
    text = body[:MAX_BODY_BYTES].decode("utf-8", "replace")
    rules = parse_robots(text, fetch_status=status,
                         robots_url=ROBOTS_URL)
    matched = rules.matched_rule(FEED_URL)
    report["governing_group"] = rules.matched_group(FEED_URL)
    report["governing_lines"] = governing_lines(text)
    report["matched_rule"] = (
        {"allow": matched[0], "pattern": matched[1]}
        if matched else None)
    report["crawl_delay_seconds"] = rules.crawl_delay()
    report["verdict"] = (
        "allowed" if rules.allowed(FEED_URL) else "disallowed")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="BBC feed-host robots probe (read-only).")
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    report = probe()
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print(text)
    # Exit 0 on every fetched verdict: the report is the
    # evidence QA second-checks, and a red run would bury
    # which verdict landed. Only an internal failure (above)
    # exits non-zero.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
