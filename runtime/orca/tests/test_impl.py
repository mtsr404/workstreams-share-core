"""実行環境のアダプター Orca: CLI の答えをインターフェースの一般の形にする所と、セッションの id のそろえ方"""
import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402
import runtime  # noqa: E402

impl = layers.impl('runtime')
NOW = 1_428_100_000.0
H = 3600


def ms(ago):
    return int((NOW - ago) * 1000)


def agent(state, ago):
    return {'paneKey': 'structured-agent-session-claude_1a2b3c4d_5e6f_4a7b_8c9d_0123456789ab:1', 'state': state, 'stateStartedAt': ms(ago), 'updatedAt': ms(ago)}


def runner_for(worktrees=(), tabs=()):
    def run(cmd, timeout=60):
        if cmd[1:3] == ['worktree', 'ps']:
            return 0, json.dumps({'ok': True, 'result': {'worktrees': list(worktrees)}}), ''
        if cmd[1:3] == ['tab', 'list']:
            return 0, json.dumps({'ok': True, 'result': {'tabs': list(tabs)}}), ''
        if cmd[1:3] == ['orchestration', 'run-current']:
            return 0, json.dumps({'ok': True, 'result': {'run': {'id': 'run_me'}}}), ''
        if cmd[1:3] == ['orchestration', 'send']:
            return 0, json.dumps({'ok': True}), ''
        raise AssertionError(cmd)
    return run


class Worktrees(unittest.TestCase):
    def one(self, **w):
        return runtime.worktrees(runner_for([{'path': '/w/a/', **w}]))['/w/a']

    def test_working_or_blocked_is_busy(self):
        self.assertTrue(self.one(agents=[agent('done', 5 * H), agent('working', 10)])['busy'])
        self.assertTrue(self.one(agents=[agent('blocked', 5 * H)])['busy'])
        self.assertFalse(self.one(agents=[agent('done', 5 * H)])['busy'])

    def test_latest_agent_update_then_last_activity(self):
        self.assertAlmostEqual(self.one(agents=[agent('done', 5 * H), agent('done', 3 * H)])['last_active_s'], NOW - 3 * H, delta=1)
        self.assertAlmostEqual(self.one(agents=[], lastActivityAt=ms(4 * H))['last_active_s'], NOW - 4 * H, delta=1)
        self.assertIsNone(self.one(agents=[])['last_active_s'])

    def test_main_worktree(self):
        self.assertTrue(self.one(isMainWorktree=True)['main'])


class Tabs(unittest.TestCase):
    def test_active_counts_as_loaded(self):
        got = runtime.browser_pages(runner_for(tabs=[{'url': 'http://localhost:1/', 'active': True}, {'url': 'http://localhost:2/'}]))
        self.assertEqual(got, [{'url': 'http://localhost:1/', 'loaded': True}, {'url': 'http://localhost:2/', 'loaded': False}])


class Runs(unittest.TestCase):
    def test_run_current_and_send(self):
        self.assertEqual(runtime.run_current(runner_for()), 'run_me')
        self.assertTrue(runtime.notify('run_b', 's', 'b', runner=runner_for())[0])

    def test_worktree_path_gives_the_root_and_the_name(self):
        import re
        m = re.match(runtime.worktree_path_pattern(), '/home/u/.orca/worktrees/repo/kid-a/src/x.py')
        self.assertEqual(m.groups(), ('/home/u/.orca/worktrees/repo/kid-a', 'kid-a'))
        self.assertIsNone(re.search(runtime.worktree_path_pattern(), '/home/u/repo/src'))


class SessionKey(unittest.TestCase):
    def test_env_and_list_forms_match(self):
        self.assertEqual(runtime.session_key('claude_1a2b3c4d_5e6f_4a7b'), runtime.session_key('1A2B3C4D-5E6F-4a7b'))


class Words(unittest.TestCase):
    def test_commands_and_patterns_come_from_the_adapter(self):
        self.assertIn('--type question', runtime.cmd('ask'))
        self.assertRegex('orca orchestration send --to x --type question', runtime.pattern('ask_sent'))
        self.assertEqual(runtime.cmd('set_parent', child='/c', parent='/p'), impl.COMMANDS['set_parent'].replace('{child}', '/c').replace('{parent}', '/p'))



