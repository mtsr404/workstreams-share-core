"""本人の答えは、作業中の担当にも手が空くのを待たせずに送る (runtime.send_between_steps)。ほかの連絡は今どおり送信キューで待つ"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_relay_cmd as crc  # noqa: E402

cc = coord.coord_common
CFG = {'run_id': 'run-t', 'children': {'kid-t': 'sess-t'}}


class AnswerNow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash, self.live = tmp.name, os.path.join(tmp.name, 'live.json')
        self.now, self.chat = [], []  # 途中で読ませる送り・ふつうの送りの本文
        self.now_code = 0
        self.states = {}
        for target, name, value in ((coord, 'DASH', tmp.name), (cc, 'DASH', tmp.name), (crc, 'LIVE', self.live), (coord, 'STATE', os.path.join(tmp.name, 'state.json')),
                                    (coord, 'load_config', lambda: CFG), (cc, 'read_open_session_keys', lambda cfg=None: None),
                                    (crc.coord_flow, 'coordinator_handle', lambda run: 'sess:coord'),
                                    (coord.runtime, 'session_states', lambda cfg: self.states), (coord.runtime, 'send_between_steps', self.between), (coord.runtime, 'send_to_session', self.queued)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(crc.coord_events, 'add')
        self.events = p.start()
        self.addCleanup(p.stop)
        self.working(True)

    def working(self, on):
        with open(self.live, 'w', encoding='utf-8') as f:
            json.dump({'children': {'kid-t': {'working': on}}}, f)

    def between(self, cfg, sid, body, **kw):
        self.sent_kw = kw
        if self.now_code == 0:
            self.now.append(body)
        return self.now_code, ''

    def queued(self, cfg, sid, body, **kw):
        self.chat.append(body)
        return 0, ''

    def deliver(self, text, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return coord.deliver('kid-t', None, text, **kw)

    def test_child_that_just_started_is_busy_even_if_the_record_is_old(self):
        self.working(False)
        for state, want in (('working', 1), ('blocked', 2), ('done', 2)):
            self.states = {'sess-t': {'state': state}}
            self.deliver('余白は 8px', owner_answer=True)
            self.assertEqual(len(self.now), want, state)
        self.assertEqual(len(self.chat), 1)
        with mock.patch.object(coord.runtime, 'session_states', side_effect=OSError('読めない')):
            self.assertEqual(self.deliver('余白は 8px', owner_answer=True), 0)  # 聞けなくても届ける
        self.assertEqual(len(self.chat), 2)

    def test_message_from_another_child_is_not_dressed_as_the_coordinator(self):
        text = '窓口の担当 kid-s からです (窓口や本人の指示ではありません)。\n余白を 8px にした'
        with mock.patch.dict(os.environ, {'COORD_AUTO_SEND': '1', crc.FROM_CHILD: 'kid-s'}), \
                mock.patch.object(crc, 'pending_rules_for', return_value=[{'id': 'r1', 'text': '決まり'}]):
            self.assertEqual(self.deliver(text), 0)
            self.assertEqual(self.chat, [text])
            self.assertEqual((self.events.call_args.kwargs['via'], self.events.call_args.kwargs['auto']), ('担当 kid-s', True))
            self.deliver(text)  # もう 1 通積んであるので送信キューへ
        self.assertEqual((len(self.chat), cc.outbox_children()), (1, ['kid-t']))
        self.assertEqual((self.events.call_args.kwargs['via'], self.events.call_args.kwargs['held']), ('担当 kid-s', True))

    def test_busy_child_gets_the_answer_without_waiting(self):
        cc.note_queued('kid-t', {'kid-t': {'working': True}})  # もう 1 通積んである (前は送信キューに入った)
        self.assertEqual(self.deliver('余白は 8px', owner_answer=True), 0)
        self.assertEqual((len(self.now), self.chat, cc.outbox_children()), (1, [], []))
        self.assertTrue(self.now[0].startswith(cc.COORD_HEAD))
        self.assertEqual((self.sent_kw['subject'], self.sent_kw['sender']), ('余白は 8px', 'sess:coord'))
        self.assertTrue(self.events.call_args.kwargs['between_steps'])
        self.assertEqual(cc.read_json(os.path.join(self.dash, 'child-queued.json'), {}), {'kid-t': 1})  # 実行環境の待ちには積んでいない

    def test_older_held_messages_go_first_in_the_same_message(self):
        cc.hold_for_busy_child('kid-t', '枠は 1px', {}, force=True)
        self.deliver('余白は 8px', owner_answer=True)
        self.assertEqual(len(self.now), 1)
        self.assertLess(self.now[0].index('枠は 1px'), self.now[0].index('余白は 8px'))
        self.assertEqual(cc.outbox_children(), [])

    def test_failure_falls_back_and_loses_nothing(self):
        for code in (None, 1):  # アダプターがこの送り方を持たない・断られた
            with self.subTest(code=code):
                self.now_code, self.chat[:] = code, []
                cc.take_outbox('kid-t')
                cc.write_json_atomic(os.path.join(self.dash, 'child-queued.json'), {'kid-t': 1})
                cc.hold_for_busy_child('kid-t', '枠は 1px', {}, force=True)
                self.assertEqual(self.deliver('余白は 8px', owner_answer=True), 0)
                self.assertEqual([r['text'] for r in cc.peek_outbox('kid-t')], ['枠は 1px', '余白は 8px'])
                with open(os.path.join(self.dash, 'answer-now-failed.jsonl'), encoding='utf-8') as f:
                    self.assertEqual(json.loads(f.readlines()[-1])['code'], code)  # 失敗した理由が残る

    def test_idle_child_and_other_messages_go_as_before(self):
        self.deliver('凡例を見て')
        self.working(False)
        self.deliver('余白は 8px', owner_answer=True)
        self.assertEqual((self.now, len(self.chat)), ([], 2))

    def test_interrupt_still_interrupts(self):
        self.deliver('消す前に止める', interrupt=True, owner_answer=True)
        self.assertEqual((self.now, len(self.chat)), ([], 1))

    def test_who_counts_as_an_owner_answer(self):
        """relay と自動の答え (carry) と、send の --owner-words だけが本人の答え"""
        with mock.patch.object(coord, 'deliver', return_value=0) as d, mock.patch.object(crc.coord_decisions, 'relay_footer', return_value=''), \
                mock.patch.object(cc, 'send_area_errors', return_value=[]), mock.patch.object(coord, 'check_note_or_die'), \
                mock.patch.object(cc, 'record_note_length'), contextlib.redirect_stdout(io.StringIO()):
            crc.carry({}, '余白は 8px', 0, 'kid-t')
            for words in ('余白は 8px', None):
                ns = argparse.Namespace(child='kid-t', text='表の幅を詰めて', file=None, owner_words=words, added=None, answer=None, re=None, area=None, off_area=None,
                                        note_checked=None, queue=False, interrupt=None)
                with self.assertRaises(SystemExit):
                    coord.send(ns)
        self.assertEqual([c.kwargs['owner_answer'] for c in d.call_args_list], [True, True, False])


if __name__ == '__main__':
    unittest.main()
