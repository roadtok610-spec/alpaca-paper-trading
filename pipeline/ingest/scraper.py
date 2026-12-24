"""Parser/scraper core: body fetch for headline survivors only.

Headline-first design record (Dec 23, 2026, Ben direction via
Primary; scraper build released, R2 writes still Ben-gated) section
5: the scraper is invoked each run on headline survivors only, is
universal (every article whose feed/API does not ship the body, any
news site, no per-outlet allowlist), complies with robots.txt, does
no paywall or bot-wall circumvention, and counts failures with a
reason per outlet -- never silently, so coverage bias toward
scrape-friendly sites is measured, not hidden. Extracted bodies are
stored with provenance (source URL, fetched-at, extractor version)
at ``bodies/<date>/<article_id>.txt`` where <date> is the UTC fetch
date. Short retention and the deletion lifecycle bound the posture;
the funnel must not be load-bearing on scraped bodies alone.

This module is the core only: no workflow, no registry change, no
real R2 writer. The transport is injected and must NOT follow
redirects itself -- it returns ``(status, headers, body)`` for the
exact URL requested, and this module follows at most
``MAX_REDIRECTS`` hops manually, re-checking robots.txt for every
hop's origin before requesting it. (The feed fetcher's
UrllibTransport follows redirects inside urllib, so the Actions
wiring PR must supply a no-follow transport; feeding a following
transport here would skip the per-hop robots check.) Tests use
fakes; nothing here touches the network by itself.

Dormancy: ``dry_run`` defaults to True and the only writer that
exists is the null writer, which records would-be bodies and writes
nothing (``writes_attempted`` stays 0). ``dry_run=False`` fails
closed unless the writer explicitly declares itself a real R2
writer -- none exists until Ben's Phase 3 go-ahead, so a wiring
mistake cannot turn this core into a live writer.

Caps arithmetic (design section 5: batching must be shown). A body
is one object at ``bodies/<date>/<article_id>.txt`` -- the deletion
lifecycle deletes per article, so bodies cannot be batched into a
shared object without breaking that contract. One scraped body is
therefore exactly one Put attempt (and one Class A attempt, one
bytes charge) through the writer's reserve-before-request caps.
100 survivors would need 100 Puts, over the settled 80 Put/run
cap, so the scrape budget is derived from the caps counter before
any fetch: at most ``min(Put remaining, Class A remaining)``
bodies are stored, and survivors beyond the budget are reported
``deferred_cap`` unfetched -- never fetched-then-dropped, and never
silently skipped. Only a stored body charges the budget: a counted
failure (robots, paywall, throttle) uses no Put, so it does not
consume one either. Robots.txt and article GETs are not R2 operations
and charge no Class A/B; they are counted separately in the report
so host load is visible.
"""
import json
import re
import time
import urllib.parse
from datetime import datetime, timezone
from html.parser import HTMLParser

from .caps import CLASS_A_PER_RUN, PUT_PER_RUN, CapExceeded
from .writer import NullWriter, WritePathUnavailable

EXTRACTOR_VERSION = "body-extractor/v1"
USER_AGENT = "alpaca-paper-trading-news-ingest/1.0"
# The product token robots.txt groups are matched against.
ROBOTS_TOKEN = "alpaca-paper-trading-news-ingest"
MAX_REDIRECTS = 3
# Below this many extracted characters a page is a snippet, a
# paywall teaser, or a JS shell -- not a body Data can full-read.
MIN_BODY_CHARS = 200

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ScraperError(Exception):
    """The survivor list itself is malformed (not a per-article
    failure): duplicates or unusable IDs fail loudly, zero fetches,
    mirroring headline triage -- a body must never land under a
    guessed or duplicated article_id."""


def body_key(date_str, article_id):
    """bodies/<YYYY-MM-DD>/<article_id>.txt, validated not sanitised."""
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ScraperError("date %r is not YYYY-MM-DD" % (date_str,))
    if not isinstance(article_id, str) or not _ID_RE.match(article_id) \
            or ".." in article_id:
        raise ScraperError(
            "article_id %r is not well-formed; refusing rather than "
            "sanitising it into a different ID" % (article_id,))
    return "bodies/%s/%s.txt" % (date_str, article_id)


