"""止めるチェックと注意だけの検査 (検査の名前で決める。AI の判定で止める検査は置かない)"""
import os
import sys
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
import coord_common as cc  # noqa: E402
import coord_findings as cf  # noqa: E402
import coord_route  # noqa: E402
from fakes import FakeLayers  # noqa: E402

SECRET = 'gh' + 'p_' + 'A1b2C3d4' * 5
ITEM = {'id': 'q', 'kind': 'question', 'task': 't', 'title': '色を決める', 'decide': '何色か', 'why': '棚のラベル', 'why_owner': 'x', 'checked': 'y', 'options': [{'label': '赤', 'description': '遠くから見える'}, {'label': '青', 'description': '棚の色になじむ'}]}
LAYER = """
def in_english(item):
    return ['secret value found', 'Anything at all']


ITEM_ERRORS = (in_english,)
"""


class Split(unittest.TestCase):
    def test_word_ending_in_sk_is_not_a_key(self):
        import coord_item_checks as checks
        tail = 'a1b2c3d4' * 4
        for name in ('F-disk-cleanup-of-old-build-files-0309', 'task-list-for-the-new-shelf-order', 'RISK-review-of-the-whole-plan-0309'):
            self.assertEqual(checks.secret_errors(f'- [found] {name}: 状態'), [], name)
        for text in ('sk-' + tail, 'KEY=sk-' + tail, '(sk-' + tail + ')', '値はsk-' + tail, 'my_sk-' + tail, 'sk-' + 'proj-' + tail, 'xsk-' + 'ant-' + tail):
            self.assertEqual(len(checks.secret_errors(text)), 1, text[:8])

    def test_secret_and_broken_shape_block_and_the_rest_warn(self):
        with FakeLayers():
            block, warn = cc.split_gate(cc.item_errors({**ITEM, 'decide': '', 'why': f'鍵は {SECRET}', 'options': []}) + cf.tag('mechanism_how_errors', ['注意だけ']))
            self.assertEqual({e.check for e in block}, {'item_shape_errors', 'secret_errors'})
            self.assertIn('注意だけ', warn)

    def test_wording_does_not_change_the_level(self):
        with FakeLayers():
            e = cf.tag('secret_errors', ['found a credential'])
            self.assertEqual(cc.split_gate(e), (e, []))

    def test_unnamed_text_is_stopped(self):
        self.assertEqual(cc.split_gate(['何かの文']), (['何かの文'], []))

    def test_layer_check_warns_unless_it_says_block(self):
        with FakeLayers(project={'impl': LAYER}):
            self.assertEqual(cc.split_gate(cc.item_errors(ITEM)), ([], ['secret value found', 'Anything at all']))
        with FakeLayers(project={'impl': LAYER + "\nCHECK_LEVELS = {'in_english': 'block'}\n"}):
            self.assertEqual(len(cc.split_gate(cc.item_errors(ITEM))[0]), 2)

    def test_owner_value_chooses_the_level_but_not_for_secrets(self):
        broken = {**ITEM, 'why': f'鍵は {SECRET}', 'options': []}
        with FakeLayers(project={'impl': LAYER}, personal={'layer.json': {'check_levels': {'in_english': 'off', 'item_shape_errors': 'warn', 'secret_errors': 'off'}}}):
            block, warn = cc.split_gate(cc.item_errors(broken))
            self.assertEqual([e.check for e in block], ['secret_errors'])
            self.assertEqual({e.check for e in warn}, {'item_shape_errors'})
        with FakeLayers(personal={'layer.json': {'check_levels': {'item_shape_errors': 'なんとなく'}}}):
            self.assertTrue(cc.split_gate(cc.item_errors(broken))[0])  # 読めない強さは止める

    def test_child_draft_is_sent_back_only_for_what_stops(self):
        with FakeLayers(project={'impl': LAYER}):
            self.assertEqual(coord_route._publish_check(dict(ITEM)), [])
            self.assertTrue(coord_route._publish_check({**ITEM, 'why': f'鍵は {SECRET}'}))


if __name__ == '__main__':
    unittest.main()
