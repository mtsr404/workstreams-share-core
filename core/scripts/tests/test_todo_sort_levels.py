"""一覧の並び: 本人がダッシュボードで付けた高・中・低を先に見て、次に重要さ・期限で並べる。優先の種類 (priority_order) は分類で、並びには使わない"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402


class SortLevels(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.path = os.path.join(t.name, 'priority.json')
        p = mock.patch.object(coord_common, 'PRIORITY', self.path)
        p.start()
        self.addCleanup(p.stop)
        self.answers_path = os.path.join(t.name, 'answers.json')
        self.answered([])
        q = mock.patch.object(coord, 'ANSWERS', self.answers_path)
        q.start()
        self.addCleanup(q.stop)

    def answered(self, ids):
        with open(self.answers_path, 'w') as f:
            json.dump([{'question_id': i, 'at': '2015-03-01 10:00'} for i in ids], f)

    def levels(self, rows):
        with open(self.path, 'w') as f:
            json.dump({k: {'level': v} for k, v in rows.items()}, f)

    def ids(self, todo):
        return [t['id'] for t in coord.sort_todo(todo, order=('外の返事待ち', '表示の崩れ'))]

    def test_high_then_middle_then_low(self):
        self.levels({'c': 'high', 'a': 'low'})
        self.assertEqual(self.ids([{'id': 'a'}, {'id': 'b'}, {'id': 'c'}]), ['c', 'b', 'a'])

    def test_priority_kind_does_not_decide_the_order(self):
        self.levels({})
        todo = [{'id': 'a', 'priority': '表示の崩れ'}, {'id': 'b', 'priority': '外の返事待ち'}, {'id': 'c'}]
        self.assertEqual(self.ids(todo), ['a', 'b', 'c'])  # 今の並びのまま (種類では並べ替えない)

    def test_within_a_level_important_and_due_decide(self):
        self.levels({'x': 'high', 'y': 'high'})
        todo = [{'id': 'y', 'due': '2015-03-12'}, {'id': 'x', 'due': '2015-03-10'}, {'id': 'z', 'due': '2015-03-01'}]
        self.assertEqual(self.ids(todo), ['x', 'y', 'z'])  # 同じ高の中は期限順。中の z は高の後ろ



class SortLevelsFromClosedVersion(SortLevels):
    """高は前の版 (閉じた版) に付けてあっても、同じタスクの今の版に届き、先頭のまとまりに並ぶ"""
    def test_high_set_on_closed_earlier_version_reaches_the_new_one(self):
        self.levels({'old-1': 'high'})
        state = {'todo': [], 'questions': [{'id': 'old-1', 'status': 'closed', 'task': 'F-x'}]}
        state_path = self.path + '.state'
        with open(state_path, 'w') as f:
            json.dump(state, f)
        with mock.patch.object(coord, 'STATE', state_path):
            todo = [{'id': 'a'}, {'id': 'b'}, {'id': 'new-2', 'task': 'F-x'}]
            self.assertEqual(self.ids(todo), ['new-2', 'a', 'b'])


class Lanes(SortLevels):
    """同じ区分の中は、軽い 2 枚 → 出し直し 1 枚 → 重い 1 枚のくり返し。期限まで 30 分を切った物は先頭"""
    def test_two_light_then_reissue_then_heavy(self):
        self.levels({})
        self.answered(['r1', 'r2', 'old'])
        fig = [{'path': '/x.png'}]
        todo = [{'id': 'h1', 'images': fig}, {'id': 'r1'}, {'id': 'h2', 'approval': ['design', 'external_send']}, {'id': 'l1'},
                {'id': 'l2', 'approval': 'external_send'}, {'id': 'r2', 'images': fig}, {'id': 'l3'}, {'id': 'n', 'reissue_of': ['old']}, {'id': 'h3', 'approval': 'design'}]
        self.assertEqual(self.ids(todo), ['l1', 'l2', 'r1', 'h1', 'l3', 'r2', 'h2', 'n', 'h3'])

    def test_empty_lane_is_skipped(self):
        self.levels({})
        fig = [{'path': '/x.png'}]
        self.assertEqual(self.ids([{'id': 'h1', 'images': fig}, {'id': 'h2', 'images': fig}, {'id': 'l1'}]), ['l1', 'h1', 'h2'])

    def test_judge_round_image_alone_is_light(self):
        self.levels({})
        self.assertEqual(self.ids([{'id': 'h', 'images': [{'path': '/y.png'}]}, {'id': 'j', 'images': [{'path': '/z.png', 'judge_round': 1}]}]), ['j', 'h'])

    def test_due_soon_goes_first_and_owner_level_still_wins(self):
        import time
        soon = time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + 10 * 60))
        later = time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + 5 * 3600))
        self.levels({'top': 'high'})
        todo = [{'id': 'later-1', 'due': later}, {'id': 'later-2', 'due': later, 'images': [{'path': '/x.png'}]}, {'id': 'soon', 'due': soon, 'images': [{'path': '/x.png'}]}, {'id': 'top'}]
        self.assertEqual(self.ids(todo), ['top', 'soon', 'later-1', 'later-2'])


if __name__ == '__main__':
    unittest.main()