# --- robots.txt -----------------------------------------------------
# RFC 9309 subset: groups of User-agent lines followed by Allow /
# Disallow rules and Crawl-delay. The most specific matching group
# wins (exact token beats "*"); within it the longest matching rule
# wins and Allow wins a tie. "*" and "$" pattern metacharacters are
# honoured. Anything unparseable is ignored line by line -- a broken
# robots.txt must not crash the run, and the fetch-status rules in
# _robots_for decide the fail-closed cases (401/403, 5xx).

class RobotsRules:
    def __init__(self, groups):
        # groups: list of (agents set, [(allow_bool, pattern)], delay)
        self._groups = groups

    def _group_for(self, token):
        token = token.lower()
        star = None
        for agents, rules, delay in self._groups:
            if token in agents:
                return rules, delay
            if "*" in agents:
                star = (rules, delay)
        return star if star is not None else ([], None)

    def allowed(self, url, token=ROBOTS_TOKEN):
        parsed = urllib.parse.urlparse(url)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        rules, _ = self._group_for(token)
        best_len, best_allow = -1, True
        for allow, pattern in rules:
            if not pattern:
                continue
            if _robots_pattern_matches(pattern, path):
                if len(pattern) > best_len or (
                        len(pattern) == best_len and allow):
                    best_len, best_allow = len(pattern), allow
        return best_allow

    def crawl_delay(self, token=ROBOTS_TOKEN):
        return self._group_for(token)[1]


def _robots_pattern_matches(pattern, path):
    regex = ""
    for char in pattern:
        if char == "*":
            regex += ".*"
        elif char == "$":
            regex += "$"
        else:
            regex += re.escape(char)
    return re.match(regex, path) is not None


def parse_robots(text):
    groups = []
    agents, rules, delay = [], [], None
    seen_rule = False

    def flush():
        if agents:
            groups.append((set(agents), list(rules), delay))

    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = line.split(":", 1)
        field, value = field.strip().lower(), value.strip()
        if field == "user-agent":
            if seen_rule:
                flush()
                agents, rules, delay, seen_rule = [], [], None, False
            agents.append(value.lower())
        elif field in ("allow", "disallow") and agents:
            seen_rule = True
            rules.append((field == "allow", value))
        elif field == "crawl-delay" and agents:
            seen_rule = True
            try:
                delay = float(value)
            except ValueError:
                delay = None
    flush()
    return RobotsRules(groups)


# --- extraction -----------------------------------------------------
# Stdlib HTML parsing only: no new dependency, deterministic output.
# Preference order: JSON-LD articleBody when it is at least as long
# as the DOM extraction (many outlets ship the full text there),
# else the <article> element, else <main>, else the whole body --
# collecting paragraph/heading/list/quote text and skipping
# script/style/nav/header/footer/aside/form furniture.

_SKIP_TAGS = frozenset(
    {"script", "style", "nav", "header", "footer", "aside", "form",
     "noscript", "svg", "button", "select", "textarea"})
_BLOCK_TAGS = frozenset(
    {"p", "h1", "h2", "h3", "h4", "li", "blockquote", "pre"})


class _BodyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._scope_depth = {"article": 0, "main": 0}
        self._in_jsonld = False
        self._jsonld_chunks = []
        self.jsonld_bodies = []
        self.accessible_for_free = None
        # blocks[scope] -> list of block texts; scope is the innermost
        # of article/main/body the block appeared in.
        self.blocks = {"article": [], "main": [], "body": []}
        self._current = None  # [scope, chunks]

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag in _SKIP_TAGS:
            if tag == "script" and \
                    attr.get("type") == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_chunks = []
            else:
                self._skip_depth += 1
            return
        if tag in self._scope_depth:
            self._scope_depth[tag] += 1
        if tag in _BLOCK_TAGS and self._skip_depth == 0 \
                and self._current is None:
            scope = "article" if self._scope_depth["article"] else \
                "main" if self._scope_depth["main"] else "body"
            self._current = [scope, []]

    def handle_endtag(self, tag):
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self._read_jsonld("".join(self._jsonld_chunks))
            return
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag in self._scope_depth:
            self._scope_depth[tag] = max(
                0, self._scope_depth[tag] - 1)
        if tag in _BLOCK_TAGS and self._current is not None:
            scope, chunks = self._current
            text = " ".join("".join(chunks).split())
            if text:
                self.blocks[scope].append(text)
            self._current = None

    def handle_data(self, data):
        if self._in_jsonld:
            self._jsonld_chunks.append(data)
        elif self._current is not None and self._skip_depth == 0:
            self._current[1].append(data)

    def _read_jsonld(self, text):
        try:
            payload = json.loads(text)
        except ValueError:
            return
        stack = [payload]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                body = node.get("articleBody")
                if isinstance(body, str) and body.strip():
                    self.jsonld_bodies.append(body.strip())
                free = node.get("isAccessibleForFree")
                if free is False or free == "False":
                    self.accessible_for_free = False
                stack.extend(node.values())


