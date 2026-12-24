"""作業中の担当への送りの預かり。作業中の担当へは 1 通までを送り、それより後は預かって、手が空いたときに 1 通にまとめて送る"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import time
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
        for module in (cc, sync_live):
            p = mock.patch.object(module, 'DASH', self.dash)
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

    def test_a_child_no_longer_registered_is_left_alone(self):
        for child in ('child-a', 'child-closed'):
            cc.hold_for_busy_child(child, '軸の案', {}, force=True)
        sent = []
        with mock.patch.object(sync_live, 'load_config', return_value={'children': {'child-a': 's'}}):
            sync_live.flush_outbox({}, send=lambda c, t: sent.append(c) or 0)
        self.assertEqual((sent, cc.outbox_children()), (['child-a'], ['child-closed']))

    def test_control_characters_are_removed_before_sending(self):
        cc.hold_for_busy_child('child-a', 'Tests\x00nit の\t表\n次の行', {}, force=True)
        sent = []
        sync_live.flush_outbox(IDLE, send=lambda c, t: sent.append(t) or 0)
        self.assertIn('Testsnit の\t表\n次の行', sent[0])
        self.assertNotIn('\x00', sent[0])

    def stuck(self, now, ok=True):
        told = []
        sync_live.notify_stuck_outbox(BUSY, now, lambda subject, body: told.append((subject, body)) or ok)
        return told

    def test_old_rows_are_told_and_told_again_while_they_stay(self):
        """1 回だけの通知を読み落とし、何時間も届いていないことに気付かなかった"""
        cc.hold_for_busy_child('child-a', '余白の案', {}, force=True)
        cc.hold_for_busy_child('child-old', '登録に無い担当の分', {}, force=True)
        now = time.time()
        self.assertEqual(self.stuck(now + 800), [])
        self.assertEqual(len(self.stuck(now + 1000, ok=False)), 1)  # 通知を送れなかった回は、次の回にもう一度送る
        told = self.stuck(now + 1060)
        self.assertEqual(told[0][0], 'OUTBOX-STUCK 1 人')
        self.assertIn('child-a: 1 通', told[0][1])
        self.assertNotIn('child-old', told[0][1])
        self.assertEqual(self.stuck(now + 1120), [])
        self.assertEqual(len(self.stuck(now + 1060 + 1800)), 1)

    def test_a_refused_send_is_told_at_once_with_the_reason(self):
        """断られた理由も担当の名前も残らず、どの連絡が届いていないか分からなかった"""
        cc.hold_for_busy_child('child-a', '余白の案', {}, force=True)
        def send(child, text):
            raise RuntimeError('宛先が閉じている')
        now, out = time.time(), io.StringIO()
        with contextlib.redirect_stdout(out):
            sync_live.flush_outbox(IDLE, send=send)
            self.assertEqual(self.stuck(now), [])  # 1 回だけの失敗では通知しない
            sync_live.flush_outbox(IDLE, send=send)
        self.assertRegex(out.getvalue(), r'outbox error child-a \(1 通、古い物は \d\d-\d\d \d\d:\d\d、続けて 2 回目\): .*宛先が閉じている')
        self.assertIn('続けて 2 回断られた', self.stuck(now)[0][1])
        sync_live.flush_outbox(IDLE, send=lambda c, t: 0)
        self.assertEqual(cc.read_json(os.path.join(self.dash, 'outbox-failed.json'), None), {})  # 届いたら数え直す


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
                  mock.patch.object(sync_live, 'DASH', self.dash), mock.patch.object(sync_live, 'STATE', os.path.join(self.dash, 'state.json')),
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

    def test_a_refused_reply_falls_back_and_leaves_the_reason(self):
        """返事が断られると、理由を残さずに同じ送り方だけを毎分繰り返し、何時間も届かなかった"""
        cc.hold_for_busy_child('child-a', '影は付けない', {}, force=True)
        msgs = [{'id': 'm-1', 'from_handle': 'sess:session-a', 'to_handle': runtime.run_handle('r1'), 'type': 'status', 'created_at': '2015-04-15T10:00:01Z'}]
        out, sent = io.StringIO(), []
        go = lambda code: sync_live.reply_outbox_while_busy('child-a', time.time() + 700, inbox=lambda *a: (msgs, None), reply=lambda *a: (False, '返事は断る'),  # noqa: E731
                                                            between=lambda cfg, sid, body, **kw: sent.append(body) or (code, '混んでいる'))
        with contextlib.redirect_stdout(out):
            self.assertFalse(go(1))
            self.assertIn('m-1 への返事: 返事は断る / 作業の途中で読ませる送り: 混んでいる', out.getvalue())
            self.assertEqual(cc.outbox_children(), ['child-a'])
            self.assertTrue(go(0))
        self.assertEqual((len(sent), cc.outbox_children()), (2, []))

    def test_a_child_whose_next_turn_can_be_queued_does_not_wait(self):
        """作業中が何時間も続く別の機械の担当へ、手が空くのを待って届かなかった"""
        cc.hold_for_busy_child('child-a', '影は付けない', {}, force=True)
        never = lambda *a, **kw: self.fail('ほかの送り方は使わない')  # noqa: E731
        sent = []
        self.assertTrue(sync_live.reply_outbox_while_busy('child-a', inbox=never, reply=never, between=never, queue=lambda cfg, sid, body: sent.append((sid, body)) or (0, '')))
        self.assertEqual((sent[0][0], '影は付けない' in sent[0][1], cc.outbox_children()), ('session-a', True, []))
        self.assertTrue(self.events.call_args.kwargs['queued_turn'])
        cc.hold_for_busy_child('child-a', '影は付ける', {}, force=True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(sync_live.reply_outbox_while_busy('child-a', queue=lambda *a: (1, '相手の機械が答えない')))
        self.assertIn('答えない', cc.read_json(os.path.join(self.dash, 'outbox-failed.json'), {})['child-a']['why'])

    def test_young_outbox_waits(self):
        cc.hold_for_busy_child('child-a', 'x', {}, force=True)
        self.assertFalse(sync_live.reply_outbox_while_busy('child-a', inbox=lambda *a: ([], None), reply=lambda *a: (True, '')))


if __name__ == '__main__':
    unittest.main()
