"""担当の worktree の親を窓口にそろえる (窓口の下でないところに担当の worktree を作らない)。止めずに、child add で付け直して 1 行で通知する"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_movers import Base, coord  # noqa: E402
import layers  # noqa: E402
import coord_common as cc  # noqa: E402

COORD_WT = '/w/proj-x/front'
KID_WT = '/w/proj-x/worker-c'


def fake_runtime(parent, found=True, set_ok=(True, None)):
    """実行環境のインターフェースの、 worktree の親の読み書きを差し替える"""
    calls = []

    def get(cli, run, wt):
        calls.append(('get', wt))
        return {'found': found, 'parent': parent or ''}

    def put(cli, run, wt, to):
        calls.append(('set', wt, to))
        return set_ok
    return mock.patch.multiple(cc.runtime, worktree_parent=get, set_worktree_parent=put), calls


class EnsureParent(unittest.TestCase):
    def check(self, parent, **kw):
        patch, calls = fake_runtime(parent, **kw)
        with patch:
            return cc.ensure_parent(KID_WT, COORD_WT), calls

    def test_parent_is_the_coordinator_nothing_to_do(self):
        note, calls = self.check(COORD_WT)
        self.assertIsNone(note)
        self.assertEqual(len(calls), 1)

    def test_no_parent_is_fixed_and_told(self):
        note, calls = self.check(None)
        self.assertIn('前: なし', note)
        self.assertIn('付け直した', note)
        self.assertEqual(calls[1], ('set', KID_WT, COORD_WT))

    def test_other_parent_is_fixed(self):
        self.assertIn('前: /w/proj-x/other-place', self.check('/w/proj-x/other-place')[0])

    def test_failure_says_the_command(self):
        note, _ = self.check(None, set_ok=(False, 'no_such_place'))
        self.assertIn('失敗した', note)
        self.assertIn('no_such_place', note)

    def test_unknown_worktree_or_no_runtime_is_only_told(self):
        self.assertIn('見つからず', self.check(None, found=False)[0])
        with mock.patch.object(cc.runtime, 'worktree_parent', return_value=None):
            self.assertIn('確認なかった', cc.ensure_parent(KID_WT, COORD_WT))


class ChildAddTells(Base):
    def test_child_add_prints_the_fix_and_does_not_stop(self):
        with mock.patch.object(cc, 'ensure_parent', return_value='worktree worker-c を窓口の下へ付け直した (前: なし)') as ep, \
                mock.patch.object(cc, 'resolve_worktree', return_value=KID_WT):
            out = self.run_cmd(coord.child_add, key='worker-c', title='目盛り', repo='r', tickets='', stage='s', phase='working', badge='', now='', next='', note='', session=None)
        self.assertIn('付け直した', out)
        self.assertIn(f'{layers.child_word()}のカード worker-c を足した', out)
        ep.assert_called_once()


class ChildAddWritesArea(Base):
    """child add は担当の範囲 (child_areas) を書く。範囲が空だと、送りの範囲の突き合わせがいつも「範囲の外」になる"""

    def add(self, **kw):
        written = []
        real = cc.write_json_atomic

        def keep(path, data):
            if path == coord.CONFIG:
                written.append(data)
            else:
                real(path, data)
        with mock.patch.object(cc, 'ensure_parent', return_value=None), mock.patch.object(cc, 'resolve_worktree', return_value=KID_WT), \
                mock.patch.object(cc, 'write_json_atomic', side_effect=keep):
            out = self.run_cmd(coord.child_add, key='worker-c', title='凡例の色の数え直し', repo='r', tickets='', stage='s', phase='working',
                               badge='', now='', next='', note='', session=None, **kw)
        return out, written

    def test_title_becomes_area_without_flag(self):
        out, written = self.add()
        self.assertIn('題を範囲にした', out)
        self.assertEqual(written[-1]['child_areas']['worker-c'], ['凡例の色の数え直し'])

    def test_area_flag_is_written(self):
        _, written = self.add(area=['色の一覧の表', '凡例のまわり'])
        self.assertEqual(written[-1]['child_areas']['worker-c'], ['色の一覧の表', '凡例のまわり'])


if __name__ == '__main__':
    unittest.main()
