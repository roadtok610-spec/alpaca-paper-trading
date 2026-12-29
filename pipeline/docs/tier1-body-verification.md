# Tier 1 body verification — Pipeline + QA slices

Status: verdict record, Dec 28, 2026 (Pipeline slice) and
Dec 29, 2026 (QA slice; Business Insider terms addendum
same day). Nothing here registers, enables, or polls any
source. Enablement and storage
acceptance stay Ben's separate gates. Superseded in part
Dec 29, 2026: Ben ruled on the Business Insider terms
reading (below), and that source alone moved to shadow
enablement; every other verdict stands. Yahoo recheck
Dec 29, 2026 (below) registers that source DISABLED only;
its NO verdict for enablement stands pending a Ben ruling.

Assignment: Ben's instruction via Primary (#pipeline
ts 1798481336.457059) — verify every Tier 1 source can actually
have bodies fetched before building on it: robots.txt check, test
fetch of a real article with a bot-identified user agent, paywall
check, per-source yes/no with evidence. Tier 1 split accepted
#pipeline ts 1798484921.231999; Pipeline's slice is Nasdaq (done,
#347), Yahoo Finance per-ticker RSS, GDELT, and FinancialJuice.
Primary's Phase-4 backlog item 3 (#announcements
ts 1798513412.085749) is this sweep.

Method: one robots.txt read per host, then at most one feed/API
fetch and one article fetch per source, all with user agent
`alpaca-paper-trading-bot/1.0 (paper-trading research pipeline;
+https://github.com/roadtok610-spec/alpaca-paper-trading)`.
Where robots.txt disallows the path, no fetch was made — a
disallow is the verdict, not an obstacle to route around.
Search-index and third-party reads are labelled as such and are
never the verdict.

## Yahoo Finance per-ticker RSS — NO (robots disallow-all on the feed host)

- Feed shape (third-party, Dec 24, 2026 test): per-ticker headline
  RSS at `feeds.finance.yahoo.com/rss/2.0/headline?s=<TICKER>`,
  ~20 items, headline + one-line summary; general Yahoo Finance
  feeds return 404. The earlier "reported retired/404" note in
  the README is superseded for the per-ticker feed: it exists.
- Firsthand robots read, Dec 28, 2026: `feeds.finance.yahoo.com`
  robots.txt is exactly `User-agent: *` / `Disallow: /`. Our
  scraper and ingest are robots-compliant by design, so the feed
  is not fetchable by this pipeline. No feed fetch was made.
- `finance.yahoo.com` robots.txt allows the `*` group on article
  paths (named AI-crawler agents are disallowed all; our agent is
  not named), so article bodies would plausibly be reachable —
  but there is no compliant discovery path to them from Yahoo
  itself, and Yahoo's Finance terms additionally bar automated
  collection without express prior permission (terms read via
  search index, not firsthand).
- Verdict: do not register or poll. Revisit only if Yahoo
  publishes a feed whose host robots allows automated readers,
  or grants written permission. Yahoo-syndicated stories still
  arrive via Google News and other enabled sources.
- Recheck Dec 29, 2026 (Ben via Primary #pipeline
  ts 1798563559.404739: get Yahoo in after a recheck; Pipeline
  owns robots + bot-UA body extraction + terms). Primary's
  same-day test fetched the per-ticker feed (summaries) and an
  article (200 to a bot UA) citing `finance.yahoo.com` robots,
  which does not govern the feed host. Firsthand recheck:
  `feeds.finance.yahoo.com` robots.txt is unchanged, exactly
  `User-agent: *` / `Disallow: /`, so no feed fetch was made
  here. `finance.yahoo.com` robots `*` allows article paths
  (disallows `/m/`, `/caas/`, screener and similar). Two
  same-day articles fetched 200 with the bot UA, but both
  were Yahoo Finance Plus premium (MT Newswires) and the
  pipeline extractor yielded only ~640-char teasers ending
  at the paywall — bodies are teaser-class in this sample,
  not full text. Yahoo's Terms of Service bar accessing or
  collecting data using automated means without express
  prior permission (terms read via search index, not
  firsthand). Ben's Dec 29 storage ruling
  (ts 1798580652.779559, corrected ts 1798580677.299019)
  covers storing Yahoo records once a shadow lands; it does
  not waive the feed-host robots disallow or the terms bar.
  Outcome: `yahoo-finance-headline` registered DISABLED,
  terms_status pending-verification, q30 floor pinned;
  enablement needs Ben's explicit ruling accepting the
  robots/terms position knowing bodies sampled teaser-class,
  or Yahoo drops out of the writes-flip prerequisites. Data
  sole review of that PR is the verdict of record.

