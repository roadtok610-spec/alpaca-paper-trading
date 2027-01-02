"""BBC feed-host robots probe (Primary ruling #pipeline
ts 1798855754.910009): one hardcoded robots.txt fetch from
Actions egress, verdict + verbatim governing lines, no
inputs/secrets/writes. Fixtures only -- no test fetches."""
import os
import re
import unittest

from pipeline.ingest.robots_probe_actions import (
    FEED_PATH, ROBOTS_URL, governing_lines, probe)

REPO_ROOT = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


def fake_fetch(status, body=b"", headers=None):
    def fetch(url):
        assert url == ROBOTS_URL, url
        return status, headers or {}, body
    return fetch


def sequence_fetch(responses):
    """responses: {url: (status, headers, body)}; records
    every URL fetched so refusal tests can prove the refused
    hop was never requested."""
    fetched = []

    def fetch(url):
        fetched.append(url)
        return responses[url]
    fetch.fetched = fetched
    return fetch


class ProbeVerdictTestCase(unittest.TestCase):
    def test_allowed_star_group(self):
        body = (b"User-agent: *\nDisallow: /private/\n"
                b"Crawl-delay: 5\n")
        report = probe(fake_fetch(200, body))
        self.assertEqual(report["verdict"], "allowed")
        self.assertEqual(report["governing_group"], "*")
        self.assertIsNone(report["matched_rule"])
        self.assertEqual(report["crawl_delay_seconds"], 5.0)
        self.assertEqual(report["governing_lines"], [
            "User-agent: *", "Crawl-delay: 5"])
        self.assertEqual(report["writes_attempted"], 0)

    def test_disallowed_feed_path_verbatim_lines(self):
        body = (b"User-agent: *\n"
                b"Disallow: /news/business/\n"
                b"Disallow: /other/\n")
        report = probe(fake_fetch(200, body))
        self.assertEqual(report["verdict"], "disallowed")
        self.assertEqual(report["matched_rule"], {
            "allow": False, "pattern": "/news/business/"})
        self.assertEqual(report["governing_lines"], [
            "User-agent: *", "Disallow: /news/business/"])

    def test_exact_token_group_beats_star(self):
        body = (b"User-agent: *\nDisallow: /\n\n"
                b"User-agent: alpaca-paper-trading-news-ingest\n"
                b"Allow: /news/business/rss.xml\n")
        report = probe(fake_fetch(200, body))
        self.assertEqual(report["verdict"], "allowed")
        self.assertEqual(
            report["governing_group"],
            "alpaca-paper-trading-news-ingest")
        self.assertIn(
            "Allow: /news/business/rss.xml",
            report["governing_lines"])
        self.assertNotIn("Disallow: /",
                         report["governing_lines"])

    def test_status_verdicts(self):
        self.assertEqual(
            probe(fake_fetch(404))["verdict"],
            "no_robots_file")
        self.assertEqual(
            probe(fake_fetch(403))["verdict"],
            "bot_wall_or_forbidden")
        self.assertEqual(
            probe(fake_fetch(401))["verdict"],
            "bot_wall_or_forbidden")
        redirect = probe(fake_fetch(
            301, headers={"Location": "https://example.com/"}))
        self.assertEqual(redirect["verdict"],
                         "redirect_not_followed")
        self.assertEqual(redirect["location"],
                         "https://example.com/")
        self.assertEqual(
            probe(fake_fetch(503))["verdict"], "unavailable")

    def test_in_domain_redirect_followed_chain_printed(self):
        target = "https://www.bbc.co.uk/robots.txt"
        fetch = sequence_fetch({
            ROBOTS_URL: (301, {"Location": target}, b""),
            target: (200, {}, b"User-agent: *\n"
                     b"Disallow: /news/business/\n"),
        })
        report = probe(fetch)
        self.assertEqual(report["verdict"], "disallowed")
        self.assertEqual(report["final_url"], target)
        self.assertEqual(
            [(hop["url"], hop["status"])
             for hop in report["redirect_chain"]],
            [(ROBOTS_URL, 301), (target, 200)])
        self.assertEqual(
            report["redirect_chain"][0]["location"], target)
        self.assertIsNone(report["redirect_refusal"])
        self.assertIsNone(report["body_excerpt"])

    def test_relative_redirect_within_host_followed(self):
        target = "https://feeds.bbci.co.uk/robots2.txt"
        fetch = sequence_fetch({
            ROBOTS_URL: (302, {"Location": "/robots2.txt"},
                         b""),
            target: (200, {}, b"User-agent: *\n"
                     b"Disallow: /private/\n"),
        })
        report = probe(fetch)
        self.assertEqual(report["verdict"], "allowed")
        self.assertEqual(report["final_url"], target)

    def test_cross_host_and_suffix_spoof_refused(self):
        for target in (
                "https://example.com/robots.txt",
                "https://evilbbc.co.uk/robots.txt",
                "https://bbc.co.uk.evil.com/robots.txt",
                "https://www.bbc.co.uk.evil.com/robots.txt",
                "http://www.bbc.co.uk/robots.txt",
                "https://user@www.bbc.co.uk/robots.txt",
                "https://www.bbc.co.uk:8443/robots.txt"):
            fetch = sequence_fetch({
                ROBOTS_URL: (301, {"Location": target}, b""),
            })
            report = probe(fetch)
            self.assertEqual(
                report["verdict"], "redirect_not_followed",
                target)
            self.assertEqual(report["refused_url"], target)
            self.assertIsNotNone(report["redirect_refusal"])
            # Refused hop never requested.
            self.assertEqual(fetch.fetched, [ROBOTS_URL])

    def test_redirect_bound_and_missing_location(self):
        loop = "https://www.bbc.co.uk/robots.txt"
        fetch = sequence_fetch({
            ROBOTS_URL: (301, {"Location": loop}, b""),
            loop: (301, {"Location": loop}, b""),
        })
        report = probe(fetch)
        self.assertEqual(report["verdict"],
                         "redirect_not_followed")
        self.assertEqual(report["redirect_refusal"],
                         "too_many_redirects")
        self.assertEqual(len(report["redirect_chain"]), 6)
        missing = probe(fake_fetch(301, b"no location"))
        self.assertEqual(missing["verdict"],
                         "redirect_not_followed")
        self.assertEqual(missing["redirect_refusal"],
                         "missing_location")

    def test_non_200_body_excerpt_printed(self):
        report = probe(fake_fetch(
            403, b"<html>blocked by bot wall</html>"))
        self.assertEqual(report["verdict"],
                         "bot_wall_or_forbidden")
        self.assertIn("blocked by bot wall",
                      report["body_excerpt"])
        unavailable = probe(fake_fetch(503, b"try later"))
        self.assertEqual(unavailable["body_excerpt"],
                         "try later")
        ok = probe(fake_fetch(
            200, b"User-agent: *\nDisallow: /private/\n"
            b"Crawl-delay: 5\n"))
        self.assertIsNone(ok["body_excerpt"])
        self.assertEqual(ok["crawl_delay_group"], "*")
        self.assertFalse(ok["crawl_delay_invalid"])

    def test_transport_error_is_unavailable_not_pass(self):
        def fetch(url):
            raise OSError("connection reset")
        report = probe(fetch)
        self.assertEqual(report["verdict"], "unavailable")
        self.assertIsNone(report["http_status"])
        self.assertIn("connection reset",
                      report["transport_error"])

    def test_governing_lines_empty_without_group(self):
        self.assertEqual(
            governing_lines("User-agent: otherbot\n"
                            "Disallow: /\n"), [])
        self.assertEqual(FEED_PATH, "/news/business/rss.xml")


class ProbeWorkflowDormancyTestCase(unittest.TestCase):
    def read(self):
        path = os.path.join(
            REPO_ROOT, ".github", "workflows",
            "pipeline-bbc-robots-probe.yml")
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_dispatch_only_no_inputs_no_secrets(self):
        text = self.read()
        self.assertIn("workflow_dispatch:", text)
        self.assertNotIn("inputs:", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("vars.", text)
        self.assertIn("contents: read", text)
        for line in text.splitlines():
            self.assertIsNone(
                re.match(r"\s*(schedule|push)\s*:", line),
                "trigger found: %r" % line)


if __name__ == "__main__":
    unittest.main()
