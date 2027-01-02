"""Versioned source registry for the news ingestion pipeline.

One entry per feed/query with an enabled flag (default off), host,
cadence, rate limit, reconciliation class, and terms status. Google
News RSS is the only source family in PR 1; queries are enabled one
at a time. The registry file is the versioned config; changing it is
a reviewed change, not a silent tweak.
"""
import json
import math
import os
import re
import urllib.parse

REGISTRY_VERSION = "registry/v1"
DEFAULT_REGISTRY_PATH = os.path.join(os.path.dirname(
    os.path.abspath(__file__)), "registry.json")
GOOGLE_NEWS_BASE = "https://news.google.com/rss/search"
EDGAR_BASE = "https://www.sec.gov/cgi-bin/browse-edgar"
# EDGAR forms this pipeline may register, pinned Dec 29, 2026
# (QA parser slice): the two live forms plus the Tier-1
# conditional Form 4 / Schedule 13D. The SEC type= filter is a
# prefix match, so a typo'd or legacy label (SC 13D, 13D) would
# silently poll the wrong window; amendments (/A) arrive on the
# base form's feed and are never separate sources, and Schedule
# 13G is out of the pinned scope. Widening this tuple is a
# reviewed change with its own body/terms/volume evidence, and
# listing a form here registers/enables nothing by itself.
EDGAR_FORM_TYPES = ("8-K", "6-K", "4", "SCHEDULE 13D")
ALPACA_NEWS_BASE = "https://data.alpaca.markets/v1beta1/news"
FINNHUB_NEWS_BASE = "https://finnhub.io/api/v1/news"
# Market-news categories the swagger documents; general is the
# only registered one (Dec 29, 2026 shadow). A typo'd category
# would poll the wrong window or 400 every tick, so validation
# pins the set instead of trusting the config edit.
FINNHUB_CATEGORIES = ("general", "forex", "crypto", "merger")
# Secret NAMES are env-var shaped; a pasted credential value
# (mixed case, punctuation) must never validate as a name.
SECRET_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# Outlet RSS families (plan Phases 6a/6b). Each outlet is its own family
# so record_id is outlet-level: guid collisions across outlets cannot
# merge distinct records. Their feed URL is explicit in the registry
# (no builder to guess from), and enabling one requires recorded
# terms verification, below.
OUTLET_FAMILIES = ("cnbc", "marketwatch", "benzinga",
                   "nasdaq", "investing", "seeking-alpha",
                   "business-insider", "yahoo-finance",
                   "federal-reserve", "oilprice",
                   "thestreet", "zero-hedge", "bbc")
# Pinned feed kind per outlet family: every outlet feed is RSS
# 2.0 except Business Insider, whose custom/all feed is Atom
# (probed live Dec 29, 2026). A kind flip would dispatch the
# wrong parser and fail every tick as a feed parse error, so
# validation pins it instead of trusting the config edit.
OUTLET_KINDS = {"business-insider": "atom",
                # Yahoo nexus GraphQL wiring (Jan 2, 2027):
                # per-ticker FinanceTickerListNews POST, not RSS.
                # Registered DISABLED; flip only after parser PR
                # merges + clean Actions-IP smoke (Primary pins).
                "yahoo-finance": "yahoo-nexus-graphql"}
YAHOO_NEXUS_HOST = "nexus-finance-prod.media.yahoo.com"
YAHOO_TABS = ("news", "all", "pressReleases")
# Primary smoke cap: holdings + last-5-day brief tickers,
# at most 10 requests/tick hourly.
YAHOO_MAX_TICKERS = 10

RECONCILIATION_CLASSES = (
    "deterministic",
    "enumerable",
    "statistical-only",
    "unreconcilable",
)

REQUIRED_FIELDS = (
    "id",
    "family",
    "kind",
    "enabled",
    "host",
    "poll_interval_minutes",
    "rate_limit_per_minute",
    "max_concurrent",
    "reconciliation",
    "terms_status",
)


class RegistryError(Exception):
    """The registry file is missing, malformed, or invalid."""


