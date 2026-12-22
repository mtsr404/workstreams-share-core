"""止まった件 (id が stalled- か、止まった件を掘り起こす担当の質問) を本人へ出す前の注意 (coord_common.stalled_decider_errors)。
本人がその後に出した結論を探した範囲 (searched) が無ければ 1 件の注意を返し、あれば何も返さない。
選択肢に会議や人へ回す道は求めない (回す道を求めると、判断を先へ送るだけの選択肢が増える)。誰が決める話かも判定しない"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import layers  # noqa: E402

PARKED = {'id': 'stalled-ex-1', 'kind': 'question', 'title': '凡例を地図の右に寄せるか',
          'options': [{'label': '寄せる'}, {'label': '下に置いたままにする'}, {'label': '凡例を消す'}]}
SEARCHED = '答えの記録と連絡の欄を 2015-02-27〜2015-03-10 の分だけ見た'


class Decider(unittest.TestCase):
    def test_parked_question_without_searched_gets_one_note(self):
        e = cc.stalled_decider_errors(PARKED)
        self.assertEqual(len(e), 1)
        self.assertTrue(e[0].startswith(cc.STALLED_DECIDER_MARK))
        self.assertIn('searched', e[0])

    def test_no_route_option_is_asked(self):
        # 回す道 (会議・人) が選択肢に無くても、searched があれば何も出さない。注意の文も回す道や決める人を求めない
        self.assertEqual(cc.stalled_decider_errors({**PARKED, 'searched': SEARCHED}), [])
        e = ' '.join(cc.stalled_decider_errors(PARKED))
        for word in ('定例', '回す道', '任せる', 'who'):
            self.assertNotIn(word, e)

    def test_question_from_the_steward_is_checked_whatever_its_id(self):
        # 止まった件を掘り起こす担当の名前はレイヤーの値 (ledger_steward) から読む
        with mock.patch.object(layers, 'value', lambda key, default=None: 'kid-digger' if key == 'ledger_steward' else default):
            self.assertTrue(cc.stalled_decider_errors({'id': 'item-k', 'kind': 'question', 'child': 'kid-digger', 'options': []}))

    def test_other_items_are_untouched(self):
        self.assertEqual(cc.stalled_decider_errors({'id': 'item-m', 'kind': 'question', 'options': [{'label': '寄せる'}]}), [])
        self.assertEqual(cc.stalled_decider_errors({'id': 'stalled-ex-2', 'kind': 'action'}), [])


if __name__ == '__main__':
    unittest.main()
