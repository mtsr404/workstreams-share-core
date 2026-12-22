"""本人がダッシュボードで高・低を押したら、その場で一覧が並べ直る (次の公開まで待たない)"""
import json
import os
import sys
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_lower_priority import LowerApi  # noqa: E402  (coord-template を import の道に足す)
import coord  # noqa: E402
import coord_common  # noqa: E402


class PriorityResort(LowerApi):
    def setUp(self):
        super().setUp()
        d = os.path.dirname(self.state)
        self.priority = os.path.join(d, 'priority.json')
        for obj, name, value in ((coord_common, 'PRIORITY', self.priority), (coord, 'STATE', self.state), (coord, 'ANSWERS', self.answers)):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)

    def press(self, item_id, level):
        req = urllib.request.Request(self.base + '/api/priority', data=json.dumps({'id': item_id, 'level': level}).encode(), method='POST',
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status

    def order(self):
        with open(self.state) as f:
            return [t['id'] for t in json.load(f)['todo']]

    def test_high_moves_to_the_top_and_low_to_the_bottom_at_once(self):
        self.assertEqual(self.order(), ['item-a', 'item-b'])
        self.assertEqual(self.press('item-b', 'high'), 200)
        self.assertEqual(self.order(), ['item-b', 'item-a'])
        self.assertEqual(self.press('item-b', 'mid'), 200)
        self.assertEqual(self.press('item-a', 'low'), 200)
        self.assertEqual(self.order(), ['item-b', 'item-a'])


if __name__ == '__main__':
    unittest.main()