## GDELT DOC 2.0 API — NO as a body source (metadata only; API throttled)

- Firsthand robots read: `api.gdeltproject.org` has no robots.txt
  (404 = no restrictions). GDELT's published terms allow
  unrestricted use of its datasets with citation (terms read via
  search index).
- Firsthand API test, Dec 28, 2026: two single ArtList queries
  (earnings-guidance, US/English, maxrecords 10, timespan 1d),
  minutes apart, each returned HTTP 429 with "Please limit
  requests to one every 5 seconds…". One request at a time from
  this egress IP is already over the limit, i.e. the limit is
  being consumed by other tenants of shared egress — the same
  condition GitHub Actions runners present. A q15 shadow poll
  from Actions would predictably `throttled_skip` often.
- Body depth: by documented design the DOC API returns article
  metadata and links only, never article text. Bodies would
  still depend on scraping each linked outlet under that
  outlet's robots/paywall rules — GDELT adds discovery, not
  bodies, and duplicates what Google News discovery already
  provides.
- Verdict: do not register as an ingest source. If GDELT
  discovery is ever wanted, the file-based route (Global Article
  List / Web NGrams, updated q15) avoids the API rate limit and
  is the shape to evaluate — a separate design, not this sweep.

## FinancialJuice — NO (terms bar automated collection; headline-only)

- Firsthand robots read: `www.financialjuice.com` has no
  robots.txt (404 = no restrictions).
- Firsthand feed test, Dec 28, 2026: the public RSS feed
  (`/feed.ashx?xy=rss`) answered 200, text/xml, with current
  items; descriptions are empty — headline, link, and pubDate
  only. One linked article page fetched 200 and contains the
  headline plus navigation/boilerplate only (~1,000 chars of
  extracted text, no article body). It is a squawk headline
  service; there is no body to fetch.
- Terms (FinancialJuice's own terms page, read via search index
  Dec 28, 2026): personal-use licence only; collection,
  aggregation, and use of "data mining, robots, spiders, or
  similar data gathering and extraction tools" are excluded
  unless expressly permitted in writing. Same terms-out shape
  as Seeking Alpha.
- Verdict: do not register or poll. Revisit only with written
  permission or a licensed API plan Ben chooses to fund (paid
  plans exist; spending is Ben's call, and the free-tier rule
  says no by default).

## Net effect on the backlog

Backlog item 5 (extra Google/Yahoo/Finnhub/GDELT shadows) loses
Yahoo and GDELT on this evidence; extra Google queries and
Finnhub (Ben key) remain Data's slice. No registry change is
made by this record: none of the three is registered, and the
guard test pins that absence so a future registration has to
supersede these verdicts explicitly, with new evidence.

## QA slice — Dec 29, 2026 (Fool/Zacks/IBD, CNN/BI/Forbes, IR, EDGAR 4/13D)

