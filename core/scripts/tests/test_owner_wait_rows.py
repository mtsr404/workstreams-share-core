"""タスクの状態に本人の答え待ちと書いてあるのに、開いたチケットと結び付いていないタスクを、見回りで並べる。
チャットで聞いたまま止まるタスクや、閉じたチケットを待ち続けるタスクを残さないため"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class OwnerWaitRows(unittest.TestCase):
    def state(self, status, todo):
        return {'ledger': {'unassigned': [{'id': 'row-k', 'status': status}]}, 'todo': todo}

    def test_wait_without_item_is_listed(self):
        s = self.state('本人の答え待ち', [{'id': 'item-q', 'status': 'open'}])
        self.assertEqual([r[1] for r in cc.owner_wait_rows_without_item(s)], ['row-k'])

    def test_wait_naming_open_item_passes(self):
        s = self.state('本人の答え待ち (凡例の案は item-b で聞いている)', [{'id': 'item-b', 'status': 'open'}])
        self.assertEqual(cc.owner_wait_rows_without_item(s), [])

    def test_wait_naming_closed_item_is_listed(self):
        s = self.state('本人の答え待ち (前に item-c で聞いた)', [{'id': 'item-c', 'status': 'closed'}])
        self.assertEqual(len(cc.owner_wait_rows_without_item(s)), 1)

    def test_item_linked_by_ledger_row_passes(self):
        s = self.state('本人待ち', [{'id': 'item-d', 'status': 'open', 'ledger_row': 'row-k'}])
        self.assertEqual(cc.owner_wait_rows_without_item(s), [])

    def test_negated_wait_passes(self):
        self.assertEqual(cc.owner_wait_rows_without_item(self.state('本人の答え待ちではない。印刷所の見積もりを待つ', [])), [])

    def test_negation_with_later_mention_passes(self):
        st = '本人の答え待ちではない。凡例の版は先に別の行で出す (本人の答え待ちのチケットは 2 件まで)'
        self.assertEqual(cc.owner_wait_rows_without_item(self.state(st, [])), [])

    def test_other_status_passes(self):
        self.assertEqual(cc.owner_wait_rows_without_item(self.state('凡例を描いている', [])), [])


if __name__ == '__main__':
    unittest.main()
