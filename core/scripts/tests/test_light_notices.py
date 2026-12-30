"""返事の要らない通知で担当を起こさない。催促は、送る直前に担当の最新の報告を見る"""
import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_movers as cm  # noqa: E402
import coord_night  # noqa: E402
import coord_relay_cmd as crc  # noqa: E402
import sync_live  # noqa: E402
import sync_notices  # noqa: E402
import sync_watches  # noqa: E402

KID = 'child-a'
AT = '2015-03-09 14:20'
NOW_S = time.mktime(time.strptime(AT, '%Y-%m-%d %H:%M'))


def task(rid, **mover):
    return {'id': rid, 'what': '棚の札を刷る', 'status': '刷っている', 'revisit_at': '2015-03-09 13:00',
            'mover': {'kind': 'child', 'name': KID, 'handed_at': '2015-03-09 09:00', **mover}}


class Notes(unittest.TestCase):
    def test_note_waits_for_the_next_message_and_is_replaced(self):
        state = {'pending_rules': [{'id': 'r1', 'text': '決まりの文', 'at': AT, 'targets': [KID], 'delivered': []}]}
        self.assertTrue(cc.set_note(state, KID, 'pr:11', '前の文', AT))
        self.assertTrue(cc.set_note(state, KID, 'pr:11', '#11 は待つ', AT))
        text = cc.with_pending_rules(cc.pending_rules_for(state, KID), '本文')
        self.assertEqual(text, f'【待機中に増えた決まり。今の作業から従ってください】\n決まりの文\n\n【記録。返事は要らない】\n- {AT[5:]} #11 は待つ\n\n本文')
        self.assertNotIn('決まり', cc.with_pending_rules([r for r in state['pending_rules'] if r.get('note')], '本文'))  # 記録だけなら決まりの見出しは出さない
        self.assertNotIn('#11', crc.list_rules(state))
        cc.set_note(state, KID, 'pr:11', '', AT)
        self.assertEqual([r['id'] for r in state['pending_rules']], ['r1'])
        self.assertFalse(cc.set_note(state, KID, 'pr:11', '', AT))

    def test_note_alone_never_wakes_a_working_child(self):
        state = {}
        cc.set_note(state, KID, 'pr:11', '#11 は待つ', AT)
        self.assertEqual(sync_notices.stale_rule_children(state, {KID: {'working': True}}, '2031-08-19 10:00'), [])

    def test_delivered_note_is_dropped_at_night(self):
        state = {}
        cc.set_note(state, KID, 'pr:11', '#11 は待つ', AT)
        coord_night.drop_unreachable_rules(state, {KID})
        self.assertEqual(len(state['pending_rules']), 1)
        cc.mark_rules(state, KID, state['pending_rules'])
        coord_night.drop_unreachable_rules(state, {KID})
        self.assertEqual((state['pending_rules'], state.get('rules_done')), ([], None))


