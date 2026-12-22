"""off_rows_with_merged_prs: 開いた範囲の外の件のうち、文に出る PR が 1 本以上あって全部マージ済みのものを、
済んだ見込みの件として見回りに並べる (止めない)。開いた PR・知らない番号・閉じた件・残す件・カードの書き換えの依頼は並べない"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402

STATES = {'101': 'merged', '102': 'merged', '103': 'open'}


def pr(n):
    return {'state': STATES[n]} if n in STATES else None


class OffAreaMerged(unittest.TestCase):
    def test_all_merged_is_listed(self):
        rows = [{'id': 'out-a', 'status': 'open', 'head': '本人の答え: 凡例を二段階にして trunk に入れる。#101 で二段階にし'}]
        out = cc.off_rows_with_merged_prs(rows, pr=pr)
        self.assertTrue(out and 'out-a' in out[0] and '#101' in out[0])

    def test_one_open_pr_is_not_listed(self):
        rows = [{'id': 'out-b', 'status': 'open', 'head': '#102 で描いたあと #103 で色を合わせる'}]
        self.assertEqual(cc.off_rows_with_merged_prs(rows, pr=pr), [])

    def test_no_pr_is_not_listed(self):
        self.assertEqual(cc.off_rows_with_merged_prs([{'id': 'out-c', 'status': 'open', 'head': '凡例の並びを本人が決める'}], pr=pr), [])

    def test_closed_or_keep_is_not_listed(self):
        rows = [{'id': 'out-d', 'status': 'done', 'head': '#101'}, {'id': 'out-e', 'status': 'open', 'keep': True, 'head': '#101'}]
        self.assertEqual(cc.off_rows_with_merged_prs(rows, pr=pr), [])

    def test_unknown_pr_is_not_listed(self):
        self.assertEqual(cc.off_rows_with_merged_prs([{'id': 'out-f', 'status': 'open', 'head': '#106 を描き直す'}], pr=pr), [])

    def test_card_rewrite_request_is_not_listed(self):
        rows = [{'id': 'out-g', 'status': 'open', 'head': 'カードの待ちの欄を書き換えて: #101 で済んだ'}]
        self.assertEqual(cc.off_rows_with_merged_prs(rows, pr=pr), [])

    def test_in_patrol(self):
        rows = [{'id': 'out-h', 'status': 'open', 'head': '#101 で目盛りを足す'}, {'id': 'out-i', 'status': 'open', 'head': '#103 で目盛りを足す'}]
        with mock.patch.object(cc, 'pr_state', pr):
            found = dict(cc.patrol_findings({}, [], [], rows, 0))
        merged = [v for k, v in found.items() if 'マージ済み' in k][0]
        self.assertEqual([r.split()[0] for r in merged], ['out-h'])

if __name__ == '__main__':
    unittest.main()
