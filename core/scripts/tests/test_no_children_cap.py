"""担当の人数に一律の上限を置かない。前は上限 (既定 15) を超えると、待つだけの担当を閉じる候補として並べ、
止まった作業の洗い出しが「上限以下になったら立てる」と担当を立てるのを先へ送っていた。
人数の上限は持ち主ごとの考え方なので、コアに一律の数を置かない (1 人の担当の手持ちの上限 child_load_max は別の話)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402


class NoChildrenCap(unittest.TestCase):
    def test_no_cap_on_the_number_of_children(self):
        for name in ('children_cap', 'children_over_cap', 'children_over_cap_note', 'CHILDREN_CAP_DEFAULT'):
            self.assertFalse(hasattr(coord_common, name), name)

    def test_patrol_and_child_add_do_not_read_a_cap(self):
        with open(coord.__file__, encoding='utf-8') as f:
            self.assertNotIn('children_cap', f.read())


if __name__ == '__main__':
    unittest.main()
