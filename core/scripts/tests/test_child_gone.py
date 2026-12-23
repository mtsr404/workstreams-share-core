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
        for mod, name, value in ((sync_live, 'GONE_NOTIFIED', os.path.join(tmp.name, 'gone.json')), 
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
        self.assertEqual(sync_live.notify_gone_children(data, notify), ['child-z'])
        self.assertEqual(sync_live.notify_gone_children(data, notify), [])  # 2 回目は言わない
        self.assertEqual(len(told), 1)
        self.assertIn('監査役 child-z', told[0][1])
        self.assertIn('送信キューに 1 通', told[0][1])
        sync_live.notify_gone_children({'children': {'child-z': {}}}, notify)  # 開き直した
        sync_live.notify_gone_children(data, notify)  # また閉じた
        self.assertEqual(len(told), 2)

    def test_not_told_while_only_missing_from_the_list(self):
        self.assertEqual(sync_live.notify_gone_children({'children': {'child-z': {'missing_since': T0}}}, lambda *a: self.fail('通知した')), [])

    def test_outbox_is_not_flushed_to_gone_child(self):
        cc.hold_for_busy_child('child-z', '棚の数えの続き', {}, force=True)
        sent = []
        with mock.patch.object(cc, 'reset_queued_for_idle'):
            for state in ({'gone': True}, {'missing_since': T0}):
                sync_live.flush_outbox({'child-z': state}, send=lambda c, t: sent.append(c) or 0)
            self.assertEqual(sent, [])
            self.assertEqual(len(cc.peek_outbox('child-z')), 1)
            sync_live.flush_outbox({'child-z': {}}, send=lambda c, t: sent.append(c) or 0)
        self.assertEqual(sent, ['child-z'], '一覧に戻れば届ける')

    def look(self, now_s, before=None, listed=('child-p',), last_at_ms=None, tail=None):
        states = {cc.session_key(CFG['children'][n]): {'state': 'done'} for n in listed}
        messages = [{'role': 'assistant', 'text': '数えている', 'at_ms': last_at_ms}] if last_at_ms else []
        with mock.patch.object(sync_live, 'agent_states', return_value=states), \
                mock.patch.object(sync_live, 'tail', tail or (lambda sid: {'messages': messages, 'working': False})), \
                mock.patch.object(sync_live, 'read_reports', return_value=[]), \
                mock.patch.object(sync_live, 'container_usage', return_value={}):
            return sync_live.snapshot(previous=before or {}, now_s=now_s)[0]

    def test_gone_only_after_the_wait(self):
        """起動し直した直後の一覧には一部の担当しか載らない。載っていないだけでは「無い」と書かず、載らないまま動きも無ければ書く"""
        first = self.look(T0)
        self.assertEqual(first['children']['child-z'].get('missing_since'), T0)
        self.assertNotIn('gone', first['children']['child-z'])
        self.assertNotIn('missing_since', first['children']['child-p'])
        soon = self.look(T0 + 299, first)
        self.assertNotIn('gone', soon['children']['child-z'])
        self.assertTrue(self.look(T0 + 300, soon)['children']['child-z'].get('gone'))
        back = self.look(T0 + 300, soon, listed=('child-p', 'child-z'))
        self.assertNotIn('missing_since', back['children']['child-z'])
        self.assertNotIn('gone', self.look(T0 + 310, back)['children']['child-z'], '消えた時刻は数え直す')

    def test_moving_conversation_is_not_gone(self):
        before = {'children': {'child-z': {'missing_since': T0}}}
        self.assertNotIn('gone', self.look(T0 + 900, before, last_at_ms=(T0 + 700) * 1000)['children']['child-z'])
        self.assertTrue(self.look(T0 + 1000, before, last_at_ms=(T0 + 700) * 1000)['children']['child-z'].get('gone'))

    def test_unreadable_conversation_or_list(self):
        def fail(sid):
            raise RuntimeError('読めない')
        first = self.look(T0, tail=fail)['children']['child-z']
        self.assertEqual((first.get('missing_since'), first.get('gone')), (T0, None))
        self.assertTrue(self.look(T0 + 300, {'children': {'child-z': first}}, tail=fail)['children']['child-z'].get('gone'))
        self.assertNotIn('missing_since', self.look(T0 + 300, {'children': {'child-z': first}}, listed=())['children']['child-z'], '空の一覧では判断しない')

    def test_the_added_record_does_not_say_gone_while_missing(self):
        [line] = cc.facts_for_text('', {}, [], {'child-z': {'missing_since': T0, 'last_at': '03:11'}}, children=('child-z',))
        self.assertIn('終わったとは限らない', line)
        self.assertIn('最後の動き 03:11', line)
        self.assertNotIn('届かない', line)


if __name__ == '__main__':
    unittest.main()
