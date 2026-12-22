"""時刻で動く 2 つの監視のテスト。本人の作業を約束の時刻が来たら一覧に出す監視と、本人の答えが処理されずに残っていないかを見る監視。
どちらも点検表を流す決まった時点を待たずに、時刻が来たら通知する"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402

T0 = time.mktime(time.strptime('2015-03-24 15:05', '%Y-%m-%d %H:%M'))


class OwnerWorkDue(unittest.TestCase):
    def state(self, todo=()):
        return {'todo': list(todo), 'ledger': {'human': [
            {'id': 'count-paper', 'what': '本人が紙の表の色を数える', 'show_at': '2015-03-24 13:00'},
            {'id': 'late-count', 'what': '後で数える分', 'show_at': '2015-03-24 17:00'},
            {'id': 'undated', 'what': 'いつ数えるか決めていない分'}]}}

    def test_past_promise_and_missing_time_are_due_until_listed(self):
        due = cc.owner_work_due(self.state(), '2015-03-24 15:05', {}, [])
        self.assertEqual([r['id'] for r, _ in due], ['count-paper', 'undated'])
        listed = self.state([{'id': 'item-k', 'ledger_row': 'count-paper'}])
        self.assertEqual([r['id'] for r, _ in cc.owner_work_due(listed, '2015-03-24 15:05', {}, [])], ['undated'])

    def test_lowered_and_closed_items_do_not_count_as_shown(self):
        # 下げたチケットと閉じたチケットは本人の目に入らないので、一覧に出したことに数えない
        listed = self.state([{'id': 'item-k', 'ledger_row': 'count-paper'}])
        due = cc.owner_work_due(listed, '2015-03-24 15:05', {'item-k': {'at': '2015-03-24 13:00:01'}}, [])
        self.assertIn('count-paper', [r['id'] for r, _ in due])
        self.assertEqual([r['id'] for r, _ in cc.owner_work_due(listed, '2015-03-24 15:05', {'item-k': {'at': '1', 'until': '2015-03-24 14:00:01'}}, [])], ['undated'])
        closed = self.state([{'id': 'item-k', 'ledger_row': 'count-paper', 'status': 'closed'}])
        self.assertIn('count-paper', [r['id'] for r, _ in cc.owner_work_due(closed, '2015-03-24 15:05', {}, [])])
        self.assertNotIn('count-paper', [r['id'] for r, _ in cc.owner_work_due(closed, '2015-03-24 15:05', {}, [{'question_id': 'item-k'}])])

    def test_notification_renotifies_every_30_minutes_or_when_it_grows(self):
        notified = {}
        out = sync_live.owner_work_notification(self.state(), [], notified, T0, '2015-03-24 15:05')
        self.assertEqual(out[0][0], 'OWNER-WORK-DUE 2 件')
        self.assertEqual(sync_live.owner_work_notification(self.state(), [], notified, T0 + 600, '2015-03-24 15:15'), [])
        self.assertEqual(len(sync_live.owner_work_notification(self.state(), [], notified, T0 + 1900, '2015-03-24 15:36')), 1)
        out = sync_live.owner_work_notification(self.state(), [], notified, T0 + 1900 + 60, '2015-03-24 17:01')  # 17 時の分が加わって件数が増えた
        self.assertEqual(out[0][0], 'OWNER-WORK-DUE 3 件')


class AnswerPending(unittest.TestCase):
    ANSWERS = [{'question_id': 'item-old', 'at': '2015-03-24 13:00:01', 'processed_at': '2015-03-24 13:00:02'},
               {'question_id': 'item-wait', 'at': '2015-03-24 14:00:01', 'choices': ['濃い色']},
               {'question_id': 'item-fresh', 'at': '2015-03-24 15:00:01'}]

    def test_unprocessed_for_10_minutes(self):
        self.assertEqual([i for i, _ in cc.answers_pending(self.ANSWERS, T0)], [1])
        out = sync_live.owner_work_notification({}, self.ANSWERS, {}, T0, '2015-03-24 15:05')
        self.assertEqual(out[0][0], 'ANSWER-PENDING-DUE 1 件')
        self.assertIn('item-wait', out[0][1])


class LedgerCommand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'todo_drafts': [], 'questions': [], 'ledger': {'human': [], 'unassigned': [{'id': 'row-q', 'what': '色の見本'}]}}, f)
        for name, value in (('STATE', self.state), ('DASH', tmp.name)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)

    def call(self, fn, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                fn(argparse.Namespace(**kw))
            except SystemExit as e:
                return e.code, out.getvalue() + err.getvalue()
        return 0, out.getvalue()

    def test_owner_work_rows_need_a_promised_time(self):
        base = dict(section='human', id='row-p', what='本人が紙の表を数える', from_='色の相談', needs='本人', status='待ち', revisit=None)
        code, msg = self.call(coord.ledger_add, **base, show_at=None)
        self.assertNotEqual(code, 0)
        self.assertIn('--show-at', msg)
        self.assertEqual(self.call(coord.ledger_add, **base, show_at='2015-03-25 10:00')[0], 0)
        moved = dict(row_id='row-q', section=None, status=None, needs=None, what=None, revisit=None, to_section='human')
        self.assertNotEqual(self.call(coord.ledger_set, **moved, show_at=None)[0], 0)
        self.assertEqual(self.call(coord.ledger_set, **moved, show_at='2015-03-25 11:00')[0], 0)


if __name__ == '__main__':
    unittest.main()
