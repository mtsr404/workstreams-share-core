"""推奨のラベルが付いた選択肢を持つチケットに、失敗や悪化の件数だけが書かれ、差し引きや推す理由が無ければ注意を出す。
本人はその数を見て、推奨の案で良くなるのかを判断できないため (止めはしない)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402

OPTS = [{'label': '読み込みを 2 回に分ける (推奨)', 'description': '待ちは 1 回あたり約 4 秒'}, {'label': '分けない'}]


class RecommendBadCounts(unittest.TestCase):
    def test_failed_runs_are_warned(self):
        item = {'options': OPTS, 'checked': '6 回の試しのうち 2 回は読み込みが途中で落ちた'}
        self.assertTrue(cc.recommend_with_bad_counts_warnings(item))

    def test_worse_counts_are_warned(self):
        item = {'options': [{'label': '来週の配布に入れる (推奨)'}],
                'why': '合う 20・あいまい 7・外れ 3。前は合っていて今回外れたのが 5 件、別に見つかった誤りが 2 件'}
        self.assertTrue(cc.recommend_with_bad_counts_warnings(item))

    def test_after_fix_numbers_pass(self):
        item = {'options': OPTS, 'checked': '直した後は 10 回とも最後まで読めた。直す前は 6 回中 2 回が途中で落ちた'}
        self.assertEqual(cc.recommend_with_bad_counts_warnings(item), [])

    def test_net_reason_passes(self):
        item = {'options': OPTS, 'why': 'まだ 5 件は読み込みが落ちるが、差し引きでは外れが 9 件少ない'}
        self.assertEqual(cc.recommend_with_bad_counts_warnings(item), [])

    def test_no_recommend_passes(self):
        item = {'options': [{'label': '分ける'}, {'label': '分けない'}], 'why': '2 回落ちた'}
        self.assertEqual(cc.recommend_with_bad_counts_warnings(item), [])

    def test_in_item_warnings(self):
        self.assertIn('recommend_with_bad_counts_warnings', cc.ITEM_WARNINGS)


if __name__ == '__main__':
    unittest.main()
