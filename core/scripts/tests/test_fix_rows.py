"""答えで「全部直す」が選ばれたときに、直しの 1 件ごとにタスクができることを確認する。
1 つの答えにまとめたままだと、どの直しが済んだかを後から数えられないので、タスクに分けて持つ。
見るのは次の 3 つ: 答えを担当へ渡すとタスクが直しの数だけでき、タスクを外すには本人の答えが要る /
担当を閉じるときは残りのタスクを次の担当へ回す / 確認した結果が書かれるまでタスクは「確認待ち」のまま"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_movers import Base, coord, cm  # noqa: E402
import coord_common as cc  # noqa: E402

ITEM = {'id': 'item-k', 'child': 'child-a', 'title': '献立カードの印刷の直し',
        'why': '直すもの:\n1. 材料の欄を 2 段階に分ける\n2. 写真の枠を細くする\n3. 分量の単位をグラムにそろえる\n終わりの補足',
        'options': [{'label': '全部直す (推奨)', 'description': '- 余白に作る順の番号を振る\n- 裏面に保存の目安を刷る'}, {'label': '二つだけ', 'description': 'y'}]}


class Extract(unittest.TestCase):
    def test_numbered_and_bulleted_lines_of_the_chosen_option(self):
        rows = cc.fix_rows_for_answer(ITEM, {'choices': ['全部直す (推奨)']}, 3, '2015-04-25 13:40')
        self.assertEqual([r['what'] for r in rows], ['材料の欄を 2 段階に分ける', '写真の枠を細くする', '分量の単位をグラムにそろえる',
                                                     '余白に作る順の番号を振る', '裏面に保存の目安を刷る'])
        self.assertEqual([r['id'] for r in rows][:2], ['item-k-f01', 'item-k-f02'])
        self.assertTrue(all(r['kind'] == 'fix' and 'answers[3]' in r['from'] for r in rows))

    def test_not_all_or_no_list_gives_nothing(self):
        self.assertEqual(cc.fix_rows_for_answer(ITEM, {'choices': ['二つだけ']}, 3, 'y'), [])
        self.assertEqual(cc.fix_rows_for_answer({'id': 'item-m', 'why': '並びの無い文だけ'}, {'choices': ['全部やる']}, 3, 'y'), [])

    def test_fixes_field_wins(self):
        rows = cc.fix_rows_for_answer({**ITEM, 'fixes': ['表紙を差し替える', '索引を足す']}, {'choices': ['全部直す (推奨)']}, 2, 'y')
        self.assertEqual([r['what'] for r in rows], ['表紙を差し替える', '索引を足す'])


class Flow(Base):
    def setUp(self):
        super().setUp()
        s = self.read()
        s['questions'] = [ITEM]
        self.write(s)
        self.answers = os.path.join(self.dir, 'answers.json')
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-k', 'choices': ['全部直す (推奨)'], 'note': '', 'at': '2015-04-25 13:00:01'}], f)
        for name, value in (('ANSWERS', self.answers),):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord.coord_decisions, 'add_relayed', return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def relay(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            coord.mark_relayed([0], ['child-a'], {0: ITEM['title']})
        return out.getvalue()

    def test_relaying_all_makes_one_row_per_fix_for_the_child(self):
        out = self.relay()
        rows = self.rows()
        self.assertEqual(sorted(rows), ['item-k-f01', 'item-k-f02', 'item-k-f03', 'item-k-f04', 'item-k-f05'])
        self.assertTrue(all(r['mover']['name'] == 'child-a' for r in rows.values()))
        self.assertTrue(all(r['mover'].get('handed_at') for r in rows.values()))  # 担当へ送ったことがタスクに残る
        self.assertEqual([c for c, _ in self.sent], ['child-a'])
        self.assertIn('[タスク item-k-f01]', self.sent[0][1])
        self.assertIn(cc.fix_word('fix_check', '直ったかを確認'), self.sent[0][1])  # 確認の仕方はレイヤーの値 fix_check が言い換える (coord_common.fix_word)
        self.assertIn('5 件のタスク', out)
        self.relay()  # 2 回目に渡してもタスクの数は変わらない
        self.assertEqual(len(self.rows()), 5)

    def test_done_without_verification_stays_open_as_waiting_for_check(self):
        self.relay()
        out = self.run_cmd(coord.ledger_done, row_id='item-k-f01', note='PR #46 で直した', verified=None, owner_ok=False)
        self.assertIn('確認待ち', out)
        self.assertTrue(self.rows()['item-k-f01']['status'].startswith('確認待ち'))
        self.run_cmd(coord.ledger_done, row_id='item-k-f01', note='PR #46', verified='刷り直したカードで材料の欄が 2 段階になっていた', owner_ok=False)
        self.assertNotIn('item-k-f01', self.rows())
        self.assertEqual(self.read()['ledger_done'][-1]['verified'], '刷り直したカードで材料の欄が 2 段階になっていた')

    def test_dropping_a_fix_becomes_an_owner_item_not_a_close(self):
        self.relay()
        out = self.run_cmd(coord.ledger_done, row_id='item-k-f03', note='単位の揃えは見送る', verified=None, owner_ok=False)
        self.assertIn('drop-item-k-f03', out)
        row = self.rows()['item-k-f03']
        self.assertEqual(row['mover'], {'kind': 'owner', 'name': 'drop-item-k-f03', 'at': mock.ANY})
        draft = next(t for t in self.read()['todo_drafts'] if t['id'] == 'drop-item-k-f03')
        self.assertEqual([o['label'] for o in draft['options']], ['外してよい', '続ける'])
        self.run_cmd(coord.ledger_drop, row_id='item-k-f02', why='写真の枠は今の太さで足りると読んだ')
        self.assertEqual(self.rows()['item-k-f02']['mover']['name'], 'drop-item-k-f02')
        # 本人の答えが「外してよい」なら閉じられ、閉じた記録の根拠に答えの位置 (answers[n]) が残る
        with open(self.answers) as f:
            answers = json.load(f)
        with open(self.answers, 'w') as f:
            json.dump(answers + [{'question_id': 'drop-item-k-f03', 'choices': ['外してよい'], 'at': '2015-04-25 13:00:02'}], f)
        self.run_cmd(coord.ledger_done, row_id='item-k-f03', note='本人の答えで外す', verified=None, owner_ok=True)
        self.assertNotIn('item-k-f03', self.rows())
        self.assertEqual(self.read()['ledger_done'][-1]['evidence'], f'answers[{len(answers)}]')

    def test_archiving_the_child_hands_rows_to_the_next_child(self):
        self.relay()
        self.sent.clear()
        with mock.patch.object(coord, 'retro_done', return_value=True), mock.patch.object(coord.coord_decisions, 'read_rows', return_value=[]):
            out = self.run_cmd(coord.child_archive, keys=['child-a'], done=False, note='', decisions_checked=None, hand_rows_to='child-b')
        self.assertTrue(all(r['mover']['name'] == 'child-b' and r['mover']['handed_from'] == 'child-a' for r in self.rows().values()))
        self.assertIn('PR の番号が無い直し 5 件', out)
        self.assertEqual([c for c, _ in self.sent], ['child-b'])

    def test_archiving_without_a_next_child_lists_fixes_without_pr(self):
        self.relay()
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(coord.child_archive, keys=['child-a'], done=False, note='', decisions_checked=None)
        self.assertIn('PR の番号が無い直し 5 件', str(e.exception))
        self.assertIn('--hand-rows-to', str(e.exception))


if __name__ == '__main__':
    unittest.main()
