"""News ingestion pipeline: Google News RSS, dormant by default.

Fetches, parses, dedupes, validates, batches, and manifests. The
writer is the null writer unless both write gates are on (the
PIPELINE_WRITES_ENABLED repo variable + an explicit write mode);
the real R2 writer behind those gates still needs Ben's Phase 3
canary go-ahead before either gate is flipped.
"""

__version__ = "ingest/v1"
