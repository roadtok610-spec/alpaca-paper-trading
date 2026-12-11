#!/usr/bin/env python3
"""Issue #68: follow-up nit 2 from the helper review of PR #65 (issue #48).

RELEASES.md step 3 (pre-pull `git status --porcelain` check): the STOP
sentence named staged changes and modified tracked files outside
`journal/`, but an untracked file outside `journal/` (other than
`splits_detected.json`) was only implicitly a block, via the
only-acceptable-entries sentence. The rule is now explicit: any other
entry — staged, modified, or untracked — is a block. Docs only, no
code change.

Red/green (repo convention, issue #58): against main this file
fails — step 3 still says "Any staged change, or any modified tracked
file outside `journal/`". It passes once the STOP sentence covers all
three entry kinds.

Offline: no network, no orders, no live state. Run from the repo
root: python3 -m unittest discover -s tests -t .
"""
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class PrePullUntrackedBlockTestCase(unittest.TestCase):
    def test_step3_stop_sentence_covers_all_entry_kinds(self):
        with open(os.path.join(HERE, 'RELEASES.md')) as f:
            text = f.read()
        # The old wording named only staged changes and modified tracked
        # files; an untracked file outside journal/ was only implicit.
        self.assertNotIn('Any staged change, or any modified', text)
        # The rule is now explicit: any other entry of any kind blocks.
        self.assertIn('Any other entry — staged, modified,\n   or untracked —',
                      text)
        # The STOP consequence is unchanged.
        self.assertIn('STOP, do not\n   pull, report as a block', text)
        # The acceptable-entries sentence is unchanged context.
        self.assertIn('The only acceptable\n   entries are the hourly cron',
                      text)


if __name__ == '__main__':
    unittest.main()
