"""near_same: 題・決めることの #番号の集まりが両方にあって違えば、文がほとんど同じでも同じとみなさない。
同じ担当の「PR #A を入れるか」と「PR #B を入れるか」を同じとみなし、後から出した 1 枚が前の 1 枚を閉じていた"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_publish import ItemCommands  # noqa: E402


def item(title, decide='棚に並べるか'):
    return {'title': title, 'decide': decide}


class NearSameNumbers(unittest.TestCase):
    def test_different_numbers_are_not_the_same(self):
        self.assertFalse(cc.near_same(item('PR #101 を棚に並べるか'), item('PR #102 を棚に並べるか')))

    def test_same_numbers_are_the_same(self):
        self.assertTrue(cc.near_same(item('PR #101 を棚に並べるか'), item('PR #101 を棚に並べるか (直した版)')))

    def test_number_in_decide_counts(self):
        a = {'title': '棚に並べるか', 'decide': 'PR #101 を並べるか'}
        b = {'title': '棚に並べるか', 'decide': 'PR #102 を並べるか'}
        self.assertFalse(cc.near_same(a, b))

    def test_number_on_one_side_only_falls_back_to_the_text(self):
        # 片方にしか番号が無ければ、今までどおり文の近さで決める
        self.assertTrue(cc.near_same(item('PR #101 を棚に並べるか'), item('PR を棚に並べるか', decide='棚に並べるか')))
        self.assertFalse(cc.near_same(item('PR #101 を棚に並べるか', decide='色を決めるか'), item('掲示板の膜を貼るか', decide='膜を貼るか')))

    def test_same_set_in_a_different_order_is_the_same(self):
        self.assertTrue(cc.near_same(item('PR #101 と #102 を棚に並べるか'), item('PR #102 と #101 を棚に並べるか')))


class PublishKeepsTheOtherNumber(ItemCommands, unittest.TestCase):
    def test_item_for_another_number_does_not_close_the_first(self):
        self.assertEqual(self.add(id='shelf-a', title='PR #101 を棚に並べるか', decide='PR #101 を棚に並べるか')[0], 0)
        self.assertEqual(self.publish('shelf-a')[0], 0)
        code, out = self.add(id='shelf-b', title='PR #102 を棚に並べるか', decide='PR #102 を棚に並べるか', new_task='102 を棚に並べる')
        self.assertEqual(code, 0, out)
        code, out = self.publish('shelf-b')
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(t['id'] for t in self.read()['todo']), ['shelf-a', 'shelf-b'])


if __name__ == '__main__':
    unittest.main()