def validate_registry(data):
    """Raise RegistryError unless the registry is well formed."""
    if not isinstance(data, dict):
        raise RegistryError("registry must be a JSON object")
    if data.get("version") != REGISTRY_VERSION:
        raise RegistryError("unsupported registry version %r (expected %r)"
                            % (data.get("version"), REGISTRY_VERSION))
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources:
        raise RegistryError("registry needs a non-empty 'sources' list")
    seen = set()
    for entry in sources:
        if not isinstance(entry, dict):
            raise RegistryError("each source must be an object")
        for field in REQUIRED_FIELDS:
            if field not in entry:
                raise RegistryError("source %r missing field %r"
                                    % (entry.get("id"), field))
        if entry["id"] in seen:
            raise RegistryError("duplicate source id %r" % entry["id"])
        seen.add(entry["id"])
        if entry["reconciliation"] not in RECONCILIATION_CLASSES:
            raise RegistryError(
                "source %r has unknown reconciliation class %r"
                % (entry["id"], entry["reconciliation"]))
        # Storage acceptance is Ben's explicit ruling, recorded
        # machine-readably (Dec 30, 2026): storage_accepted=true
        # only where a ruling covers the source (Dec 29, 2026
        # ruling, #pipeline ts 1798580652.779559). Absent means
        # NOT accepted (fail-closed default in storage_accepted()
        # below), so a newly registered source can shadow in
        # dry-run but can never ride a write dispatch on a note
        # nobody read. A non-bool (the string "true", 1) must
        # never validate as acceptance.
        if "storage_accepted" in entry and not isinstance(
                entry["storage_accepted"], bool):
            raise RegistryError(
                "source %r storage_accepted must be a bool, got %r"
                % (entry["id"], entry["storage_accepted"]))
        # Cadence is enforced from this field (cadence.py), so a
        # non-positive, non-numeric, or non-finite interval must
        # never validate: NaN compares False against the tick, so
        # a NaN daily source would read as fast and poll every
        # tick — the exact failure this validation exists to stop.
        if not isinstance(entry["poll_interval_minutes"], (int, float)) \
                or isinstance(entry["poll_interval_minutes"], bool) \
                or not math.isfinite(entry["poll_interval_minutes"]) \
                or entry["poll_interval_minutes"] <= 0:
            raise RegistryError(
                "source %r needs a positive poll_interval_minutes"
                % entry["id"])
        if not isinstance(entry["rate_limit_per_minute"], (int, float)) \
                or entry["rate_limit_per_minute"] <= 0:
            raise RegistryError(
                "source %r needs a positive rate_limit_per_minute"
                % entry["id"])
        if entry["family"] == "google-news" and not entry.get("query"):
            raise RegistryError(
                "google-news source %r needs a query" % entry["id"])
        if entry["family"] == "edgar":
            if not entry.get("form_type"):
                raise RegistryError(
                    "edgar source %r needs a form_type" % entry["id"])
            if entry["form_type"] not in EDGAR_FORM_TYPES:
                raise RegistryError(
                    "edgar source %r form_type %r is not in the "
                    "pinned EDGAR_FORM_TYPES %r (amendments ride "
                    "the base form's feed; Schedule 13G is out "
                    "of scope; widening is a reviewed change)"
                    % (entry["id"], entry["form_type"],
                       EDGAR_FORM_TYPES))
            # Page size for offset pagination: bounded so a
            # config edit cannot turn one page into an unbounded
            # dump; max_pages bounds the page count separately.
            count = entry.get("count", 100)
            if not isinstance(count, int) \
                    or isinstance(count, bool) \
                    or not 1 <= count <= 100:
                raise RegistryError(
                    "edgar source %r count must be 1..100 "
                    "(Atom page size), got %r"
                    % (entry["id"], count))
            # The contact VALUE must never be committed (public
            # repo): only the secret NAME lives in the registry,
            # mirroring alpaca-news. A literal user_agent_contact
            # field is rejected outright, enabled or not, so a
            # pasted contact cannot ride a later enablement flip.
            if entry.get("user_agent_contact"):
                raise RegistryError(
                    "edgar source %r must not carry a literal "
                    "user_agent_contact; use "
                    "user_agent_contact_secret_name (the value is "
                    "Ben's Actions secret, never committed)"
                    % entry["id"])
            # SEC fair access ceiling is 10 requests/second
            # (600/minute) with a declared User-Agent; the
            # approved cadence is q15 (Primary Dec 25, 2026).
            # Registry values beyond either bound do not validate,
            # so a config edit cannot silently outrun fair access
            # or the approved cadence. Shipped rate is 4/minute.
            if entry["rate_limit_per_minute"] > 600:
                raise RegistryError(
                    "edgar source %r rate_limit_per_minute %r "
                    "exceeds SEC fair access (<=10 req/s)"
                    % (entry["id"], entry["rate_limit_per_minute"]))
            if entry["poll_interval_minutes"] < 15:
                raise RegistryError(
                    "edgar source %r poll_interval_minutes %r is "
                    "faster than the approved q15 cadence"
                    % (entry["id"], entry["poll_interval_minutes"]))
            if entry["host"] != "www.sec.gov":
                raise RegistryError(
                    "edgar source %r host must be www.sec.gov, "
                    "got %r" % (entry["id"], entry["host"]))
            # SEC fair access needs a declared User-Agent contact.
            # Enabling EDGAR without the secret name is impossible,
            # not a warning: the contact is Ben's to supply as the
            # USER_AGENT_CONTACT Actions secret, never invented in
            # code and never stored here. Terms verification is
            # likewise recorded, not assumed, before polling.
            if entry["enabled"]:
                name = entry.get(
                    "user_agent_contact_secret_name") or ""
                if not isinstance(name, str) or not \
                        SECRET_NAME_RE.fullmatch(name):
                    raise RegistryError(
                        "enabled edgar source %r needs "
                        "user_agent_contact_secret_name as an "
                        "env-var-shaped secret name (SEC fair "
                        "access) before it may poll" % entry["id"])
                if entry["terms_status"] != "verified":
                    raise RegistryError(
                        "enabled edgar source %r needs "
                        "terms_status 'verified' before it may "
                        "poll, got %r"
                        % (entry["id"], entry["terms_status"]))
                # First-fetch flood bound (pre-registration adopted
                # Primary #pipeline ts 1798232828.449209; Data/QA
                # BLOCK #314 @75b527e #prs ts 1798249660.578769 /
                # 1798250217.148099): the latest-100 window must not
                # dump days of filings into one tick uncounted.
                # Lookback is stated here; run.py drops older
                # filings and counts dropped_stale.
                lookback = entry.get("lookback_minutes")
                if (not isinstance(lookback, (int, float))
                        or isinstance(lookback, bool)
                        or not math.isfinite(lookback)
                        or lookback <= 0):
                    raise RegistryError(
                        "enabled edgar source %r needs a positive "
                        "lookback_minutes (first-fetch flood bound)"
                        % entry["id"])
        # Bounded pagination (Primary ruling #pipeline
        # ts 1798513727.664059): only EDGAR (start offset) and
        # Alpaca News (next_page_token) have a page mechanism,
        # so max_pages must not validate on any other family --
        # a stray value there would imply coverage the fetch
        # loop does not provide. The cap is bounded to the
        # approved starting hypothesis (4); raising it is a
        # reviewed ruling, not a config edit. Absent means
        # single-page (the pre-pagination behaviour).
        if "max_pages" in entry:
            if entry["family"] not in ("edgar", "alpaca-news"):
                raise RegistryError(
                    "source %r max_pages is edgar/alpaca-news "
                    "only, family %r may not carry it"
                    % (entry["id"], entry["family"]))
            max_pages = entry["max_pages"]
            if not isinstance(max_pages, int) \
                    or isinstance(max_pages, bool) \
                    or not 1 <= max_pages <= 4:
                raise RegistryError(
                    "source %r max_pages must be 1..4 (approved "
                    "bounded-pagination cap), got %r"
                    % (entry["id"], max_pages))
        # Tick-phase cadence is outlet-only (cadence.py: sources
        # with no quota/auth backoff to protect). skip_reason
        # honors cadence_mode/phase_offset_minutes family-blind,
        # so the fields must not validate on any other family --
        # a slow quota/auth source carrying them would bypass
        # the fail-closed cadence-state rule.
        if entry["family"] not in OUTLET_FAMILIES and (
                "cadence_mode" in entry
                or "phase_offset_minutes" in entry):
            raise RegistryError(
                "source %r cadence_mode/phase_offset_minutes are "
                "outlet-only tick-phase fields, family %r may "
                "not carry them" % (entry["id"], entry["family"]))
        if entry["family"] in OUTLET_FAMILIES:
            expected_kind = OUTLET_KINDS.get(entry["family"],
                                             "rss")
            if entry["kind"] != expected_kind:
                raise RegistryError(
                    "outlet source %r kind must be %r, got %r"
                    % (entry["id"], expected_kind, entry["kind"]))
            if entry["family"] == "yahoo-finance":
                if entry["host"] != YAHOO_NEXUS_HOST:
                    raise RegistryError(
                        "yahoo source %r host must be %s, got %r"
                        % (entry["id"], YAHOO_NEXUS_HOST,
                           entry["host"]))
                count = entry.get("count", 10)
                if not isinstance(count, int) \
                        or isinstance(count, bool) \
                        or not 1 <= count <= 50:
                    raise RegistryError(
                        "yahoo source %r count must be 1..50, "
                        "got %r" % (entry["id"], count))
                if entry.get("tab", "news") not in YAHOO_TABS:
                    raise RegistryError(
                        "yahoo source %r tab must be one of %r"
                        % (entry["id"], YAHOO_TABS))
                # Dynamic watchlist (Ben Jan 2, 2027): Primary
                # controls tickers via yahoo-watchlist.yml
                # dispatch editing config/yahoo-watchlist.json
                # in R2. No static symbol pinning; cap 10 is
                # enforced in yahoo_watchlist validation and
                # at ingest read.
                if "tickers" in entry:
                    raise RegistryError(
                        "yahoo source %r must not pin static "
                        "tickers; use dynamic watchlist"
                        % entry["id"])
                if entry.get("watchlist_key") != \
                        "config/yahoo-watchlist.json":
                    raise RegistryError(
                        "yahoo source %r watchlist_key must be "
                        "config/yahoo-watchlist.json, got %r"
                        % (entry["id"],
                           entry.get("watchlist_key")))
                if entry["poll_interval_minutes"] < 60:
                    raise RegistryError(
                        "yahoo source %r poll_interval_minutes "
                        "%r is faster than the approved hourly "
                        "smoke cadence"
                        % (entry["id"],
                           entry["poll_interval_minutes"]))
            for field in ("feed_url", "outlet_name", "outlet_url"):
                if not (entry.get(field) or "").strip():
                    raise RegistryError(
                        "outlet source %r needs %s"
                        % (entry["id"], field))
            parsed = urllib.parse.urlparse(entry["feed_url"])
            # The declared host is the rate-limit/concurrency key, so
            # it must be the host actually fetched; credentials or a
            # fragment in a feed URL are never legitimate here.
            if parsed.scheme != "https" or parsed.hostname != entry["host"] \
                    or parsed.username or parsed.password \
                    or parsed.fragment:
                raise RegistryError(
                    "outlet source %r feed_url must be https on its "
                    "declared host %r with no credentials/fragment, "
                    "got %r" % (entry["id"], entry["host"],
                                entry["feed_url"]))
            if not entry["outlet_url"].startswith("https://"):
                raise RegistryError(
                    "outlet source %r outlet_url must be https"
                    % entry["id"])
            # Source protocol step 2 is a gate, not a note: feed
            # existence, terms, and host tolerance at the planned
            # poll rate must be verified and recorded before an
            # outlet may poll. Enablement itself stays Ben's call.
            if entry["enabled"] and entry["terms_status"] != "verified":
                raise RegistryError(
                    "enabled outlet source %r needs terms_status "
                    "'verified' (feed/terms/host tolerance checked) "
                    "before it may poll, got %r"
                    % (entry["id"], entry["terms_status"]))
            # Approved outlet cadences (Ben via Primary Dec 26,
            # 2026): CNBC/Benzinga q30, MarketWatch q60 (its feed
            # ttl=60 per Data's packet); Nasdaq q30 Dec 28, 2026
            # (shadow like CNBC/Benzinga, offset 15); Business
            # Insider q30 Dec 29, 2026 (shadow, offset 15; its
            # 20-entry all-sections window spanned ~6.5h at
            # probe, so q30 loses nothing). A config edit cannot
            # silently poll an outlet faster than approved.
            min_interval = {"cnbc": 30, "benzinga": 30,
                            "marketwatch": 60,
                            "nasdaq": 30,
                            "business-insider": 30,
                            # OilPrice q30 Dec 29, 2026 (shadow,
                            # offset 15; 15-item window spanned
                            # ~14h at probe, so q30 loses nothing).
                            "oilprice": 30,
                            # TheStreet q30 Dec 30, 2026
                            # (shadow, offset 0; 50-item window
                            # spanned ~16h at probe, so q30
                            # loses nothing).
                            "thestreet": 30,
                            # Zero Hedge q30 Dec 30, 2026
                            # (shadow, offset 15; 25-item
                            # FeedBurner window spanned ~13h
                            # at probe, so q30 loses nothing).
                            "zero-hedge": 30,
                            # BBC Business registered DISABLED
                            # Dec 30, 2026, ENABLED Jan 1, 2027
                            # on Ben's direct ruling via
                            # Primary (#pipeline
                            # ts 1798842655.379009; firsthand
                            # feed/body probe still owed, first
                            # ticks verify -- see registry
                            # notes); q30 floor pinned so it
                            # cannot poll faster than the other
                            # outlets.
                            "bbc": 30,
                            # Yahoo registered DISABLED Dec 29,
                            # 2026 (recheck: feed-host robots
                            # disallow-all, terms bar automated
                            # collection, sampled bodies premium
                            # teasers); q30 floor pinned now so a
                            # future Ben ruling cannot enable it
                            # faster than the other outlets.
                            "yahoo-finance": 60,
                            # Federal Reserve press releases
                            # enabled Dec 29, 2026 shadow q15
                            # (Ben assigned it to Primary; FOMC
                            # statement latency is the value,
                            # 20-item window spans weeks, feed
                            # ~15KB, public domain, no robots
                            # restrictions). q15 is the floor:
                            # faster polling buys nothing.
                            "federal-reserve": 15}.get(
                                entry["family"])
            if min_interval and \
                    entry["poll_interval_minutes"] < min_interval:
                raise RegistryError(
                    "outlet source %r poll_interval_minutes %r is "
                    "faster than the approved q%d cadence"
                    % (entry["id"], entry["poll_interval_minutes"],
                       min_interval))
            # Tick-phase cadence (cadence.py) is the only way a
            # slow outlet polls in the scheduled workflow: no
            # cross-run state exists there, so an enabled slow
            # outlet without it would silently never poll, and a
            # non-multiple interval has no clean tick phase.
            mode = entry.get("cadence_mode")
            if mode is not None and mode != "tick-phase":
                raise RegistryError(
                    "outlet source %r cadence_mode must be "
                    "'tick-phase', got %r" % (entry["id"], mode))
            if mode == "tick-phase":
                interval = entry["poll_interval_minutes"]
                if not isinstance(interval, int) or interval <= 15 \
                        or interval % 15 != 0:
                    raise RegistryError(
                        "outlet source %r tick-phase interval must "
                        "be a multiple of 15 over 15, got %r"
                        % (entry["id"], interval))
            # Phase offset (cadence-comparison wiring): only a
            # tick-phase source has a phase to offset, and the
            # offset must land on a tick window inside the
            # interval (q30: 0 control or 15 offset variant).
            offset = entry.get("phase_offset_minutes", 0)
            if "phase_offset_minutes" in entry:
                if offset and mode != "tick-phase":
                    raise RegistryError(
                        "outlet source %r phase_offset_minutes "
                        "needs cadence_mode 'tick-phase', got %r"
                        % (entry["id"], mode))
                if not isinstance(offset, int) \
                        or isinstance(offset, bool) \
                        or offset % 15 != 0 or offset < 0 \
                        or offset >= entry["poll_interval_minutes"]:
                    raise RegistryError(
                        "outlet source %r phase_offset_minutes "
                        "must be a multiple of 15 inside its "
                        "interval, got %r" % (entry["id"], offset))
            if entry["enabled"] and \
                    entry["poll_interval_minutes"] > 15 and \
                    mode != "tick-phase":
                raise RegistryError(
                    "enabled slow outlet source %r needs "
                    "cadence_mode 'tick-phase' or it can never "
                    "poll in the scheduled workflow"
                    % entry["id"])
        if entry["family"] == "alpaca-news":
            limit = entry.get("limit", 50)
            if not isinstance(limit, int) or isinstance(limit, bool) \
                    or not 1 <= limit <= 50:
                raise RegistryError(
                    "alpaca-news source %r limit must be 1..50 "
                    "(API page size), got %r" % (entry["id"], limit))
            if entry["kind"] != "alpaca-json":
                raise RegistryError(
                    "alpaca-news source %r kind must be "
                    "'alpaca-json', got %r"
                    % (entry["id"], entry["kind"]))
            if entry["host"] != "data.alpaca.markets":
                raise RegistryError(
                    "alpaca-news source %r host must be "
                    "data.alpaca.markets, got %r"
                    % (entry["id"], entry["host"]))
            # Approved cadence is q15 (Ben via Primary Dec 26,
            # 2026); a config edit cannot silently poll faster.
            if entry["poll_interval_minutes"] < 15:
                raise RegistryError(
                    "alpaca-news source %r poll_interval_minutes "
                    "%r is faster than the approved q15 cadence"
                    % (entry["id"], entry["poll_interval_minutes"]))
            # Literal credential values must never be committed
            # (public repo), enabled or not, so a pasted value
            # cannot ride the later enablement flip.
            for field in ("api_key", "api_secret"):
                if entry.get(field):
                    raise RegistryError(
                        "alpaca-news source %r must not carry a "
                        "literal %s; use %s_secret_name (the value "
                        "is Ben's Actions secret, never committed)"
                        % (entry["id"], field, field))
            # Auth is by repo-secret NAME only, fullmatch (#279
            # carried nit: a prefix match let trailing junk
            # validate). Names are checked whenever present, so
            # the disabled wiring entry cannot carry a pasted
            # value shape either. Values are Ben's to set as
            # Actions secrets, read from the environment at run
            # time, never stored in the registry or code.
            for field in ("api_key_secret_name",
                          "api_secret_secret_name"):
                name = entry.get(field)
                if name is not None and (not isinstance(name, str)
                        or not SECRET_NAME_RE.fullmatch(name)):
                    raise RegistryError(
                        "alpaca-news source %r %s must be an "
                        "env-var-shaped secret name, got %r"
                        % (entry["id"], field, name))
            if entry["enabled"]:
                for field in ("api_key_secret_name",
                              "api_secret_secret_name"):
                    if not entry.get(field):
                        raise RegistryError(
                            "enabled alpaca-news source %r needs "
                            "%s as an env-var-shaped secret name "
                            "before it may poll"
                            % (entry["id"], field))
                # Terms verification is recorded, not assumed,
                # mirroring EDGAR/outlet RSS: the flip PR sets
                # enabled and terms_status=verified together,
                # after Ben confirms the secrets are set.
                if entry["terms_status"] != "verified":
                    raise RegistryError(
                        "enabled alpaca-news source %r needs "
                        "terms_status 'verified' before it may "
                        "poll, got %r"
                        % (entry["id"], entry["terms_status"]))

        if entry["family"] == "finnhub":
            if entry["kind"] != "finnhub-json":
                raise RegistryError(
                    "finnhub source %r kind must be "
                    "'finnhub-json', got %r"
                    % (entry["id"], entry["kind"]))
            if entry["host"] != "finnhub.io":
                raise RegistryError(
                    "finnhub source %r host must be finnhub.io, "
                    "got %r" % (entry["id"], entry["host"]))
            if entry.get("category") not in FINNHUB_CATEGORIES:
                raise RegistryError(
                    "finnhub source %r category must be one of "
                    "%r, got %r" % (entry["id"],
                                    FINNHUB_CATEGORIES,
                                    entry.get("category")))
            # Approved cadence is q15 (Primary shadow assignment
            # Dec 29, 2026; free tier 60 calls/minute, one call
            # per tick); a config edit cannot poll faster.
            if entry["poll_interval_minutes"] < 15:
                raise RegistryError(
                    "finnhub source %r poll_interval_minutes %r "
                    "is faster than the approved q15 cadence"
                    % (entry["id"], entry["poll_interval_minutes"]))
            # Literal credential values must never be committed
            # (public repo), enabled or not. Auth is by
            # repo-secret NAME only, fullmatch, mirroring
            # alpaca-news; the value is Ben's Actions secret,
            # read from the environment at run time and sent
            # as a header, never in the recorded feed_url.
            if entry.get("api_key"):
                raise RegistryError(
                    "finnhub source %r must not carry a literal "
                    "api_key; use api_key_secret_name (the value "
                    "is Ben's Actions secret, never committed)"
                    % entry["id"])
            name = entry.get("api_key_secret_name")
            if name is not None and (not isinstance(name, str)
                    or not SECRET_NAME_RE.fullmatch(name)):
                raise RegistryError(
                    "finnhub source %r api_key_secret_name must "
                    "be an env-var-shaped secret name, got %r"
                    % (entry["id"], name))
            if entry["enabled"]:
                if not name:
                    raise RegistryError(
                        "enabled finnhub source %r needs "
                        "api_key_secret_name as an env-var-shaped "
                        "secret name before it may poll"
                        % entry["id"])
                if entry["terms_status"] != "verified":
                    raise RegistryError(
                        "enabled finnhub source %r needs "
                        "terms_status 'verified' before it may "
                        "poll, got %r"
                        % (entry["id"], entry["terms_status"]))

