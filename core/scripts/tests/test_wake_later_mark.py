"""決定の later の記録 (coord_wake.later_marks)"""
import inspect
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_wake as cw  # noqa: E402

NOW = time.mktime((2031, 3, 5, 15, 0, 0, 0, 0, -1))
DEC = [{'id': 'd901-child-a', 'child': 'child-a', 'mark': {'kind': 'later', 'when': '2031-03-08 10:00'}},
       {'id': 'd902-child-a', 'child': 'child-a', 'mark': {'kind': 'later', 'when': '2031-03-02 10:00'}},
       {'id': 'd903-child-b', 'child': 'child-b', 'mark': {'kind': 'later', 'when': '2031-03-10 10:00'}}]


class LaterMark(unittest.TestCase):
    def test_future_later_counts(self):
        rows = cw.later_marks('child-a', NOW, DEC)
        self.assertEqual([r['id'] for r in rows], ['d901-child-a'])

    def test_past_or_other_child_does_not(self):
        self.assertEqual(cw.later_marks('nobody', NOW, DEC), [])
        self.assertEqual(cw.later_marks('child-a', time.mktime((2031, 3, 9, 0, 0, 0, 0, 0, -1)), DEC), [])

    def test_wired_in_may_stop(self):
        self.assertIn('later_marks(child)', inspect.getsource(cw.may_stop))



class OtherPartyApproval(unittest.TestCase):
    """止まる前の検査: 社外の人の「承認」待ちを、窓口の承認待ちと読まない (窓口か本人を待つときだけ窓口待ち)"""

    def test_other_party_approval_is_not_coordinator(self):
        for text in ('取引先の担当者さんの承認を待っている', '先方の承認が届いたら続ける', 'CI の結果を待つ'):
            self.assertTrue(cw.names_wait_other(text), text)

    def test_coordinator_or_owner_approval_is_not_other(self):
        for text in ('本人の承認を待っている', '窓口の答えを待つ', '承認を待つ'):
            self.assertIsNone(cw.names_wait_other(text), text)


if __name__ == '__main__':
    unittest.main()
