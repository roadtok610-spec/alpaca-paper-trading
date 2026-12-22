"""News ingestion pipeline (PR 1, Phase 1): Google News RSS, dormant.

Fetches, parses, dedupes, validates, batches, and manifests — and
writes nothing to Cloudflare. The writer is a null writer; the real
R2 writer does not exist yet and is gated behind two switches (a repo
variable + an explicit write mode) that are both off in PR 1.
"""

__version__ = "ingest/v1"