class Later(unittest.TestCase):
    """coord.py send --later: 担当を起こさず、次の連絡に添える"""

    def setUp(self):
        self.state = {}
        self.sent = []

        class Edit:
            __enter__ = lambda _: self.state  # noqa: E731
            __exit__ = lambda *_: False  # noqa: E731
        for name, value in (('StateEdit', Edit), ('load_config', lambda: {'children': {KID: 's'}}), ('deliver', lambda *a, **k: self.sent.append(a) or 0)):
            p = mock.patch.object(crc._coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(crc.coord_events, 'add', lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)

    def send(self, text, **kw):
        a = argparse.Namespace(**{**dict.fromkeys(('file', 'interrupt', 'owner_words', 'added', 'answer', 're', 'area', 'off_area', 'note_checked')),
                                  'child': KID, 'text': text, 'now': False, 'later': True, **kw})
        with mock.patch.dict(os.environ, {'COORD_AUTO_SEND': '1', crc.FROM_CHILD: 'child-b'}), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
            crc.send(a)
        return e.exception.code

    def test_it_does_not_wake_the_child_and_goes_with_the_next_message(self):
        self.assertEqual((self.send('札を刷った'), self.send('棚を見た')), (0, 0))
        self.assertEqual(self.sent, [])
        text = cc.with_pending_rules(cc.pending_rules_for(self.state, KID), '本文')
        self.assertTrue(text.startswith('【記録。返事は要らない】\n'))
        self.assertLess(text.index('札を刷った'), text.index('棚を見た'))  # 後の連絡が前の連絡を消さない

    def test_words_that_must_arrive_now_are_refused(self):
        for kw in ({'interrupt': '止める'}, {'now': True}, {'re': ['msg_0123456789ab']}):
            self.assertNotEqual(self.send('札を刷った', **kw), 0)
        self.assertEqual((self.state, self.sent), ({}, []))


class ReplyLine(unittest.TestCase):
    def test_it_says_which_kind_to_send(self):
        line = crc.reply_line('<送るコマンド>')
        self.assertIn(f"{crc.runtime.word('status_kind')} でも窓口は読む。答えが要るときは {crc.runtime.word('ask_kind')}。", line)


class Files(unittest.TestCase):
    def setUp(self):
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash, ignore_errors=True)
        self.state = os.path.join(self.dash, 'state.json')
        cfg = {'run_id': 'r1', 'children': {KID: 'session-a'}}
        for p in (mock.patch.object(cc, 'DASH', self.dash), mock.patch.object(cc, 'REPORTS', os.path.join(self.dash, 'reports')),
                  mock.patch.object(sync_live, 'STATE', self.state), mock.patch.object(sync_live, 'load_config', return_value=cfg),
                  mock.patch.object(sync_live.coord_flow, 'coordinator_handle', return_value='sess:coord'),
                  mock.patch.object(sync_watches, 'write_state', side_effect=lambda s, actor: self.write(s))):
            p.start()
            self.addCleanup(p.stop)

    def write(self, state):
        with open(self.state, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)

    def report(self, at, text):
        os.makedirs(cc.REPORTS, exist_ok=True)
        with open(os.path.join(cc.REPORTS, f'{KID}.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': at, 'text': text}, ensure_ascii=False) + '\n')

    def queue(self, *texts):
        for t in texts:
            cc.hold_for_busy_child(KID, t, {}, force=True)
        path = os.path.join(self.dash, 'child-outbox', f'{KID}.jsonl')
        rows = [{**r, 'at': AT + ':00'} for r in cc.peek_outbox(KID)]
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)