def load_registry(path=None):
    """Load and validate the registry (default: registry.json here)."""
    path = path or DEFAULT_REGISTRY_PATH
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RegistryError("cannot load registry %r: %s" % (path, exc))
    validate_registry(data)
    return data


def enabled_sources(registry):
    """Sources with enabled=true, in registry order."""
    return [s for s in registry["sources"] if s.get("enabled")]


def storage_accepted(entry):
    """True only on explicit storage_accepted=true.

    Fail-closed: a missing flag, or any value validation would
    have rejected, reads as not accepted. Acceptance is Ben's
    ruling recorded in the registry, never inferred from
    enablement, terms_status, or note prose.
    """
    return entry.get("storage_accepted") is True


def feed_url(entry, *, page_token=None, start=None):
    """Build the feed URL for a registry entry.

    ``start`` (EDGAR offset) and ``page_token`` (Alpaca) build
    bounded-pagination page URLs; page 1 passes neither, so its
    URL -- and its conditional-request state -- is unchanged
    from the single-page era. A page_token URL is fetch-only:
    callers must never put it in a report, manifest, or log
    (run.py redacts it from failure details).
    """
    if entry["family"] == "edgar":
        params = {
            "action": "getcurrent",
            "type": entry["form_type"],
            "owner": "include",
            "count": entry.get("count", 100),
            "output": "atom",
        }
        if start:
            params["start"] = start
        return EDGAR_BASE + "?" + urllib.parse.urlencode(params)
    if entry["family"] == "alpaca-news":
        # include_content=true (Ben ruling Dec 27, 2026, via Data
        # #pipeline ts 1798392009.375179): Alpaca canonical URLs
        # resolve to wrong pages, so the body must arrive with
        # the record; summary-depth only, named in provenance.
        params = {"limit": entry.get("limit", 50), "sort": "desc",
                  "include_content": "true"}
        symbols = entry.get("symbols") or []
        if symbols:
            params["symbols"] = ",".join(symbols)
        if page_token:
            params["page_token"] = page_token
        return ALPACA_NEWS_BASE + "?" + urllib.parse.urlencode(params)
    if entry["family"] == "finnhub":
        # No token parameter, ever: auth rides the
        # X-Finnhub-Token header (run.py), so this recorded
        # URL is safe in reports/manifests/logs.
        return FINNHUB_NEWS_BASE + "?" + urllib.parse.urlencode(
            {"category": entry["category"]})
    if entry["family"] == "finnhub":
        # No token parameter, ever: auth rides the
        # X-Finnhub-Token header (run.py), so this recorded
        # URL is safe in reports/manifests/logs.
        return FINNHUB_NEWS_BASE + "?" + urllib.parse.urlencode(
            {"category": entry["category"]})
    if entry["family"] in OUTLET_FAMILIES:
        url = entry.get("feed_url") or ""
        if not url:
            raise RegistryError(
                "outlet source %r needs a feed_url" % entry["id"])
        return url
    if entry["family"] != "google-news":
        raise RegistryError("no feed URL builder for family %r"
                            % entry["family"])
    params = {
        "q": entry["query"],
        "hl": entry.get("hl", "en-US"),
        "gl": entry.get("gl", "US"),
        "ceid": entry.get("ceid", "US:en"),
    }
    return GOOGLE_NEWS_BASE + "?" + urllib.parse.urlencode(
        params, safe=":")
