"""config の quiet_children = {担当: 理由} に挙げた担当には、窓口のスクリプトが関わらない。再開させる・催促する・手が空いたと通知する・閉じる候補に挙げる、のどれもしない"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402
import sync_live  # noqa: E402

NOW = 1_000_000.0
OLD_MS = (NOW - 4 * 3600) * 1000
CONFIG = {'children': {'child-a': 'sid-a', 'child-q': 'sid-q'}, 'quiet_children': {'child-q': '別の窓口が受け持つ'}}


class OwnerDirect(unittest.TestCase):
    def test_idle_states_leave_out_quiet_child(self):
        live = {k: {'working': False, 'last_at_ms': OLD_MS, 'last_text': '色見本の返事待ち'} for k in ('child-a', 'child-q')}
        states = coord_common.child_states(CONFIG, live, NOW, tail_of=lambda k: None)
        self.assertIn('child-a', states)
        self.assertNotIn('child-q', states)

    def test_close_candidates_leave_out_quiet_child(self):
        s = {'children': [{'key': k, 'phase': 'done', 'stage': '凡例を出し終えた'} for k in ('child-a', 'child-q')], 'todo': [], 'scheduled_checks': []}
        live = {k: {'working': False, 'last_at_ms': OLD_MS} for k in ('child-a', 'child-q')}
        with mock.patch.object(coord_common, 'load_config', return_value=CONFIG):
            self.assertEqual(coord_common.close_candidates(s, live, NOW), ['child-a'])

    def test_wake_and_shape_see_only_watched_children(self):
        watched = sync_live.watched_config(CONFIG)
        self.assertEqual(set(watched['children']), {'child-a'})
        self.assertEqual(set(CONFIG['children']), {'child-a', 'child-q'})  # 元の config は変えない

    def test_no_key_means_everyone_watched(self):
        self.assertEqual(set(sync_live.watched_config({'children': {'child-b': 1}})['children']), {'child-b'})


if __name__ == '__main__':
    unittest.main()
