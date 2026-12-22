"""Orca のアダプターで、担当のセッションが開いていないときに、質問への返事 (reply) と振り返り (retro) を送らずに止めることを確認する。
開いているかは worktree ps --json の paneKey に担当のセッションの id があるかで見て、開いていれば orchestration reply で返す。
同じ流れをコアの側では試しの実行環境で確認している"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import layers  # noqa: E402

PS = {'result': {'worktrees': [{'path': '/w/child-a', 'agents': [{'paneKey': 'structured-agent-session-claude_00000000_0000_4000_8000_000000000001:1'}]}]}}
CFG = {'children': {'child-a': '00000000-0000-4000-8000-000000000001', 'child-z': '00000000-0000-4000-8000-000000000002'},
       'orca_app': 'orca-app', 'chat_send': '/x/orca-chat-send.mjs', 'orca_cli': 'orca', 'run_id': 'run-a'}


class GoneOnReplyAndRetro(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for mod in (coord, cc):
            p = mock.patch.object(mod, 'DASH', tmp.name)
            p.start()
            self.addCleanup(p.stop)
        for name, value in (('STATE', os.path.join(tmp.name, 'state.json')), ('load_config', mock.Mock(return_value=CFG))):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, fn):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[1:3] == ['worktree', 'ps']:
                return mock.Mock(stdout=json.dumps(PS), stderr='', returncode=0)
            return mock.Mock(stdout='{"ok":true}', stderr='', returncode=0)
        with mock.patch.object(cc.subprocess, 'run', side_effect=run), mock.patch.object(coord.subprocess, 'run', side_effect=run), \
                mock.patch.object(coord.coord_events, 'add'), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                code = fn()
            except SystemExit as e:
                code = e.code
        return code, [c for c in calls if c[1:3] != ['worktree', 'ps']], out.getvalue() + err.getvalue()

    def test_reply_to_gone_childs_question_is_held(self):
        code, sends, out = self.run_cmd(lambda: coord.carry({'reply_to': 'msg_0123456789ab'}, '【本人の答え】選択: 青の案', 1, 'child-z'))
        self.assertEqual(code, 4)
        self.assertEqual(sends, [])
        held = [r['text'] for r in cc.peek_outbox('child-z')]
        self.assertEqual(len(held), 1)
        self.assertTrue(held[0].startswith('【本人の答え】選択: 青の案'))
        self.assertIn('d1-child-z', held[0])  # 返事の道にも決定の id と記録の付け方を添える
        self.assertIn('child archive child-z', out)

    def test_reply_to_open_childs_question_is_sent(self):
        code, sends, _ = self.run_cmd(lambda: coord.carry({'reply_to': 'msg_0123456789ab'}, '選択: 青の案', 1, 'child-a'))
        self.assertEqual(code, 0)
        self.assertEqual(sends[0][1:3], ['orchestration', 'reply'])

    def test_retro_to_gone_child_stops_with_a_hint(self):
        with mock.patch.object(coord, 'chat_send') as send, mock.patch.object(coord, 'retro_command', return_value='/retro'):
            code, _, out = self.run_cmd(lambda: coord.child_retro(argparse.Namespace(key='child-z')))
        self.assertNotEqual(code, 0)
        send.assert_not_called()
        self.assertIn('child archive child-z', out)

    def test_unreadable_ps_warns_and_still_sends(self):
        def run(cmd, **kw):
            if cmd[1:3] == ['worktree', 'ps']:
                return mock.Mock(stdout='', stderr='unreachable', returncode=1)
            return mock.Mock(stdout='{"ok":true}', stderr='', returncode=0)
        with mock.patch.object(cc.subprocess, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(coord.hold_if_gone(CFG, 'child-z', CFG['children']['child-z'], 'y'))
        self.assertIn('確認せずに送る', out.getvalue())


if __name__ == '__main__':
    unittest.main()
