"""本人の依頼に結ばれたタスクを 24 時間を超えて先へ送る決定は、窓口・担当が自分でしない (本人の一覧のチケットにして、本人のチケットを待つ形で持たせる)。
本人の依頼が本人の知らないうちに先送りされ続けないように、待つかどうかを窓口と担当だけで決めない"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402,F401
import coord_ledger_cmd as lc  # noqa: E402


class LongWait(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with open(os.path.join(tmp.name, 'requests.json'), 'w') as f:
            json.dump({'rows': [{'id': 'r-1', 'state': 'open', 'tasks': ['ledger:F-kou']},
                                {'id': 'r-2', 'state': 'done', 'tasks': ['ledger:F-otsu']}]}, f)
        p = mock.patch.object(lc._coord, 'DASH', tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.mktime(time.strptime('2031-01-02 03:17', '%Y-%m-%d %H:%M'))

    def err(self, rows, revisit, mover):
        return lc.long_wait_error(rows, revisit, mover, now_s=self.now)

    def test_more_than_a_day_on_a_requested_task_is_the_owners_call(self):
        self.assertIn('本人の一覧のチケット', self.err(['F-kou'], '2031-01-08 10:00', {'kind': 'event', 'name': '甲'}))
        self.assertIn('本人の一覧のチケット', self.err(['F-kou'], '2031-01-08 10:00', {'kind': 'child', 'name': 'kid'}))

    def test_short_waits_owner_items_and_untied_tasks_pass(self):
        self.assertIsNone(self.err(['F-kou'], '2031-01-03 02:00', {'kind': 'child', 'name': 'kid'}))  # 24 時間以内
        self.assertIsNone(self.err(['F-kou'], '2031-01-08 10:00', {'kind': 'owner', 'name': 'item-a'}))  # 本人のチケットを待つ
        self.assertIsNone(self.err(['F-otsu'], '2031-01-08 10:00', {'kind': 'coord'}))  # 閉じた依頼
        self.assertIsNone(self.err(['F-hei'], '2031-01-08 10:00', {'kind': 'coord'}))  # 依頼に結ばれていない


if __name__ == '__main__':
    unittest.main()
