#!/usr/bin/env python3
"""Issue #67: follow-up nit from the helper review of PR #65 (issue #48).

RELEASES.md's regression paragraph said: fetch `origin main` and
record main HEAD — that is the gated HEAD. After a fetch, local
`main` may be stale; the gated HEAD is the fetched one, so it should
read record `origin/main` HEAD. Steps 1-2 already say `origin/main`,
so this is a one-word consistency fix. Docs only, no code change.

Red/green (repo convention, issue #58): against main this file
fails — RELEASES.md still says "record main HEAD". It passes once
the paragraph says "record `origin/main` HEAD".

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class GatedHeadWordingTestCase(unittest.TestCase):
    def test_regression_paragraph_records_origin_main_head(self):
        with open(os.path.join(HERE, 'RELEASES.md')) as f:
            text = f.read()
        # The old wording named the possibly-stale local `main`.
        self.assertNotIn('record main HEAD', text)
        # The gated HEAD is the fetched one.
        self.assertIn('record `origin/main` HEAD', text)
        # Steps 1-2 already say `origin/main` (unchanged context).
        self.assertIn('If origin/main HEAD differs from', text)


if __name__ == '__main__':
    unittest.main()
