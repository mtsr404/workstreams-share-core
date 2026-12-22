"""窓口の CLI (coord.py) がレイヤーのアダプターの登録の並びを流すことのテスト。外側は試しのアダプターに置き換える。
登録の並び: COORD_COMMANDS・ON_ANSWERS_PROCESSED・ITEM_PINNED・PATROL_FINDINGS"""
import contextlib
import io
import os
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402

FAKE = textwrap.dedent('''
    CALLS = []

    def pin_urgent(item):
        return item.get('id') == 'pinned'

    def remember(indexes):
        CALLS.append(list(indexes))

    def broken(indexes):
        raise RuntimeError('壊れた')

    def find(state):
        return [('試しの見回り', ['行 1'])]

    def placed(state):
        return [('位置を決めた見回り', [])]
    placed.after = '見出し A'

    def failing(state):
        raise ValueError('読めない')

    def add(sub):
        sub.add_parser('fake-cmd').set_defaults(fn=lambda a: print('動いた'))

    ITEM_PINNED = (pin_urgent,)
    ON_ANSWERS_PROCESSED = (broken, remember)
    PATROL_FINDINGS = (find, placed, failing)
    COORD_COMMANDS = (add,)
''')


class LayerHooks(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        os.makedirs(os.path.join(t.name, 'project'))
        with open(os.path.join(t.name, 'project', 'impl.py'), 'w', encoding='utf-8') as f:
            f.write(FAKE)
        p = mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': t.name})
        p.start()
        self.addCleanup(p.stop)
        self.fake = coord.layers.impl('project')

    def tearDown(self):
        for k in [k for k in sys.modules if k.startswith('coord_layer_')]:
            sys.modules.pop(k)  # 本物のアダプターを読み直させる

    def test_no_layers_means_no_hooks(self):
        with mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': os.path.join(os.path.dirname(self.fake.__file__), 'none')}):
            self.assertEqual(coord.layer_hooks('ITEM_PINNED'), [])
            self.assertEqual([t['id'] for t in coord.sort_todo([{'id': 'a'}, {'id': 'pinned'}], order=())], ['a', 'pinned'])

    def test_pinned_items_go_first(self):
        todo = [{'id': 'a', 'important': '「週の内に」', 'due': '2015-03-10'}, {'id': 'b'}, {'id': 'pinned'}]
        self.assertEqual([t['id'] for t in coord.sort_todo(todo, order=())], ['pinned', 'a', 'b'])

    def test_after_answers_runs_every_hook_even_if_one_fails(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            coord.after_answers_processed([3, 5])
        self.assertEqual(self.fake.CALLS, [[3, 5]])
        self.assertIn('broken が失敗した', out.getvalue())

    def test_patrol_findings_go_after_the_named_heading_or_last(self):
        found = coord.with_layer_findings([('見出し A の続き', []), ('見出し B', [])], {})
        heads = [h for h, _ in found]
        self.assertEqual(heads[:3], ['見出し A の続き', '位置を決めた見回り', '見出し B'])
        self.assertEqual(heads[3], '試しの見回り')
        self.assertIn('failing が読めなかった', heads[4])

    def test_commands_are_added(self):
        with mock.patch.object(sys, 'argv', ['coord.py', 'fake-cmd']), contextlib.redirect_stdout(io.StringIO()) as out:
            coord.main()
        self.assertIn('動いた', out.getvalue())


if __name__ == '__main__':
    unittest.main()
