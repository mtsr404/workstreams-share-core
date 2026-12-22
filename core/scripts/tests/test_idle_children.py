"""仕事の無い担当の数え (coord_idle_children): 控えの書き直し・窓口に出す文・出した回の記録・出てから消えるまでの時間"""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_idle_children as ic  # noqa: E402

NOW = 1_000_000.0
OLD_MS = (NOW - 3600) * 1000


def live(*names):
    return {n: {'working': False, 'last_at_ms': OLD_MS} for n in names}


class Refresh(unittest.TestCase):
    def setUp(self):
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash)
        self.asked = 0

    def heads(self):
        self.asked += 1
        return {'u/kid-b', 'u/someone-else'}

    def run_refresh(self, now_s, state=None, names=('kid-a', 'kid-b', 'kid-c')):
        facts = lambda cfg: ({'kid-a': 'u/kid-a', 'kid-b': 'refs/heads/u/kid-b', 'kid-c': 'u/kid-c'}, 5)  # noqa: E731
        state = state if state is not None else {'ledger': {'found': [{'id': 'F-1', 'mover': {'kind': 'child', 'name': 'kid-c'}}]}}
        return ic.refresh(live(*names), now_s=now_s, dash=self.dash, state=state, cfg={}, heads_fn=self.heads, facts_fn=facts)

    def test_counts_children_without_task_item_or_pr(self):
        snap = self.run_refresh(NOW)
        self.assertEqual(snap['idle'], ['kid-a'])  # kid-b は開いた PR、kid-c は開いたタスク
        self.assertEqual((snap['children'], snap['agents']), (3, 5))
        self.assertEqual(snap['open_heads'], ['u/kid-b'])  # ほかの人の PR は控えに持たない
        with open(os.path.join(self.dash, ic.SNAPSHOT), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['idle'], ['kid-a'])

    def test_asks_the_code_host_once_in_five_minutes(self):
        self.run_refresh(NOW)
        snap = self.run_refresh(NOW + 60, state={})  # タスクが閉じた分はすぐ数えに入る
        self.assertEqual(self.asked, 1)
        self.assertEqual(snap['idle'], ['kid-a', 'kid-c'])
        self.run_refresh(NOW + ic.FACTS_EVERY_S)
        self.assertEqual(self.asked, 2)

    def test_unreadable_prs_are_left_out_of_the_judgement(self):
        self.heads = lambda: None
        snap = self.run_refresh(NOW)
        self.assertIsNone(snap['open_heads'])
        self.assertEqual(snap['idle'], ['kid-a', 'kid-b'])
        self.assertIn('開いた PR は読めなかった', ic.notice(snap, NOW))


class Notice(unittest.TestCase):
    def test_text_has_counts_and_names(self):
        text = ic.notice({'at': NOW, 'children': 43, 'agents': 47, 'idle': ['kid-a', 'kid-b'], 'open_heads': []}, NOW)
        self.assertIn('担当が 43 人', text)
        self.assertIn('セッション 47', text)
        self.assertIn('仕事の無い担当 2 人', text)
        self.assertIn('kid-a, kid-b', text)
        self.assertIn('閉じる', text)
        self.assertNotIn('数えたのは', text)

    def test_quiet_without_idle_and_notes_old_count(self):
        self.assertIsNone(ic.notice({'at': NOW, 'children': 3, 'idle': []}, NOW))
        self.assertIsNone(ic.notice({}, NOW))
        self.assertIn('数えたのは', ic.notice({'at': NOW - ic.STALE_S - 60, 'children': 3, 'idle': ['kid-a'], 'open_heads': []}, NOW))


class CloseTimes(unittest.TestCase):
    def setUp(self):
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash)

    def test_record_keeps_shown_rows_and_one_row_when_gone(self):
        base = 1_765_000_000.0
        self.assertFalse(ic.record({'idle': []}, False, base, self.dash))  # 出ていない間は書かない
        ic.record({'children': 3, 'idle': ['kid-a', 'kid-b']}, True, base, self.dash)
        ic.record({'children': 3, 'idle': ['kid-a', 'kid-b']}, True, base + 600, self.dash)
        ic.record({'children': 2, 'idle': ['kid-b']}, True, base + 1200, self.dash)
        ic.record({'children': 1, 'idle': []}, False, base + 1800, self.dash)
        ic.record({'children': 1, 'idle': []}, False, base + 2400, self.dash)
        rows = ic.read_rows(self.dash)
        self.assertEqual(len(rows), 4)
        times = {c['child']: c for c in ic.close_times(rows)}
        self.assertEqual((times['kid-a']['minutes'], times['kid-a']['shown']), (20, 2))
        self.assertEqual((times['kid-b']['minutes'], times['kid-b']['shown']), (30, 3))
        self.assertIn('出した回 3', ic.summary(rows))
        self.assertIn('中央値 30 分', ic.summary(rows))

    def test_still_shown_child_has_no_time(self):
        rows = [{'at': '2015-03-14 09:26:53', 'idle': ['kid-a']}, {'at': '2015-03-14 09:58:07', 'idle': ['kid-a']}]
        self.assertEqual(ic.close_times(rows)[0]['gone'], None)
        self.assertIn('出たまま 1 人 (kid-a)', ic.summary(rows))
        self.assertIsNone(ic.summary([]))


if __name__ == '__main__':
    unittest.main()