class OpenUrlTab(unittest.TestCase):
    def test_moves_to_the_worktree_before_switching_the_tab(self):
        from unittest import mock
        calls = []

        def call(cfg, *args, timeout=60):
            calls.append(args[:2])
            page = {'browserPageId': 'page-a', 'result': '{"href": "file:///w/a.html", "title": "a", "text": "a"}'}
            return {'ok': True, 'result': {**page, 'tab': page, 'tabs': []}}
        with mock.patch.object(impl, 'json_call', side_effect=call), mock.patch.object(impl, 'screen_url', return_value=None), mock.patch.object(impl.time, 'sleep'):
            res = impl.open_url_view({}, '/w', '/w/a.html', True)
        self.assertEqual((res['ok'], res['moved']), (True, 'activate'))
        self.assertLess(calls.index(('worktree', 'activate')), calls.index(('tab', 'switch')))

    def test_move_view_always_activates(self):
        calls = []
        self.assertEqual(impl.move_view_to_worktree(lambda *a: calls.append(a) or {'ok': True}, '/w', 'path:/w'), 'activate')
        self.assertEqual(calls, [('worktree', 'activate', '--worktree', 'path:/w')])
        self.assertEqual(impl.move_view_to_worktree(lambda *a: {'ok': False}, '/w', 'path:/w'), 'activate-failed')


class RemoveWorktree(unittest.TestCase):
    """閉じた担当の worktree の片付け: orca worktree rm に片付けのフックと、入り済みのブランチを消す指定を付ける"""
    def test_rm_runs_hooks_and_deletes_merged_branch(self):
        from unittest import mock
        seen = []

        def run(argv, **kw):
            seen.append(argv)
            return mock.Mock(returncode=0, stdout='{"ok": true}', stderr='')
        self.assertEqual(impl.remove_worktree('orca', '/w/a', True, run=run), (True, None))
        self.assertEqual(seen[0], ['orca', 'worktree', 'rm', '--worktree', 'path:/w/a', '--run-hooks', '--delete-branch', '--force', '--json'])
        ok, err = impl.remove_worktree('orca', '/w/a', False, run=lambda argv, **kw: mock.Mock(returncode=1, stdout='', stderr='archive hook failed'))
        self.assertFalse(ok)
        self.assertIn('archive hook failed', err)


class MessageShapes(unittest.TestCase):
    """エージェントのテストが試しの記録を作るインターフェース (delivered_text・send_line) が、Orca の読む側 (delivered_message・message_command) と合う"""

    def test_delivered_text_is_read_back(self):
        text = runtime.delivered_text('窓口', 'status', 'Re: 題', '本文の行', reply='orca orchestration reply --id msg_1')
        self.assertTrue(text.startswith(runtime.word('sent_marker')))
        self.assertEqual(runtime.delivered_message(text)['subject'], 'Re: 題')
        self.assertEqual(runtime.delivered_message(text)['body'], '本文の行')

    def test_send_line_is_read_as_a_question(self):
        line = runtime.send_line('ask', 'run:r', '件名', "本文の 'x'")
        self.assertRegex(line, runtime.pattern('ask_sent'))
        m = runtime.message_command(line)
        self.assertEqual((m or {}).get('subject'), '件名')

    def test_body_file_path_stops_at_the_shell_separator(self):
        # 送るのに続けて ; や && で別のコマンドをつないでも、本文のファイルの道に区切りの記号を含めない
        # (含めると、先にあるファイルを「まだ無い」と読み、送る時の検査が止める)
        for tail in ('; rm -f /tmp/x', ' ; rm -f /tmp/x', '&& echo ok', ' | tail -1'):
            line = runtime.send_line('ask', 'run:r', '件名', '本文').split(' --body ')[0] + ' --body-file /tmp/body.md' + tail
            m = runtime.message_command(line)
            self.assertEqual((m or {}).get('body_file'), '/tmp/body.md', tail)
        line = runtime.send_line('ask', 'run:r', 'a; b', '本文').split(' --body ')[0] + " --body-file '/tmp/a b.md'"
        m = runtime.message_command(line)
        self.assertEqual(m['subject'], 'a; b', '引用符の中の ; は区切りではない')
        self.assertEqual(m['body_file'], '/tmp/a b.md')


if __name__ == '__main__':
    unittest.main()
