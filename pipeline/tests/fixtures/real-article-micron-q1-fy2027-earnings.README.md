# Real-article fixture provenance

`real-article-micron-q1-fy2027-earnings.htm` is a real downloaded
earnings/guidance article, committed at Ben's direction (via Primary,
2026-12-24) so the scraper is tested against a live candidate's HTML,
not only synthetic markup. It is the exact response body, unedited
(including the EDGAR SGML wrapper around the HTML).

- Article: "Micron Technology, Inc. Reports Record Results for the
  First Quarter of Fiscal 2027" — earnings release with fiscal Q2
  2027 guidance, dated December 17, 2026.
- Source URL:
  https://www.sec.gov/Archives/edgar/data/723125/000072312526000042/a2027q1ex991-pressrelease.htm
- Fetched: 2026-12-24 (UTC), 273,784 bytes,
  sha256 d0fa5e280d72eb0b6cd76ca12ac90d52c3ccf5d030704d032117ad606054ff9c.
- Redistribution basis: this is Exhibit 99.1 to a Form 8-K publicly
  filed on SEC EDGAR (accession directory 000072312526000042) — a
  company press release marked "FOR IMMEDIATE RELEASE" and
  disseminated by the SEC for public inspection. It is not a
  paywalled or copyrighted outlet page copied without a basis;
  copyright in the release text remains Micron's, and the fixture is
  kept for offline parser testing only.

Why this article: its layout is div/table-cell only (224 divs,
1,422 td cells, no p/h/li elements), which the v1 paragraph-only
extractor parsed to an empty body. That failure is the point of the
fixture — see `RealArticleFixtureTestCase` in
`pipeline/tests/test_ingest_scraper.py`. Tests are offline only:
no live network, no R2 writes or deletes.
