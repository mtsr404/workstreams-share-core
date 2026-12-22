"""本人の答えが選択の無いコメントだけなら、次に動くのは AI の側なので、そのチケットを一覧 (todo) から待ちの欄へ移すことを確認する。
一覧には本人が動くチケットだけを残す。窓口が返事を書けば一覧へ戻る"""
import json
import os
import sys
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_common as cc  # noqa: E402


def state():
    return {'todo': [{'id': 'item-a', 'title': '棚の配置'}, {'id': 'item-b', 'title': '値ラベルの色'}], cc.TODO_WAITING: []}


def entry(note, choices=(), qid='item-a'):
    return {'question_id': qid, 'choices': list(choices), 'note': note, 'at': '2015-03-08 10:00:01'}


class HideWhileAiWorks(unittest.TestCase):
    def test_comments_that_send_work_back_hide_the_item(self):
        for note in ('棚の高さを三通り並べてほしい。', '仕入れ先の納期を聞いて、選ぶ段階になったら通知して',
                     '通路側から見た図も欲しい', '一段減らして', '奥の棚は何段階?', 'ラベルの文字を太く', '夏までに', 'これで決まり'):
            s = state()
            self.assertTrue(cc.hide_while_ai_works(s, entry(note), '2015-03-08 10:00:01'), note)
            self.assertEqual([t['id'] for t in s['todo']], ['item-b'])
            moved = s[cc.TODO_WAITING][0]
            self.assertEqual(moved['id'], 'item-a')
            self.assertEqual(moved['waiting_since'], '2015-03-08 10:00:01')
            self.assertIn('AI の側の作業に戻った', moved['waiting_reason'])

    def test_comment_on_an_action_item_counts_as_no_choice(self):
        s = state()
        self.assertTrue(cc.hide_while_ai_works(s, entry('仕入れ先の納期を聞いて、選ぶ段階になったら通知して', ['コメント']), 'now'))
        s = state()
        self.assertFalse(cc.hide_while_ai_works(s, entry('棚は構築終えた', ['構築した']), 'now'))

    def test_choices_and_plain_decisions_stay_listed(self):
        for e in (entry('', ['低い棚にする']), entry('寸法も見て', ['低い棚にする']), entry('  '), entry('', ['コメント'])):
            s = state()
            self.assertFalse(cc.hide_while_ai_works(s, e, 'now'), e)
            self.assertEqual(len(s['todo']), 2)
            self.assertEqual(s[cc.TODO_WAITING], [])

    def test_items_not_in_the_list_are_left_alone(self):
        s = state()
        s[cc.TODO_WAITING].append({'id': 'item-w', 'waiting_since': 'x'})
        self.assertFalse(cc.hide_while_ai_works(s, entry('寸法を測って', qid='item-w'), 'now'))
        self.assertFalse(cc.hide_while_ai_works(s, entry('寸法を測って', qid='dep:card-x'), 'now'))
        self.assertEqual(len(s['todo']), 2)
        self.assertEqual(len(s[cc.TODO_WAITING]), 1)


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server_harness  # noqa: E402  ローカルの server と試しの実行環境の土台


class AnswerEndpointHidesItem(server_harness.LocalServer):
    """server の /api/answer を通る道でも、選択の無いコメントでチケットが一覧から外れることを見る"""

    def write_state(self):
        with open(os.path.join(self.dash, 'state.json'), 'w') as f:
            json.dump({'todo': [{'id': 'item-p', 'kind': 'question', 'title': '看板の書体'}, {'id': 'item-q', 'kind': 'question', 'title': '看板の大きさ'}],
                       'children': [{'key': 'child-a'}]}, f)

    def read_state(self):
        with open(os.path.join(self.dash, 'state.json')) as f:
            return json.load(f)

    def test_comment_only_answer_moves_the_item_out_of_the_list(self):
        self.write_state()
        self.post({'question_id': 'item-p', 'choices': [], 'note': '手書き風の書体も見本を作って'})
        s = self.read_state()
        self.assertEqual([t['id'] for t in s['todo']], ['item-q'])
        self.assertEqual([t['id'] for t in s['todo_waiting']], ['item-p'])

    def test_answer_with_a_choice_keeps_the_item(self):
        self.write_state()
        self.post({'question_id': 'item-q', 'choices': ['横長'], 'note': '入口の幅に合わせて'})
        s = self.read_state()
        self.assertEqual([t['id'] for t in s['todo']], ['item-p', 'item-q'])
        self.assertFalse(s.get('todo_waiting'))


if __name__ == '__main__':
    unittest.main()
