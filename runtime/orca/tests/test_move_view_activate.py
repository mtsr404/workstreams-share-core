"""実行環境のアダプター Orca: 本人の画面をある worktree へ移す処理 (move_view_to_worktree) が、Orca の CLI の
worktree activate だけで移し、 worktree の中のファイルを開いて移った形にしないこと (CLI の打ち方と答えの読み方)"""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402

impl = layers.impl('runtime')


class FakeOrca:
    """Orca の CLI の代わり。worktree show --worktree active の答えは、呼んだプロセスの cwd の worktree であって、
    本人が画面で見ている worktree ではない。その答え方をまねて、いつも決まった worktree を返す"""

    def __init__(self, active='/w/front-desk', activate_ok=True):
        self.active, self.activate_ok, self.calls = active, activate_ok, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ('worktree', 'show'):
            return {'ok': True, 'result': {'worktree': {'path': self.active}}}
        if args[:2] == ('worktree', 'activate'):
            return {'ok': self.activate_ok}
        return {'ok': True}


class MoveView(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.wt = os.path.join(self.dir, 'job-b')
        os.makedirs(self.wt)
        open(os.path.join(self.wt, 'NOTES.txt'), 'w').close()  # 開いてはいけない、 worktree の中のファイル

    def opened_files(self, orca):
        return [c for c in orca.calls if c[:2] == ('file', 'open')]

    def test_always_activates_even_when_active_reads_the_same_worktree(self):
        # active の答えは本人の画面を表さないので、移す先と同じ値でも比べずに activate を打つ
        orca = FakeOrca(active=self.wt)
        self.assertEqual(impl.move_view_to_worktree(orca, self.wt, f'path:{self.wt}'), 'activate')
        self.assertIn(('worktree', 'activate', '--worktree', f'path:{self.wt}'), orca.calls)

    def test_does_not_rely_on_active(self):
        orca = FakeOrca()
        impl.move_view_to_worktree(orca, self.wt, f'path:{self.wt}')
        self.assertEqual([c for c in orca.calls if c[:2] == ('worktree', 'show')], [])

    def test_never_opens_a_file_even_when_activate_fails(self):
        orca = FakeOrca(activate_ok=False)
        self.assertEqual(impl.move_view_to_worktree(orca, self.wt, f'path:{self.wt}'), 'activate-failed')
        self.assertEqual(self.opened_files(orca), [])


if __name__ == '__main__':
    unittest.main()
