"""選択肢が空のチケットに注意を出す (止めない)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class NoOptions(unittest.TestCase):
    def test_empty_is_warned(self):
        self.assertTrue(cc.no_options_warnings({'title': 'プリンタに紙を足す', 'options': []}))
        self.assertTrue(cc.no_options_warnings({'title': '凡例の色を選ぶ'}))

    def test_with_options_passes(self):
        self.assertEqual(cc.no_options_warnings({'options': [{'label': '紙を足した'}]}), [])

    def test_in_item_warnings(self):
        self.assertIn('no_options_warnings', cc.ITEM_WARNINGS)


if __name__ == '__main__':
    unittest.main()
