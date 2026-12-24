"""数えるだけの重い手順 (sync_counts) は別のプロセスで流れ、監視の 1 周と本人のコメントの渡しを待たせない"""
import contextlib
import fcntl
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_counts  # noqa: E402
import sync_live  # noqa: E402
import sync_notices  # noqa: E402

NOW_S = 1426000000


class Proc:
    def __init__(self):
        self.done, self.killed = None, False

    def poll(self):
        return self.done

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.done = -9


class Tick(unittest.TestCase):
    def setUp(self):
        self.made, self.told = [], []
        self.counter = sync_counts.Counter(popen=lambda *a, **k: self.made.append(Proc()) or self.made[-1])

    def tick(self, s):
        return self.counter.tick(NOW_S + s, lambda subject, body: self.told.append(subject))

    def test_one_at_a_time_and_not_more_often_than_the_interval(self):
        self.assertTrue(self.tick(0))
        self.assertFalse(self.tick(sync_counts.COUNTS_EVERY_S + 1))  # 前の 1 回がまだ動いている
        self.made[0].done = 0
        self.assertTrue(self.tick(sync_counts.COUNTS_EVERY_S + 2))
        self.made[1].done = 0
        self.assertFalse(self.tick(sync_counts.COUNTS_EVERY_S + 3))
        self.assertEqual((len(self.made), self.told), (2, []))

    def test_a_run_that_never_ends_is_stopped_told_once_and_started_again(self):
        self.tick(0)
        self.assertFalse(self.tick(sync_counts.COUNTS_STUCK_S))
        self.assertEqual((self.made[0].killed, self.told), (True, ['COUNTS-STUCK']))
        self.assertTrue(self.tick(sync_counts.COUNTS_STUCK_S + 60))


class RunOnce(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def read(self, name):
        with open(os.path.join(self.dir, name), encoding='utf-8') as f:
            return json.load(f)

    def run_once(self, make):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return sync_counts.run_once(self.dir, NOW_S, make), out.getvalue()

    def test_notices_reach_the_watcher_once_and_a_failed_step_does_not_stop_the_rest(self):
        def boom():
            raise RuntimeError('棚が無い')
        took, out = self.run_once(lambda notified, now_s, put: [('a', boom), ('b', lambda: put('REQUEST-GAPS 1 件', '棚')), ('c', lambda: notified.update(words_s=now_s))])
        self.assertEqual(list(took), ['a', 'b', 'c'])
        self.assertIn('counts step error a', out)
        self.assertEqual(self.read(sync_counts.NOTIFIED), {'words_s': NOW_S})
        self.assertIsNone(self.read(sync_counts.RUN)['now'])
        self.assertEqual(sync_counts.take(self.dir), [('REQUEST-GAPS 1 件', '棚')])
        self.assertEqual(sync_counts.take(self.dir), [])

    def test_first_run_carries_what_was_already_told(self):
        with open(os.path.join(self.dir, 'due-notified.json'), 'w') as f:
            json.dump({'request_gaps': ['done|r-1'], 'request_s': 5, 'mover_s': 9}, f)
        seen = []
        self.run_once(lambda notified, now_s, put: seen.append(dict(notified)) or [('a', lambda: notified.update(request_s=6))])
        self.run_once(lambda notified, now_s, put: seen.append(dict(notified)) or [])
        self.assertEqual(seen, [{'request_gaps': ['done|r-1'], 'request_s': 5}, {'request_gaps': ['done|r-1'], 'request_s': 6}])

    def test_a_second_process_leaves_while_the_first_is_counting(self):
        with open(os.path.join(self.dir, 'counts.lock'), 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIsNone(self.run_once(lambda *a: self.fail('2 つ目が数えた'))[0])

    def test_steps_keep_their_own_interval_across_processes(self):
        notified, sent = {'pr_rows_s': NOW_S - 60, 'words_s': NOW_S, 'request_s': NOW_S}, []
        with mock.patch.object(sync_live, 'layer_steps', return_value=[]), mock.patch.dict(sync_live.PR_ROWS_SEEN, {'at': 0}), \
                mock.patch.object(sync_live, 'STATE', os.path.join(self.dir, 'none.json')):
            for name, fn in sync_counts.steps(notified, NOW_S, lambda s, b: sent.append(s)):
                fn()
            self.assertEqual((notified['pr_rows_s'], sent), (NOW_S - 60, []))
            dict(sync_counts.steps(notified, NOW_S + 3600, lambda s, b: None))['close_merged_pr_rows']()
        self.assertEqual(notified['pr_rows_s'], NOW_S + 3600)


class WatcherDoesNotCount(unittest.TestCase):
    def test_the_round_has_no_counting_step(self):
        import inspect
        round_code = inspect.getsource(sync_notices.notify_due)
        for name in ('request_notifications(', 'collect_owner_words(', 'close_merged_pr_rows('):
            self.assertNotIn(name, round_code)
        self.assertNotIn('close_merged_pr_rows', [n for n, _ in sync_live.watch_steps({})])


if __name__ == '__main__':
    unittest.main()
