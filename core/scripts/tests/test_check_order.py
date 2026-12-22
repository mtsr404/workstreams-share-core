"""登録の一覧 (ITEM_WARNINGS など) を流す順は、コアの一覧の後にレイヤーの種類の順でつなぐ。レイヤーの値 check_order が
{一覧の名前: [検査の名前, ...]} を持てば、その順に並べ替える (並べていない名前は後ろに元の順で)。注意の文は流した順に出る"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_item_checks as ic  # noqa: E402
from fakes import FakeLayers  # noqa: E402

LAYER = '''
def layer_a_warnings(item):
    return ['A']


def layer_b_warnings(item):
    return ['B']


ITEM_WARNINGS = ('layer_a_warnings', 'layer_b_warnings')
'''
CORE = list(ic.ITEM_WARNINGS)


class CheckOrder(unittest.TestCase):
    def test_without_order_core_then_layers(self):
        with FakeLayers(project={'impl': LAYER}):
            self.assertEqual([n for n, _ in ic.registered('ITEM_WARNINGS')], CORE + ['layer_a_warnings', 'layer_b_warnings'])
            self.assertIsNone(ic.check_order('ITEM_WARNINGS'))

    def test_order_from_layer_values(self):
        order = ['layer_b_warnings', CORE[1], 'layer_a_warnings', CORE[0]]
        with FakeLayers(project={'impl': LAYER}, personal={'layer.json': {'check_order': {'ITEM_WARNINGS': order}}}):
            names = [n for n, _ in ic.registered('ITEM_WARNINGS')]
        self.assertEqual(names, order + CORE[2:])

    def test_personal_wins_over_project(self):
        with FakeLayers(project={'impl': LAYER, 'layer.json': {'check_order': {'ITEM_WARNINGS': ['layer_a_warnings']}}},
                        personal={'layer.json': {'check_order': {'ITEM_WARNINGS': ['layer_b_warnings']}}}):
            self.assertEqual(ic.registered('ITEM_WARNINGS')[0][0], 'layer_b_warnings')

    def test_order_in_any_kind_of_layer_is_read(self):
        # 個人・プロジェクト以外の種類 (ここでは実行環境) に置いた並びも効く
        with FakeLayers(project={'impl': LAYER}, runtime={'layer.json': {'check_order': {'ITEM_WARNINGS': ['layer_b_warnings']}}}):
            self.assertEqual(ic.check_order('ITEM_WARNINGS'), ['layer_b_warnings'])
            self.assertEqual(ic.registered('ITEM_WARNINGS')[0][0], 'layer_b_warnings')

    def test_other_lists_keep_their_order(self):
        with FakeLayers(personal={'layer.json': {'check_order': {'ITEM_WARNINGS': [CORE[-1]]}}}):
            self.assertEqual([n for n, _ in ic.registered('PUBLISH_ERRORS')], list(ic.PUBLISH_ERRORS))


if __name__ == '__main__':
    unittest.main()
