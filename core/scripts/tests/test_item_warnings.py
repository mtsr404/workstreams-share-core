"""チケットを出すときと直すときの注意 (止めはしない) は、ITEM_WARNINGS の 1 か所に並べる。publish と edit の両方がその一覧を回す"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_common as cc  # noqa: E402
from test_publish import ItemCommands  # noqa: E402

# 試しのプロジェクトの検査: 案に「公開」があれば注意を出す (レイヤーの ITEM_WARNINGS に名前で並べる)
PROJECT = '''
def live_option_warnings(item):
    return ['公開の案がある (試しの注意)'] if any('公開' in o.get('label', '') for o in item.get('options') or []) else []


ITEM_WARNINGS = ('live_option_warnings',)
'''

class ItemWarnings(unittest.TestCase):
    def test_every_name_exists(self):
        for name in cc.ITEM_WARNINGS:
            self.assertTrue(callable(getattr(cc, name)), name)

    def test_combines_warnings(self):
        item = {'title': '凡例の見た目の案を選ぶか', 'images': [], 'options': [{'label': '公開の前に色見本を刷る'}]}
        with FakeLayers(project={'impl': PROJECT}):
            w = cc.item_warnings(item)
        # コアの注意 (図が無い) とレイヤーの注意を、コアの一覧のあとにレイヤーの一覧の順で 1 つにまとめる
        self.assertTrue(any('図も動画も' in x for x in w), w)
        self.assertEqual(w[-1], '公開の案がある (試しの注意)')
        with FakeLayers():
            w = cc.item_warnings(item)
        self.assertTrue(any('図も動画も' in x for x in w) and not any('公開' in x for x in w), w)


class PublishAndEditRunTheList(ItemCommands, unittest.TestCase):
    """todo publish と todo edit が、どちらも注意の一覧 (coord_common.item_warnings) を回す"""

    def test_publish_and_edit_both_run_the_list(self):
        calls = []
        real = cc.item_warnings
        with mock.patch.object(cc, 'item_warnings', side_effect=lambda t, *a, **k: calls.append(t.get('id')) or real(t, *a, **k)):
            self.assertEqual(self.add()[0], 0)
            calls.clear()
            self.assertEqual(self.publish()[0], 0)
            self.assertIn('q1', calls)
            calls.clear()
            self.assertEqual(self.edit('why', '3/27 のあなたの「凡例が欲しい」から。今出す理由: 凡例の色を一つ減らすか')[0], 0)
            self.assertIn('q1', calls)


if __name__ == '__main__':
    unittest.main()
