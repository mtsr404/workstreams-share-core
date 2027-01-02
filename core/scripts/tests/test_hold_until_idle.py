"""手が空くまで送信キューに置く担当 (runtime.hold_until_idle) への送り。作業中に届いた連絡が未読のまま残ると、内容の無い続きの依頼ができる"""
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
import coord_ask_gates as gates  # noqa: E402
import coord_relay_cmd as crc  # noqa: E402
import sync_live  # noqa: E402
import sync_watches  # noqa: E402

cc, runtime = coord.coord_common, coord.runtime
CFG = {'run_id': 'run-t', 'children': {'kid-far': 'sess-far', 'kid-near': 'sess-near'}}
KID = 'kid-far'


class HoldUntilIdle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash, self.live = tmp.name, os.path.join(tmp.name, 'live.json')
        self.chat, self.now, self.now_code, self.states = [], [], 0, {}
        state = os.path.join(tmp.name, 'state.json')
        for target, name, value in ((coord, 'DASH', tmp.name), (cc, 'DASH', tmp.name), (sync_live, 'DASH', tmp.name), (gates, 'DASH', tmp.name),
                                    (crc, 'LIVE', self.live), (coord, 'STATE', state), (sync_live, 'STATE', state),
                                    (coord, 'load_config', lambda: CFG), (sync_live, 'load_config', lambda: CFG),
                                    (cc, 'read_open_session_keys', lambda cfg=None: None), (crc.coord_flow, 'coordinator_handle', lambda run: 'sess:coord'),
                                    (coord.runtime, 'hold_until_idle', lambda cfg, sid: sid == 'sess-far'),
                                    (coord.runtime, 'session_states', lambda cfg: self.states), (coord.runtime, 'send_between_steps', self.between),
                                    (coord.runtime, 'queue_turn', lambda *a: (None, '次の番に積めない')), (coord.runtime, 'send_to_session', self.queued)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(crc.coord_events, 'add')
        self.events = p.start()
        self.addCleanup(p.stop)
        self.working(False)

    def working(self, on):
        self.kids = {k: {'working': on} for k in CFG['children']}
        cc.write_json_atomic(self.live, {'children': self.kids})

    def between(self, cfg, sid, body, **kw):
        if self.now_code == 0:
            self.now.append(body)
        return self.now_code, '混んでいる'

    def queued(self, cfg, sid, body, **kw):
        self.chat.append(body)
        return 0, ''

    def deliver(self, text, child=KID, **kw):
        self.out = io.StringIO()
        with contextlib.redirect_stdout(self.out):
            return coord.deliver(child, None, text, **kw)

    def flush(self, later=0, send=None):
        at = time.time() + later
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(time, 'time', return_value=at):
            return sync_live.flush_outbox(self.kids, send=send or (lambda c, t: self.chat.append(t) or 0))

    def held(self):
        return [r['text'] for r in cc.peek_outbox(KID)]

    def waits(self):
        with open(os.path.join(self.dash, 'outbox-waits.jsonl'), encoding='utf-8') as f:
            return [json.loads(line) for line in f]

    def test_the_first_message_to_a_busy_child_waits(self):
        self.working(True)
        self.assertEqual(self.deliver('枠は 1px'), 0)
        self.assertEqual((self.chat, self.now, self.held()), ([], [], ['枠は 1px']))
        self.assertIn('作業が終わったら届く', self.out.getvalue())
        self.assertTrue(self.events.call_args.kwargs['held'])
        self.deliver('枠は 1px', child='kid-near')  # 同じ機械の担当は、1 通目を実行環境の待ちに積む
        self.assertEqual(len(self.chat), 1)

    def test_messages_right_after_a_send_wait_even_if_the_record_is_old(self):
        """監視の記録が作業中に替わる前の 4 秒に 3 通を送り、担当が最初の依頼を閉じた後に空の依頼ができた"""
        for text in ('余白は 8px', '枠は 1px', '影は付けない'):
            self.deliver(text)
        self.assertEqual((len(self.chat), self.held()), (1, ['枠は 1px', '影は付けない']))
        self.assertEqual(self.flush(later=30), [])  # 監視も、送った直後は渡さない
        self.assertEqual(self.flush(later=100), [KID])
        self.assertEqual((len(self.chat), self.held()), (2, []))
        self.assertIn('2 件をまとめて', self.chat[-1])
        self.assertEqual((self.waits()[0]['how'], [w >= 99 for w in self.waits()[0]['waits_s']]), ('idle', [True, True]))

    def test_the_flush_itself_is_not_held_again(self):
        cc.mark_just_sent(KID)
        with mock.patch.dict(os.environ, {crc.FLUSHING: '1'}):
            self.deliver('まとめた 1 通')
        self.assertEqual((len(self.chat), self.held()), (1, []))
        with mock.patch.object(sync_watches.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run:
            sync_watches._send_command(KID, 'まとめた 1 通')
        self.assertEqual(run.call_args.kwargs['env'][crc.FLUSHING], '1')

    def test_an_answer_does_not_wait(self):
        for kw in ({'owner_answer': True}, {'soon': True}):
            with self.subTest(kw):
                self.now[:], self.chat[:] = [], []
                self.working(True)
                cc.hold_for_busy_child(KID, '枠は 1px', {}, force=True)
                self.deliver('余白は 8px', **kw)
                self.assertEqual((len(self.now), self.chat, self.held()), (1, [], []))
                self.assertLess(self.now[0].index('枠は 1px'), self.now[0].index('余白は 8px'))
                self.working(False)
                cc.mark_just_sent(KID)
                self.deliver('余白は 8px', **kw)  # 手が空いていれば、送った直後でも送る
                self.assertEqual((len(self.chat), self.held()), (1, []))
        self.working(True)
        self.deliver('消す前に止める', interrupt=True)
        self.assertEqual((len(self.chat), self.held()), (2, []))

    def test_an_answer_that_was_refused_goes_at_the_next_round(self):
        self.working(True)
        self.now_code = 1
        self.assertEqual(self.deliver('余白は 8px', soon=True), 0)
        self.assertEqual(self.held(), ['余白は 8px'])
        self.assertEqual(self.flush(), [])  # まだ断られる。残したまま理由を残す
        self.assertIn('混んでいる', cc.read_json(os.path.join(self.dash, 'outbox-failed.json'), {})[KID]['why'])
        self.now_code = 0
        self.assertEqual(self.flush(), [KID])
        self.assertEqual((len(self.now), self.held()), (1, []))

    def test_a_long_task_gets_the_waiting_messages_once_an_hour(self):
        self.working(True)
        self.flush()  # 作業中と最初に見た時刻が残る
        self.deliver('枠は 1px')
        self.deliver('影は付けない')
        self.assertEqual(self.flush(later=3500), [])
        self.assertEqual(self.flush(later=3700), [KID])
        self.assertEqual((len(self.now), '2 件をまとめて' in self.now[0], self.held(), self.waits()[0]['how']), (1, True, [], 'between_steps'))
        self.deliver('目盛りは 5 本')
        self.assertEqual(self.flush(later=3800), [])  # 渡した後は、もう 60 分数える
        self.assertEqual(self.flush(later=7400), [KID])
        self.working(False)
        self.flush(later=7500)
        self.assertEqual(cc.read_json(os.path.join(self.dash, cc.BUSY_SINCE), None), {})

    def test_waiting_for_a_busy_child_is_not_reported_as_stuck(self):
        self.working(True)
        self.deliver('枠は 1px')
        told = []
        stuck = lambda later: sync_live.notify_stuck_outbox(self.kids, time.time() + later, lambda s, b: told.append(s) or True)  # noqa: E731
        self.assertEqual((stuck(4000), len(stuck(4600)), len(told)), ([], 1, 1))
        os.unlink(os.path.join(self.dash, 'outbox-stuck-notified.json'))
        self.working(False)
        self.assertEqual(len(stuck(1000)), 1)  # 手が空いているのに残っていれば、今までどおり 15 分で通知する

    def test_only_a_reply_to_the_childs_own_question_counts(self):
        rows = [{'kind': 'child_ask', 'child': KID, 'msg_id': 'm-1'}, {'kind': 'child_ask', 'child': 'kid-near', 'msg_id': 'm-2'},
                {'kind': 'child_flag', 'child': KID, 'msg_id': 'm-3'}]
        self.assertEqual([crc.answers_waiting_child(ids, KID, rows) for ids in (['m-1'], ['m-2'], ['m-3'], [])], [True, False, False, False])

    def test_a_reply_faster_than_the_intake_record_is_still_a_reply(self):
        """受付の記録が書かれるより先に答えると、答えが手の空くまで送信キューに残り、担当が待ち続けた"""
        mine = runtime.session_handle(coord.load_config()['children'][KID])
        box = {'m-4': {'type': 'question', 'from_handle': mine}, 'm-5': {'type': 'question', 'from_handle': 'ほかの担当'}, 'm-6': {'type': 'status', 'from_handle': mine}}
        got = [crc.answers_waiting_child([i], KID, [], find=box.get) for i in ('m-4', 'm-5', 'm-6', 'm-7')]
        self.assertEqual(got, [True, False, False, False])

    def test_the_inbox_is_not_read_when_the_record_already_tells(self):
        rows = [{'kind': 'child_ask', 'child': 'kid-near', 'msg_id': 'm-2'}]
        self.assertFalse(crc.answers_waiting_child(['m-2'], KID, rows, find=lambda i: self.fail('inbox を読んだ')))

    def test_news_of_a_pr_just_held(self):
        now = time.time()
        at = lambda ago: time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now - ago))  # noqa: E731
        cc.write_json_atomic(os.path.join(self.dash, gates.ORDER), {'rows': [
            {'pr': '71', 'state': 'hold', 'held_at': at(60), 'by': KID}, {'pr': '72', 'state': 'hold', 'held_at': at(8000), 'by': KID},
            {'pr': '73', 'state': 'wait', 'by': KID}, {'pr': '74', 'state': 'hold', 'by': KID}, {'pr': '75', 'state': 'hold', 'held_at': at(60), 'by': 'kid-x'}]})
        cc.write_json_atomic(os.path.join(self.dash, 'state.json'), {'ledger': {'found': [{'id': 'P-75', 'pr': '75', 'mover': {'kind': 'child', 'name': 'kid-near'}}]}})
        mark = gates.codehost.pr_mark()
        about = lambda pr, child=KID: gates.about_held_pr(f'{mark}{pr} は入れないで', child, now, self.dash)  # noqa: E731
        self.assertEqual([about(n) for n in ('71', '710', '72', '73', '74', '75')], [True, False, False, False, False, False])
        self.assertTrue(about('75', 'kid-near'))  # タスクで PR を持つ担当
        self.assertFalse(about('71', 'kid-near'))

    def test_the_time_of_the_hold_is_kept(self):
        cc.write_json_atomic(os.path.join(self.dash, gates.ORDER), {'rows': [{'pr': '71', 'state': 'wait'}]})
        with mock.patch.object(gates, 'load_config', return_value=CFG):
            self.assertIn('held_at', gates.set_order(pr='71', state='hold')[0])
            self.assertIn('held_at', gates.set_order(pr='71', note='組に入れない')[0])
            self.assertNotIn('held_at', gates.set_order(pr='71', state='wait')[0])

    def test_send_picks_who_does_not_wait(self):
        ns = lambda: argparse.Namespace(child=KID, text='表の幅を詰めて', file=None, owner_words=None, added=None, answer=None, re=None, area=None,  # noqa: E731
                                        off_area=None, note_checked=None, queue=False, interrupt=None)
        with mock.patch.object(coord, 'deliver', return_value=0) as d, mock.patch.object(cc, 'send_area_errors', return_value=[]), \
                mock.patch.object(gates, 'about_held_pr', return_value=True), contextlib.redirect_stdout(io.StringIO()):
            for env in ({}, {crc.FROM_CHILD: 'kid-near', 'COORD_AUTO_SEND': '1'}):
                with mock.patch.dict(os.environ, env), self.assertRaises(SystemExit):
                    coord.send(ns())
        self.assertEqual([c.kwargs['soon'] for c in d.call_args_list], [True, False])

    def send(self, *argv, env=None):
        self.out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['coord.py', 'send', KID, *argv]), mock.patch.object(cc, 'send_area_errors', return_value=[]), \
                mock.patch.object(crc, 'current_facts', return_value=''), mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(self.out), self.assertRaises(SystemExit) as done:
            coord.main()
        self.assertEqual(done.exception.code, 0)

    def test_a_change_of_instructions_does_not_wait(self):
        """前の指示を変える連絡が、担当の作業が終わるまで届かず、古い前提で作り続けた"""
        self.working(True)
        self.send('--text', '枠は 1px')
        self.assertEqual((self.held(), self.now), (['枠は 1px'], []))
        self.assertIn('--now', self.out.getvalue())
        self.send('--now', '--text', '枠は 2px に変える')
        self.assertEqual((self.held(), len(self.now), self.chat), ([], 1, []))
        self.assertLess(self.now[0].index('枠は 1px'), self.now[0].index('枠は 2px に変える'))
        self.send('--now', '--text', '余白の案', env={crc.FROM_CHILD: 'kid-near', 'COORD_AUTO_SEND': '1'})
        self.assertEqual((self.held(), len(self.now), '--now' in self.out.getvalue()), (['余白の案'], 1, False))  # ほかの担当からの連絡は待たせる

    def test_a_reply_reaches_a_child_that_kept_working_after_the_question(self):
        self.working(True)
        asked = {'ev-1': {'kind': 'child_ask', 'child': KID, 'msg_id': 'msg_0a1b2c3d4e5f'}}
        with mock.patch.object(crc.coord_events, 'load', return_value=asked), mock.patch.object(crc, 'is_question_id', return_value=True), \
                mock.patch.object(cc, 'mark_child_asks'), mock.patch.object(cc, 'mark_replying'), mock.patch('coord_route.early_touch', return_value=None):
            self.send('--re', 'msg_0a1b2c3d4e5f', '--text', '別に直す')
        self.assertEqual((self.held(), len(self.now)), ([], 1))

    ANSWER = '表紙の色を変える案と、目次を足す案を、1 枚ずつ分けて並べてください。印刷は、色が決まった日に始めます。'

    def reply(self, *more, recorded, sent_before=()):
        """質問 msg_0a1b2c3d4e5f への返事を 1 回送る。recorded は、受付の記録がもう書かれているか"""
        events = {'ev-1': {'kind': 'child_ask', 'child': KID, 'msg_id': 'msg_0a1b2c3d4e5f'}} if recorded else {}
        events.update({f's-{i}': r for i, r in enumerate(sent_before)})
        box = {'type': 'question', 'from_handle': runtime.session_handle(CFG['children'][KID])}
        before = self.now + self.chat  # 送り始めた記録は、送る前に残す
        with mock.patch.object(crc.coord_events, 'load', return_value=events), mock.patch.object(crc, 'is_question_id', return_value=True), \
                mock.patch.object(runtime, 'inbox_message', return_value=box), mock.patch.object(cc, 'mark_child_asks') as mark, \
                mock.patch.object(cc, 'mark_replying', side_effect=lambda *a: self.assertEqual(self.now + self.chat, before)) as start, \
                mock.patch('coord_route.early_touch', return_value=None):
            self.send('--re', 'msg_0a1b2c3d4e5f', *more, '--text', self.ANSWER)
        self.assertEqual((mark.call_args.args, start.call_args.args), ((['msg_0a1b2c3d4e5f'], 'send'),) * 2)

    def test_the_answer_arrives_once_in_each_order(self):
        for name, busy, recorded in (('記録より先', True, False), ('記録の後', True, True), ('手が空いている', False, True), ('手が空いていて記録より先', False, False)):
            with self.subTest(name):
                self.now.clear()
                self.chat.clear()
                self.working(busy)
                self.reply(recorded=recorded)
                self.flush(later=4000)
                self.assertEqual((''.join(self.now + self.chat).count(self.ANSWER), self.held()), (1, []))
                self.assertEqual(bool(self.now), busy)

    def test_a_resent_answer_is_merged_with_the_waiting_one(self):
        self.working(True)
        self.send('--text', self.ANSWER)
        self.send('--text', '別の連絡')
        self.assertEqual(len(self.held()), 2)
        self.reply('--now', recorded=True)
        self.assertEqual((self.held(), len(self.now)), ([], 1))
        self.assertEqual((self.now[0].count(self.ANSWER), self.now[0].count('別の連絡')), (1, 1))
        self.assertNotIn('同じです', self.now[0])

    def test_a_resent_answer_that_already_arrived_says_so(self):
        sent = {'kind': 'coord_send', 'child': KID, 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'body': self.ANSWER + '\n\n' + crc.coord_wake.reply_line(['msg_0a1b2c3d4e5f'])}
        self.working(True)
        self.reply(recorded=True, sent_before=[sent])
        self.assertIn('に送った物と同じです', self.now[0])
        self.assertIn('やり直さずに', self.now[0])
        for other in ({**sent, 'child': 'kid-near'}, {**sent, 'at': '2015-04-15 10:00:00'}, {**sent, 'body': '別の文です。' * 10}):
            self.assertEqual(crc.repeat_note(KID, self.ANSWER, [other], []), '')
        self.assertEqual(crc.repeat_note(KID, '続けてください', [{**sent, 'body': '続けてください'}], []), '')

    def test_a_long_repeat_is_found_from_the_cut_record(self):
        long = '目次の項目ごとに、載せる写真の枚数と大きさを並べて書きます。' * 40
        row = {'kind': 'coord_send', 'child': KID, 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'body': long[:crc.EVENT_BODY_MAX]}
        self.assertIn('同じです', crc.repeat_note(KID, long, [row], []))
        self.assertEqual(crc.repeat_note(KID, '頭が違う。' + long, [row], []), '')

    def test_merging_keeps_the_reply_line_of_the_dropped_row(self):
        line = crc.coord_wake.reply_line(['msg_0a1b2c3d4e5f'])
        rows = [{'at': '', 'text': self.ANSWER + '\n\n' + line + '\n\n' + cc.facts_block(['x: 作業中'])}, {'at': '', 'text': self.ANSWER}]
        got = cc.without_repeats(rows)
        self.assertEqual((len(got), got[0]['text'].count(line)), (1, 1))
        self.assertEqual(cc.without_repeats([{'at': '', 'text': 'あ'}, {'at': '', 'text': 'い'}]), [{'at': '', 'text': 'あ'}, {'at': '', 'text': 'い'}])


if __name__ == '__main__':
    unittest.main()
