"""マージ済みのブランチのままの worktree は、監視が担当へ直接送る。窓口へ上げるのは、2 時間たっても直らないときだけ"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_events  # noqa: E402
import coord_wake  # noqa: E402
import sync_live  # noqa: E402

T0 = 1_428_480_000
KID = 'kid-a'
ONE = [{'sid': 's-1', 'state': 'done', 'since_s': T0, 'title': ''}]


class ShapeDirect(unittest.TestCase):
    def setUp(self):
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash, ignore_errors=True)
        self.row = {'name': KID, 'path': '/w/' + KID, 'repo': 'app', 'branch': 'work/done', 'id': 'i-a', 'agents': ONE}
        self.config = {'children': {KID: 'sess-a'}}
        self.state = {'ledger': {'work': [{'id': 'F-1', 'mover': {'kind': 'child', 'name': KID}}]}}
        self.working = False
        self.send_ok = True
        self.sent, self.told = [], []
        self.prs = {'work/done': 'merged', 'work/next': 'open', 'work/done-2': 'merged'}
        for p in (mock.patch.object(sync_live, 'DASH', self.dash), mock.patch.object(sync_live, 'ANSWERS', os.path.join(self.dash, 'answers.json')),
                  mock.patch.object(coord_events, 'EVENTS', os.path.join(self.dash, 'events.jsonl')),
                  mock.patch.object(coord_wake, 'workspace_rows', lambda ps: ps),
                  mock.patch.object(coord_wake, 'wake_due', return_value=([], [], [])), mock.patch.object(coord_wake, 'parallel_due', return_value=[]),
                  mock.patch.object(coord_wake, 'branch_prs', lambda path, branch, run: [{'number': 309, 'state': self.prs[branch], 'base': 'develop'}]),
                  mock.patch.object(coord_wake, 'default_branch', lambda path, run: 'develop')):
            p.start()
            self.addCleanup(p.stop)

    def tick(self, minute):
        """監視の 1 周。返す: この周に (担当へ送った数, 窓口へ上げた数)"""
        before = len(self.sent), len(self.told)
        sync_live.wake_children(self.config, self.state, {KID: {'working': self.working}}, [], T0 + minute * 60, processes=[], agents={}, ps=[self.row],
                                send=lambda *a: self.sent.append(a) or self.send_ok, notify=lambda *a: self.told.append(a))
        return len(self.sent) - before[0], len(self.told) - before[1]

    def test_goes_to_the_child_not_the_coordinator(self):
        self.assertEqual(self.tick(0), (1, 0))
        child, subject, body = self.sent[0]
        self.assertEqual((child, subject), (KID, 'WORKSPACE-SHAPE'))
        self.assertIn('work/done', body)
        self.assertIn('origin/develop', body)
        with open(os.path.join(self.dash, 'events.jsonl'), encoding='utf-8') as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([(r['child'], r['verdict'], r['sent']) for r in rows if r['kind'] == 'child_wake'], [(KID, 'shape_direct', True)])

    def test_sent_once_even_if_the_child_works_and_stops_again(self):
        """届いた担当は動き出し、また手が空く。そのたびに送り直さない"""
        self.tick(0)
        for minute in range(1, 119):
            self.working = minute % 10 < 5
            self.assertEqual(self.tick(minute), (0, 0), minute)

    def test_escalates_once_after_two_hours(self):
        got = [(m, self.tick(m)) for m in range(0, 400, 5)]
        self.assertEqual([(m, n) for m, n in got if n != (0, 0)], [(0, (1, 0)), (120, (0, 1))])
        self.assertIn('2 時間たっても', self.told[0][1])

    def test_working_child_is_not_escalated_until_idle(self):
        self.tick(0)
        self.working = True
        self.assertEqual(self.tick(180), (0, 0))
        self.working = False
        self.assertEqual(self.tick(181), (0, 1))

    def test_fixed_branch_is_silent_and_next_merge_is_new(self):
        self.tick(0)
        self.row['branch'] = 'work/next'
        self.assertEqual(self.tick(150), (0, 0))
        self.row['branch'] = 'work/done-2'
        self.assertEqual(self.tick(160), (1, 0))

    def test_child_without_work_is_left_to_close_candidates(self):
        """残りの仕事の無い担当には送らない。仕事が付いたら送る"""
        state, self.state = self.state, {'ledger': {}}
        self.assertEqual((self.tick(0), self.tick(200)), ((0, 0), (0, 0)))
        self.assertEqual(cc.close_candidates({}, {KID: {'last_at_ms': 1}}, T0), [KID])
        self.state = state
        self.assertEqual(self.tick(201), (1, 0))

    def test_other_problems_still_go_to_the_coordinator(self):
        self.row['agents'] = ONE * 2
        self.assertEqual(self.tick(0), (1, 1))
        self.assertIn('セッションが 2 つ', self.told[0][1])
        self.assertNotIn('マージ済み', self.told[0][1].split('。')[0])
        self.assertEqual(self.tick(1), (0, 0))

    def test_already_passed_on_by_the_coordinator_is_not_resent(self):
        """前のコードが窓口へ出した崩れは、窓口が担当へ渡している。入れ替えた直後にまとめて送り直さない"""
        old = coord_wake.shape_problems(KID, [self.row], True, lambda p, b: [{'number': 309, 'state': 'merged'}])
        with open(os.path.join(self.dash, coord_wake.WAKE_STATE), 'w', encoding='utf-8') as f:
            json.dump({'shape': {KID: ' / '.join(old)}}, f, ensure_ascii=False)
        self.assertEqual((self.tick(0), self.tick(10), self.tick(200)), ((0, 0), (0, 0), (0, 0)))

    def test_failed_send_reaches_the_coordinator_later(self):
        self.send_ok = False
        self.assertEqual((self.tick(0), self.tick(1), self.tick(120)), ((1, 0), (0, 0), (0, 1)))


if __name__ == '__main__':
    unittest.main()
