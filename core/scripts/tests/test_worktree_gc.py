"""閉じた担当の worktree の片付け (coord_worktree_gc と coord.py の child archive・worktree gc・resume)。
カードを外しても worktree が実行環境に残り、数十に積もっていた"""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord  # noqa: E402
import coord_worktree_gc as gc  # noqa: E402
from fakes import FakeLayers  # noqa: E402


def git(cwd, *args):
    subprocess.run(['git', '-C', cwd, *args], check=True, capture_output=True,
                   env={**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@x'})


class Check(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers()
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        git(self.repo, 'init', '-q')
        with open(os.path.join(self.repo, 'a.txt'), 'w') as f:
            f.write('a\n')
        git(self.repo, 'add', 'a.txt')
        git(self.repo, 'commit', '-qm', 'a')

    def test_clean_worktree_is_removed_without_force(self):
        self.assertEqual(gc.check(self.repo), {'ok': True, 'force': False, 'reason': '', 'generated': []})

    def test_only_generated_files_are_removed_with_force(self):
        os.makedirs(os.path.join(self.repo, '.playwright-mcp'))
        open(os.path.join(self.repo, '.playwright-mcp', 'shot.png'), 'w').close()
        open(os.path.join(self.repo, 'run.log'), 'w').close()
        c = gc.check(self.repo)
        self.assertTrue(c['ok'] and c['force'], c)
        self.assertEqual(sorted(c['generated']), ['.playwright-mcp/', 'run.log'])

    def test_changed_tracked_file_keeps_the_worktree(self):
        with open(os.path.join(self.repo, 'a.txt'), 'a') as f:
            f.write('b\n')
        c = gc.check(self.repo)
        self.assertFalse(c['ok'])
        self.assertIn('a.txt', c['reason'])

    def test_untracked_ordinary_file_keeps_the_worktree(self):
        open(os.path.join(self.repo, 'notes.md'), 'w').close()
        c = gc.check(self.repo)
        self.assertFalse(c['ok'])
        self.assertIn('notes.md', c['reason'])

    def test_commit_on_no_branch_keeps_the_worktree(self):
        git(self.repo, 'checkout', '-q', '--detach')
        self.assertTrue(gc.check(self.repo)['ok'])  # ブランチの頭と同じ commit なら、外れていても消してよい
        git(self.repo, 'commit', '-q', '--allow-empty', '-m', 'b')
        c = gc.check(self.repo)
        self.assertFalse(c['ok'])
        self.assertIn('どのブランチにも無い', c['reason'])
        git(self.repo, 'branch', 'kept')
        self.assertTrue(gc.check(self.repo)['ok'])

    def test_worktree_still_used_somewhere_is_kept(self):
        def broken(path):
            raise RuntimeError('down')
        for hooks, ok, word in (([lambda p: ''], True, ''), ([lambda p: '', lambda p: f'{p} の結果待ち'], False, '結果待ち'), ([broken], False, '見られない')):
            with mock.patch.object(coord.coord_common, '_layer_hooks', lambda name: hooks if name == 'WORKTREE_IN_USE' else []):
                c = gc.check(self.repo)
            self.assertEqual(c['ok'], ok)
            self.assertIn(word, c['reason'])

    def test_layer_can_add_generated_patterns(self):
        open(os.path.join(self.repo, 'notes.md'), 'w').close()
        with mock.patch.object(gc.layers, 'value', lambda k: ['notes.md'] if k == 'worktree_generated' else None):
            self.assertTrue(gc.check(self.repo)['ok'])

    def test_unreadable_path_is_not_removed(self):
        c = gc.check(os.path.join(self.repo, 'missing'))
        self.assertFalse(c['ok'])

    def test_remove_passes_force_and_reports_runtime_failure(self):
        open(os.path.join(self.repo, 'run.log'), 'w').close()
        seen = []
        ok, note = gc.remove({}, self.repo, remover=lambda cfg, p, force: (seen.append((p, force)), (True, None))[1])
        self.assertTrue(ok)
        self.assertEqual(seen, [(self.repo, True)])
        ok, note = gc.remove({}, self.repo, remover=lambda cfg, p, force: (False, 'hook failed'))
        self.assertFalse(ok)
        self.assertIn('hook failed', note)


ROWS = [{'path': '/w/coord', 'has_session': True, 'child_paths': ['/w/a', '/w/b', '/w/c', '/w/tool']},
        {'path': '/w/a', 'has_session': False}, {'path': '/w/b', 'has_session': True}, {'path': '/w/c', 'has_session': False},
        {'path': '/other/repo/a', 'has_session': False}]


class Candidates(unittest.TestCase):
    def test_only_coordinator_children_without_card_or_session(self):
        # b はセッションがある・c はカードがある・tool は担当でない worktree ・ほかのリポジトリの同じ名前 a は窓口の下でない
        self.assertEqual(gc.candidates(ROWS, '/w/coord', cards={'c'}, tools={'tool'}), [('a', '/w/a')])

    def test_no_coordinator_row_means_nothing(self):
        self.assertEqual(gc.candidates(ROWS, '/w/none', cards=set()), [])


class ArchiveRemovesWorktree(unittest.TestCase):
    def test_archive_removes_the_archived_childs_worktree_and_reports_kept_ones(self):
        cfg = {'coordinator_worktree': '/w/coord'}
        calls = []

        def fake_remove(c, path, run=None, remover=None):
            calls.append(path)
            return (False, '書き換えが残っている: M x.py') if path == '/w/c' else (True, '消した')
        out = io.StringIO()
        with mock.patch.object(coord, 'runtime_worktrees', return_value=ROWS), \
                mock.patch.object(coord.coord_worktree_gc, 'remove', side_effect=fake_remove), contextlib.redirect_stdout(out):
            removed, kept = coord.remove_child_worktrees(['a', 'c', 'zzz'], cfg)
        self.assertEqual(calls, ['/w/a', '/w/c'])
        self.assertEqual(removed, ['a'])
        self.assertEqual(kept, [('c', '書き換えが残っている: M x.py')])
        self.assertIn('c の worktree を残した', out.getvalue())

    def test_unreadable_list_does_not_stop_archive(self):
        out = io.StringIO()
        with mock.patch.object(coord, 'runtime_worktrees', side_effect=RuntimeError('down')), contextlib.redirect_stdout(out):
            self.assertEqual(coord.remove_child_worktrees(['a'], {}), ([], []))
        self.assertIn('worktree gc --apply', out.getvalue())


class GcCommand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'children': [{'key': 'c'}]}, f)
        for p in (mock.patch.object(coord, 'STATE', self.state),
                  mock.patch.object(coord, 'load_config', return_value={'coordinator_worktree': '/w/coord', 'tool_worktrees': ['tool']}),
                  mock.patch.object(coord, 'runtime_worktrees', return_value=ROWS)):
            p.start()
            self.addCleanup(p.stop)

    def run_gc(self, apply):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = coord.worktree_gc(argparse.Namespace(apply=apply, names=[]))
        return r, out.getvalue()

    def test_dry_run_counts_and_does_not_remove(self):
        with mock.patch.object(coord.coord_worktree_gc, 'check', return_value={'ok': True, 'force': False, 'reason': '', 'generated': []}), \
                mock.patch.object(coord.coord_worktree_gc, 'remove') as rm:
            r, out = self.run_gc(False)
        rm.assert_not_called()
        self.assertEqual(r['found'], ['a'])
        self.assertEqual(r['removed'], [])
        self.assertIn('worktree gc --apply', out)

    def test_apply_removes_and_keeps_changed(self):
        with mock.patch.object(coord.coord_worktree_gc, 'remove', return_value=(False, '書き換えが残っている: ?? n.md')):
            r, _ = self.run_gc(True)
        self.assertEqual(r['kept'], [['a', '書き換えが残っている: ?? n.md']])
        with mock.patch.object(coord.coord_worktree_gc, 'remove', return_value=(True, '消した')):
            r, _ = self.run_gc(True)
        self.assertEqual(r['removed'], ['a'])


if __name__ == '__main__':
    unittest.main()
