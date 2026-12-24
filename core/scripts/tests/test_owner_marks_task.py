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

    KIDS = {'kid', 'pair', 'idle'}

    def resolve(self, item, state=None, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return tc.resolve_item_task(item, self.STATE if state is None else state, self.KIDS, **kw)

    def test_child_name_becomes_its_only_open_task_or_stops(self):
        item = {'id': 'q', 'task': 'kid'}
        self.assertIsNone(self.resolve(item))
        self.assertEqual((item['task'], item['child']), ('T-one', 'kid'))
        self.assertIsNone(self.resolve({'id': 'q', 'task': 'T-two'}))
        for task, want in (('pair', 'T-two'), ('idle', 'new_task'), ('', 'new_task'), ('T-five', '作業の記録に無い'), ('T-old', '済んだタスク')):
            item = {'id': 'q', 'task': task}
            with mock.patch.dict(os.environ, {'COORD_ROUTE_SEND': '1'}):  # スクリプトが担当の下書きを取り込むときも止める
                err = self.resolve(item, {**self.STATE, 'ledger_done': [{'id': 'T-old'}]})
            self.assertIn(want, err or '', task)
            self.assertEqual(item['task'], task)
        self.assertIsNone(self.resolve({'id': 'q', 'task': 'idle'}, {}))  # 作業の記録を使わない窓口では止めない

    def test_a_task_that_only_puts_in_another_pr_is_not_picked(self):
        """担当の開いたタスクが 1 つでも、ほかの PR を入れるだけのタスクは別の話"""
        rows = [{'id': 'P-11', 'pr': '11', 'mover': {'kind': 'child', 'name': 'kid'}}, {'id': 'P-12', 'pr': '#12', 'mover': {'kind': 'coord'}}]
        state = {'ledger': {'found': rows}}
        self.assertIn('P-11', self.resolve({'id': 'q', 'task': 'kid'}, state))  # 候補には見せる
        for pr in ('12', '#12', 'https://h.example/o/r/pull/12'):
            item = {'id': 'q', 'task': 'kid', 'pr': pr}
            self.assertIsNone(self.resolve(item, state))
            self.assertEqual(item['task'], 'P-12')  # 同じ PR のタスクは、動かす人が違っても結ぶ

    def test_new_task_is_made_only_when_the_item_is_published(self):
        state = {'ledger': {'found': [{'id': 'F-q', 'mover': {'kind': 'coord'}}]}}
        item = {'id': 'q', 'task': 'idle', 'new_task': '凡例の色を決める'}
        self.assertIsNone(self.resolve(item, state))
        self.assertEqual((item['task'], len(state['ledger']['found'])), ('idle', 1))
        self.assertIsNone(self.resolve(item, state, create=True))
        made = state['ledger']['found'][-1]
        self.assertEqual((item['task'], item['child'], 'new_task' in item), ('F-q-2', 'idle', False))
        self.assertEqual((made['id'], made['what'], made['mover']['kind'], made['mover']['name']), ('F-q-2', '凡例の色を決める', 'owner', 'q'))

    def test_items_without_an_open_task_are_counted_and_told_once(self):
        import sync_live
        state = dict(self.STATE, ledger_done=[{'id': 'T-old'}], todo=[{'id': 'a', 'task': 'T-one'}, {'id': 'b', 'task': 'kid'}, {'id': 'c'}],
                     todo_waiting=[{'id': 'd', 'task': 'T-old'}, {'id': 'e', 'task': 'T-five'}])
        self.assertEqual([t['id'] for t, _ in cc.items_without_task(state, self.KIDS)], ['b', 'c', 'd', 'e'])
        self.assertEqual(cc.items_without_task({'todo': [{'id': 'c'}]}, self.KIDS), [])
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sync_live, 'DASH', d):
            told = []
            watch = lambda ok=True: sync_live.watch_item_tasks(state, lambda s, b: told.append((s, b)) or ok, self.KIDS)  # noqa: E731
            self.assertEqual(watch(False), [])  # 送れなければ、次の回にもう一度送る
            self.assertEqual((watch(), watch()), (['b', 'c', 'd', 'e'], []))
            self.assertEqual([t[0] for t in told], ['ITEM-NO-TASK 4 枚'] * 2)
            self.assertIn('T-old は済んだタスク', told[0][1])

    def test_marks_follow_the_item_to_its_new_task(self):
        """タスクを付け替えると、本人が下げたチケットが一覧に戻った"""
        with tempfile.TemporaryDirectory() as d:
            low, pri = os.path.join(d, 'low.json'), os.path.join(d, 'pri.json')
            with open(low, 'w') as f:
                json.dump({'task:T-typo': {'at': '1'}, 'x': {'at': '2'}}, f)
            state = {'todo': [{'id': 'a', 'task': 'T-one'}, {'id': 'x', 'task': 'T-two'}]}
            with mock.patch.object(cc, 'LOWERED', low), mock.patch.object(cc, 'PRIORITY', pri), mock.patch.object(cc, 'child_names', return_value=self.KIDS):
                self.assertEqual(cc.move_marks(state, state['todo'][0], 'T-typo'), ['low.json'])
                self.assertEqual(cc.move_marks(state, state['todo'][0], 'T-one'), [])
                cc.move_marks(state, state['todo'][1], 'pair')  # 担当の名前だったチケットのフラグは、チケットの id で付いている
            with open(low) as f:
                self.assertEqual(json.load(f), {'task:T-one': {'at': '1'}, 'task:T-two': {'at': '2'}})

    def test_fill_tasks_counts_without_writing(self):
        with tempfile.TemporaryDirectory() as d:
            st = os.path.join(d, 'state.json')
            state = dict(self.STATE, todo=[{'id': 'a', 'task': 'kid'}, {'id': 'b', 'task': 'pair'}, {'id': 'c', 'task': 'T-two'}, {'id': 'e'}])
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