class Reminders(Files):
    def notice(self, *rows):
        """監視が作る本物の文"""
        (subject, body), = sync_live.due_notifications({'ledger': {'found': list(rows)}}, {}, NOW_S, AT)
        return f'{cc.AUTO_HEADER}\n{subject}\n{body}'

    def test_ids_are_read_from_the_real_texts(self):
        rows = [task('F-a-1'), task('F-b')]
        self.assertEqual(cm.due_ids(self.notice(*rows)), ['F-a-1', 'F-b'])
        self.assertEqual(cm.due_ids(cm.hand_text(rows, KID, reminded=True)), ['F-a-1', 'F-b'])
        self.assertEqual(cm.due_ids(cm.hand_text(rows, KID)), [])  # 新しく持たせる文は催促でない
        self.assertEqual(cm.due_ids(self.notice(*[task(f'F-{i}') for i in range(sync_live.LEDGER_NOTIFY_ROWS + 2)])), [])  # 全部を挙げていなければ捨てない

    def test_reminder_answered_while_waiting_is_not_sent(self):
        state = {'ledger': {'found': [task('F-a'), task('F-b')]}}
        self.write(state)
        self.queue(self.notice(task('F-a')), self.notice(task('F-a'), task('F-b')), 'F-a の別の連絡')
        self.report('2015-03-09 14:00', 'F-b 続ける: 催促の前の報告')
        self.report('2015-03-09 14:25', 'F-a 済み: 刷った')
        got = []
        self.assertTrue(sync_watches._flush_child(KID, {}, lambda c, body: got.append(body) or 0))
        self.assertIn('連絡 2 件', got[0])  # F-b にはまだ返していないので、その催促は届く
        self.assertIn('F-a の別の連絡', got[0])
        self.assertEqual(cc.peek_outbox(KID), [])

    def test_only_settled_reminders_means_no_message(self):
        self.write({'ledger': {'found': []}})  # 待つ間に閉じた
        self.queue(self.notice(task('F-a')))
        self.assertFalse(sync_watches._flush_child(KID, {}, lambda c, body: self.fail('送った')))
        self.assertEqual(cc.peek_outbox(KID), [])

    def test_a_longer_id_is_another_task(self):
        self.assertFalse(cm.settled_reminder(self.notice(task('F-a')), AT, [task('F-a')], [{'at': '2015-03-09 14:30', 'text': 'F-a-2 済み: 刷った'}]))

    def test_no_reminder_right_after_a_report(self):
        due = lambda r: sync_live.due_notifications({'ledger': {'found': [r]}}, {}, NOW_S, AT)  # noqa: E731
        self.assertEqual(due(task('F-a', reported_at='2015-03-09 14:05')), [])
        self.assertEqual(len(due(task('F-a', reported_at='2015-03-09 13:20'))), 1)
        self.assertEqual(len(due(task('F-a', reported_at='2015-03-09 14:05', handed_at='2015-03-09 14:10'))), 1)  # 報告の後に持たせ直した
        self.assertEqual(len(due({**task('F-a', reported_at='2015-03-09 14:05'), 'reopened_at': '2015-03-09 14:10'})), 1)  # 報告の後に本人の指摘が足された

    def test_reports_are_read_before_the_reminders_are_made(self):
        order = []
        with mock.patch.object(sync_notices, 'absorb_row_reports', side_effect=lambda *a: order.append('報告')), \
                mock.patch.object(sync_notices, 'advance_owner_asks'), mock.patch.object(sync_live, 'DUE_NOTIFIED', os.path.join(self.dash, 'due.json')), \
                mock.patch.object(sync_notices, 'flush_stale_rules'), \
                mock.patch.object(sync_notices, 'due_notifications', side_effect=lambda *a: order.append('催促') or (_ for _ in ()).throw(KeyboardInterrupt)):
            with self.assertRaises(KeyboardInterrupt):
                sync_notices.notify_due({})
        self.assertEqual(order, ['報告', '催促'])


class Rules(Files):
    def setUp(self):
        super().setUp()
        self.write({'pending_rules': [{'id': 'r1', 'text': '決まりの文', 'at': AT, 'targets': [KID], 'delivered': []}]})

    def delivered(self):
        with open(self.state, encoding='utf-8') as f:
            return json.load(f)['pending_rules'][0]['delivered']

    def test_rules_are_read_between_steps(self):
        got = []
        with mock.patch.object(sync_live, 'send_to_child', side_effect=AssertionError):
            self.assertTrue(sync_watches.send_rules(KID, between=lambda cfg, sid, body, **kw: got.append(body) or (0, '')))
        self.assertEqual((got[0].count('決まりの文'), '返事は要らない' in got[0], got[0].startswith(cc.AUTO_HEAD)), (1, True, True))
        self.assertEqual(self.delivered(), [KID])

    def test_refused_or_missing_way_falls_back(self):
        for code in (1, None):
            with mock.patch.object(sync_live, 'send_to_child', return_value=True) as usual:
                self.assertTrue(sync_watches.send_rules(KID, between=lambda *a, **kw: (code, '断られた')))
            usual.assert_called_once()
        self.assertEqual(self.delivered(), [])

    def test_rules_wait_for_the_queue_and_for_a_child_on_another_machine(self):
        now = time.time()
        with mock.patch.object(sync_watches, '_held_until_idle', return_value=True):
            self.assertTrue(sync_watches.rules_can_wait(KID, now))
            with mock.patch.object(cc, 'long_busy', return_value=True):
                self.assertFalse(sync_watches.rules_can_wait(KID, now))
        with mock.patch.object(sync_watches, '_held_until_idle', return_value=False):
            self.assertFalse(sync_watches.rules_can_wait(KID, now))
            self.queue('前の連絡')
            self.assertTrue(sync_watches.rules_can_wait(KID, now))


if __name__ == '__main__':
    unittest.main()
