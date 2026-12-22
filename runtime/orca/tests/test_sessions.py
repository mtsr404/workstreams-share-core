"""Orca のセッションと worktree の形: セッションの id の 2 つの書き方・worktree ps の開いているセッション・worktree の親の読み書き。
閉じた worktree の担当へも、送りのコマンドは「送れた」と返す (Orca は閉じたセッションの記録にも書き込める) ので、送る前に開いているかを見る"""
import json
import os
import sys
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_common as cc  # noqa: E402

PS = {'result': {'worktrees': [{'path': '/w/proj-y/worker-i', 'agents': [{'paneKey': 'structured-agent-session-claude_abcdef02_0000_4000_8000_000000000003:1'}]}]}}
COORD_WT = '/w/proj-y/front'
KID_WT = '/w/proj-y/worker-i'


class SessionGone(unittest.TestCase):
    def test_both_id_forms_match(self):
        keys = cc.open_session_keys(PS)
        self.assertFalse(cc.session_gone('abcdef02-0000-4000-8000-000000000003', keys))
        self.assertFalse(cc.session_gone('claude_abcdef02_0000_4000_8000_000000000003', keys))
        self.assertTrue(cc.session_gone('abcdef02-0000-4000-8000-0000000000ff', keys))

    def test_unreadable_list_is_none(self):
        self.assertIsNone(cc.open_session_keys({'error': 'no list'}))

    def test_read_runs_worktree_ps(self):
        with mock.patch('subprocess.run', return_value=mock.Mock(stdout=json.dumps(PS), returncode=0)) as run:
            keys = cc.read_open_session_keys('orca')
        self.assertEqual(run.call_args[0][0], ['orca', 'worktree', 'ps', '--json'])
        self.assertEqual(keys, {'abcdef02-0000-4000-8000-000000000003'})
        with mock.patch('subprocess.run', return_value=mock.Mock(stdout='', returncode=1)):
            self.assertIsNone(cc.read_open_session_keys('orca'))


def fake_orca(parent):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[2] == 'show':
            w = {'path': KID_WT, **({'parentWorktreeId': f'repo::{parent}'} if parent else {})}
            return mock.Mock(stdout=json.dumps({'ok': True, 'result': {'worktree': w}}), stderr='')
        return mock.Mock(stdout=json.dumps({'ok': True}), stderr='')
    return run, calls


class EnsureParent(unittest.TestCase):
    def test_parent_is_the_coordinator_nothing_to_do(self):
        run, calls = fake_orca(COORD_WT)
        self.assertIsNone(cc.ensure_parent(KID_WT, COORD_WT, run=run))
        self.assertEqual(len(calls), 1)

    def test_no_parent_is_fixed_and_told(self):
        run, calls = fake_orca(None)
        note = cc.ensure_parent(KID_WT, COORD_WT, run=run)
        self.assertIn('前: なし', note)
        self.assertIn('付け直した', note)
        self.assertEqual(calls[1][1:7], ['worktree', 'set', '--worktree', f'path:{KID_WT}', '--parent-worktree', f'path:{COORD_WT}'])

    def test_other_parent_is_fixed(self):
        run, _ = fake_orca('/w/proj-y/elsewhere')
        self.assertIn('前: /w/proj-y/elsewhere', cc.ensure_parent(KID_WT, COORD_WT, run=run))

    def test_failure_says_the_command(self):
        def run(cmd, **kw):
            if cmd[2] == 'show':
                return mock.Mock(stdout=json.dumps({'ok': True, 'result': {'worktree': {'path': KID_WT}}}), stderr='')
            return mock.Mock(stdout=json.dumps({'ok': False, 'error': 'denied'}), stderr='')
        note = cc.ensure_parent(KID_WT, COORD_WT, run=run)
        self.assertIn('失敗した', note)
        self.assertIn('--parent-worktree path:', note)


class NotifyCoordinator(unittest.TestCase):
    def test_ok_is_read_from_the_orca_answer(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, 'notify.log')
            with mock.patch.object(cc, 'load_config', return_value={'run_id': 'run-0002', 'orca_cli': '/opt/bin/orca'}), \
                    mock.patch('subprocess.run', return_value=mock.Mock(stdout='{"ok": true}', stderr='', returncode=0)) as run:
                self.assertTrue(cc.notify_coordinator('件名 1', '本文 1', log_path=log))
            self.assertEqual(run.call_args[0][0][:4], ['/opt/bin/orca', 'orchestration', 'send', '--to'])
            with mock.patch.object(cc, 'load_config', return_value={'run_id': 'run-0002'}), \
                    mock.patch('subprocess.run', return_value=mock.Mock(stdout='{"ok": false}', stderr='refused', returncode=0)):
                self.assertFalse(cc.notify_coordinator('件名 2', '本文 2', log_path=log))
            with open(log) as f:
                self.assertEqual([x.split()[2] for x in f], ['OK', 'NG'])


if __name__ == '__main__':
    unittest.main()
