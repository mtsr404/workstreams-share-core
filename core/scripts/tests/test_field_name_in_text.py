"""本人が読む文に、チケットの欄の名前 (例 evidence) がそのまま出ていれば注意を返す。止めはしない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class FieldNameInText(unittest.TestCase):
    def test_evidence_is_warned(self):
        self.assertTrue(cc.field_name_in_text_warnings({'why': '凡例の色は 4 つのまま。細かい数は evidence'}))

    def test_plain_text_passes(self):
        self.assertEqual(cc.field_name_in_text_warnings({'why': '細かい数は下の「色ごとの数」の表'}), [])

    def test_path_or_identifier_passes(self):
        self.assertEqual(cc.field_name_in_text_warnings({'why': 'notes/evidence.txt と counted_at 列を見る'}), [])

    def test_in_item_warnings(self):
        self.assertIn('field_name_in_text_warnings', cc.ITEM_WARNINGS)


if __name__ == '__main__':
    unittest.main()