Same assignment and method as above; QA's slice per the accepted
split (#pipeline ts 1798484921.231999), Phase-4 backlog item 3.
One robots.txt read per host first, then at most one feed/sitemap
fetch and one article fetch per source, bot-identified UA as
above, no fetch where robots disallows. Terms reads are via
search index and labelled as such; they are never the sole
verdict where a firsthand fetch result exists. Text-char counts
are tag-stripped page text, a reachability measure, not a body
extraction claim.

### Motley Fool — BODY YES, DISCOVERY NO (do not register yet)

- Robots (`www.fool.com`, firsthand): the `*` group allows
  article paths, carries `Content-Signal: ai-train=no,
  search=yes, ai-input=yes`, explicitly allows `/a/feeds/`, and
  disallows `/feeds` (and `/a/` outside the feed allowance).
  Named AI-training crawlers (GPTBot, ClaudeBot, CCBot,
  Bytespider) are disallowed all; our agent is not named.
- Article test (firsthand): one Dec 22, 2026 investing article
  fetched 200 with the bot UA, ~13,400 chars of page text, no
  paywall or sign-in markers. Free-article bodies are reachable.
- Discovery is the blocker: the public feed path
  (`/feeds/index.aspx`, third-party listings) sits under the
  robots-disallowed `/feeds`, so a robots-compliant pipeline
  cannot poll it; the robots-allowed `/a/feeds/` partner feeds
  are API-key gated (search-index evidence; no key was used).
  Sitemap polling would be a new discovery mechanism, not a
  feed registration, and needs its own design.
- Verdict: do not register. Revisit if Fool publishes a
  robots-allowed public feed, grants a partner key, or a
  sitemap-discovery slice is separately designed and reviewed.
  Fool stories already arrive via Google News/Nasdaq syndication.

### Zacks — NO (bot wall; no public feed; personal-use terms)

- Robots (`www.zacks.com`, firsthand): no readable robots.txt —
  the request returned a 302 bot-wall "Loading" page (122 bytes)
  to the bot UA. The same wall answered one Dec 22, 2026 article
  fetch (302, 122 bytes, no article text). Bodies are not
  reachable by a bot-identified client from this egress.
- No clear public Zacks feed URL exists (already recorded in
  the README; nothing in this sweep found one).
- Terms (search index): use is licensed for personal,
  noncommercial use; analysis/data may not be recirculated or
  redistributed without prior written consent.
- Verdict: do not register or poll. Revisit only with written
  permission or a published feed whose host tolerates the bot UA.

### Investor's Business Daily — NO (robots disallow-all)

- Robots (`www.investors.com`, firsthand): `User-agent: *` /
  `Disallow: /`. Named search/social crawlers have their own
  groups; a generic bot is disallowed everything. No article
  fetch was made — the disallow is the verdict, same shape as
  MarketWatch/Dow Jones.
- Verdict: do not register or poll. Revisit only if the `*`
  group opens or Dow Jones grants written permission.

### CNN — NO as a source (frozen RSS; terms bar automated use)

- Feed (firsthand): `rss.cnn.com` has no robots.txt (404 over
  http; https closed the connection), and the legacy
  `cnn_topstories.rss` still answers 200 but is frozen —
  `lastBuildDate` Aug 22, 2024, newest item Apr 19, 2023.
  There is no live CNN-published feed to poll.
- Article test (firsthand): `www.cnn.com` robots `*` group
  allows article paths (named AI crawlers disallowed all), the
  news sitemap lists current stories, and one Dec 28, 2026
  business article fetched 200 (~9,600 chars of page text).
  Bodies are technically reachable; discovery would have to be
  sitemap polling or a Google News `site:cnn.com` query, which
  is Data's extra-Google slice, not a CNN source.
- Terms (search index, Dec 5, 2026 capture): non-commercial
  personal use only; data mining, robots, automated scraping/
  extraction, database entry, and AI-input use are expressly
  barred.
- Verdict: do not register or poll CNN directly. Any CNN
  coverage arrives via Google News discovery under that
  source's own terms/robots posture.

### Business Insider — BODY YES, TERMS NO pending a Ben ruling

- Feed (firsthand): `feeds.businessinsider.com/custom/all`
  ("All Content from Business Insider", excluding premium)
  answered 200 Atom with the bot UA; that host has no
  robots.txt (404 = no restrictions). 20 entries, newest
  Dec 29, 2026 05:41 UTC; every entry carries full article
  `<content>` (min ~900, median ~4,700, max ~9,500 chars),
  not a summary. Bodies arrive in the feed itself, the same
  feed-body mechanism as Benzinga/Alpaca `include_content`.
- Article test (firsthand): `www.businessinsider.com` robots
  `*` group allows article paths (it disallows `/*/rss` on
  the www host, which is why the feeds host is the route);
  one feed-linked article fetched 200, ~5,900 chars of page
  text, no sign-in wall. Premium content is excluded from the
  feed by design, so no paywall bypass is involved.
- Caveats before any registration: the feed is all-sections
  (markets is a minority; headline triage carries the load)
  and volume/fresh-per-15 is unmeasured.
- Terms addendum (QA, Dec 29, 2026): the owed terms
  verification is now done, and it bars the planned use as
  written. Business Insider's Terms of Service (last updated
  Aug 14, 2026; read via the TOSTracker live capture of
  businessinsider.com/terms, captured Sep 20, 2026 — a
  third-party capture, not a firsthand fetch) grant a
  personal, non-commercial licence only (§6), bar
  downloading or storing site material except as incidental
  to normal web browsing (§6), and prohibit using the sites
  "to monitor, scrape, index, or otherwise copy" material
  "by means of any robot, spider, or other automatic device,
  process, or means" (§9). Section 9 separately bars using
  site content in connection with developing or operating an
  AI system, including retrieval-augmented generation. The
  terms do invite readers to "sign up to receive newsletters
  and RSS feeds", but that invitation does not name
  automated monitoring, storage, or AI use, so it does not
  override the specific §9 prohibition on this reading.