def extract_body(html_text):
    """Extract article text; returns (text, method).

    method is "json_ld", "article", "main", or "body". Text is
    blank-line-separated blocks, whitespace-collapsed. An empty
    string means nothing extractable was found -- the caller turns
    that into a counted failure, never a stored empty body.
    """
    text, method, _free = _extract(html_text)
    return text, method


def _extract(html_text):
    parser = _BodyParser()
    parser.feed(html_text or "")
    parser.close()
    dom_text, dom_method = "", "body"
    for scope in ("article", "main", "body"):
        candidate = "\n\n".join(parser.blocks[scope])
        if len(candidate) > len(dom_text):
            dom_text, dom_method = candidate, scope
        if scope == "article" and candidate:
            break
    jsonld = max(parser.jsonld_bodies, key=len, default="")
    if jsonld and len(jsonld) >= len(dom_text):
        return jsonld, "json_ld", parser.accessible_for_free
    return dom_text, dom_method, parser.accessible_for_free


def _paywall_marked(html_text, parser_free):
    if parser_free is False:
        return True
    lowered = (html_text or "").lower()
    return "isaccessibleforfree" in lowered.replace(" ", "") \
        and '"false"' in lowered


# --- scrape run -----------------------------------------------------

def _origin(url):
    parsed = urllib.parse.urlparse(url)
    return "%s://%s" % (parsed.scheme, parsed.netloc)


def _valid_http_url(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        _ = parsed.port
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.hostname) \
        and not parsed.username and not parsed.password


def scrape_budget(caps):
    """Bodies fetchable under the settled caps, from current usage.

    One body = one Put + one Class A attempt (module docstring), so
    the budget is the smaller remaining headroom. A fresh counter
    gives min(80, 100) = 80: 100 survivors cannot all be scraped in
    one run, by design of the caps, and the excess is deferred.
    """
    usage = caps.usage()
    return max(0, min(PUT_PER_RUN - usage["put_attempts"],
                      CLASS_A_PER_RUN - usage["class_a_attempts"]))


