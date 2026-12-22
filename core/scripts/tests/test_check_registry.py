"""検査の登録 (coord_item_checks の ITEM_ERRORS・PUBLISH_ERRORS・ITEM_WARNINGS・CHECK_MARKS・EDIT_RULES) のテスト。
外側のレイヤーを、試しのアダプター (一時のフォルダの layers/personal/impl.py) に置き換えて、コアが自分の一覧のあとにレイヤーの一覧を流すことを確認する"""
import os
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_item_checks as ic  # noqa: E402

FAKE = textwrap.dedent('''
    MARK = '試しの検査: '


    def shape_errors(item):
        return ['試しの形の誤り'] if item.get('bad_shape') else []


    def needs_answers_errors(item, answers, enabled=False):
        return [f"{MARK}答え {len(answers)} 件・読む {enabled}"] if item.get('title') == 'x' else []


    def edited_errors(item):
        return [f"{MARK}{item.get('title')}"] if item.get('title') else []


    def loose_errors(item):
        return ['前からある緩い誤り'] if item.get('loose') else []


    def tail_warnings(item):
        return ['試しの注意']


    ITEM_ERRORS = ('shape_errors',)
    PUBLISH_ERRORS = ('needs_answers_errors', edited_errors, 'loose_errors', 'not_defined_errors')
    ITEM_WARNINGS = ('tail_warnings',)
    CHECK_MARKS = ((MARK, 'trial'),)
    EDIT_RULES = {'edited_errors': (('title',), ('title',)), 'loose_errors': (('title', 'why'), ())}
    MOVED_VALUE = 42
''')


class Registry(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        os.makedirs(os.path.join(d.name, 'personal'))
        with open(os.path.join(d.name, 'personal', 'impl.py'), 'w', encoding='utf-8') as f:
            f.write(FAKE)
        p = mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': d.name})
        p.start()
        self.addCleanup(p.stop)

    def names(self, list_name):
        return [n for n, _ in ic.registered(list_name)]

    def test_layer_lists_follow_the_core_lists(self):
        self.assertEqual(self.names('ITEM_WARNINGS')[:len(ic.ITEM_WARNINGS)], list(ic.ITEM_WARNINGS))
        self.assertEqual(self.names('ITEM_WARNINGS')[-1], 'tail_warnings')
        self.assertEqual(self.names('PUBLISH_ERRORS'), list(ic.PUBLISH_ERRORS) + ['needs_answers_errors', 'edited_errors', 'loose_errors'])  # 無い名前は飛ばす
        self.assertEqual(ic.item_warnings({})[-1], '試しの注意')

    def test_item_errors_runs_the_layer_item_errors(self):
        self.assertIn('試しの形の誤り', cc.item_errors({'id': 'a', 'kind': 'action', 'task': 't', 'title': 'y', 'decide': 'd', 'why': 'w', 'bad_shape': 1}))

    def test_publish_passes_only_the_context_a_check_names(self):
        item = {'title': 'x'}
        self.assertNotIn('試しの検査: 答え', ' '.join(ic.publish_errors(item)))  # 既定の無い answers が無ければ流さない
        errs = ic.publish_errors(item, answers=[{}, {}], enabled=True, owner_notes=())
        self.assertIn('試しの検査: 答え 2 件・読む True', errs)
        self.assertIn(('edited_errors', '試しの検査: x'), ic.publish_error_pairs(item))

    def test_check_marks_add_the_layer_marks(self):
        marks = ic.check_marks()
        self.assertIn((ic.SPECULATION_MARK, 'speculation'), marks)
        self.assertEqual(marks[-1], ('試しの検査: ', 'trial'))

    def test_edit_errors_follow_the_edit_rules(self):
        before, after = {'title': 'a', 'loose': 1}, {'title': 'b', 'loose': 1}
        self.assertEqual(ic.edit_errors(before, after, ['why']), [])  # 前からある緩い誤りは返さない
        self.assertEqual(ic.edit_errors(before, after, ['title']), ['試しの検査: b'])
        self.assertEqual(ic.edit_errors({'title': 'a'}, after, ['why']), ['前からある緩い誤り'])  # 書き換えで増えた誤りは返す
        self.assertEqual(ic.edit_errors(before, after, ['images']), [])  # 関わる欄でなければ流さない

    def test_layer_names_are_not_reached_by_name_from_the_core(self):
        # レイヤーの名前は登録の一覧を通してだけ流れ、コアのモジュールの属性としては引けない
        self.assertIn('tail_warnings', self.names('ITEM_WARNINGS'))
        for name in ('MOVED_VALUE', 'tail_warnings'):
            self.assertFalse(hasattr(cc, name), name)
            self.assertFalse(hasattr(ic, name), name)


class WithoutLayers(unittest.TestCase):
    def test_core_alone_runs_only_the_core_checks(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': d}):
            self.assertEqual([n for n, _ in ic.registered('PUBLISH_ERRORS')], list(ic.PUBLISH_ERRORS))
            self.assertEqual(ic.check_marks(), [(getattr(ic, m), r) for m, r in ic.CHECK_MARKS])
            self.assertFalse(hasattr(ic, 'tail_warnings'))


if __name__ == '__main__':
    unittest.main()
