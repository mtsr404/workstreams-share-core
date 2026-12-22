"""発言の行き先が d<番号>-<担当> の形のとき (coord_owner_words.decision_closed)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_owner_words as ow  # noqa: E402

DEC = [{'id': 'd901-child-a', 'mark': {'kind': 'in'}},
       {'id': 'd902-child-a', 'mark': {'kind': 'none', 'reason': '操作の依頼'}},
       {'id': 'd903-child-b', 'mark': {'kind': 'later', 'when': '2031-03-08 10:00'}},
       {'id': 'd904-x', 'mark': None}]


class DecisionRef(unittest.TestCase):
    def test_marked_in_is_closed(self):
        self.assertIs(ow.ref_closed('d901-child-a', {}, decisions=DEC), True)

    def test_marked_none_is_closed(self):
        self.assertIs(ow.ref_closed('d902-child-a', {}, decisions=DEC), True)

    def test_later_is_open(self):
        self.assertIs(ow.ref_closed('d903-child-b', {}, decisions=DEC), False)

    def test_unmarked_is_open(self):
        self.assertIs(ow.ref_closed('d904-x', {}, decisions=DEC), False)

    def test_unknown_is_none(self):
        self.assertIsNone(ow.ref_closed('d999-nobody', {}, decisions=DEC))


if __name__ == '__main__':
    unittest.main()
