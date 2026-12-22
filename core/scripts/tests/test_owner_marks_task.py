"""本人の印 (下げた状態・高中低) はチケットでなくタスク (チケットの task) に付ける。同じタスクのチケットを作り直しても、高・下げが残る。
チケットの task に担当の名前しかなければ、その担当の開いたタスクに替えるか止める"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, HERE)
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_todo_cmd as tc  # noqa: E402

NAMES = {'kid'}
OLD = {'id': 'legend-a', 'task': 'T-legend', 'child': 'kid'}
NEW = {'id': 'legend-b', 'task': 'T-legend', 'child': 'kid'}
LONE = {'id': 'note-x', 'task': 'kid', 'child': 'kid'}


class Marks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'priority.json')

    def write(self, rows):
        with open(self.path, 'w') as f:
            json.dump(rows, f)

    def read(self):
        with open(self.path) as f:
            return json.load(f)

    def test_task_of_an_item(self):
        self.assertEqual(cc.item_task(OLD, NAMES), 'T-legend')
        self.assertIsNone(cc.item_task(LONE, NAMES))  # 担当の名前はタスクでない
        self.assertEqual((cc.mark_key(OLD, NAMES), cc.mark_key(LONE, NAMES)), ('task:T-legend', 'note-x'))

    def test_a_mark_set_on_one_item_reaches_the_remade_item_of_the_same_task(self):
        state = {'questions': [dict(OLD, status='closed')], 'todo': [NEW, LONE]}
        self.write({})
        self.assertEqual(cc.set_mark(self.path, {'todo': [OLD]}, 'legend-a', {'level': 'high', 'at': '2015-03-02 09:14:27'}, NAMES), 'task:T-legend')
        got = cc.marks_by_item(self.read(), state, NAMES)
        self.assertEqual(got['legend-b'], {'level': 'high', 'at': '2015-03-02 09:14:27'})  # 作り直した新しいチケットにも効く
        self.assertNotIn('note-x', got)

    def test_marks_written_on_item_ids_before_are_spread_to_the_task(self):
        # 前の版はチケットの id で書いた。同じタスクの新しいチケットにも、いちばん新しい印を広げる (移し替えなしで効く)
        self.write({'legend-a': {'level': 'low', 'at': '2015-03-01 08:41:09'}, 'note-x': {'level': 'high', 'at': '2015-03-01 08:42:51'}})
        got = cc.marks_by_item(self.read(), {'questions': [OLD], 'todo': [NEW, LONE]}, NAMES)
        self.assertEqual((got['legend-b']['level'], got['note-x']['level']), ('low', 'high'))

    def test_setting_mid_or_unfolding_clears_the_whole_task(self):
        state = {'todo': [OLD, NEW]}
        self.write({'legend-a': {'at': '2015-03-01 08:41:09'}, 'task:T-legend': {'at': '2015-03-02 09:14:27'}})
        cc.set_mark(self.path, state, 'legend-b', None, NAMES)
        self.assertEqual(self.read(), {})
        self.write({'task:T-legend': {'at': '2015-03-02 09:14:27'}})
        with mock.patch.object(cc, 'child_names', return_value=NAMES):
            row = cc.unfold_lowered('legend-b', '本人がコメントした', path=self.path, log_path=self.path + '.log', state=state)
        self.assertEqual(row, {'at': '2015-03-02 09:14:27'})
        self.assertEqual(self.read(), {})

    def test_sorting_puts_the_remade_high_item_first(self):
        self.write({'task:T-legend': {'level': 'high', 'at': '2015-03-02 09:14:27'}})
        with mock.patch.object(cc, 'PRIORITY', self.path), mock.patch.object(cc, 'child_names', return_value=NAMES):
            self.assertEqual([t['id'] for t in tc.sort_todo([dict(LONE), dict(NEW)])], ['legend-b', 'note-x'])


class TaskOfNewItems(unittest.TestCase):
    STATE = {'ledger': {'found': [{'id': 'T-one', 'mover': {'kind': 'child', 'name': 'kid'}},
                                  {'id': 'T-two', 'mover': {'kind': 'child', 'name': 'pair'}}, {'id': 'T-three', 'mover': {'kind': 'child', 'name': 'pair'}}]}}

    def test_child_name_becomes_its_only_open_task_or_stops(self):
        item = {'id': 'q', 'task': 'kid'}
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(tc.resolve_item_task(item, self.STATE, {'kid', 'pair', 'idle'}))
        self.assertEqual((item['task'], item['child']), ('T-one', 'kid'))
        err = tc.resolve_item_task({'id': 'q', 'task': 'pair'}, self.STATE, {'kid', 'pair', 'idle'})
        self.assertIn('T-two T-three', err)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertIsNone(tc.resolve_item_task({'id': 'q', 'task': 'idle'}, self.STATE, {'kid', 'pair', 'idle'}))  # 選ぶタスクが無ければ止めない
        self.assertIn('開いたタスクが無い', out.getvalue())
        self.assertIsNone(tc.resolve_item_task({'id': 'q', 'task': 'T-five'}, self.STATE, {'kid'}))  # タスクの id はそのまま

    def test_fill_tasks_counts_without_writing(self):
        with tempfile.TemporaryDirectory() as d:
            st = os.path.join(d, 'state.json')
            state = dict(self.STATE, todo=[{'id': 'a', 'task': 'kid'}, {'id': 'b', 'task': 'pair'}, {'id': 'c', 'task': 'T-nine'}, {'id': 'e'}])
            with open(st, 'w') as f:
                json.dump(state, f)
            out = io.StringIO()
            with mock.patch.object(coord, 'STATE', st), mock.patch.object(coord, 'load_config', return_value={'children': {'kid': 's1', 'pair': 's2'}}), \
                    contextlib.redirect_stdout(out):
                tc.todo_fill_tasks(argparse.Namespace(apply=False))
            self.assertIn('埋められる: 1 枚 / 担当の名前のままで埋まらない: 1 枚 / task が空: 1 枚', out.getvalue())
            with open(st) as f:
                self.assertEqual(json.load(f)['todo'][0]['task'], 'kid')  # 数えるだけでは書かない


if __name__ == '__main__':
    unittest.main()
