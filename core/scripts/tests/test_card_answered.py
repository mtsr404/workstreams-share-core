"""見回りのテスト: 担当のカードが名前を挙げて待つチケットに、本人がもう答えてチケットが閉じていれば拾う (通知するだけ)。
待つ理由の無くなった担当が、カードの文のとおりに止まり続けないようにする"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


def state(card, status='closed'):
    return {'children': [dict(key='child-a', **card)],
            'questions': [{'id': 'item-a', 'status': status}]}


ANS = [{'question_id': 'item-a'}]


class CardAnswered(unittest.TestCase):
    def test_card_waiting_on_answered_item_is_found(self):
        st = state({'stage': '#233 の仕上げは item-a の返事待ち'})
        rows = cc.card_waits_on_answered_item(st, ANS)
        self.assertTrue(rows and 'item-a' in rows[0] and 'child-a' in rows[0])

    def test_open_item_passes(self):
        st = state({'next': 'item-a の答えを待ってから余白を詰める'}, status='open')
        self.assertEqual(cc.card_waits_on_answered_item(st, ANS), [])

    def test_unanswered_closed_item_passes(self):
        st = state({'now': 'item-a の返事待ち'})
        self.assertEqual(cc.card_waits_on_answered_item(st, []), [])

    def test_card_not_waiting_passes(self):
        st = state({'now': 'item-a で決まった幅で余白を詰めている'})
        self.assertEqual(cc.card_waits_on_answered_item(st, ANS), [])

    def test_longer_id_does_not_match_prefix(self):
        st = state({'now': 'item-a-wide の返事待ち'})
        self.assertEqual(cc.card_waits_on_answered_item(st, ANS), [])

    def test_in_patrol(self):
        st = state({'stage': '#233 の仕上げは item-a の答えを待つ'})
        rows = [r for _, rs in cc.patrol_findings(st, ANS, [], [], 0) for r in rs]
        self.assertTrue([r for r in rows if 'item-a' in r and 'child-a' in r])
        st = state({'stage': '#233 は item-a で決まった幅で詰めている'})
        self.assertFalse([r for _, rs in cc.patrol_findings(st, ANS, [], [], 0) for r in rs if 'item-a' in r])


if __name__ == '__main__':
    unittest.main()
