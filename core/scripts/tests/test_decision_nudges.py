"""扱いの記録 (mark) の無いまま 24 時間を過ぎた決定を持つ担当だけに、見回りが通知を送る (coord_common.decision_nudges)。
同じ担当へは 20 時間あけ、本人がその担当と 30 分以内に話していれば送らない。扱いを記録した決定・今いない担当の決定は数えない"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402

NOW = time.mktime(time.strptime('2015-03-30 10:00:09', '%Y-%m-%d %H:%M:%S'))
CH = [{'key': 'kid-p'}, {'key': 'kid-q'}]
STALE = '2015-03-29 10:00:01'  # NOW より 24 時間と 8 秒前
FRESH = '2015-03-30 10:00:02'  # NOW より 7 秒前


class DecisionNudges(unittest.TestCase):
    def test_only_the_stale_unmarked_decision_is_listed(self):
        d = [{'id': 'dec-1', 'child': 'kid-p', 'relayed_at': STALE}, {'id': 'dec-2', 'child': 'kid-p', 'relayed_at': FRESH}]
        self.assertEqual(cc.decision_nudges(d, CH, [], {}, NOW), {'kid-p': ['dec-1']})

    def test_marked_decision_and_absent_child_are_left_out(self):
        d = [{'id': 'dec-1', 'child': 'kid-p', 'relayed_at': STALE, 'mark': {'kind': 'none'}},
             {'id': 'dec-3', 'child': 'kid-gone', 'relayed_at': STALE}]
        self.assertEqual(cc.decision_nudges(d, CH, [], {}, NOW), {})

    def test_child_nudged_within_the_gap_is_left_out(self):
        d = [{'id': 'dec-1', 'child': 'kid-p', 'relayed_at': STALE}]
        self.assertEqual(cc.decision_nudges(d, CH, [], {'kid-p': NOW - 2 * 3600}, NOW), {})
        self.assertEqual(cc.decision_nudges(d, CH, [], {'kid-p': NOW - 22 * 3600}, NOW), {'kid-p': ['dec-1']})

    def test_child_the_owner_is_talking_to_is_left_out(self):
        d = [{'id': 'dec-1', 'child': 'kid-p', 'relayed_at': STALE}, {'id': 'dec-4', 'child': 'kid-q', 'relayed_at': STALE}]
        ev = [{'kind': 'owner_child_chat', 'child': 'kid-p', 'at': '2015-03-30 10:00:05'}]
        self.assertEqual(cc.decision_nudges(d, CH, ev, {}, NOW), {'kid-q': ['dec-4']})


if __name__ == '__main__':
    unittest.main()
