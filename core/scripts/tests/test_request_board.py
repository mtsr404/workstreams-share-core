"""要求の板の材料: 誰の番かと次の手は窓口が要求ごとに書き、板はそれで列に分ける (分け直さない)。
1 件の木は、要求のタスク → 作業の記録の子の行 → 担当が分けた作業 → その下の作業。お客さまの名前はレイヤーの値で伏せる"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_requests as cr  # noqa: E402

NOW = time.mktime((2015, 4, 7, 15, 0, 0, 0, 0, -1))


def blank():
    return {'since': '2015-04-01 10:00:01', 'rows': [], 'none': {}, 'no_request': {}}


def state():
    return {'ledger': {'unassigned': [{'id': 'A', 'what': '画面を直す', 'mover': {'kind': 'child', 'name': 'kid'}},
                                      {'id': 'A2', 'what': '子の行', 'parent': 'A', 'mover': {'kind': 'child', 'name': 'kid'}}]},
            'ledger_done': [{'id': 'A1', 'what': '閉じた子の行', 'parent': 'A', 'closed_how': 'verified', 'evidence': '画面で確認した'}],
            'children': [{'key': 'kid', 'stage': '実装'}], 'todo': []}


def step(i, parent, root, st='open'):
    return {'id': i, 'parent': parent, 'root': root, 'state': st, 'by': 'kid', 'what': f'作業 {i}', 'evidence': 'テストの出力' if st != 'open' else None}


class Turn(unittest.TestCase):
    def test_lane_comes_from_what_the_front_wrote(self):
        data = blank()
        a = cr.new(data, '甲', '頼み', ['w-a'], ['ledger:A'], NOW - 3600)
        b = cr.new(data, '乙', '頼み', ['w-b'], [], NOW - 3600)
        cr.set_turn(a, 'owner', '一覧のチケット x に答える', 'kid', NOW - 1800)
        board = cr.board(data, state(), {'kid'}, {})
        self.assertEqual([c['id'] for c in board['owner']], [a['id']])
        self.assertEqual(board['owner'][0]['next'], '一覧のチケット x に答える')
        self.assertEqual(board['owner'][0]['who'], 'kid')
        self.assertEqual(board['none'][0]['next'], cr.NO_TURN)  # 書いていなければ「誰も持っていない」に置き、書くよう出す
        self.assertTrue(board['none'][0]['stale'])
        self.assertEqual(b['id'], board['none'][0]['id'])

    def test_stale_after_new_words_or_tasks(self):
        data = blank()
        a = cr.new(data, '甲', '頼み', ['w-a'], [], NOW - 7200)
        cr.set_turn(a, 'worker', '今: 実装', '', NOW - 3600)
        self.assertFalse(cr.turn_stale(a))
        cr.link(data, a, ['w-b'], [], NOW - 60)
        self.assertTrue(cr.turn_stale(a))
        gap = cr.gaps(data, {}, [], {}, set(), lambda p: None, NOW)
        self.assertEqual([g['key'] for g in gap['turn']], [a['id']])

    def test_bad_turn_is_refused(self):
        row = {}
        with self.assertRaises(ValueError):
            cr.set_turn(row, 'someone', 'x')
        with self.assertRaises(ValueError):
            cr.set_turn(row, 'owner', '  ')

    def test_done_lane_puts_untold_first(self):
        data = blank()
        for i, told in ((1, '2015-04-07 10:00:01'), (2, '')):
            r = cr.new(data, f'件 {i}', '頼み', [f'w-{i}'], [], NOW - 9000)
            r['state'], r['closed'] = 'done', {'at': f'2015-04-07 1{i}:00:01'}
            r['result'] = {'kind': '出した', 'evidence': ['#1'], 'told_at': told}
        board = cr.board(data, {}, set(), {})
        self.assertEqual([c['what'] for c in board['done']], ['件 2', '件 1'])


class Tree(unittest.TestCase):
    def test_tree_goes_down_to_steps_and_counts(self):
        data = blank()
        a = cr.new(data, '甲', '頼み', ['w-a'], ['ledger:A', 'child:kid'], NOW - 3600)
        steps = [step('A2.1', 'A2', 'A2', 'done'), step('A2.2', 'A2', 'A2'), step('A2.2.1', 'A2.2', 'A2')]
        nodes = cr.tree(a, state(), {'kid'}, steps)
        top = nodes[0]
        self.assertEqual((top['kind'], top['id'], top['open']), ('タスク', 'A', True))
        self.assertEqual(sorted((c['id'], c['open']) for c in top['children']), [('A1', False), ('A2', True)])
        a2 = next(c for c in top['children'] if c['id'] == 'A2')
        self.assertEqual([c['id'] for c in a2['children']], ['A2.1', 'A2.2'])
        self.assertEqual(a2['children'][1]['children'][0]['id'], 'A2.2.1')
        self.assertEqual(nodes[1]['kind'], '担当')
        self.assertEqual(sorted(cr.ledger_subtree(a, state())), ['A', 'A1', 'A2'])
        c = cr.card(a, state(), {'kid'}, {'A2': {'open': 2, 'all': 3}})
        self.assertEqual((c['done'], c['all']), (1, 2 + 3))  # タスクと担当 (どちらも開いている) + 作業 3 件 (済み 1)


class Masks(unittest.TestCase):
    def test_masks_from_layer_value(self):
        with mock.patch.object(cr.layers, 'value', side_effect=lambda k: [['[^\\s\\u3040-\\u309f]+ ?(?<![仕同])様', 'お客さま']] if k == 'request_masks' else None):
            out = cr.masked({'a': ['テスト社様のデータを消す', 'API仕様', '同様']})
        self.assertEqual(out, {'a': ['お客さまのデータを消す', 'API仕様', '同様']})

    def test_no_masks_keeps_text(self):
        with mock.patch.object(cr.layers, 'value', return_value=None):
            self.assertEqual(cr.masked('テスト社様'), 'テスト社様')


if __name__ == '__main__':
    unittest.main()
