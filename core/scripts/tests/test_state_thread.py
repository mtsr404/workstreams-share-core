"""担当の状態 (live.json) の書き込みを、通知を作る手順と別に動かす。手順の 1 つが遅くても、担当の状態は書かれ続ける"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402


class StateRound(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out, self.t, self.n, self.sent, self.dumps = os.path.join(tmp.name, 'live.json'), 0, 0, [], []
        for name, value in (('OUT', self.out), ('snapshot', self.snapshot)):
            p = mock.patch.object(sync_live, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.clock, self.latest = sync_live.WatchClock(lambda: self.t), sync_live.Latest()

    def snapshot(self):
        self.n += 1
        return {'n': self.n, 'children': {}}, {}

    def round(self):
        return sync_live.state_round(self.latest, self.clock, notify=lambda s, b: self.sent.append((s, b)), dump=lambda: self.dumps.append(1))

    def written(self):
        with open(self.out, encoding='utf-8') as f:
            return json.load(f)['n']

    def test_state_is_written_while_a_step_hangs_and_the_coordinator_hears_once(self):
        self.clock.step('stats')
        self.clock.step('wake')
        for t, sent in ((60, 0), (299, 0), (300, 1), (360, 1), (899, 1)):
            self.t = t
            self.assertTrue(self.round(), t)
            self.assertEqual((self.written(), len(self.sent), len(self.dumps)), (self.n, sent, sent), t)
        self.assertEqual(self.sent[0][0], 'SYNC-SLOW')
        self.assertIn('5 分終わっていない (今は wake)', self.sent[0][1])
        self.assertTrue('SYNC-SLOW'.startswith(sync_live.urgent_subjects()))  # まとめを待たずに送る

    def test_a_step_that_never_returns_stops_the_writing_so_the_watch_is_restarted(self):
        self.clock.step('wake')
        self.assertTrue(self.round())
        self.t = 900
        self.assertFalse(self.round())
        self.assertEqual(self.written(), 1)
        self.clock.end()
        self.assertTrue(self.round())  # 1 周が終われば、また書く
        self.assertEqual(self.written(), 3)

    def test_each_round_is_told_again(self):
        for _ in range(2):
            self.clock.step('wake')
            self.t += 400
            self.round()
            self.clock.end()
        self.assertEqual(len(self.sent), 2)

    def test_a_failed_reading_does_not_stop_the_loop(self):
        with mock.patch.object(sync_live, 'snapshot', side_effect=RuntimeError('cli broke')):
            self.assertFalse(self.round())
        self.assertFalse(os.path.exists(self.out))

    def test_end_names_the_long_steps(self):
        for name, at in (('a', 0), ('b', 5), ('c', 45), ('a', 50)):
            self.t = at
            self.clock.step(name)
        self.t = 70
        self.assertEqual(self.clock.end(), (70, [('b', 40), ('a', 25), ('c', 5)]))
        self.assertEqual(self.clock.running_s(), 0)

    def test_steps_of_the_round_are_marked(self):
        seen = []
        with mock.patch.object(sync_live, 'WATCH_CLOCK', self.clock):
            sync_live.run_watch_steps([('x', lambda: seen.append(self.clock.name)), ('y', lambda: seen.append(self.clock.name))], impls=[])
        self.assertEqual(seen, ['x', 'y'])


class LatestValue(unittest.TestCase):
    def test_next_waits_for_a_new_one_and_skips_the_missed(self):
        latest = sync_live.Latest()
        latest.put('old')
        self.assertIsNone(latest.next(0.01))

        def put_when_waited():
            while not latest.cond._waiters:  # 決まった秒数で渡すと、待ち始めるのが遅れた回に先に届く
                time.sleep(0.005)
            latest.put('new')
        t = threading.Thread(target=put_when_waited, daemon=True)
        t.start()
        self.addCleanup(t.join)
        self.assertEqual(latest.next(20), 'new')


if __name__ == '__main__':
    unittest.main()