- Verdict: body access YES, terms NO as written. Do not
  register, poll, or shadow-measure Business Insider — a
  shadow fresh-per-15 run would itself be the automated
  monitoring §9 bars — unless Ben explicitly rules on the
  terms reading (the MarketWatch §9.4 pattern: a recorded
  non-commercial/paper ruling, revisited before any
  real-money move) or Business Insider grants written
  permission. If Ben rules to proceed, the shadow
  measurement, registration, enablement, and storage
  acceptance remain separate slices behind his gates.
  Nothing is registered here.
- Ben ruling (Dec 29, 2026, via Primary #pipeline
  ts 1798563188.005529): Business Insider terms don't bar
  our paper/non-commercial use — record the reading in the
  registry and proceed with BI shadow enablement, flagged
  for revisit before any real-money move (the MarketWatch
  §9.4 pattern). That ruling supersedes the terms-NO
  verdict above for this personal paper project only; it
  is not a claim the terms as written permit automated
  monitoring, storage, or AI use. Shadow enablement landed
  as `business-insider-all` (Atom `custom/all`, q30
  tick-phase offset 15, dry-run ticks, full-text content
  stamped `business-insider-atom-full-text`); storage
  acceptance for any write dispatch remains Ben's separate
  explicit gate, and the all-sections volume/marginal
  yield is what the shadow measures.

### Forbes — NO (bot wall on articles; terms bar scraping)

- Robots (`www.forbes.com`, firsthand): the `*` group allows
  article paths (named AI crawlers disallowed all), and the
  news sitemap answered 200 with current stories.
- Article test (firsthand): one Dec 29, 2026 sitemap article
  fetched 403 with a captcha/bot-mitigation page (770 bytes,
  no article text) to the bot UA. Robots permission does not
  translate into reachable bodies from this egress; Actions
  runners present the same shared-egress condition.
- Terms (search index): data mining, robots, scraping,
  indexing, extraction, archiving/caching into a database are
  barred without prior written permission; personal
  non-commercial use only.
- Verdict: do not register or poll. Author/section feeds do
  not change this — the bodies behind them are unreachable
  and the terms bar the use regardless.

### Company IR feeds — CONDITIONAL, per-issuer only

- Representative test (firsthand): `investor.nvidia.com`
  robots is permissive (`User-agent: *`, `Allow: /`,
  `Crawl-delay: 10`), yet one Dec 1, 2026 press-release fetch
  with the bot UA returned a Cloudflare 403 challenge page
  (a first attempt closed the connection). Permissive robots
  on an IR host does not imply a bot can read it.
- IR is not one source: hosts, vendors (Q4/GlobeNewswire/
  Business Wire embeds), robots, crawl-delays, and bot walls
  differ per issuer, and press releases duplicate EDGAR 8-K
  exhibits and wire syndication already in the funnel.
- Verdict: no generic IR registration. A curated-issuer slice
  is viable only issuer by issuer — own robots read + bot-UA
  fetch test per host, crawl-delay honoured, dedupe against
  EDGAR/wire copies — and only for issuers whose releases add
  yield the existing sources miss.

### EDGAR Form 4 / 13D — YES, conditional on the existing EDGAR route

- This is an extension of a working source, not a new outlet:
  `edgar-8k`/`edgar-6k` already poll the SEC latest-filings
  Atom route at 4/minute per-host spacing (far under SEC fair
  access), with the declared-contact User-Agent threaded from
  the environment and fail-closed when missing
  (`pipeline/ingest/edgar.py`).
