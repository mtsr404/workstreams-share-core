"""coord.py resume の 2b (窓口の下の worktree と config.json の children の突き合わせ) のテスト。
担当でない worktree (config.json の tool_worktrees。例: 順番の確保専用の worktree) は、毎回「config.json に無い」「セッションが無い」で要対応に出ていた"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402


def me(*names):
    return {'path': '/w/coord', 'child_paths': [f'/w/{n}' for n in names]}


class WorktreeMatch(unittest.TestCase):
    def setUp(self):
        self.byname = {'child-a': {'has_session': True}, 'turn-place': {'has_session': False},
                       'stray': {'has_session': False}, 'old-child': {'has_session': False}}

    def test_tool_worktree_is_not_reported(self):
        cfg = {'children': {'child-a': 's-a'}, 'tool_worktrees': ['turn-place']}
        kids, missing, left, idle, tools = coord.child_worktree_match(cfg, me('child-a', 'turn-place'), self.byname, set())
        self.assertEqual((kids, missing, idle, tools), (['child-a'], [], [], ['turn-place']))

    def test_without_the_setting_it_is_still_reported(self):
        cfg = {'children': {'child-a': 's-a'}}
        _, missing, _, idle, tools = coord.child_worktree_match(cfg, me('child-a', 'turn-place'), self.byname, set())
        self.assertEqual((missing, idle, tools), (['turn-place'], ['turn-place'], []))

    def test_other_unknown_and_archived_places_keep_their_handling(self):
        cfg = {'children': {'child-a': 's-a'}, 'tool_worktrees': ['turn-place']}
        _, missing, left, idle, _ = coord.child_worktree_match(cfg, me('child-a', 'turn-place', 'stray', 'old-child'), self.byname, {'old-child'})
        self.assertEqual((missing, left, idle), (['stray'], ['old-child'], ['stray']))

    def test_a_registered_child_with_the_same_name_is_still_a_child(self):
        """tool_worktrees に書いた名前でも、children にあれば担当として突き合わせる (書き違いで担当が監視から消えない)"""
        cfg = {'children': {'turn-place': 's-t'}, 'tool_worktrees': ['turn-place']}
        kids, _, _, idle, tools = coord.child_worktree_match(cfg, me('turn-place'), self.byname, set())
        self.assertEqual((kids, idle, tools), (['turn-place'], ['turn-place'], []))


if __name__ == '__main__':
    unittest.main()