class _Scraper:
    def __init__(self, transport, writer, *, now, timeout,
                 sleep=time.sleep, clock=time.monotonic):
        self.transport = transport
        self.writer = writer
        self.now = now
        self.timeout = timeout
        self.sleep = sleep
        self.clock = clock
        self.robots_cache = {}  # origin -> RobotsRules | reason str
        self.robots_fetches = 0
        self.article_fetches = 0
        self._last_request_at = {}  # origin -> monotonic time

    def _get(self, url):
        headers = {"User-Agent": USER_AGENT,
                   "Accept": "text/html,application/xhtml+xml"}
        return self.transport.get(url, headers, self.timeout)

    def _robots_for(self, url):
        """RobotsRules for url's origin, or a failure-reason string.

        2xx: parse. 401/403: disallow everything (RFC 9309 -- the
        host is refusing even the rules file). Other 4xx (incl. 404):
        no restrictions. 5xx / transport error / redirect loop:
        fail closed as robots_unavailable; the article is not
        fetched on a guess.
        """
        origin = _origin(url)
        if origin in self.robots_cache:
            return self.robots_cache[origin]
        current = origin + "/robots.txt"
        result = "robots_unavailable"
        for _ in range(MAX_REDIRECTS + 1):
            self.robots_fetches += 1
            try:
                status, headers, body = self._get(current)
            except Exception:
                break
            if status in (301, 302, 303, 307, 308):
                location = _header(headers, "location")
                if not location:
                    break
                current = urllib.parse.urljoin(current, location)
                if not _valid_http_url(current):
                    break
                continue
            if 200 <= status < 300:
                result = parse_robots(
                    body.decode("utf-8", errors="replace"))
            elif status in (401, 403):
                result = parse_robots("User-agent: *\nDisallow: /\n")
            elif 400 <= status < 500:
                result = parse_robots("")
            break
        self.robots_cache[origin] = result
        return result

    def scrape_one(self, survivor):
        """Returns a per-article result dict; failures carry a reason
        and never raise (one bad outlet must not kill the batch)."""
        article_id = survivor["article_id"]
        url = survivor.get("canonical_url") or survivor.get("url") \
            or survivor.get("link")
        outlet = survivor.get("outlet_name") or (
            urllib.parse.urlparse(url).hostname
            if isinstance(url, str) else None) or "unknown"
        result = {"article_id": article_id, "outlet": outlet,
                  "source_url": url, "status": "failed",
                  "reason": None}
        if not _valid_http_url(url):
            # Includes userinfo URLs: credentials in a link are never
            # fetched with, echoed, or stored.
            result["reason"] = "invalid_url"
            result["source_url"] = None
            return result
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            rules = self._robots_for(current)
            if isinstance(rules, str):
                result["reason"] = rules
                return result
            if not rules.allowed(current):
                result["reason"] = "robots_disallowed"
                return result
            self._respect_crawl_delay(current, rules)
            self.article_fetches += 1
            try:
                status, headers, body = self._get(current)
            except Exception:
                result["reason"] = "transport_error"
                return result
            if status in (301, 302, 303, 307, 308):
                location = _header(headers, "location")
                if not location:
                    result["reason"] = "redirect_without_location"
                    return result
                current = urllib.parse.urljoin(current, location)
                if not _valid_http_url(current):
                    result["reason"] = "invalid_url"
                    return result
                continue
            return self._finish(result, current, status, headers, body)
        result["reason"] = "too_many_redirects"
        return result

    def _respect_crawl_delay(self, url, rules):
        """Wait out the origin's robots Crawl-delay between article
        requests. The first request to an origin never waits; the
        delay is a floor between requests, honoured exactly as
        declared (no cap invented here -- the wiring PR's runtime
        guard bounds the run as a whole)."""
        delay = rules.crawl_delay()
        origin = _origin(url)
        last = self._last_request_at.get(origin)
        if delay and last is not None:
            wait = delay - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_request_at[origin] = self.clock()

    def _finish(self, result, final_url, status, headers, body):
        result["final_url"] = final_url
        if status in (429, 503):
            # Host throttling is counted, never retried in-run and
            # never routed around (same posture as throttled_skip).
            result["reason"] = "throttled_http_%d" % status
            return result
        if status in (402, 451):
            result["reason"] = "paywalled_http_%d" % status
            return result
        if status in (401, 403):
            result["reason"] = "bot_wall_or_forbidden_http_%d" % status
            return result
        if status in (404, 410):
            result["reason"] = "gone_http_%d" % status
            return result
        if not 200 <= status < 300:
            result["reason"] = "http_%d" % status
            return result
        content_type = (_header(headers, "content-type") or "") \
            .split(";")[0].strip().lower()
        if content_type and content_type not in (
                "text/html", "application/xhtml+xml", "text/plain"):
            result["reason"] = "unsupported_content_type"
            result["content_type"] = content_type
            return result
        charset = "utf-8"
        raw_type = _header(headers, "content-type") or ""
        match = re.search(r"charset=([\w.-]+)", raw_type)
        if match:
            charset = match.group(1)
        try:
            html_text = body.decode(charset, errors="replace")
        except LookupError:
            html_text = body.decode("utf-8", errors="replace")
        if content_type == "text/plain":
            text, method = html_text.strip(), "plain_text"
            paywalled = False
        else:
            text, method, parser_free = _extract(html_text)
            paywalled = _paywall_marked(html_text, parser_free)
        if len(text) < MIN_BODY_CHARS:
            result["reason"] = "paywalled_snippet" if paywalled \
                else "extraction_too_short"
            result["extracted_chars"] = len(text)
            return result
        fetched_at = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        key = body_key(self.now.strftime("%Y-%m-%d"),
                       result["article_id"])
        stored = (
            "article_id: %s\n"
            "source_url: %s\n"
            "final_url: %s\n"
            "outlet: %s\n"
            "fetched_at: %s\n"
            "extractor: %s (%s)\n"
            "---\n%s\n" % (
                result["article_id"], result["source_url"], final_url,
                result["outlet"], fetched_at, EXTRACTOR_VERSION,
                method, text))
        try:
            put = self.writer.put(key, stored,
                                  content_type="text/plain")
        except CapExceeded:
            result["reason"] = "cap_exceeded"
            return result
        result.update(status="scraped", reason=None, key=key,
                      size=put["size"], extracted_chars=len(text),
                      extraction=method, fetched_at=fetched_at,
                      extractor=EXTRACTOR_VERSION)
        return result


