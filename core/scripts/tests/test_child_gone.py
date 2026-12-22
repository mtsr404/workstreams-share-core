"""登録に残っているのにセッションが開いていない担当への送り。
閉じた worktree の担当へ送ると、送りのスクリプトは「送れた」と返しても届いていない
(閉じたセッションの記録にも書き込めてしまう)。届かない送りを送れたと言わない"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402

CFG = {'children': {'child-p': '00000000-0000-4000-8000-000000000001', 'child-z': '00000000-0000-4000-8000-000000000009'},
       'auditor': 'child-z'}

# 試しの実行環境: 開いているセッションは child-p だけ。送りは記録するだけで「送れた」と返す
# (実行環境の worktree の一覧の読み方・送り方は、そのアダプターのテストで確認する)
FAKE_RUNTIME = '''
SENT = []
def read_open_session_keys(cli_path=None):
    return {'00000000-0000-4000-8000-000000000001'}
def send_to_session(cfg, sid, body, queue=True, tmp_dir=None):
    SENT.append((sid, body))
    return 0, ''
'''


class SessionGone(unittest.TestCase):
    """開いているセッションの集合が読めない・空なら判断しない (届くか分からないので止めずに送る)。読み方は実行環境のアダプターのテスト"""
    def test_unreadable_or_empty_list_does_not_judge(self):
        self.assertFalse(cc.session_gone('00000000-0000-4000-8000-000000000009', None))
        self.assertFalse(cc.session_gone('00000000-0000-4000-8000-000000000009', set()))
        self.assertTrue(cc.session_gone('00000000-0000-4000-8000-000000000008', {cc.session_key('child-p')}))


class DeliverHoldsForGone(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        for mod in (coord, cc):
            p = mock.patch.object(mod, 'DASH', tmp.name)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'STATE', os.path.join(tmp.name, 'state.json'))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'load_config', return_value=CFG)
        p.start()
        self.addCleanup(p.stop)

    def deliver(self, child):
        with FakeLayers(runtime={'impl': FAKE_RUNTIME}) as fl, \
                mock.patch.object(coord.coord_events, 'add'), contextlib.redirect_stdout(io.StringIO()) as out:
            code = coord.deliver(child, None, '監査役へ: ラベルの文字を見直して')
            sends = list(fl.module('runtime').SENT)
        return code, sends, out.getvalue()

    def test_gone_child_is_held_not_sent(self):
        code, sends, out = self.deliver('child-z')
        self.assertNotEqual(code, 0)  # 窓口に「送れた」と見せない
        self.assertEqual(sends, [])
        self.assertEqual([r['text'] for r in cc.peek_outbox('child-z')], ['監査役へ: ラベルの文字を見直して'])
        self.assertIn('child archive child-z', out)

    def test_open_child_is_sent(self):
        code, sends, _ = self.deliver('child-p')
        self.assertEqual(code, 0)
        self.assertEqual(len(sends), 1)
        self.assertEqual(cc.peek_outbox('child-p'), [])


T0 = 1_000_000_000.0


class WatcherTellsOnce(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for mod, name, value in ((sync_live, 'GONE_NOTIFIED', os.path.join(tmp.name, 'gone.json')), (sync_live, 'GONE_SEEN', os.path.join(tmp.name, 'gone-seen.json')),
                                 (cc, 'DASH', tmp.name)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(sync_live, 'load_config', return_value=CFG)
        p.start()
        self.addCleanup(p.stop)

    def test_tells_once_and_again_after_reopen(self):
        told = []
        notify = lambda subject, body: told.append((subject, body))  # noqa: E731
        cc.hold_for_busy_child('child-z', '棚の数えの続き', {}, force=True)
        data = {'children': {'child-p': {'working': False}, 'child-z': {'gone': True}}}
        wait = sync_live.GONE_CONFIRM_S
        self.assertEqual(sync_live.notify_gone_children(data, notify, now_s=T0), [])  # 初めて無いと見ただけでは言わない
        self.assertEqual(sync_live.notify_gone_children(data, notify, now_s=T0 + wait), ['child-z'])
        self.assertEqual(sync_live.notify_gone_children(data, notify, now_s=T0 + wait + 60), [])  # 2 回目は言わない
        self.assertEqual(len(told), 1)
        self.assertIn('監査役 child-z', told[0][1])
        self.assertIn('送信キューに 1 通', told[0][1])
        sync_live.notify_gone_children({'children': {'child-z': {}}}, notify, now_s=T0 + wait + 120)  # 開き直した
        sync_live.notify_gone_children(data, notify, now_s=T0 + wait + 180)  # また閉じた
        sync_live.notify_gone_children(data, notify, now_s=T0 + 2 * wait + 180)
        self.assertEqual(len(told), 2)

    def test_everyone_gone_for_a_moment_after_restart_is_not_told(self):
        """実行環境が起動し直した直後は全員のセッションが無いように見える。もう一度見て戻っていれば通知しない"""
        told = []
        notify = lambda subject, body: told.append(subject)  # noqa: E731
        everyone_gone = {'children': {'child-p': {'gone': True}, 'child-z': {'gone': True}}}
        back = {'children': {'child-p': {}, 'child-z': {}}}
        sync_live.notify_gone_children(everyone_gone, notify, now_s=T0)
        sync_live.notify_gone_children(everyone_gone, notify, now_s=T0 + 60)
        sync_live.notify_gone_children(back, notify, now_s=T0 + 120)
        sync_live.notify_gone_children(everyone_gone, notify, now_s=T0 + sync_live.GONE_CONFIRM_S + 10)  # 消えた時刻は数え直す
        self.assertEqual(told, [])

    def test_outbox_is_not_flushed_to_gone_child(self):
        cc.hold_for_busy_child('child-z', '棚の数えの続き', {}, force=True)
        sent = []
        with mock.patch.object(cc, 'reset_queued_for_idle'):
            sync_live.flush_outbox({'child-z': {'gone': True}}, send=lambda c, t: sent.append(c) or 0)
        self.assertEqual(sent, [])
        self.assertEqual(len(cc.peek_outbox('child-z')), 1)

    def test_snapshot_marks_gone(self):
        states = {cc.session_key(CFG['children']['child-p']): {'state': 'done'}}
        with mock.patch.object(sync_live, 'agent_states', return_value=states), \
                mock.patch.object(sync_live, 'tail', return_value={'items': [], 'working': False}), \
                mock.patch.object(sync_live, 'read_reports', return_value=[]), \
                mock.patch.object(sync_live, 'container_usage', return_value={}):
            data, _ = sync_live.snapshot()
        self.assertTrue(data['children']['child-z'].get('gone'))
        self.assertFalse(data['children']['child-p'].get('gone'))


if __name__ == '__main__':
    unittest.main()
