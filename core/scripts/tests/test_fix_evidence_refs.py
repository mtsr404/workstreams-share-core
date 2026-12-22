"""本人が読む欄で根拠の欄を名前 (evidence) で指す書き方を、窓口のスクリプトが「下の開くボタン」に書き換える (止めずに直す)。
本人の画面に欄の名前は出ないので、名前で指しても本人は辿れない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class FixEvidenceRefs(unittest.TestCase):
    def test_checked_is_rewritten(self):
        item = {'checked': '凡例は 5 色で足りた。詳細: evidence'}
        self.assertEqual(cc.fix_evidence_refs(item), ['checked'])
        self.assertEqual(item['checked'], '凡例は 5 色で足りた。詳細:下の開くボタン')

    def test_word_in_parens_is_rewritten(self):
        item = {'why': '縮尺の目盛りが 1 本ずれる (詳しくは evidence)'}
        cc.fix_evidence_refs(item)
        self.assertEqual(item['why'], '縮尺の目盛りが 1 本ずれる (詳しくは下の開くボタン)')

    def test_no_particle_gets_ha(self):
        item = {'why': '色の数え方は全文 evidence'}
        cc.fix_evidence_refs(item)
        self.assertEqual(item['why'], '色の数え方は全文は下の開くボタン')

    def test_path_is_untouched(self):
        item = {'why': '表は notes/evidence-map.txt に書いた'}
        self.assertEqual(cc.fix_evidence_refs(item), [])
        self.assertEqual(item['why'], '表は notes/evidence-map.txt に書いた')

    def test_fixed_text_passes_field_name_warning(self):
        item = {'checked': '凡例の色を数えた。内訳は evidence'}
        cc.fix_evidence_refs(item)
        self.assertEqual(cc.field_name_in_text_warnings(item), [])


if __name__ == '__main__':
    unittest.main()
