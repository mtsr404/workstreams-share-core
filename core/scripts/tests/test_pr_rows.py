"""add_pr_rows: チケットが PR の番号を持つのに作業の記録にタスクが無ければ、そのチケットの担当のタスクとして足す (止めずに足す)。
タスクの有る番号・担当の無いチケットは足さず、2 回目は何も足さない"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402


class PrRows(unittest.TestCase):
    def state(self):
        return {'ledger': {'unassigned': [{'id': 'P-pr101', 'pr': '#101'}]},
                'todo': [{'id': 'item-a', 'child': 'helper-b', 'pr': '104', 'title': '凡例の並びを入れ替える'}, {'id': 'item-b', 'child': 'helper-b', 'pr': '#101'}],
                'todo_waiting': [{'id': 'item-c', 'pr': '106'}]}

    def test_missing_row_is_added_to_the_child(self):
        s = self.state()
        self.assertEqual(len(cc.add_pr_rows(s, '2015-04-13 08:10', '2015-04-14 18:40')), 1)
        row = s['ledger']['unassigned'][-1]
        self.assertEqual((row['id'], row['pr'], row['mover']['name']), ('P-pr104', '#104', 'helper-b'))

    def test_existing_row_and_no_child_are_skipped(self):
        s = self.state()
        cc.add_pr_rows(s, 'n', 'r')
        self.assertEqual([r['id'] for r in s['ledger']['unassigned']], ['P-pr101', 'P-pr104'])

    def test_second_run_adds_nothing(self):
        s = self.state()
        cc.add_pr_rows(s, 'n', 'r')
        self.assertEqual(cc.add_pr_rows(s, 'n', 'r'), [])

    def test_number_in_title_is_picked(self):
        s = {'ledger': {}, 'todo': [{'id': 'item-d', 'child': 'helper-b', 'title': '#105 (目盛りの試し) を trunk に入れるか'}]}
        self.assertEqual(len(cc.add_pr_rows(s, 'n', 'r')), 1)
        self.assertEqual(s['ledger']['unassigned'][0]['pr'], '#105')


class ClosedRowIsNotReadded(unittest.TestCase):
    """入って閉じた PR のタスクは、チケットの側に番号が残っていても足し直さない。足し直しを繰り返しても、閉じた通知は 1 回だけ"""

    def test_row_in_ledger_done_is_not_added_again(self):
        s = {'ledger': {'unassigned': []}, 'ledger_done': [{'id': 'P-pr107', 'pr': '#107', 'closed_note': '#107 (release-a) が入った'}],
             'todo': [{'id': 'item-e', 'child': 'helper-c', 'pr': '107', 'title': '目盛りの単位を足す'}]}
        self.assertEqual(cc.add_pr_rows(s, 'n', 'r'), [])
        self.assertEqual(s['ledger']['unassigned'], [])

    def test_merged_close_and_readd_cycle_notifies_once(self):
        merged = {'state': 'merged', 'base': 'release-a', 'merged_at': '2015-04-13T10:00:01Z'}
        told = []
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.json')
            row = {'id': 'P-pr107', 'pr': '#107', 'status': '#107 のマージ待ち', 'mover': {'kind': 'child', 'name': 'helper-c'}}
            with open(path, 'w') as f:
                json.dump({'ledger': {'unassigned': [dict(row)]}, 'ledger_done': []}, f)
            with mock.patch.object(sync_live, 'STATE', path), mock.patch.object(sync_live, 'PR_ROWS_TOLD', os.path.join(d, 'told.json')):
                for k in range(3):
                    with mock.patch.dict(sync_live.PR_ROWS_SEEN, {'at': 0}):
                        sync_live.close_merged_pr_rows(time.time() + k, pr=lambda n: merged, notify=lambda s, b: told.append(b))
                    with open(path) as f:  # ほかの書き手が同じタスクを足し直す
                        st = json.load(f)
                    st['ledger']['unassigned'].append(dict(row))
                    with open(path, 'w') as f:
                        json.dump(st, f)
        self.assertEqual(len(told), 1)
        self.assertIn('P-pr107: #107 (release-a 2015-04-13) が入ったので閉じた', told[0])


if __name__ == '__main__':
    unittest.main()
