# Tier 1 body verification — Pipeline slice (Yahoo / GDELT / FinancialJuice)

Status: verdict record, Dec 28, 2026 (evening MST). Nothing here
registers, enables, or polls any source. Enablement and storage
acceptance stay Ben's separate gates.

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
