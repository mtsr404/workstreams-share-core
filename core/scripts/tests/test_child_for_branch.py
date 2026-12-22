"""child_for_branch: ブランチの名前から、そのブランチを今使っている担当を引く (見回りが作業の記録にタスクの無い開いた PR を担当のタスクとして足すときに使う)。
担当の worktree は窓口の worktree と同じ親の下に並ぶ。どの担当も使っていないブランチは None"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class ChildForBranch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        for name, branch in (('hub-a', 'trunk'), ('helper-a', 'dev-a/legend-split')):
            wt = os.path.join(self.root, name)
            os.makedirs(wt)
            subprocess.run(['git', 'init', '-q', '-b', branch, wt], check=True)
        self.cfg = {'coordinator_worktree': os.path.join(self.root, 'hub-a'), 'children': {'helper-a': 's-a', 'helper-z': 's-z'}}

    def test_branch_owner_is_found(self):
        self.assertEqual(cc.child_for_branch('dev-a/legend-split', self.cfg), 'helper-a')

    def test_unknown_branch_is_none(self):
        self.assertIsNone(cc.child_for_branch('dev-a/scale-fix', self.cfg))


if __name__ == '__main__':
    unittest.main()
