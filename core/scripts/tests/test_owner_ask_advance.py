"""本人の指摘を追うタスクのうち、まだのものを、タスクができた後の出来事 (本人の答え・渡した記録・担当の報告や連絡) で作業中へ進める。
窓口のチャットから再開させたタスクは動かさない。OWNER-ASK-DUE の通知は、30 分を過ぎたまだのタスクを古い順に先へ並べ、見直しの時刻を過ぎた作業中のタスクは数だけ添える"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402

ANSWER_AT = '2015-03-17 09:20'  # 本人がチケットに答えた時刻
ITEMS = {'q-frame': {'id': 'q-frame', 'child': 'kid-r'}}


def row(id_, source, added='2015-03-17 09:10', status=cc.OWNER_ASK_NOT_STARTED, **kw):
    return {'id': id_, 'what': f'{id_} の指摘', 'from': source, 'status': status, 'added_at': added, **kw}


class Event(unittest.TestCase):
    def event(self, r, answers=(), reports=None, inbox=None):
        return cc.owner_ask_event(r, ITEMS, list(answers), reports or {}, inbox or {})

    def test_owner_answer_after_the_row(self):
        r = row('ask-c', 'relay q-frame')
        answers = [{'question_id': 'q-frame', 'at': '2015-03-17 09:00:02', 'choices': ['案 1']},  # タスクができる前の答えは数えない
                   {'question_id': 'q-frame', 'at': ANSWER_AT + ':00', 'choices': ['案 2 で構築し直す']}]
        self.assertEqual(self.event(r, answers), f'作業中: {ANSWER_AT[5:]} 本人が q-frame に答えた (案 2 で構築し直す)')

    def test_relayed_and_child_report_and_message(self):
        r = row('ask-c', 'relay q-frame')
        relayed = [{'question_id': 'q-frame', 'at': '2015-03-17 09:00:01', 'relayed_at': '2015-03-17 10:00:01', 'relayed_to': ['kid-r']}]
        self.assertIn('kid-r へ渡した', self.event(r, relayed))
        self.assertIn('kid-r から報告「枠を引き始めた」', self.event(r, reports={'kid-r': [{'at': '2015-03-17 09:15', 'text': '枠を引き始めた'}]}))
        # 出来事が 2 つあれば、早いほう (報告) の時刻を書く
        report_at = '2015-03-17 09:15'
        both = self.event(r, relayed, reports={'kid-r': [{'at': report_at, 'text': '枠を引き始めた'}]})
        self.assertIn(report_at[5:], both)

    def test_send_rows_follow_the_child(self):
        r = row('ask-b', 'send kid-s', added='2015-03-17 08:50')
        self.assertIsNone(self.event(r, reports={'kid-s': [{'at': '2015-03-17 08:45', 'text': '前の報告'}]}))
        self.assertIn('kid-s から連絡「見出しの列: 並べ替え」', self.event(r, inbox={'kid-s': [('2015-03-17 08:58', '見出しの列: 並べ替え')]}))

    def test_chat_rows_are_not_moved(self):
        # 窓口のチャットから再開させたタスクは、窓口が手を付けるまで動かさない
        r = row('ask-a', 'chat 2015-03-17 07:40', added='2015-03-17 08:30')
        self.assertIsNone(self.event(r, reports={'kid-z': [{'at': '2015-03-17 09:00', 'text': 'x'}]}))


class Advance(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        self.answers = os.path.join(tmp.name, 'answers.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': list(ITEMS.values()), 'ledger': {cc.OWNER_ASKS: [
                row('ask-c', 'relay q-frame'), row('ask-a', 'chat 2015-03-17 07:40', added='2015-03-17 08:30'),
                row('ask-done', 'send kid', status='子へ返した: 済み')]}}, f)
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'q-frame', 'at': ANSWER_AT + ':00', 'choices': ['案 2']}], f)
        for name, value in (('STATE', self.state), ('ANSWERS', self.answers)):
            p = mock.patch.object(sync_live, name, value)
            p.start()
            self.addCleanup(p.stop)
        for p in (mock.patch.object(sync_live, 'load_config', return_value={'children': {'kid-r': 's', 'kid': 't'}}),
                  mock.patch.object(sync_live, 'read_reports', return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def rows(self):
        with open(self.state) as f:
            return {r['id']: r['status'] for r in json.load(f)['ledger'][cc.OWNER_ASKS]}

    def test_only_rows_with_events_move_and_nothing_is_removed(self):
        moved = sync_live.advance_owner_asks({}, time.time(), inbox=lambda c: {})
        self.assertEqual(moved, ['ask-c'])
        rows = self.rows()
        self.assertTrue(rows['ask-c'].startswith(f'作業中: {ANSWER_AT[5:]} 本人が'))
        self.assertEqual(rows['ask-a'], cc.OWNER_ASK_NOT_STARTED)
        self.assertEqual(rows['ask-done'], '子へ返した: 済み')

    def test_polls_every_two_minutes(self):
        notified = {}
        sync_live.advance_owner_asks(notified, 1000.0, inbox=lambda c: {})
        self.assertEqual(sync_live.advance_owner_asks(notified, 1060.0, inbox=lambda c: {}), [])


class Due(unittest.TestCase):
    NOW = time.mktime(time.strptime('2015-03-17 10:00', '%Y-%m-%d %H:%M'))

    def test_stale_rows_first_oldest_and_working_counted(self):
        state = {'ledger': {cc.OWNER_ASKS: [
            row('new', 'send kid', added='2015-03-17 09:45'),  # 30 分たっていない
            row('ask-c', 'relay q-y', added='2015-03-17 09:10'),
            row('ask-a', 'chat 2015-03-17 07:40', added='2015-03-17 08:30'),
            row('w1', 'send kid', added='2015-03-17 07:00', status='作業中: 子へ返した', revisit_at='2015-03-17 09:30'),
            row('w2', 'send kid', added='2015-03-17 07:00', status='作業中: 子へ返した', revisit_at='2015-03-18 08:00')]}}
        notes = sync_live.due_notifications(state, {}, self.NOW, '2015-03-17 10:00')
        subject, body = next(n for n in notes if n[0].startswith('OWNER-ASK-DUE'))
        self.assertEqual(subject, 'OWNER-ASK-DUE まだ 2 件・作業中 1 件')
        self.assertLess(body.index('ask-a'), body.index('ask-c'))
        self.assertNotIn('new', body.split('\n')[0] + body.split('\n')[1])
        self.assertIn('作業中で見直しの時刻を過ぎたタスク 1 件', body)
        self.assertNotIn('w1', body)


if __name__ == '__main__':
    unittest.main()
