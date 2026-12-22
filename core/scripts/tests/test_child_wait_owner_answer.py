"""担当 A のカードが担当 B を待っているのに、B は本人の答え待ち。B を再開させても進まないので、
見回りは互いの待ちでなく、A のカードの待ちが古い (本人の答え待ちに書き換える) と書く"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


def st(b_stage, b_now, open_item=True):
    return {'todo': [{'id': 'ask-m', 'child': 'child-m'}] if open_item else [], 'children': [
        {'key': 'child-k', 'stage': 'PR', 'now': '#123 に凡例の色を足した。child-m の数え直しが届いたら見る', 'next': ''},
        {'key': 'child-m', 'stage': b_stage, 'now': b_now, 'next': ''}]}


STALE = 'child-m は本人の答え待ちなので、child-k のカードの待ちが古い (本人の答え待ちに書き換える)'


class ChildWaitOwnerAnswer(unittest.TestCase):
    def test_stage_owner_answer_wait_says_card_is_stale(self):
        rows = cc.card_waits_on_child_without_mention(st('答え待ち', '棚の数の表を構築し直した'))
        self.assertEqual(len(rows), 1)
        self.assertIn(STALE, rows[0])

    def test_owner_wait_phrase_in_now(self):
        for now in ('表を並べ終えて本人の答えを待つ', '本人の印とコメントを待つところ', '本人の答え待ちで手を止めた'):
            rows = cc.card_waits_on_child_without_mention(st('調査', now))
            self.assertIn(STALE, rows[0], now)

    def test_no_open_item_means_the_waited_card_is_stale(self):
        rows = cc.card_waits_on_child_without_mention(st('答え待ち', '棚の数の表を構築し直した', open_item=False))
        self.assertIn('child-m のカードの方が古い', rows[0])

    def test_working_child_keeps_plain_message(self):
        rows = cc.card_waits_on_child_without_mention(st('実装', '棚の番号の並びを詰めている'))
        self.assertEqual(len(rows), 1)
        self.assertNotIn('古い', rows[0])

    def test_mentioned_passes(self):
        self.assertEqual(cc.card_waits_on_child_without_mention(st('答え待ち', 'child-k に数え直しを渡す')), [])


if __name__ == '__main__':
    unittest.main()
