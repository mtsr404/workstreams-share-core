"""手の空いた担当を外から再開させるかの判定 (コアの coord_wake.py) が、Claude Code の会話の記録 (jsonl) を読めるかを確認する。
見るのは記録の行の読み方 (アダプターの transcript_row・side_work_files・tasks_dir): 質問を送ったシェルのコマンド・裏に回ったサブエージェントと
動かし直し (SendMessage)・サブエージェントの記録と裏の処理のフォルダ・自分を再開させる予約・並んだ会話の記録。
判定そのもの (待ちの見分け・再開させる回数・窓口への通知・止まる前の文) は、コアの tests/test_child_wake.py が試しのアダプターで確認する。
問いを送ったコマンド (インターフェース runtime.send_line)・届いた連絡 (インターフェース runtime.delivered_text)・担当の作業場所の道の形 (インターフェース runtime.worktree_path_pattern) は、組み立てたフォルダの実行環境のアダプターのもの"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_wake  # noqa: E402
import layers  # noqa: E402
import runtime  # noqa: E402

impl = layers.impl('agent')

T0 = 1_427_450_407  # 2015-03-27 10:00:07 UTC


def utc(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


def stamp(row):
    return impl.transcript_row(json.dumps(row))['at']


def say(t, text):
    return {'type': 'assistant', 'timestamp': utc(t), 'message': {'content': [{'type': 'text', 'text': text}]}}


def run(t, command, **opts):
    return {'type': 'assistant', 'timestamp': utc(t), 'message': {'content': [
        {'type': 'tool_use', 'id': opts.pop('id', 'toolu_x'), 'name': opts.pop('name', 'Bash'), 'input': {'command': command, **opts}}]}}


def hear(t, text):
    return {'type': 'user', 'timestamp': utc(t), 'message': {'content': [{'type': 'text', 'text': text}]}}


class Wake(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, 'projects', '-x-worktrees-repo-child-a')
        os.makedirs(self.root)
        self.path = os.path.join(self.root, 'sess.jsonl')
        self.config = {'children': {'child-a': 'sid-a', 'child-b': 'sid-b'}, 'auditor': 'child-b'}
        self.state = {'children': [{'key': 'child-a', 'stage': '凡例の並べ替え'}], 'todo': [], 'todo_drafts': []}
        self.seen = {}

    def write(self, *rows):
        with open(self.path, 'w', encoding='utf-8') as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        last = max(stamp(r) for r in rows)
        os.utime(self.path, (last, last))

    def due(self, now, answers=(), asks=(), live=None, ci=lambda pr: False, judge='{"wake": false}', processes=()):
        return self.due3(now, answers, asks, live, ci, judge, processes)[:2]

    def due3(self, now, answers=(), asks=(), live=None, ci=lambda pr: False, judge='{"wake": false}', processes=()):
        return coord_wake.wake_due(self.config, self.state, list(answers), live or {}, now, asks, paths_of=lambda c: [self.path] if c == 'child-a' else [],
                                   ci=ci, ask=lambda prompt: judge, seen=self.seen, processes=list(processes))

    def test_stop_without_a_wait_is_woken_in_5_to_10_minutes(self):
        self.write(hear(T0 - 600, '窓口からです。凡例の枠を描く'), say(T0, '凡例の枠を描いて、窓口に色見本を渡しました。次の手は返事を読んで決めます。'))
        self.assertEqual(self.due(T0 + 120), ([], []))  # 300 秒より前は判定しない
        wake, up = self.due(T0 + 300)
        self.assertEqual([c for c, _ in wake], ['child-a'])
        self.assertIn('止まる理由が見えない', coord_wake.wake_text(wake[0][1]))
        self.assertTrue(coord_wake.wake_text(wake[0][1]).endswith(f'続けられる作業を続けるか、答えが要るなら {coord_wake.ask_kind()} を出す'))

    def test_question_waiting_and_listed_item_are_not_woken(self):
        self.write(hear(T0 - 600, '窓口からです。枠の太さを二通り作って、どちらにするか聞く'),
                   run(T0 - 60, runtime.send_line('ask', 'x', 's', 'b')), say(T0, '太さを聞いています。'))
        self.assertEqual(self.due(T0 + 900), ([], []))  # 質問の答え待ち
        self.write(say(T0, '色見本を送りました。'))
        self.state['todo'] = [{'id': 'item-a', 'child': 'child-a', 'revised_at': '2015-03-27 18:00'}]
        self.assertEqual(self.due(T0 + 900), ([], []))  # 本人の一覧にチケットがある

    def test_only_a_reply_to_the_question_answers_it(self):
        # 本物の記録の形: 送った結果の文に質問の id があり、返信は件名が Re: <質問の件名> で届く
        ask_id = 'msg_0a1b2c3d4e5f'
        ask = [run(T0 - 600, runtime.send_line('ask', 'x', '枠の太さ', 'b'), id='toolu_q'),
               {'type': 'user', 'timestamp': utc(T0 - 599), 'message': {'content': [
                   {'type': 'tool_result', 'tool_use_id': 'toolu_q', 'content': f'messageId={ask_id}'}]}}]
        mail = '──── From: COORD (status) ────\nSubject: Re: {}\n細い枠にする\n[Reply: x --id msg_ffffffffffff]\n────'
        for text, answered in (('窓口からです。\n【待機中に増えた決まり】\n凡例は右に置く', False), (mail.format('色見本の報告'), False),
                               (mail.format('枠の太さ'), True), ('窓口からです。細い枠にする\n\n' + coord_wake.reply_line([ask_id]), True)):
            self.write(*ask, hear(T0 - 60, text), say(T0, '枠の太さを窓口に聞いています。'))
            tail = coord_wake.transcript_tail(self.path)
            self.assertEqual((bool(tail['asked']), bool(tail['heard']), bool(tail['answered'])), (True, True, answered), text)
            # 作業中に届いた文は、利用者の発言でなく添付 (queued_command) の行で会話に入る
            for prompt in (text, [{'type': 'text', 'text': text}]):
                self.write(*ask, {'type': 'attachment', 'timestamp': utc(T0 - 60), 'attachment': {'type': 'queued_command', 'prompt': prompt}},
                           say(T0, '枠の太さを窓口に聞いています。'))
                self.assertEqual(bool(coord_wake.transcript_tail(self.path)['answered']), answered, text)

    def test_resumed_subagent_counts_as_background_work(self):
        # SendMessage で動かし直したサブエージェントの終わりを待つのは、バックグラウンドの作業として数える
        resume = run(T0 - 60, '', name='SendMessage', id='toolu_rs')
        result = {'type': 'user', 'timestamp': utc(T0 - 59), 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'toolu_rs', 'content': [{'type': 'text', 'text': '{"success":true,"message":"Resuming agent f00d"}'}]}]}}
        self.write(resume, result, say(T0, '凡例の下書きをサブエージェントが書いています。'))
        self.assertEqual(self.due(T0 + 900), ([], []))
        done = hear(T0 + 600, '<task-notification><tool-use-id>toolu_rs</tool-use-id><status>completed</status></task-notification>')
        self.write(resume, result, say(T0, '凡例の下書きをサブエージェントが書いています。'), done, say(T0 + 610, '下書きが届きました。'))
        self.assertEqual([c for c, _ in self.due(T0 + 1500)[0]], ['child-a'])

    def test_own_running_work_keeps_it_busy(self):
        self.write(say(T0, '凡例の色を塗りました。'))
        # サブエージェントの記録のファイルが少し前に更新された
        sub = os.path.join(self.root, 'sess', 'subagents')
        os.makedirs(sub)
        with open(os.path.join(sub, 'agent-1.jsonl'), 'w') as f:
            f.write('{}\n')
        now = time.time()
        self.assertIsNotNone(coord_wake.busy_reason('child-a', self.path, now))
        os.utime(os.path.join(sub, 'agent-1.jsonl'), (now - 900, now - 900))
        self.assertIsNone(coord_wake.busy_reason('child-a', self.path, now))
        # worktree で短い通しテストが動いていれば忙しいと見る。何時間も動き続けるサーバーは数えない
        p = mock.patch.object(runtime, 'worktree_path_pattern', lambda: r'(.*?/places/[^/]+/([^/\s\']+))')
        p.start()
        self.addCleanup(p.stop)
        mark = '/places/'
        test = (120, f'/bin/sh -c cd /home/a{mark}repo/child-a && npm test')
        self.assertIn('プロセス', coord_wake.busy_reason('child-a', self.path, now, [test]))
        self.assertIsNone(coord_wake.busy_reason('child-a', self.path, now, [(3 * 3600, test[1])]))
        self.assertIsNone(coord_wake.busy_reason('child-a', self.path, now, [(120, f'/bin/sh -c cd /home/a{mark}repo/child-a-2 && x')]))
        # 裏の処理の出力 (tasks/*.output・Monitor)
        tasks = impl.tasks_dir(self.path)
        self.assertTrue(tasks.endswith(os.path.join('-x-worktrees-repo-child-a', 'sess', 'tasks')))

    def test_parallel_session_from_transcripts_when_sessions_cannot_be_read(self):
        other = os.path.join(self.root, '0000abcd.jsonl')
        with open(other, 'w', encoding='utf-8') as f:
            f.write(json.dumps(say(T0 - 7200, '凡例の文字を太くしました。')) + '\n')
        self.write(say(T0 - 60, '凡例を並べ替えています。'))
        got = coord_wake.parallel_due({'children': {'child-a': 'x'}}, T0, {}, paths_of=lambda c: [self.path, other], agents=None)
        self.assertEqual(got, [('child-a', '会話記録 0000abcd', 120)])
        self.assertEqual(coord_wake.parallel_sessions('child-a', lambda c: [self.path, other], T0)[0][2], T0 - 7200)

    def test_compact_after_the_stop_does_not_hide_the_last_message(self):
        # 本物の記録の形: 手の空いた担当に /compact を送ると、要約・注意書き・コマンド・出力の行が type user で続く
        def line(t, text, **more):
            return {'type': 'user', 'timestamp': utc(t), 'message': {'content': text}, **more}
        compact = [line(T0 + 900, 'This session is being continued from a previous conversation', isCompactSummary=True),
                   line(T0 + 860, '<local-command-caveat>x</local-command-caveat>', isMeta=True),
                   line(T0 + 860, '<command-name>/compact</command-name>\n<command-message>compact</command-message>\n<command-args></command-args>'),
                   line(T0 + 901, '<local-command-stdout>Compacted\n2 行目</local-command-stdout>')]
        self.state['children'][0]['wait_until'] = time.strftime('%Y-%m-%d %H:%M', time.localtime(T0 + 3600)) + ' 朝の確認'
        self.write(say(T0, '朝まで待ちます。'), *compact)
        tail = coord_wake.transcript_tail(self.path)
        self.assertEqual((tail['role'], tail['at']), ('assistant', T0))
        self.assertEqual(self.due(T0 + 3000), ([], []))
        self.assertEqual([c for c, _ in self.due(T0 + 3660)[0]], ['child-a'])
        # 要約の後に届いた連絡・エージェントが応答するスキルのコマンド・出力の行に続けて書いた文は、発言に数える
        for text in ('窓口からです。色を替える', '<command-message>draw</command-message>\n<command-name>/draw</command-name>',
                     '<local-command-stdout>x</local-command-stdout>\n色を替えて'):
            self.write(say(T0, '朝まで待ちます。'), *compact, hear(T0 + 1000, text))
            self.assertEqual(coord_wake.transcript_tail(self.path)['role'], 'user', text)


class ScheduledWake(unittest.TestCase):
    """自分を再開させる予約 (ScheduleWakeup) を入れてから止まった担当は、待つ相手のある担当と見る"""

    def test_schedule_tool_is_seen(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = os.path.join(tmp.name, 't.jsonl')
        with open(p, 'w', encoding='utf-8') as f:
            f.write(json.dumps({'type': 'assistant', 'timestamp': '2015-04-07T10:00:00Z', 'message': {'content': [
                {'type': 'tool_use', 'id': 't1', 'name': 'ScheduleWakeup', 'input': {'delaySeconds': 3600}},
                {'type': 'text', 'text': '凡例の次の版まで待つ'}]}}, ensure_ascii=False) + '\n')
        self.assertTrue(coord_wake.transcript_tail(p).get('scheduled'))


class TranscriptRow(unittest.TestCase):
    """記録の 1 行を一般の形にする (インターフェース agent.transcript_row)"""

    def test_blocks_calls_results_and_finished(self):
        row = impl.transcript_row(json.dumps({'type': 'assistant', 'uuid': 'u1', 'timestamp': '2015-04-07T10:00:00.000Z', 'isSidechain': True,
                                              'message': {'content': [{'type': 'text', 'text': 'a'}, {'type': 'tool_use', 'id': 't', 'name': 'Bash', 'input': {'command': 'ls'}}]}}))
        self.assertEqual((row['id'], row['role'], row['side'], row['at']), ('u1', 'assistant', True, 1428400800))
        self.assertEqual(row['blocks'][1], {'type': 'call', 'id': 't', 'name': 'Bash', 'input': {'command': 'ls'}, 'command': 'ls', 'self_wake': False})
        res = impl.transcript_row(json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 't', 'content': 'Async agent launched'}]}}))
        self.assertTrue(res['blocks'][0]['background'])
        self.assertEqual(impl.transcript_row('途中で切れた行 <tool-use-id>t9</tool-use-id>')['finished'], ['t9'])
        self.assertIsNone(impl.transcript_row('途中で切れた行'))
        self.assertEqual(impl.transcript_row(json.dumps({'type': 'user', 'message': {'content': '凡例'}}))['blocks'], [{'type': 'text', 'text': '凡例'}])
        self.assertEqual(impl.shell_command('Bash', {'command': 'ls'}), 'ls')
        self.assertIsNone(impl.shell_command('Read', {'file_path': 'x'}))


if __name__ == '__main__':
    unittest.main()
