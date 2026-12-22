"""書き直した説明が、前の版に文を足しただけなら注意する (止めはしない)。前の版の文の多くが残ったまま長くなった版を見分ける"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402

OLD = ('2015-06-02 の会で出た「地図の凡例が読めない」から。今出す理由: 2015-06-15 に配る。\n'
       '地図の右上に凡例を出し、色の数を 5 つに減らした。\n変えないもの: 地図の縮尺・点の形')


class AppendedRewrite(unittest.TestCase):
    def test_appended_is_warned(self):
        new = 'あなたの 2015-06-09 14:10 のコメントに答えて: 直すのは 1 つだけ。\n' + OLD + '\n読む人は凡例を見つけても、色の意味が分からなかった。'
        self.assertTrue(cc.appended_rewrite_warnings(OLD, new))

    def test_rewritten_passes(self):
        new = ('あなたの 2015-06-09 15:00 に答えて: 説明を作り直した。\n凡例は右上にあるが、色の名前が出ていない。色の名前は地図の点の横に添える。\n'
               '直し: 点の横に「川」「道」「駅」の名前を出す。')
        self.assertEqual(cc.appended_rewrite_warnings(OLD, new), [])

    def test_shorter_edit_passes(self):
        self.assertEqual(cc.appended_rewrite_warnings(OLD, OLD.splitlines()[0]), [])

    def test_first_version_passes(self):
        self.assertEqual(cc.appended_rewrite_warnings(None, OLD), [])


if __name__ == '__main__':
    unittest.main()
