"""窓口が todo add で担当のチケットを取り込むとき、task が担当の名前でなくても child の欄を埋める。
埋めないと、担当の止まる前の検査がその担当のチケットと見ず「質問を出していない」と差し戻し続ける"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402,F401  coord_todo_cmd は coord から読まれる
import coord_todo_cmd  # noqa: E402

STATE = {'children': [{'key': 'child-a'}],
         'ledger': {'found': [{'id': 'F-kou-2031', 'mover': {'kind': 'child', 'name': 'child-b'}}, {'id': 'F-otsu-2031', 'mover': {'kind': 'coord'}}]}}
CONFIG = {'child-a': 'sess-a', 'child-b': 'sess-b'}


class ItemChildOf(unittest.TestCase):
    def of(self, **item):
        return coord_todo_cmd.item_child_of(item, STATE, CONFIG)

    def test_task_forms(self):
        self.assertEqual(self.of(task='child-a'), 'child-a')
        self.assertEqual(self.of(task='child:child-b'), 'child-b')
        self.assertEqual(self.of(task='F-kou-2031'), 'child-b')

    def test_the_draft_place_wins_over_a_moved_task(self):
        """タスクの進める人が後で別の担当へ移っていても、下書きを書いた担当を取る"""
        self.assertEqual(self.of(task='F-otsu-2031', from_child='/x/worktrees/child-a/.scratch/coord-points/kou.json'), 'child-a')
        self.assertEqual(self.of(task='F-kou-2031', from_child='/x/worktrees/child-a/.scratch/coord-points/kou.json'), 'child-a')

    def test_the_child_who_asked_comes_before_the_task(self):
        with mock.patch.object(coord_todo_cmd.coord_decisions, 'asker_of', lambda item, dash: {'m-1': 'child-a', 'm-2': 'child-z'}.get(item.get('reply_to'))):
            self.assertEqual(self.of(task='F-kou-2031', reply_to='m-1'), 'child-a')
            self.assertEqual(self.of(task='F-kou-2031', reply_to='m-2'), 'child-b')  # もういない担当
            self.assertEqual(self.of(task='F-kou-2031', reply_to='m-1', from_child='/x/worktrees/child-b/.scratch/q.json'), 'child-b')

    def test_closed_child_card_counts(self):
        state = dict(STATE, children_archived=[{'key': 'child-old'}])
        self.assertEqual(coord_todo_cmd.item_child_of({'task': 'child-old'}, state, CONFIG), 'child-old')

    def test_unknown_stays_empty(self):
        self.assertIsNone(self.of(task='F-otsu-2031', from_child='/x/worktrees/child-z/.scratch/coord-points/kou.json'))
        self.assertIsNone(self.of(task='今日の本番'))


if __name__ == '__main__':
    unittest.main()
