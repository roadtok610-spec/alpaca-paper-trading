"""Guard tests: pipeline/README.md catches up with PR #306
(vendored Google News decoder + bodies/ read allowlist, merged
Dec 24 2026) and Primary's Dec 25 2026 dedupe-wiring ruling
(#pipeline ts 1798186043.025209).

The README is the operator-facing map of pipeline/; #306 landed
a whole module (ingest/gnews_decoder.py) and a new read prefix
(bodies/) without a README entry, and the cross_tick_dedupe
bullet still described the wiring as unruled. These tests pin
the facts the README must state so it cannot drift back:
upstream + licence + vendor-not-dependency, the undocumented
endpoint under Ben's explicit terms ruling, decode before the
robots check, the counted failure reasons, pacing/backoff,
bodies/ in the read-API prefix list, and the ruled dedupe
lookback / read-only credential shape / sequencing, and
the Dec 25 encoding answers and the slice-4 read path
(index + pending + sampled reconciliation, 37/40/53/56).
"""
import os
import re
import unittest

PIPELINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _readme_normalized():
    with open(os.path.join(PIPELINE_DIR, "README.md"),
              encoding="utf-8") as fh:
        return re.sub(r"\s+", " ", fh.read())


class _ReadmeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.readme = _readme_normalized()

    def assertInReadme(self, needle):
        self.assertTrue(needle in self.readme,
                        "README missing: %r" % needle)


class ReadmeDecoderSectionTestCase(_ReadmeCase):

    def test_decoder_module_documented_with_provenance(self):
        self.assertInReadme("`gnews_decoder.py`")
        self.assertInReadme("SSujitX/google-news-url-decoder")
        self.assertInReadme("v0.2.2")
        self.assertInReadme("MIT")
        # Vendor, not a dependency: no new runtime dependency.
        self.assertInReadme("vendored")
        self.assertInReadme("no new runtime dependency")

    def test_undocumented_endpoint_under_bens_terms_ruling(self):
        self.assertInReadme("batchexecute")
        self.assertInReadme("undocumented")
        self.assertInReadme("Ben's explicit terms ruling")

    def test_decode_before_robots_at_resolved_origin(self):
        self.assertInReadme("decoded first, before any robots check")
        self.assertInReadme("resolved publisher origin")
        self.assertInReadme("`decoded_url`")

    def test_counted_decode_failure_reasons(self):
        for reason in ("signature_missing", "rpc_shape_changed",
                       "decode_429", "decode_failed",
                       "decode_collapse"):
            self.assertInReadme(reason)
        # A decode failure is never relabelled a robots refusal.
        self.assertInReadme("never relabelled `robots_disallowed`")

    def test_decode_pacing_and_backoff(self):
        self.assertInReadme("5s, then 10s")
        self.assertInReadme("5s floor between successive survivors' "
                      "decode starts")

    def test_bodies_prefix_in_read_api_list(self):
        self.assertInReadme("serves only `raw/`, `normalized/`, "
                      "`manifests/`, `curated/`, `bodies/`")


class ReadmeDedupeWiringRulingTestCase(_ReadmeCase):

    def test_lookback_ruled_date_partitions(self):
        self.assertInReadme("current UTC date partition + previous 3 "
                      "UTC dates")
        self.assertInReadme("incomplete/truncated enumeration fails "
                      "loud pre-triage")

    def test_read_surface_and_credential_shape(self):
        self.assertInReadme("new-ID list")
        self.assertInReadme("already_curated count")
        self.assertInReadme("enumeration page count")
        self.assertInReadme("list/get-only read interface")
        self.assertInReadme("no put/delete method reachable")

    def test_owner_and_sequencing(self):
        self.assertInReadme("Pipeline wires it, Data reviews, QA "
                      "second-checks")
        # Sequencing completed: wiring built after the rerun
        # window closed; Ben's final call reuses the existing
        # R2 key pair on Actions (no new secret).
        self.assertInReadme("after Data closed the curation canary "
                      "rerun window")
        self.assertInReadme("`CURATION_WRITES_ENABLED` deleted/dormant "
                      "verified")
        self.assertInReadme("read_surface_unavailable")
        self.assertInReadme("no new secret")

    def test_encoding_answers_recorded(self):
        # Slice 4 read path recorded in README, not deferred
        # unnamed: index cross-check, pending counted, sampled
        # reconciliation, named missing/expired states.
        self.assertInReadme("Decision-index slice 4")
        self.assertInReadme("decision_index_disagreement")
        self.assertInReadme("decision_index_pending_expired")
        self.assertInReadme("decision_index_missing")
        self.assertInReadme("Sampled reconciliation re-reads 4 "
                      "indexed runs per date")
        self.assertInReadme("37 of 500 at q15")
        self.assertInReadme("40 one pending worst case")
        self.assertInReadme("53 sampled worst")
        # #344: combined worst + Class A expectation stated,
        # superseded barred phrase gone (all three locations
        # grep-swept; triage docstring pinned by the same
        # sweep in review, README pinned here).
        self.assertInReadme("56 combined worst")
        self.assertInReadme("~47 of 100")
        self.assertNotIn("fresh-run_id-" + "barred", self.readme)
        # The R + D path it replaces, named with its cap
        # finding, not silently narrowed away.
        self.assertInReadme("769 Class B reads at full q15 "
                      "against the 500/run cap")


if __name__ == "__main__":
    unittest.main()
