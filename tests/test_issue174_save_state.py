"""Issue #174 (save_state slice): durable, pid-unique state saves.

Pins the properties the #173 review asked for: the tmp file is
pid-unique and beside STATE (same filesystem, so os.replace is
atomic), no fixed-name tmp is ever written, the tmp is fsynced before
the replace and the directory after it, and stale pid-tmps from dead
writers are cleaned up on load while a live writer's tmp is left
alone. Everything runs in a temp directory; no live state.json is
touched.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import trade  # noqa: E402


class SaveStateTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = os.path.join(self.tmpdir.name, 'state.json')
        patcher = mock.patch.object(trade, 'STATE', self.state_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tmp_path_is_pid_unique_and_beside_state(self):
        one = trade._state_tmp_path(pid=111)
        two = trade._state_tmp_path(pid=222)
        self.assertNotEqual(one, two)
        for path in (one, two, trade._state_tmp_path()):
            self.assertEqual(os.path.dirname(path), self.tmpdir.name)
            self.assertTrue(path.startswith(self.state_path + '.'))
            self.assertTrue(path.endswith('.tmp'))
        self.assertIn('.%d.' % os.getpid(), trade._state_tmp_path())

    def test_save_writes_pid_tmp_never_fixed_tmp(self):
        real_replace = os.replace
        seen = []

        def spy_replace(src, dst):
            seen.append((src, dst))
            return real_replace(src, dst)

        with mock.patch('os.replace', side_effect=spy_replace):
            trade.save_state({'cash': 1.0})
        self.assertEqual(
            seen,
            [(trade._state_tmp_path(), self.state_path)])
        self.assertFalse(os.path.exists(self.state_path + '.tmp'))
        self.assertEqual(os.listdir(self.tmpdir.name), ['state.json'])
        with open(self.state_path) as f:
            self.assertEqual(json.load(f), {'cash': 1.0})

    def test_concurrent_writers_get_distinct_tmps(self):
        real_replace = os.replace
        srcs = []

        def spy_replace(src, dst):
            srcs.append(src)
            return real_replace(src, dst)

        with mock.patch('os.replace', side_effect=spy_replace):
            with mock.patch('os.getpid', return_value=111):
                trade.save_state({'cash': 1.0})
            with mock.patch('os.getpid', return_value=222):
                trade.save_state({'cash': 2.0})
        self.assertEqual(len(set(srcs)), 2)
        self.assertTrue(srcs[0].endswith('.111.tmp'))
        self.assertTrue(srcs[1].endswith('.222.tmp'))

    def test_fsync_tmp_before_replace_and_directory_after(self):
        real_fsync = os.fsync
        real_replace = os.replace
        events = []

        def spy_fsync(fd):
            tmp = trade._state_tmp_path()
            if os.path.exists(tmp):
                with open(tmp) as f:
                    events.append(('fsync-tmp', json.load(f)))
            else:
                events.append(('fsync-after-replace', None))
            return real_fsync(fd)

        def spy_replace(src, dst):
            events.append(('replace', src))
            return real_replace(src, dst)

        with mock.patch('os.fsync', side_effect=spy_fsync), \
                mock.patch('os.replace', side_effect=spy_replace):
            trade.save_state({'cash': 3.0})
        self.assertEqual([e[0] for e in events],
                         ['fsync-tmp', 'replace', 'fsync-after-replace'])
        # The tmp already held the full new state when it was fsynced.
        self.assertEqual(events[0][1], {'cash': 3.0})

    def test_save_load_round_trip_overwrites(self):
        trade.save_state({'cash': 1.0, 'positions': {}})
        trade.save_state({'cash': 2.0, 'positions': {'AAA': {}}})
        self.assertEqual(trade.load_state(),
                         {'cash': 2.0, 'positions': {'AAA': {}}})
        self.assertEqual(os.listdir(self.tmpdir.name), ['state.json'])

    def test_load_cleans_dead_writer_tmp_keeps_live_and_ignores_rest(self):
        with open(self.state_path, 'w') as f:
            json.dump({'cash': 9.0}, f)
        dead_tmp = self.state_path + '.424242.tmp'
        live_tmp = self.state_path + '.424243.tmp'
        fixed_tmp = self.state_path + '.tmp'
        for path in (dead_tmp, live_tmp, fixed_tmp):
            with open(path, 'w') as f:
                json.dump({'cash': -1.0}, f)

        def fake_kill(pid, sig):
            self.assertEqual(sig, 0)
            if pid == 424242:
                raise ProcessLookupError

        with mock.patch('os.kill', side_effect=fake_kill):
            loaded = trade.load_state()
        # STATE itself is the only thing ever read as state.
        self.assertEqual(loaded, {'cash': 9.0})
        self.assertFalse(os.path.exists(dead_tmp))
        # A live writer may be mid-save: its tmp is not touched.
        self.assertTrue(os.path.exists(live_tmp))


if __name__ == '__main__':
    unittest.main()