def _header(headers, name):
    for key, value in (headers or {}).items():
        if key.lower() == name:
            return value
    return None



def scrape_survivors(survivors, transport, writer=None, *,
                     dry_run=True, now=None, timeout=10,
                     sleep=time.sleep, clock=time.monotonic):
    """Scrape headline survivors; return the counted report.

    ``survivors`` are normalized-record-shaped dicts (article_id or
    record_id, canonical_url/url/link, outlet_name). Duplicates or
    malformed IDs raise ScraperError before any fetch. Every
    survivor ends exactly one of scraped / failed (with reason) /
    deferred_cap, so survivors = scraped + failed + deferred_cap
    holds by construction and is reported, not assumed.
    """
    if not dry_run and not getattr(writer, "is_real_r2_writer", False):
        raise WritePathUnavailable(
            "dry_run=False but no real R2 writer exists; enabling "
            "writes is Ben's Phase 3 go-ahead, refusing rather than "
            "writing")
    writer = writer if writer is not None else NullWriter()
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ScraperError(
            "now must be timezone-aware; body keys are UTC-dated")
    now = now.astimezone(timezone.utc)

    prepared, seen = [], set()
    for survivor in survivors:
        if not isinstance(survivor, dict):
            raise ScraperError("survivor %r is not a record dict"
                               % (survivor,))
        article_id = survivor.get("article_id") \
            or survivor.get("record_id")
        body_key("2000-01-01", article_id)  # ID validation, loud
        if article_id in seen:
            raise ScraperError(
                "duplicate article_id %r in survivor list"
                % article_id)
        seen.add(article_id)
        prepared.append(dict(survivor, article_id=article_id))

    budget = scrape_budget(writer.caps)
    scraper = _Scraper(transport, writer, now=now, timeout=timeout,
                       sleep=sleep, clock=clock)
    results = []
    scraped_so_far = 0
    for survivor in prepared:
        if scraped_so_far >= budget:
            url = survivor.get("canonical_url") \
                or survivor.get("url") or survivor.get("link")
            results.append({
                "article_id": survivor["article_id"],
                "outlet": survivor.get("outlet_name") or "unknown",
                "source_url": url if _valid_http_url(url) else None,
                "status": "deferred_cap", "reason": "deferred_cap"})
            continue
        entry = scraper.scrape_one(survivor)
        if entry["status"] == "scraped":
            scraped_so_far += 1
        results.append(entry)

    failures_by_outlet, failures_by_reason = {}, {}
    for entry in results:
        if entry["status"] == "failed":
            failures_by_outlet[entry["outlet"]] = \
                failures_by_outlet.get(entry["outlet"], 0) + 1
            failures_by_reason[entry["reason"]] = \
                failures_by_reason.get(entry["reason"], 0) + 1
    scraped = sum(1 for r in results if r["status"] == "scraped")
    failed = sum(1 for r in results if r["status"] == "failed")
    deferred = sum(1 for r in results
                   if r["status"] == "deferred_cap")
    return {
        "dry_run": dry_run,
        "extractor": EXTRACTOR_VERSION,
        "survivors": len(results),
        "scraped": scraped,
        "failed": failed,
        "deferred_cap": deferred,
        "complete": len(results) == scraped + failed + deferred,
        "scrape_budget": budget,
        "robots_fetches": scraper.robots_fetches,
        "article_fetches": scraper.article_fetches,
        "failures_by_outlet": failures_by_outlet,
        "failures_by_reason": failures_by_reason,
        "cap_usage": writer.caps.usage(),
        "writes_attempted": writer.writes_attempted,
        "results": results,
    }
