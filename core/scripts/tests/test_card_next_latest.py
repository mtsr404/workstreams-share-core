"""担当のカードの「次」の欄で、日付が過ぎたと通知するのは、まだ来ていない予定の日付が過ぎたときだけ。
「閉じた」「済み」のような済んだことの記録に付いた日付では通知しない"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


NOW = time.mktime(time.strptime('2015-03-24 10:00:01', '%Y-%m-%d %H:%M:%S'))


class CardNextLatest(unittest.TestCase):
    def card(self, nxt):
        return {'children': [{'key': 'a', 'next': nxt}]}

    def test_past_record_then_future_plan_passes(self):
        self.assertEqual(cc.past_card_next(self.card('凡例の案は 3/24 09:10 に閉じた。3/24 16:00 に色の数を数える'), NOW), [])

    def test_all_past_is_listed(self):
        self.assertEqual(len(cc.past_card_next(self.card('3/23 19:00 目盛りの描き直し → 3/24 07:00 色の見比べ'), NOW)), 1)

    def test_done_record_with_sumi_passes(self):
        self.assertEqual(cc.past_card_next(self.card('凡例の色を数える係。下ごしらえは 3/23 に数えまで済み'), NOW), [])

    def test_no_date_passes(self):
        self.assertEqual(cc.past_card_next(self.card('目盛りの本数を数える'), NOW), [])


if __name__ == '__main__':
    unittest.main()
