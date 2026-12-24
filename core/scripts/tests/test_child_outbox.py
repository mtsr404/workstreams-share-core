"""作業中の担当への送りの預かり。作業中の担当へは 1 通までを送り、それより後は預かって、手が空いたときに 1 通にまとめて送る"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, HERE)
sys.path.insert(0, TEMPLATE)
from fakes import FakeLayers  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_events  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402

# 試しの実行環境: 受信箱の送り手の名前は sess:<セッション>
RUNTIME = '''
def session_handle(sid):
    return 'sess:' + sid

'''

BUSY = {'child-a': {'working': True}}
IDLE = {'child-a': {'working': False}}


class Outbox(unittest.TestCase):
    def setUp(self):
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash, ignore_errors=True)
        for name in ('DASH',):
            p = mock.patch.object(cc, name, self.dash)
            p.start()
            self.addCleanup(p.stop)

    def test_one_queued_then_held(self):
        self.assertFalse(cc.hold_for_busy_child('child-a', '色の案 A', BUSY))
        cc.note_queued('child-a', BUSY)
        self.assertTrue(cc.hold_for_busy_child('child-a', '色の案 B', BUSY))
        self.assertTrue(cc.hold_for_busy_child('child-a', '色の案 C', BUSY))
        self.assertEqual(cc.outbox_children(), ['child-a'])

    def test_idle_child_is_not_held_or_counted(self):
        cc.note_queued('child-a', IDLE)
        self.assertFalse(cc.hold_for_busy_child('child-a', 'x', IDLE))
        self.assertEqual(cc.read_json(os.path.join(self.dash, 'child-queued.json'), {}), {})

    def test_flush_when_idle_as_one_message(self):
        cc.note_queued('child-a', BUSY)
        cc.hold_for_busy_child('child-a', '余白の案 B', BUSY)
        cc.hold_for_busy_child('child-a', '余白の案 C', BUSY)
        sent = []
        self.assertEqual(sync_live.flush_outbox(BUSY, send=lambda c, t: sent.append(t) or 0), [])
        self.assertEqual(sync_live.flush_outbox(IDLE, send=lambda c, t: sent.append(t) or 0), ['child-a'])
        self.assertEqual(len(sent), 1)
        self.assertIn('2 件をまとめて', sent[0])
        self.assertLess(sent[0].index('余白の案 B'), sent[0].index('余白の案 C'))
        self.assertEqual(cc.outbox_children(), [])
        self.assertEqual(cc.read_json(os.path.join(self.dash, 'child-queued.json'), {}), {})  # 送り終えたら、待たせた数の記録も空に戻る

    def test_failed_send_puts_back(self):
        cc.note_queued('child-a', BUSY)
        cc.hold_for_busy_child('child-a', '枠の案', BUSY)
        sync_live.flush_outbox(IDLE, send=lambda c, t: 1)
        self.assertEqual(len(cc.take_outbox('child-a')), 1)

    def test_rows_survive_a_watcher_stopped_while_sending(self):
        """送っている途中で監視が止まっても、取り出した預かりは預かりに残る"""
        cc.hold_for_busy_child('child-a', '目盛りの案', BUSY, force=True)

        def killed(child, text):
            raise KeyboardInterrupt  # 送りの途中で監視が止まる
        with self.assertRaises(KeyboardInterrupt):
            sync_live.flush_outbox(IDLE, send=killed)
        self.assertEqual([r['text'] for r in cc.peek_outbox('child-a')], ['目盛りの案'])

    def test_rows_added_while_sending_stay(self):
        cc.hold_for_busy_child('child-a', '凡例の案', BUSY, force=True)

        def send(child, text):
            cc.hold_for_busy_child('child-a', '送りの最中に足した案', BUSY, force=True)
            return 0
        self.assertEqual(sync_live.flush_outbox(IDLE, send=send), ['child-a'])
        self.assertEqual([r['text'] for r in cc.peek_outbox('child-a')], ['送りの最中に足した案'])

    def test_one_child_that_fails_does_not_block_the_next(self):
        for child in ('child-a', 'child-b'):
            cc.hold_for_busy_child(child, '軸の案', {}, force=True)

        def send(child, text):
            if child == 'child-a':
                raise ValueError('embedded null byte')
            return 0
        self.assertEqual(sync_live.flush_outbox({}, send=send), ['child-b'])
        self.assertEqual(cc.outbox_children(), ['child-a'])  # 送れなかった分は残る

    def test_control_characters_are_removed_before_sending(self):
        cc.hold_for_busy_child('child-a', 'Tests\x00nit の\t表\n次の行', {}, force=True)
        sent = []
        sync_live.flush_outbox(IDLE, send=lambda c, t: sent.append(t) or 0)
        self.assertIn('Testsnit の\t表\n次の行', sent[0])
        self.assertNotIn('\x00', sent[0])

    def test_rows_older_than_30_minutes_are_told_once(self):
        import time
        p = mock.patch.object(sync_live, 'DASH', self.dash)
        p.start()
        self.addCleanup(p.stop)
        cc.hold_for_busy_child('child-a', '余白の案', {}, force=True)
        cc.hold_for_busy_child('child-old', '登録に無い担当の分', {}, force=True)
        told, now = [], time.time()
        tell = lambda ok: lambda subject, body: told.append((subject, body)) or ok
        sync_live.notify_stuck_outbox(BUSY, now + 1700, tell(True))
        self.assertEqual(told, [])
        sync_live.notify_stuck_outbox(BUSY, now + 1900, tell(False))  # 通知を送れなかった回は、次の回にもう一度送る
        sync_live.notify_stuck_outbox(BUSY, now + 1960, tell(True))
        sync_live.notify_stuck_outbox(BUSY, now + 2020, tell(True))
        self.assertEqual([t[0] for t in told], ['OUTBOX-STUCK 1 人'] * 2)
        self.assertIn('child-a: 1 通', told[-1][1])
        self.assertNotIn('child-old', told[-1][1])


class ReplyWhileBusy(unittest.TestCase):
    """担当の手が空かないまま窓口へ連絡が続くときは、担当の最新の連絡への返事として預かりを届ける"""
    def setUp(self):
        self.dash = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dash, ignore_errors=True)
        p = mock.patch.object(cc, 'DASH', self.dash)
        p.start()
        self.addCleanup(p.stop)
        cfg = {'run_id': 'r1', 'runtime_cli': 'rt', 'children': {'child-a': 'session-a'}}
        fl = FakeLayers(runtime={'impl': RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        for t in (mock.patch.object(sync_live, 'load_config', return_value=cfg),
                  mock.patch.object(sync_live.coord_flow, 'coordinator_handle', return_value='sess:coord')):
            t.start()
            self.addCleanup(t.stop)
        p = mock.patch.object(coord_events, 'add')  # 届けた記録を共有の記録に書かない
        self.events = p.start()
        self.addCleanup(p.stop)

    def test_old_outbox_goes_as_reply_to_latest_message(self):
        import time
        cc.hold_for_busy_child('child-a', '影は付けない', {}, force=True)
        now = time.time() + 700
        msgs = [{'id': 'm-1', 'from_handle': 'sess:session-a', 'to_handle': runtime.run_handle('r1'), 'type': 'question', 'created_at': '2015-04-15T10:00:01Z'},
                {'id': 'm-2', 'from_handle': 'sess:session-a', 'to_handle': runtime.run_handle('r1'), 'type': 'status', 'created_at': '2015-04-15T10:00:02Z'}]
        sent = []
        ok = sync_live.reply_outbox_while_busy('child-a', now, inbox=lambda *a: (msgs, None), reply=lambda cfg, mid, body, me: (sent.append((mid, me, body)) or True, ''))
        self.assertTrue(ok)
        self.assertEqual(sent[0][:2], ('m-2', 'sess:coord'))  # 窓口のセッションの名前で返す
        self.assertIn('影は付けない', sent[0][2])
        self.assertEqual(cc.outbox_children(), [])

    def test_child_without_messages_gets_it_between_steps(self):
        """応答を終えて裏の処理を待つ担当は、作業中のまま変わらず、窓口への連絡も無いので、ずっと届かなかった"""
        import time
        now, sent = time.time() + 700, []
        cc.hold_for_busy_child('child-a', '影は付けない', {}, force=True)
        go = lambda code: sync_live.reply_outbox_while_busy('child-a', now, inbox=lambda *a: ([], None), reply=lambda *a: self.fail('返事の相手が無い'),
                                                            between=lambda cfg, sid, body, **kw: sent.append((sid, body)) or (code, ''))
        self.assertFalse(go(1))
        self.assertEqual(cc.outbox_children(), ['child-a'])  # 届かなければ残す
        self.assertTrue(go(0))
        self.assertEqual((self.events.call_args.args, self.events.call_args.kwargs['child'], self.events.call_args.kwargs['between_steps']), (('coord_send',), 'child-a', True))
        self.assertEqual(sent[-1][0], 'session-a')
        self.assertIn('影は付けない', sent[-1][1])
        self.assertEqual(cc.outbox_children(), [])

    def test_young_outbox_waits(self):
        cc.hold_for_busy_child('child-a', 'x', {}, force=True)
        self.assertFalse(sync_live.reply_outbox_while_busy('child-a', inbox=lambda *a: ([], None), reply=lambda *a: (True, '')))


if __name__ == '__main__':
    unittest.main()
