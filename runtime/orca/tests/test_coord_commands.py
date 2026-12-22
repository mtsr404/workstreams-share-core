"""実行環境のアダプター Orca: 窓口のコマンド (coord.py) が使う送り・始め直し・worktree の一覧・受信箱の、Orca での形"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402
import runtime  # noqa: E402

impl = layers.impl('runtime')
CFG = {'children': {'worker-j': 'sid'}, 'orca_app': 'orca-app', 'chat_send': '/x/orca-chat-send.mjs', 'orca_cli': 'orca', 'run_id': 'run-0003'}


class SendBetweenSteps(unittest.TestCase):
    """作業中の担当へ、実行中の tool call が終わった所で読ませる送り (orchestration send)"""
    def send(self, stdout='{"ok":true}', code=0):
        seen = {}

        def run(argv, **kw):
            seen['argv'] = argv
            with open(argv[argv.index('--body-file') + 1], encoding='utf-8') as f:
                seen['body'] = f.read()
            return mock.Mock(stdout=stdout, stderr='', returncode=code)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(subprocess, 'run', side_effect=run):
            seen['code'], _ = runtime.send_between_steps(CFG, 'sid', '余白は `8px`', subject='余白の答え', sender='sess:coord', tmp_dir=d)
            self.assertEqual(os.listdir(d), [])  # 本文の一時ファイルは残さない
        return seen

    def test_goes_by_mail_that_wakes_and_does_not_interrupt(self):
        got = self.send()
        argv = got['argv']
        self.assertEqual((got['code'], got['body'], argv[1:3]), (0, '余白は `8px`', ['orchestration', 'send']))
        value = lambda k: argv[argv.index(k) + 1]  # noqa: E731
        self.assertEqual((value('--to'), value('--type'), value('--subject'), value('--from'), value('--run')),
                         (impl.session_handle('sid'), 'handoff', '余白の答え', 'sess:coord', 'run-0003'))
        self.assertNotIn('--interrupt', argv)

    def test_child_with_its_own_run_gets_one_more_send_with_that_run(self):
        no = '{"ok":false,"error":{"code":"%s","message":"sess belongs to Run run_other9, not explicitly requested Run run-0003. x"}}'
        for second, want in (('{"ok":true}', 0), (no % 'recipient_run_mismatch', 1)):
            runs, answers = [], [(1, no % 'recipient_run_mismatch'), (0 if want == 0 else 1, second)]

            def run(argv, **kw):
                runs.append(argv[argv.index('--run') + 1])
                self.assertTrue(os.path.exists(argv[argv.index('--body-file') + 1]))
                code, out = answers.pop(0)
                return mock.Mock(stdout=out, stderr='', returncode=code)
            with tempfile.TemporaryDirectory() as d, mock.patch.object(subprocess, 'run', side_effect=run):
                code, _ = runtime.send_between_steps(CFG, 'sid', '本文', tmp_dir=d)
            self.assertEqual((bool(code), runs), (bool(want), ['run-0003', 'run_other9']))
        self.assertNotEqual(self.send(no % 'consumer_fenced', 1)['code'], 0)  # ほかの断りでは送り直さない

    def test_refusal_is_a_failure(self):
        self.assertNotEqual(self.send('{"ok":false}')['code'], 0)
        self.assertNotEqual(self.send('', 1)['code'], 0)


class NotifyKind(unittest.TestCase):
    def test_ask_goes_as_a_question_and_the_rest_as_status(self):
        for kw, want in (({}, 'status'), ({'kind': 'ask'}, 'question')):
            seen = []
            runtime.notify('run-0003', '凡例', '本文', cfg=CFG, runner=lambda argv: seen.append(argv) or (0, '{"ok":true}', ''), **kw)
            self.assertEqual(seen[0][seen[0].index('--type') + 1], want)


class SendToSession(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name

    def argv(self, **kw):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout='{"sent":true}', stderr='', returncode=0)) as run:
            code, out = runtime.send_to_session(CFG, 'sid', '本文', tmp_dir=self.dir, **kw)
        self.assertEqual((code, out), (0, '{"sent":true}'))
        self.assertEqual(run.call_args.kwargs['env'].get('ELECTRON_RUN_AS_NODE'), '1')
        return run.call_args.args[0]

    def test_queue_if_active_unless_interrupting(self):
        """既定は待ち (--queue: 作業中なら手が空いたときに届く)。割り込みは --queue を付けない"""
        argv = self.argv()
        self.assertEqual(argv[:3], ['orca-app', '/x/orca-chat-send.mjs', 'sid'])
        self.assertIn('--queue', argv)
        self.assertNotIn('--queue', self.argv(queue=False))

    def test_body_goes_by_file_and_the_file_is_removed(self):
        seen = {}

        def run(argv, **kw):
            path = argv[argv.index('--file') + 1]
            with open(path, encoding='utf-8') as f:
                seen['body'] = f.read()
            return mock.Mock(stdout='', stderr='', returncode=0)
        with mock.patch.object(subprocess, 'run', side_effect=run):
            runtime.send_to_session(CFG, 'sid', '長い本文', tmp_dir=self.dir)
        self.assertEqual(seen['body'], '長い本文')
        self.assertEqual(os.listdir(self.dir), [])

    def test_long_body_does_not_go_on_the_command_line(self):
        """引数の長さの上限に当たらないよう、長い本文もコマンドの行には載せない (コアの側は tests/test_coord_header.py)"""
        seen = {}

        def run(argv, **kw):
            with open(argv[argv.index('--file') + 1], encoding='utf-8') as f:
                seen['body'] = f.read()
            seen['argv'] = argv
            return mock.Mock(stdout='', stderr='', returncode=0)
        with mock.patch.object(subprocess, 'run', side_effect=run):
            runtime.send_to_session(CFG, 'sid', 'う' * 400_000, tmp_dir=self.dir)
        self.assertEqual(seen['body'], 'う' * 400_000)
        self.assertNotIn('--text', seen['argv'])
        self.assertLess(sum(len(a) for a in seen['argv']), 2000)
        self.assertEqual(os.listdir(self.dir), [])

    def test_timeout_counts_as_not_delivered(self):
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('x', 120)):
            code, out = runtime.send_to_session(CFG, 'sid', '本文', tmp_dir=self.dir)
        self.assertEqual(code, 124)
        self.assertIn('120 秒', out)
        self.assertEqual(os.listdir(self.dir), [])


class RestartAndTerminal(unittest.TestCase):
    def test_command_when_idle_strips_the_slash(self):
        with mock.patch.object(subprocess, 'Popen') as popen:
            self.assertEqual(runtime.send_command_when_idle(CFG, 'sid', '/clear', 1800, io.StringIO()), (True, None))
        argv = popen.call_args.args[0]
        self.assertEqual(argv[argv.index('--command') + 1], 'clear')
        self.assertEqual(argv[argv.index('--when-idle') + 1], '1800')

    def test_command_now_strips_the_slash_and_returns_the_exit(self):
        # 本人の答え待ちに入った担当へ会話の要約を今すぐ送る (コアの coord_compact.send_compact)
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout='{"sent":true}', stderr='', returncode=0)) as run:
            self.assertEqual(runtime.send_command(CFG, 'sid', '/compact', timeout=30), (0, '{"sent":true}'))
        argv = run.call_args.args[0]
        self.assertEqual(argv, ['orca-app', '/x/orca-chat-send.mjs', 'sid', '--command', 'compact'])
        self.assertEqual(run.call_args.kwargs['timeout'], 30)
        self.assertEqual(run.call_args.kwargs['env']['ELECTRON_RUN_AS_NODE'], '1')
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('x', 30)):
            self.assertEqual(runtime.send_command(CFG, 'sid', '/compact')[0], 124)

    def test_input_send(self):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout='ok', stderr='', returncode=0)) as run:
            self.assertEqual(runtime.input_send(CFG, 't1', '/clear'), (0, 'ok'))
        self.assertEqual(run.call_args.args[0], ['orca', 'terminal', 'send', '--terminal', 't1', '--text', '/clear', '--enter', '--json'])


class StatusAndReply(unittest.TestCase):
    """窓口の受信箱への区切りの通知と、担当の質問への返事の Orca での形 (コアの側は tests/test_coord_report.py・test_relay.py)"""

    def test_status_goes_to_the_run(self):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout='{"ok": true}', stderr='', returncode=0)) as run:
            self.assertTrue(runtime.notify(CFG['run_id'], 'worker-j: 進捗', '進んだ', cfg=CFG)[0])
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ['orca', 'orchestration', 'send'])
        self.assertEqual(argv[argv.index('--to') + 1], 'run:run-0003')
        self.assertEqual(argv[argv.index('--type') + 1], 'status')
        self.assertEqual((argv[argv.index('--subject') + 1], argv[argv.index('--body') + 1]), ('worker-j: 進捗', '進んだ'))

    def test_reply_names_the_message(self):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout='ok', stderr='', returncode=0)) as run:
            self.assertEqual(runtime.reply(CFG, 'msg_1', '答え'), (True, 'ok'))
            self.assertEqual(run.call_args.args[0], ['orca', 'orchestration', 'reply', '--id', 'msg_1', '--body', '答え'])
            runtime.reply(CFG, 'msg_1', '答え', sender='s')
            self.assertEqual(run.call_args.args[0][-2:], ['--from', 's'])


class SessionWords(unittest.TestCase):
    """Orca の送り手の名前と、Orca が担当の会話に入れる文の頭 (コアの側は tests/test_flow.py)"""

    def test_coordinator_handle(self):
        import coord_flow
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'run-0003.json'), 'w') as f:
                json.dump({'coordinator_session': 'sid-coord'}, f)
            self.assertEqual(coord_flow.coordinator_handle('run-0003', d), 'orca_session_id:sid-coord')

    def test_auto_continue_is_not_owner_direct(self):
        # 利用の上限が戻った後に Orca が自動で送る続きの依頼は、本人の発言として数えない
        self.assertTrue('Continue where you left off.'.startswith(runtime.injected_prefixes()))
        self.assertFalse('表の作業を続けて'.startswith(runtime.injected_prefixes()))


class WorktreeRowsAndInbox(unittest.TestCase):
    def test_worktree_rows(self):
        ps = {'result': {'worktrees': [
            {'path': '/w/coord', 'branch': 'refs/heads/me/coord', 'agents': [{'x': 1}], 'childWorktreeIds': ['repo::/w/worker-j', 'repo::/w/idle']},
            {'path': '/w/worker-j', 'branch': 'refs/heads/me/worker-j', 'agents': [{'x': 1}]},
            {'path': '/w/idle', 'agents': []}]}}
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout=json.dumps(ps), stderr='', returncode=0)):
            rows = runtime.worktree_rows(CFG)
        self.assertEqual(rows[0], {'path': '/w/coord', 'branch': 'refs/heads/me/coord', 'has_session': True, 'child_paths': ['/w/worker-j', '/w/idle']})
        self.assertFalse(rows[2]['has_session'])

    def test_inbox_unread(self):
        out = {'result': {'messages': [{'type': 'question', 'from_handle': 'term_1', 'subject': '聞きたい'}, {'type': 'status', 'from': 'x', 'subject': 's'}]}}
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout=json.dumps(out), stderr='', returncode=0)) as run:
            msgs, err = runtime.inbox_unread(CFG)
        self.assertIn('--peek', run.call_args.args[0])
        self.assertIsNone(err)
        self.assertEqual(msgs, [{'type': 'question', 'from_handle': 'term_1', 'subject': '聞きたい'}, {'type': 'status', 'from_handle': 'x', 'subject': 's'}])

    def test_inbox_unreadable(self):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(stdout='', stderr='接続できない', returncode=1)):
            msgs, err = runtime.inbox_unread(CFG)
        self.assertIsNone(msgs)
        self.assertIn('接続できない', err)

    def test_words_for_coord(self):
        self.assertEqual(runtime.word('message_id'), 'msg_…')
        self.assertTrue(runtime.word('choice_answer').endswith('chat-answer.mjs'))


if __name__ == '__main__':
    unittest.main()
