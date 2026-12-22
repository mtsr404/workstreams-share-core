"""--closes で閉じるチケットの題と出すチケットの題の 2 字の並びがほとんど重ならないとき、注意が出ることを確認する (止めはしない)。
言い換えた題は重なりが大きいので通り、決まり文句 (レイヤーの値 title_boilerplate) は重なりに数えない"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_publish import ItemCommands  # noqa: E402

# 決まり文句は試しのプロジェクトのレイヤーに置く (どのレイヤーに置いても読まれる)
FAKE = FakeLayers(project={'layer.json': {'title_boilerplate': '印刷に回して棚に並べるか'}})


def setUpModule():
    FAKE.__enter__()


def tearDownModule():
    FAKE.__exit__(None, None, None)


CARD = {'id': 'item-c', 'title': '図書室の貸し出しカードの裏に、返す日の欄を足した: 印刷に回して棚に並べるか'}
POSTER = {'id': 'item-d', 'title': '掲示板のポスターの色が日に焼けて薄れるので、上から透明の膜を貼るか'}
NEW = {'title': '日に焼けたポスターに透明の膜を貼り終えた: 印刷に回して棚に並べるか'}


class UnrelatedCloses(unittest.TestCase):
    def test_unrelated_close_is_warned(self):
        w = cc.unrelated_closes_warnings(NEW, [CARD, POSTER], ['item-c'])
        self.assertTrue(w and 'item-c' in w[0])

    def test_same_topic_close_passes(self):
        self.assertEqual(cc.unrelated_closes_warnings(NEW, [CARD, POSTER], ['item-d']), [])

    def test_reworded_title_passes(self):
        old = {'id': 'item-g', 'title': '週の当番表に、朝の水やりと夕方の戸締まりの 2 つを今書き足すか'}
        new = {'title': '週の当番表に、朝の水やりと夕方の戸締まりの 2 つをいつ書き足すか'}
        self.assertEqual(cc.unrelated_closes_warnings(new, [old], ['item-g']), [])

    def test_project_boilerplate_is_not_counted(self):
        # 決まり文句が無いと、別の話の題も決まり文句の分だけ重なって注意が出ない
        with FakeLayers():
            self.assertEqual(cc.unrelated_closes_warnings(NEW, [CARD], ['item-c']), [])
        self.assertTrue(cc.unrelated_closes_warnings(NEW, [CARD], ['item-c']))



class PublishCallsIt(ItemCommands, unittest.TestCase):
    def test_publish_calls_it(self):
        # todo publish は、出すチケット・同じ担当の開いたチケット・--closes の id を渡す
        self.assertEqual(self.add(id='item-e')[0], 0)
        self.assertEqual(self.publish('item-e')[0], 0)
        self.assertEqual(self.add(id='item-f', title='当番表の色分けを決めるか', decide='色分けを何色にするか')[0], 0)
        with mock.patch.object(cc, 'unrelated_closes_warnings', return_value=['重ならない (試し)']) as w:
            code, out = self.publish('item-f', closes=['item-e'])
        self.assertIn('重ならない (試し)', out)
        item, others, closes = w.call_args.args
        self.assertEqual((item['id'], [o['id'] for o in others], closes), ('item-f', ['item-e'], ['item-e']))


if __name__ == '__main__':
    unittest.main()
