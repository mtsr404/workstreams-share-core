"""coord.py child reset <担当>: 担当の会話を空にし、引き継ぎの文書と取り決めを読ませて区切りの通知を 1 回返させる。
会話を空にするコマンドはエージェントのアダプター、手が空くのを待って送るのは実行環境のアダプター (ここでは試しのアダプター)"""
import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
from fakes import FakeLayers  # noqa: E402

RUNTIME = '''
CALLS = []
FAIL = []
WORDS = {'session_place': '画面', 'status_kind': 'report', 'not_idle_log': 'not-idle'}


def cmd(key, **kw):
    return {'status': 'rt send --kind report'}.get(key)


def send_command_then_file_when_idle(cfg, sid, command, wait_s, body_file, log_file, label='coord'):
    CALLS.append((sid, command, wait_s, body_file, label))
    return (False, '終了コード 1: まだ作業中') if FAIL else (True, None)
'''


class Reset(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dash = os.path.join(t.name, 'dash')
        self.wt = os.path.join(t.name, 'helper-a')
        os.makedirs(os.path.join(self.wt, '.scratch'))
        os.makedirs(self.dash)
        self.cfg = {'children': {'helper-a': 's-a'}}
        self.layers = FakeLayers(runtime={'impl': RUNTIME}, agent={'impl': "RESTART_COMMAND = '/wipe'\n"})
        self.layers.__enter__()
        self.addCleanup(self.layers.__exit__)
        self.events = mock.Mock()
        for p in (mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord, 'load_config', return_value=self.cfg),
                  mock.patch.object(coord.coord_common, 'resolve_worktree', return_value=self.wt),
                  mock.patch.object(coord.coord_common, 'read_open_session_keys', return_value=None),
                  mock.patch.object(coord.coord_events, 'add', self.events)):
            p.start()
            self.addCleanup(p.stop)

    def run_reset(self, child='helper-a', **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.child_reset(argparse.Namespace(child=child, dry_run=False, **kw))
                return 0, out.getvalue()
            except SystemExit as e:
                return e.code, out.getvalue()

    def sent(self):
        return self.layers.module('runtime').CALLS

    def test_needs_the_handoff_document(self):
        code, out = self.run_reset()
        self.assertNotEqual(code, 0)
        self.assertIn('担当に .scratch/handoff.md を書かせてから流す', out)
        self.assertEqual(self.sent(), [])

    def test_clears_when_idle_then_sends_the_first_input(self):
        handoff = os.path.join(self.wt, '.scratch', 'handoff.md')
        open(handoff, 'w').close()
        code, out = self.run_reset()
        self.assertEqual(code, 0, out)
        [(sid, command, wait_s, body, label)] = self.sent()
        self.assertEqual((sid, command, wait_s, label), ('s-a', '/wipe', 1800, 'child-reset'))
        with open(body, encoding='utf-8') as f:
            text = f.read()
        self.assertTrue(text.startswith('窓口からです。helper-a の会話を空にした。続きは引き継ぎの文書から始める。\n'))
        self.assertIn(f'1. 引き継ぎの文書 {handoff} を全部読む', text)
        self.assertIn('child-protocol.md を読む', text)
        self.assertIn('rt send --kind report で窓口へ 1 回返す', text)
        self.assertIn('会話を空にした (/wipe を送った)', out)
        self.assertIn(' report を 1 回返させる。', out)
        self.events.assert_called_once_with('coord_send', child='helper-a', body=f'[会話を空にする] /wipe の後に送る文: {body}')

    def test_not_idle_or_refused_command_fails_without_the_handoff_text(self):
        # 手が空かなかった・コマンドが断られたときは、終了コードを 0 以外にして「空にできなかった」と出す (「空にした」と書いた文は送らない)
        open(os.path.join(self.wt, '.scratch', 'handoff.md'), 'w').close()
        self.layers.module('runtime').FAIL.append(1)
        code, out = self.run_reset()
        self.assertNotEqual(code, 0)
        self.assertIn('空にできなかった', out)
        self.assertIn('まだ作業中', out)
        self.events.assert_not_called()

    def test_dry_run_writes_the_text_only(self):
        open(os.path.join(self.wt, '.scratch', 'handoff.md'), 'w').close()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.child_reset(argparse.Namespace(child='helper-a', dry_run=True))
        self.assertIn('流さなかった (--dry-run)', out.getvalue())
        self.assertEqual(self.sent(), [])

    def test_child_not_in_config_or_without_session_stops(self):
        code, _ = self.run_reset(child='helper-none')
        self.assertNotEqual(code, 0)
        open(os.path.join(self.wt, '.scratch', 'handoff.md'), 'w').close()
        with mock.patch.object(coord.coord_common, 'read_open_session_keys', return_value=set()), \
                mock.patch.object(coord.coord_common, 'session_gone', return_value=True):
            code, out = self.run_reset()
        self.assertNotEqual(code, 0)
        self.assertIn('helper-a の画面がどこにも開いていない', out)
        self.assertEqual(self.sent(), [])


class WithoutAdapters(unittest.TestCase):
    def test_stops_when_the_agent_cannot_clear(self):
        with tempfile.TemporaryDirectory() as d, FakeLayers():
            wt = os.path.join(d, 'helper-a')
            os.makedirs(os.path.join(wt, '.scratch'))
            open(os.path.join(wt, '.scratch', 'handoff.md'), 'w').close()
            with mock.patch.object(coord, 'DASH', d), mock.patch.object(coord, 'load_config', return_value={'children': {'helper-a': 's-b'}}), \
                    mock.patch.object(coord.coord_common, 'resolve_worktree', return_value=wt), \
                    mock.patch.object(coord.coord_common, 'read_open_session_keys', return_value=None), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                coord.child_reset(argparse.Namespace(child='helper-a', dry_run=False))


if __name__ == '__main__':
    unittest.main()
