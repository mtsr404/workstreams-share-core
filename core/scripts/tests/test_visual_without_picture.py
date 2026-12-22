"""画面や試作を決めてもらうチケットに、図も開くボタンも無ければ注意を出す (止めない) ことを確認する。
図が無いと、本人は何について聞かれているのかを掴めない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class VisualWithoutPicture(unittest.TestCase):
    def test_prototype_without_picture_is_warned(self):
        self.assertTrue(cc.visual_without_picture_warnings({'title': '凡例を地図の外に出した試作を続けるか', 'images': []}))

    def test_with_images_passes(self):
        self.assertEqual(cc.visual_without_picture_warnings({'title': '縮尺の帯のモック', 'images': [{'path': 'a.png'}]}), [])

    def test_merge_item_passes(self):
        self.assertEqual(cc.visual_without_picture_warnings({'title': '#123 を main にマージするか', 'images': []}), [])

    def test_with_open_passes(self):
        self.assertEqual(cc.visual_without_picture_warnings({'title': '凡例の見た目の案', 'open': [{'kind': 'url', 'path': '/x'}]}), [])


if __name__ == '__main__':
    unittest.main()
