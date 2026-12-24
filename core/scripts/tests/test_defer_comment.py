"""本人の選択の無いコメントが「今週はやらない」のような見送りなら、AI の作業待ちへ移さず、保留として閉じ、言った時期に窓口が見直す点検を足す。
前は見送りも「AI の側の作業に戻った」として待ちへ移し、本人が言った時期に誰も見直さなかった"""
import os
import sys
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_common as cc  # noqa: E402
import coord_hold  # noqa: E402

AT = '2015-03-11 10:00:01'  # 水曜


def state():
    return {'todo': [{'id': 'item-a', 'title': '棚の配置'}, {'id': 'item-b', 'title': '値ラベルの色'}], cc.TODO_WAITING: [], 'questions': [], 'scheduled_checks': []}


def entry(note, choices=(), qid='item-a'):
    return {'question_id': qid, 'choices': list(choices), 'note': note, 'at': AT}


class Deferred(unittest.TestCase):
    def test_defer_words(self):
        for note in ('今週はやらない', '今はやらない。来週また見る', 'これは見送り', '後回しで', '来週に回す'):
            self.assertTrue(coord_hold.deferred(entry(note)), note)
        for note in ('棚の高さを三通り並べてほしい。', '一段減らして', '夏までに', 'なぜ今週はやらないの?', '今週はやらない? 進めて',
                     '「今週はやらない」と言われた件を調査して'):
            self.assertFalse(coord_hold.deferred(entry(note)), note)
        self.assertFalse(coord_hold.deferred(entry('今週はやらない', ['作る'])))  # 選択があれば選択で決まる

    def test_due_from_the_words(self):
        self.assertEqual(coord_hold.defer_due('今週はやらない', AT), '2015-03-16 10:00')  # 来週の月曜
        self.assertEqual(coord_hold.defer_due('来週に回す', AT), '2015-03-23 10:00')
        self.assertEqual(coord_hold.defer_due('今月は見送り', AT), '2015-04-01 10:00')
        self.assertEqual(coord_hold.defer_due('来月に回す', AT), '2015-05-01 10:00')
        self.assertEqual(coord_hold.defer_due('4/2 まで見送り', AT), '2015-04-02 10:00')
        self.assertEqual(coord_hold.defer_due('1/27 まで見送り', AT), '2016-01-27 10:00')  # 過ぎた日は来年
        self.assertEqual(coord_hold.defer_due('見送り', AT), '2015-03-18 10:00')  # 時期が無ければ 7 日後

    def test_deferred_item_is_closed_held_and_checked_later(self):
        s = state()
        self.assertEqual(coord_hold.take_answer(s, entry('今週はやらない')), 'deferred')
        self.assertEqual([t['id'] for t in s['todo']], ['item-b'])
        self.assertEqual(s[cc.TODO_WAITING], [])  # AI の作業待ちにしない
        held = s['questions'][0]
        self.assertEqual((held['id'], held['status'], held['held']['revisit']), ('item-a', 'closed', '2015-03-16 10:00'))
        check = s['scheduled_checks'][0]
        self.assertEqual((check['id'], check['due'], check['done']), ('defer-item-a', '2015-03-16 10:00', False))
        self.assertIn('今週はやらない', check['what'])
        self.assertFalse(cc.hide_while_ai_works(s, entry('今週はやらない'), AT))  # 一覧に無いので待ちへも移らない

    def test_other_comments_still_go_to_ai_work(self):
        s = state()
        self.assertIsNone(coord_hold.take_answer(s, entry('一段減らして')))
        self.assertTrue(cc.hide_while_ai_works(s, entry('一段減らして'), AT))
        self.assertEqual(s['scheduled_checks'], [])


if __name__ == '__main__':
    unittest.main()
