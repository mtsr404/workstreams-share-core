"""試した場面の数だけを書き、場面の内容を開く先が無いチケットを止める検査 (coord_common.scenario_list_errors) のテスト
(場面の数だけでは、それで十分かを本人が判断できない)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class ScenarioList(unittest.TestCase):
    def test_counts_of_tried_scenarios_need_an_open_link(self):
        for why in ('棚の画面で 9 通りの数え方を試すと 2 通りで落ちた',
                    '25 場面 × 2 周をローカルで流した',
                    '段階の数えは 1 ケースだけ確認した'):
            errs = cc.scenario_list_errors({'why': why})
            self.assertTrue(errs and errs[0].startswith(cc.SCENARIO_LIST_MARK), why)
            self.assertEqual(cc.scenario_list_errors({'why': why, 'open': [{'path': '/tmp/result.md'}]}), [])

    def test_counts_that_are_not_tried_scenarios_pass(self):
        for why in ('ラベルの色を 4 通り用意した', '6 パターンのラベルの置き方を並べた', '段階と色の組み合わせは 20 通りある', 'ラベルは 75 枚そろっている'):
            self.assertEqual(cc.scenario_list_errors({'why': why}), [], why)


# 試しの本人のコメント (良い所と、同じコメントの留保。検査が見る語 (足りな・多すぎ) を持たせた作り物の文)
OWNER_NOTE = ('棚ごとに色を分けたラベルは見つけやすくて良い\n'
              '段階の番号の欄がまだ足りない。\n'
              'ラベルの字は少し多すぎる気がする。\n')


class OwnerEndorsement(unittest.TestCase):
    """本人の評価の切り取り (良い所だけを引くこと) を止める"""

    def test_cherry_picked_praise_is_caught(self):
        item = {'why': '本人が良しとした実物: 前の答えで「ラベルは見つけやすくて良い」と言った色分けを残した'}
        errs = cc.owner_endorsement_errors(item, [OWNER_NOTE])
        self.assertTrue(errs and errs[0].startswith(cc.ENDORSE_MARK) and '足りない' in errs[0], errs)

    def test_quote_with_caveats_passes(self):
        item = {'why': '本人が良しとしたのは色分けだけ: 「棚ごとに色を分けたラベルは見つけやすくて良い」。同じコメントに'
                       '「段階の番号の欄がまだ足りない」「ラベルの字は少し多すぎる気がする」ともあったので、段階の番号の欄を足してラベルの字を減らした'}
        self.assertEqual(cc.owner_endorsement_errors(item, [OWNER_NOTE]), [])

    def test_claim_without_real_quote_is_caught_and_no_claim_passes(self):
        self.assertTrue(cc.owner_endorsement_errors({'why': 'あなたが良いと言った色分けで続ける'}, [OWNER_NOTE]))
        self.assertTrue(cc.owner_endorsement_errors({'why': 'あなたが気に入った「ラベルの高さはこれで決まり」の置き方'}, [OWNER_NOTE]))  # 本人のコメントに無い引用
        self.assertEqual(cc.owner_endorsement_errors({'why': '段階の番号の欄を足した'}, [OWNER_NOTE]), [])


if __name__ == '__main__':
    unittest.main()
