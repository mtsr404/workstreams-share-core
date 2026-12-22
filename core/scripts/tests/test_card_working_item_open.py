"""チケットを一覧に出したのにカードが作業中のままの担当を、見回りで拾う"""
import inspect
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


def st(stage, now='', nxt=''):
    return {'children': [{'key': 'child-a', 'stage': stage, 'now': now, 'next': nxt}],
            'todo': [{'id': 'child-a-merge', 'status': 'open', 'child': 'child-a'}]}


class CardWorking(unittest.TestCase):
    def test_working_card_with_open_item_is_found(self):
        rows = cc.card_working_while_item_open(st('着手', '甲の束を見ている'))
        self.assertTrue(rows and 'child-a-merge' in rows[0])

    def test_waiting_card_passes(self):
        self.assertEqual(cc.card_working_while_item_open(st('答え待ち', 'PR #123 の答え待ち')), [])

    def test_card_names_item_passes(self):
        self.assertEqual(cc.card_working_while_item_open(st('実装', 'child-a-merge を出した')), [])

    def test_card_names_item_in_next_passes(self):
        # チケットを出したまま別の直しを進める担当は、次の欄にチケットの答え待ちを書く
        self.assertEqual(cc.card_working_while_item_open(st('実装', '乙を直している', '乙 → 丙 → child-a-merge の答え待ち')), [])

    def test_next_without_item_id_is_found(self):
        rows = cc.card_working_while_item_open(st('実装', '乙を直している', '乙 → 丙'))
        self.assertTrue(rows and 'child-a-merge' in rows[0])

    def test_no_open_item_passes(self):
        s = st('着手')
        s['todo'] = []
        self.assertEqual(cc.card_working_while_item_open(s), [])

    def test_in_patrol(self):
        self.assertIn('card_working_while_item_open', inspect.getsource(cc.patrol_findings))


if __name__ == '__main__':
    unittest.main()
