"""決まり (broadcast) は、どの道で送っても本文を添えて 1 回だけ届ける。届くまでの間も、同じ担当へ毎分積み足さない"""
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
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_relay_cmd as crc  # noqa: E402
import coord_wake  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402
import sync_notices  # noqa: E402
import sync_watches  # noqa: E402

RUNTIME = '''
def session_handle(sid):
    return 'sess:' + sid

'''
KID = 'kid-remote'
BUSY = {KID: {'working': True}}
RULE = '試しの決まりの本文'


class RulesOnce(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash, ignore_errors=True)
        self.path = os.path.join(self.dash, 'state.json')
        old = time.strftime('%Y-%m-%d %H:%M', time.localtime(self.now - 3 * 3600))
        self.write({'pending_rules': [{'id': 'r1', 'text': RULE, 'at': old, 'targets': [KID, 'kid-other'], 'delivered': []}]})
        fl = FakeLayers(runtime={'impl': RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        cfg = {'run_id': 'r1', 'runtime_cli': 'rt', 'children': {KID: 'session-a'}}
        for p in (mock.patch.object(cc, 'DASH', self.dash), mock.patch.object(sync_live, 'STATE', self.path), mock.patch.object(coord, 'STATE', self.path),
                  mock.patch.object(sync_live, 'load_config', return_value=cfg), mock.patch.object(coord, 'load_config', return_value=cfg),
                  mock.patch.object(sync_watches, 'write_state', side_effect=lambda s, actor: self.write(s)),
                  mock.patch.object(sync_live.coord_flow, 'coordinator_handle', return_value='sess:coord')):
            p.start()
            self.addCleanup(p.stop)
        self.got = []

    def write(self, state):
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)

    def read(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def delivered(self):
        return self.read()['pending_rules'][0]['delivered']

    def reply_outbox(self, now_s, ok=True):
        msgs = [{'id': 'm-1', 'from_handle': 'sess:session-a', 'to_handle': runtime.run_handle('r1'), 'type': 'question', 'created_at': '2015-04-15T10:00:01Z'}]

        def reply(cfg, mid, body, me):
            if ok:
                self.got.append(body)
            return ok, ''
        return sync_live.reply_outbox_while_busy(KID, now_s, inbox=lambda *a: (msgs, None), reply=reply)

    def flush(self, notified, now_s, **kw):
        """監視の 1 周。未読が 1 通ある作業中の担当なので、送りは送信キューに入る"""
        return sync_notices.flush_stale_rules(self.read(), BUSY, notified, now_s, send=lambda c: cc.hold_for_busy_child(c, '決まりが増えました', {}, force=True), **kw)

    def test_busy_child_gets_the_text_once(self):
        """作業を続ける担当 (別の機械の担当も同じ道) に、毎分の監視が 3 時間回っても、本文の付いた 1 通だけが届く"""
        notified = {}
        for minute in range(180):
            now_s = self.now + minute * 60
            self.flush(notified, now_s)
            self.reply_outbox(now_s)
        self.assertEqual(len(self.got), 1)
        self.assertEqual((self.got[0].count(RULE), self.got[0].count('決まりが増えました')), (1, 1))
        self.assertEqual(self.delivered(), [KID])

    def test_not_delivered_waits_two_hours(self):
        """送っても届いた記録が付かない間は、同じ担当に 2 時間あけて送る"""
        notified = {}
        self.assertEqual([m for m in range(250) if self.flush(notified, self.now + m * 60, wait=lambda *a: False)], [0, 120, 240])

    def test_rules_ride_on_a_message_already_in_the_queue(self):
        """送信キューに連絡が残っている間は、決まりだけの連絡を足さない (その連絡に添わる)"""
        self.assertEqual([m for m in range(250) if self.flush({}, self.now + m * 60)], [0])

    def test_time_is_saved_before_sending(self):
        """送りの途中で落ちても、送った時刻は残っていて次の回に重ねて送らない"""
        saved = []

        def broken(child):
            raise OSError('送りの途中で落ちた')
        with self.assertRaises(OSError):
            sync_notices.flush_stale_rules(self.read(), BUSY, {}, self.now, send=broken, save=lambda n: saved.append(json.dumps(n)))
        self.assertEqual(self.flush(json.loads(saved[0]), self.now + 60), [])

    def test_failed_reply_is_not_delivered(self):
        cc.hold_for_busy_child(KID, '前の連絡', {}, force=True)
        self.assertFalse(self.reply_outbox(self.now + 700, ok=False))
        self.assertEqual((self.delivered(), len(cc.peek_outbox(KID))), ([], 1))

    def test_head_line_stays_first(self):
        """決まりを添えても、まとめた 1 通を担当の質問への返事と読み違えない (頭の行で見分ける)"""
        body = cc.outbox_body([{'at': '2015-04-15 10:00:00', 'text': '前の連絡'}], [{'id': 'r1', 'text': RULE}])
        self.assertTrue(coord_wake.OUTBOX_HEAD.search(body))
        self.assertLess(body.index(RULE), body.index('前の連絡'))

    def test_answer_sent_as_reply_carries_rules(self):
        """本人の答えを担当の質問への返事で渡す道でも、本文を添えて届いたと残す。届かなければ残さない"""
        def mark(child, rules):
            s = self.read()
            cc.mark_rules(s, child, rules)
            self.write(s)
        for code, delivered in ((1, []), (0, [KID])):
            with mock.patch.object(coord, 'hold_if_gone', return_value=False), mock.patch.object(cc, 'is_message_id', return_value=True), \
                    mock.patch.object(crc.coord_decisions, 'relay_footer', return_value=''), mock.patch.object(crc, 'mark_rules_delivered', side_effect=mark), \
                    mock.patch.object(coord, 'reply_to_child', side_effect=lambda mid, text: self.got.append(text) or code):
                self.assertEqual(crc.carry({'reply_to': 'm-1'}, '答え', 0, KID), code)
            self.assertIn(RULE, self.got[-1])
            self.assertEqual(self.delivered(), delivered)


if __name__ == '__main__':
    unittest.main()
