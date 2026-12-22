"""決定を入れた場所が git に残るファイルかの見分け。別の PC のパスを渡されても、git を呼んで待たされない"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_movers  # noqa: E402,F401  (スクリプトのフォルダを読み込めるようにする)
import coord_decisions as cd  # noqa: E402


class InGit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)
        self.repo = os.path.join(self.root, 'r')
        subprocess.run(['git', 'init', '-q', self.repo], check=True)
        with open(os.path.join(self.repo, '.gitignore'), 'w', encoding='utf-8') as f:
            f.write('out/\n')

    def test_path_outside_any_repository_does_not_run_git(self):
        with mock.patch.object(cd.subprocess, 'run', side_effect=AssertionError('git を呼んだ')):
            self.assertFalse(cd.in_git(os.path.join(self.root, 'other/pc/a.md:3'), self.repo))
            self.assertFalse(cd.in_git('/no-such-home/x/a.md:3', self.repo))

    def test_files_in_a_repository_are_told_apart_as_before(self):
        self.assertTrue(cd.in_git(os.path.join(self.repo, 'docs/new/a.md:3'), self.root))  # まだ無いフォルダでも
        self.assertFalse(cd.in_git(os.path.join(self.repo, 'out/a.md:3'), self.root))
        self.assertTrue(cd.in_git('docs/a.md:3', self.repo))


if __name__ == '__main__':
    unittest.main()
