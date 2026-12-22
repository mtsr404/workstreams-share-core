"""見回りがカードの文を読み違えないテスト。担当と同じ名前の閉じたチケットを、担当の名前で拾わない。
「待たない」と書いた文を、名前の出た担当への待ちと読まない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class AnsweredItemNamedLikeChild(unittest.TestCase):
    def st(self, now):
        return {'children': [{'key': 'child-a', 'stage': '待ち', 'now': now}, {'key': 'child-fix', 'stage': '計画'}],
                'questions': [{'id': 'child-fix', 'status': 'closed'}]}

    def test_child_name_is_not_the_item(self):
        rows = cc.card_waits_on_answered_item(self.st('child-fix の直しの計画 (チケット plan-b の答え待ち) が入るのを待つ'), [{'question_id': 'child-fix'}])
        self.assertEqual(rows, [])

    def test_item_word_still_hits(self):
        rows = cc.card_waits_on_answered_item(self.st('チケット child-fix の答え待ち'), [{'question_id': 'child-fix'}])
        self.assertTrue(rows and 'child-fix' in rows[0])


class NoWaitSentence(unittest.TestCase):
    def st(self, a_next):
        return {'children': [{'key': 'child-a', 'stage': 'PR', 'next': a_next},
                             {'key': 'child-b', 'stage': '待ち', 'now': '見せ方の答え待ち'}]}

    def test_not_waiting_is_quiet(self):
        self.assertEqual(cc.card_waits_on_child_without_mention(self.st('child-b の PR は本人の答え待ちなので待たない')), [])

    def test_waiting_still_hits(self):
        self.assertTrue(cc.card_waits_on_child_without_mention(self.st('child-b の後に入れるので、child-b の作業を待つ')))


if __name__ == '__main__':
    unittest.main()