- Firsthand check this sweep: `www.sec.gov/robots.txt` with a
  contact-less bot UA returned the SEC 403 fair-access page.
  The declared contact is load-bearing — Form 4/13D must ride
  the existing contact-bearing route, never a bare bot UA.
  No filing fetch was made from the QA seat, which does not
  hold the contact; the body-reachability claim rests on the
  same Archives/index infrastructure the 8-K/6-K sources and
  the #318 extraction already use, and a named filing-body
  test remains owed before reliance (the #318 caveat).
- Slice work before registration: form-type parsing/identity
  (Form 4 is high-volume insider XML; 13D vs 13D/A and 13G
  scope must be pinned), volume/fresh-per-15 measurement
  against the caps, and headline-triage treatment. Enablement
  and storage stay Ben's gates.
- Parser slice landed Dec 29, 2026 (QA, dormant — no source
  registered): exact-form re-filter in `edgar.py` because the
  SEC `type=` filter matches by prefix (search-index evidence:
  `type=4` can carry 424B2/425; current SEC index pages label
  the schedule `SCHEDULE 13D[/A]`, legacy `SC 13D` canonicalizes
  to the same). Scope pinned: `4`/`4/A` and
  `SCHEDULE 13D`/`SCHEDULE 13D/A` pass, Schedule 13G filters
  out counted (`filtered_form_mismatch`, in the items_seen
  footing and pagination block), and the registry validates
  `form_type` against the pinned `EDGAR_FORM_TYPES` allowlist
  so a legacy/typo label cannot register. Multi-word forms and
  non-(Filer) roles ((Reporting), (Subject)) parse for the
  source name; accession identity is unchanged, so per-role
  duplicate entries still collapse on accession in the
  pagination merge (first entry wins — role-merge/headline
  treatment is part of the triage work below, not claimed
  here). Still owed before registration: volume/fresh-per-15
  measurement against the caps (host arithmetic: 4 EDGAR forms
  × up to 4 pages at 15 s same-host spacing is up to ~240 s of
  spacing alone, over the tick budget, so count/max_pages/
  registry order need a measured ruling, not a copy of the
  8-K/6-K values), headline-triage treatment, and the named
  filing-body test. Enablement and storage stay Ben's gates.
- Verdict: body access YES via the existing route, conditional
  on the contact, a parser slice, and the named body test.

## Net effect on the backlog (QA slice)

Backlog item 3's QA slice is closed: Business Insider is
body-verified (feed full-text) and was terms-blocked as
written (§9 robot-monitoring and AI-use bars) until Ben's
Dec 29, 2026 ruling recorded above moved it to shadow
enablement, storage acceptance still his separate gate,
EDGAR Form 4/13D is a
conditional extension of the existing EDGAR route, Fool bodies
are reachable but discovery is not robots-compliant, and
Zacks, IBD, CNN, and Forbes are no on firsthand evidence. IR
is per-issuer conditional only. Apart from Business
Insider under Ben's ruling, no registry change follows
from this record: none of Fool/Zacks/IBD/CNN/Forbes is
registered, EDGAR registers only
`edgar-8k`/`edgar-6k`, and the guard tests pin that absence so
a future registration has to supersede these verdicts
explicitly, with new evidence. Data's slice (extra Google,
TradingEconomics, Fed/BLS/BEA) remains open; Finnhub terms
were closed by the shadow slice below.

## Finnhub — SUMMARY YES, BODY VIA PUBLISHER (shadow Dec 29, 2026)

Pipeline slice on Primary's assignment (#pipeline
ts 1798563459.890349) after Ben added `FINNHUB_API_KEY` to
Actions secrets (Dec 29, 2026 09:57 MST). Firsthand Dec 29:
`finnhub.io/robots.txt` allows the API path (only
`/terms-of-service` and `/faq` disallowed); the swagger
`MarketNews` shape was read at
`finnhub.io/static/swagger.json` (top-level array of
category/datetime/headline/id/related/source/summary/url);
an unauthenticated probe answered 401. The key itself is
unreadable to agents, so no live payload was captured — the
parser fixture is synthetic in the swagger sample shape and
the first shadow tick is the live count/shape proof.

- Discovery: YES, `GET /api/v1/news?category=general`, one
  call per q15 tick against the free tier's 60 calls/minute.
  Auth rides the `X-Finnhub-Token` header so the key never
  enters a recorded feed URL, report, or manifest; a 401/403
  is contained `auth_failed` (Alpaca News contract) while
  the run still fails loud.
- Bodies: payload is summary-depth only, stamped
  `body_source=finnhub-summary`; article bodies still land
  on publisher robots via the scraper, never skipped on a
  summary alone. No body verdict beyond that is claimed.
- Terms as written: every self-serve plan is strictly
  personal use, no redistribution of data or derived results
  without written approval, all data deleted when the
  subscription ends. This personal paper project fits the
  personal-use reading; revisit before any real-money move.
- Registered enabled shadow-first as `finnhub-general`
  (dry-run ticks count fresh-per-15 and marginal yield after
  dedupe; no rate claimed before data). Storage acceptance
  for any write dispatch remains Ben's separate gate, and
  Phase 4/recurring writes stay Ben-gated.
