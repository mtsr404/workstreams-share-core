"""承認の時点 (coord_checkpoints.moments_of) のコアの形: approval の欄があれば欄だけで決め、無ければプロジェクトの当て方に
題と決めること (引用の「」の中を除く) を渡す。プロジェクトの値とアダプターは試しのものに差し替える"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_checkpoints as cp  # noqa: E402


class Moments(unittest.TestCase):
    def setUp(self):
        self.seen = []

        def guess(item, head):
            self.seen.append(head)
            return ['出す前'] if '出す' in head else []
        for name, value in (('approval_moments', {'send': ('送る前',)}), ('moment_guesses', (guess,))):
            p = mock.patch.object(cp, name, lambda value=value: value)
            p.start()
            self.addCleanup(p.stop)

    def test_field_decides_without_guessing(self):
        self.assertEqual(cp.moments_of({'approval': ['send', 'plan'], 'title': '出す'}), ['送る前'])
        self.assertEqual(self.seen, [])

    def test_guess_reads_title_and_decide_without_quotes(self):
        self.assertEqual(cp.moments_of({'title': '「出す」と書いた件', 'decide': 'どうするか'}), [])
        self.assertEqual(cp.moments_of({'title': '外に出すか'}), ['出す前'])
        self.assertNotIn('「', self.seen[0])

    def test_general_kinds_without_project(self):
        self.assertTrue(set(cp.GENERAL_APPROVALS) <= set(cp.approvals()))


if __name__ == '__main__':
    unittest.main()
