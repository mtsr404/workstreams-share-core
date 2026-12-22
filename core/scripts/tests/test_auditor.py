"""監査役のスクリプト (new_audit_rows・AUDIT-DUE) のテスト"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402
import sync_live  # noqa: E402

STATE = {'todo': [{'id': 'item-b', 'coldread': {'at': '2015-03-15 09:20', 'kind': 'pass'}}],
         'questions': [{'id': 'item-a', 'coldread': {'at': '2015-03-14 09:20', 'kind': 'urgent'}}, {'id': 'item-c'}]}
ANSWERS = [{'question_id': 'item-b', 'at': '2015-03-15 13:00:01', 'note': '凡例の色はいくつ?'}, {'question_id': 'item-a', 'at': '2015-03-15 13:00:02', 'note': ''},
           {'question_id': 'item-a', 'at': '2015-03-14 13:00:01', 'note': '前の回の質問'}]


class NewRows(unittest.TestCase):
    def test_only_after_since(self):
        items, comments = coord_common.new_audit_rows(STATE, ANSWERS, '2015-03-15 00:00')
        self.assertEqual([t['id'] for t in items], ['item-b'])
        self.assertEqual([x['note'] for x in comments], ['凡例の色はいくつ?'])

    def test_same_minute_as_last_read_is_not_lost(self):
        items, _ = coord_common.new_audit_rows({'todo': [{'id': 'item-a', 'coldread': {'at': '2015-03-15 10:00:30'}}]}, [], '2015-03-15 10:00:05')
        self.assertEqual(len(items), 1)

    def test_revised_item_comes_back(self):
        state = {'todo': [{'id': 'item-a', 'coldread': {'at': '2015-03-14 10:00:01'}, 'revised_at': '2015-03-15 10:00:02'}]}
        self.assertEqual(len(coord_common.new_audit_rows(state, [], '2015-03-15 00:00')[0]), 1)

    def test_empty_since_reads_all(self):
        items, comments = coord_common.new_audit_rows(STATE, ANSWERS, '')
        self.assertEqual((len(items), len(comments)), (2, 2))


class Notification(unittest.TestCase):
    def test_hourly_only_with_new_rows(self):
        notified = {}
        subject, _ = sync_live.audit_notification(STATE, ANSWERS, '2015-03-15 00:00', notified, 1_000_000.0)
        self.assertEqual(subject, 'AUDIT-DUE 2 件')
        self.assertIsNone(sync_live.audit_notification(STATE, ANSWERS, '2015-03-15 00:00', notified, 1_000_060.0))
        self.assertIsNotNone(sync_live.audit_notification(STATE, ANSWERS, '2015-03-15 00:00', notified, 1_000_000.0 + sync_live.AUDIT_INTERVAL_S))

    def test_nothing_new_is_quiet(self):
        self.assertIsNone(sync_live.audit_notification(STATE, ANSWERS, '2015-03-16 00:00', {}, 1_000_000.0))


if __name__ == '__main__':
    unittest.main()
