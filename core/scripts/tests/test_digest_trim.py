"""窓口に届く通知の絞り込みのテスト: 待ちのチケットに関係のない返し・監査役の受け持ちの点検は、窓口への通知にしない"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402

NOW = time.mktime(time.strptime('2015-04-08 16:00:01', '%Y-%m-%d %H:%M:%S'))


class WaitingResultBack(unittest.TestCase):
    def test_only_returns_naming_the_item(self):
        state = {'todo_waiting': [{'id': 'item-a', 'child': 'child-a', 'title': '週ごとの集計表の色分け', 'waiting_since': '2015-04-08 11:00:01'}]}
        other = {'id': 'ev1', 'kind': 'child_flag', 'child': 'child-a', 'at': '2015-04-08 14:00:01', 'subject': 'item-b の下書きを出した'}
        self.assertIsNone(sync_live.waiting_result_notification(state, {}, NOW, events=[other]))
        hit = dict(other, id='ev2', subject='item-a の色を直した')
        self.assertIn('item-a', sync_live.waiting_result_notification(state, {}, NOW, events=[other, hit])[1])
        by_title = dict(other, id='ev3', subject='週ごとの集計表の色分けを見直した')
        self.assertIsNotNone(sync_live.waiting_result_notification(state, {}, NOW, events=[by_title]))


class AuditorChecks(unittest.TestCase):
    def test_auditor_check_not_in_coordinator_digest(self):
        state = {'scheduled_checks': [{'id': 'chk-a', 'due': '2015-04-08 15:00', 'owner': 'auditor-a', 'what': 'x'},
                                      {'id': 'chk-b', 'due': '2015-04-08 15:00', 'owner': '窓口', 'what': 'y'}]}
        with mock.patch.object(sync_live, 'auditor_name', return_value='auditor-a'):
            out = sync_live.due_notifications(state, {}, NOW, '2015-04-08 16:00')
        subjects = [s for s, _ in out]
        self.assertIn('CHECK chk-b', subjects)
        self.assertNotIn('CHECK chk-a', subjects)


if __name__ == '__main__':
    unittest.main()
