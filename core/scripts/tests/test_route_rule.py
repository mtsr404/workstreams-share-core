"""送り先の決まり (coord_route_rule): 作業中の担当があなた待ち・届いていない依頼・高のチケットを持つときだけ注意し、
注意を残した行を夜の整理が日ごとに数える"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_route_rule as rr  # noqa: E402

STATE = {'todo': [{'id': 'kou-1', 'child': 'child-a', 'revised_at': '2031-01-02 03:04:05'},
                  {'id': 'otsu-1', 'child': 'child-a'}, {'id': 'hei-1', 'child': 'child-b'}]}
WORKING = {'child-a': {'working': True}, 'child-b': {'working': True}}


class RouteRule(unittest.TestCase):
    def test_idle_child_is_never_warned(self):
        self.assertIsNone(rr.check('child-a', STATE, [], [{'id': 'd1', 'child': 'child-a'}], {'child-a': {'working': False}}, [{'x': 1}], {}))

    def test_working_child_without_waits_is_not_warned(self):
        self.assertIsNone(rr.check('child-b', STATE, [], [], WORKING, [], {}))

    def test_comment_not_yet_redone_and_unmarked_decision_count_as_waiting(self):
        answers = [{'question_id': 'kou-1', 'note': '直して', 'at': '2031-01-03 03:04:05'},
                   {'question_id': 'otsu-1', 'choices': ['作る'], 'note': '', 'at': '2031-01-03 03:04:05'}]
        decisions = [{'id': 'd1', 'child': 'child-a'}, {'id': 'd2', 'child': 'child-a', 'mark': {'kind': 'in'}}]
        hit = rr.check('child-a', STATE, answers, decisions, WORKING, [], {})
        self.assertEqual(hit['waiting'], ['kou-1', 'd1'])
        # 直した後のコメントは待ちに数えない
        self.assertEqual(rr.owner_waiting('child-a', STATE, [{'question_id': 'kou-1', 'note': '直して', 'at': '2031-01-01 03:04:05'}], []), [])

    def test_outbox_and_high_items_warn(self):
        self.assertEqual(rr.check('child-b', STATE, [], [], WORKING, [{'body': 'x'}], {})['outbox'], 1)
        hit = rr.check('child-b', STATE, [], [], WORKING, [], {'hei-1': {'level': 'high'}, 'kou-1': {'level': 'high'}})
        self.assertEqual(hit['high'], ['hei-1'])
        self.assertIn('高のチケット 1 件 (hei-1)', rr.warning_text('child-b', hit))
        self.assertIn('同じファイルを書き換えて分けると衝突する直し', rr.warning_text('child-b', hit))

    def test_night_counts_the_day(self):
        with tempfile.TemporaryDirectory() as d:
            hit = {'waiting': ['a'], 'outbox': 0, 'high': []}
            rr.record(d, 'child-a', hit, now='2031-01-02 03:04:05')
            rr.record(d, 'child-a', hit, now='2031-01-02 04:04:05')
            rr.record(d, 'child-b', hit, now='2031-01-03 03:04:05')
            self.assertEqual(rr.day_count(d, '2031-01-02'), (2, {'child-a': 2}))
            self.assertEqual(rr.day_count(os.path.join(d, 'none'), '2031-01-02'), (0, {}))


if __name__ == '__main__':
    unittest.main()
