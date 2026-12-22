"""見回りのテスト: 担当のカードの待ちの文に挙げた PR が、もうマージ済みなら (担当, PR, 入った先) を出す。
待ちの語のある文の PR だけを見て、欄どうしは 1 つの文につながない"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402

PRS = {'101': {'state': 'merged', 'base': 'release'}, '102': {'state': 'merged', 'base': 'main'}, '103': {'state': 'open', 'base': 'release'}}


class CardWaitsMergedPr(unittest.TestCase):
    def test_wait_on_merged_pr_is_listed(self):
        s = {'children': [{'key': 'child-a', 'stage': '待ち: #101 の版の確認・#102 の続きの取り込み'}]}
        self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [('child-a', '#101', 'release'), ('child-a', '#102', 'main')])

    def test_wait_on_open_pr_passes(self):
        s = {'children': [{'key': 'child-a', 'now': '#103 のレビュー待ち'}]}
        self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [])

    def test_fields_are_not_joined_into_one_sentence(self):
        s = {'children': [{'key': 'child-a', 'now': '回答待ち。#102 は main に入った', 'next': 'あなたの返事待ち'}]}
        self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [])

    def test_pr_without_wait_passes(self):
        s = {'children': [{'key': 'child-a', 'now': '#101 は入った。次は印刷の向き'}]}
        self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [])

    def test_wait_beyond_a_middle_branch_passes(self):
        # 途中のブランチ (release) に入っただけの PR を、その先 (main) へ届くのを待つと書いた待ちは、まだ正しい待ち (レイヤーの値 pr_waits_beyond)
        beyond = [{'base': 'release', 'wait': 'main\\s*に入る'}]
        with mock.patch.object(cc.layers, 'value', side_effect=lambda k: beyond if k == 'pr_waits_beyond' else None):
            s = {'children': [{'key': 'child-a', 'now': '待ち: #101 が main に入るのを待つ'}]}
            self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [])
            s = {'children': [{'key': 'child-a', 'now': '#102 が main に入るのを待つ'}]}  # main に入った PR は、もう待たない
            self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [('child-a', '#102', 'main')])
            s = {'children': [{'key': 'child-a', 'now': '#101 の版の確認待ち'}]}  # 先へ届くのを待つ言い方でなければ出す
            self.assertEqual(cc.card_waits_on_merged_pr(s, pr=PRS.get), [('child-a', '#101', 'release')])


if __name__ == '__main__':
    unittest.main()
