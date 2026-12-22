"""受付の記録に書く種類は、どれも coord_events.kinds() にあること (無い種類を書くと send --interrupt が知らない種類として落ち、急ぎの割り込みを送れない)"""
import glob
import os
import re
import sys
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_events  # noqa: E402

CALL = re.compile(r"\b(?:coord_events|ev)\.add\(\s*'([a-z_]+)'")


class Kinds(unittest.TestCase):
    def test_every_written_kind_is_known(self):
        used = set()
        for path in glob.glob(os.path.join(TEMPLATE, '*.py')) + glob.glob(os.path.join(TEMPLATE, 'dashboard', '*.py')):
            with open(path, encoding='utf-8') as f:
                used |= set(CALL.findall(f.read()))
        self.assertTrue(used)
        self.assertEqual(sorted(used - set(coord_events.kinds())), [])


if __name__ == '__main__':
    unittest.main()
