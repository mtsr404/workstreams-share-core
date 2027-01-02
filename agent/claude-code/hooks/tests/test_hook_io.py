"""フックの入出力のテスト: stdin の JSON を渡してフックを動かし、Claude Code の形 (permissionDecision・decision・additionalContext・stdout の文・終了コード) で答えるかを見る。
判断の内容はコアのテスト (scripts/tests/test_coord_turn_rules.py) と、実行環境のレイヤーのテストにある。
流し方: 組み立てたフォルダの直下で python3 layers/agent/hooks/tests/test_hook_io.py"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _base import SKILL, TEMPLATE, hear, run_hook, say, write  # noqa: E402
import agent  # noqa: E402

ANSWERS = [{'question_id': 'item-a', 'choices': ['案 B で進める'], 'note': '添えた一言の原文', 'at': '2015-03-14 10:00:01',
            'processed_at': '2015-03-14 10:00:02', 'relayed_at': '2015-03-14 10:00:02', 'relayed_to': ['child-a']}]


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.coord = os.path.join(self.root, 'coord')
        os.makedirs(os.path.join(self.coord, 'dashboard'))
        for name in os.listdir(TEMPLATE):  # 窓口のフォルダ (coord_common・coord_events とレイヤー)
            if name.endswith('.py') or name == 'layers':
                os.symlink(os.path.join(TEMPLATE, name), os.path.join(self.coord, name))
        write(os.path.join(self.coord, 'config.json'), {'children': {'kid': 'sess-kid', 'aud': 'sess-aud'}, 'auditor': 'aud', 'run_id': 'local-1'})
        write(os.path.join(self.coord, 'dashboard', 'answers.json'), ANSWERS)
        write(os.path.join(self.coord, 'dashboard', 'state.json'), {'todo': [{'id': 'item-a', 'title': 't'}]})
        os.makedirs(os.path.join(self.root, 'reg'))
        self.registry = os.path.join(self.root, 'reg', '*.json')
        write(os.path.join(self.root, 'reg', 'local-1.json'), {'coord_dir': self.coord, 'coordinator_session': 'sess-coord',
                                                            'coordinator_worktree': os.path.join(self.root, 'wt')})
        self.state = os.path.join(self.root, 'state')

    def hook(self, name, payload, session='sess-coord', **kw):
        env = {'COORD_HOOK_STATE_DIR': self.state, **kw.pop('env', {})}
        return run_hook(name, payload, session=session, registry=self.registry, env=env, **kw)

    def answer(self, out):
        return json.loads(out) if out.strip() else None


class SkillLookup(Base):
    def test_without_the_env_the_hook_finds_the_skill_from_its_place(self):
        # 組み立てたフォルダの layers/agent/hooks/ から 3 つ上がスキルのフォルダ
        out, code = self.hook('coord-after-compact.py', {'source': 'compact'}, env={'WORKSTREAMS_SKILL': None})
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('【窓口の決まりを戻した】'), out[:200])

    def test_missing_skill_does_nothing(self):
        out, code = self.hook('coord-after-compact.py', {'source': 'compact'}, env={'WORKSTREAMS_SKILL': os.path.join(self.root, 'none')})
        self.assertEqual((out, code), ('', 0))


class AfterCompact(Base):
    def test_coordinator_gets_rules_within_the_limit(self):
        out, code = self.hook('coord-after-compact.py', {'source': 'compact'})
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('【窓口の決まりを戻した】'))
        self.assertLessEqual(len(out.rstrip('\n')), 10000)

    def test_other_sessions_and_broken_input(self):
        self.assertEqual(self.hook('coord-after-compact.py', {'source': 'compact'}, session='nobody'), ('', 0))
        out, code = self.hook('coord-after-compact.py', 'こわれた')  # 分からない始まりは圧縮と同じに扱う
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith('【窓口の決まりを戻した】'))

    def test_clear_brings_the_brief_first(self):
        with open(os.path.join(self.coord, 'dashboard', 'brief.md'), 'w') as f:
            f.write('# 窓口の要約の正本')
        out, _ = self.hook('coord-after-compact.py', {'source': 'clear'})
        self.assertTrue(out.startswith('【窓口を始め直した】'))
        self.assertIn('# 窓口の要約の正本', out)


class AskUi(Base):
    def test_coordinator_is_denied(self):
        out = self.answer(self.hook('coord-no-ask-ui.py', {'tool_name': agent.ask_ui_tool(), 'hook_event_name': 'PreToolUse'})[0])
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn('todo add', out['hookSpecificOutput']['permissionDecisionReason'])
        import layers
        if layers.values('agent').get('ask_ui_words'):  # このエージェントの呼び名に置き換わる (_hook.reword)
            self.assertIn('選択肢 UI は出さない', out['hookSpecificOutput']['permissionDecisionReason'])

    def test_others_pass(self):
        self.assertEqual(self.hook('coord-no-ask-ui.py', {'tool_name': agent.ask_ui_tool()}, session='nobody'), ('', 0))
        self.assertEqual(self.hook('coord-no-ask-ui.py', {'tool_name': 'Bash'}), ('', 0))
        self.assertEqual(self.hook('coord-no-ask-ui.py', 'こわれた'), ('', 0))


class StepGuard(Base):
    """担当がサブエージェントに渡す作業を、分けた作業として記録してから渡させる (判断の内容と止める場合はコアの test_steps の SubagentStep)"""

    def guard(self, prompt, session='sess-kid'):
        return self.hook('coord-step-guard.py', {'tool_name': agent.subagent_tools()[0], 'hook_event_name': 'PreToolUse',
                                                 'tool_input': {agent.subagent_prompt_field(): prompt}},
                         session=session, env={'COORD_LEDGER_HOME': os.path.join(self.root, 'no-central')})

    def test_child_passes_when_the_central_is_not_running(self):
        # 動かす開いたタスクがあっても、中央に届かなければ記録できないので通す (止める場合はコアの test_steps の SubagentStep)
        write(os.path.join(self.coord, 'dashboard', 'state.json'), {'todo': [{'id': 'item-a', 'title': 't'}],
                                                                   'ledger': {'unassigned': [{'id': 'A-1', 'mover': {'kind': 'child', 'name': 'kid'}}]}})
        self.assertEqual(self.guard('画面を直す'), ('', 0))
        self.assertEqual(self.guard('step: T1.1\n画面を直す'), ('', 0))

    def test_child_without_open_rows_passes(self):
        self.assertEqual(self.guard('調査する'), ('', 0))

    def test_others_pass(self):
        self.assertEqual(self.guard('画面を直す', session='sess-coord'), ('', 0))
        self.assertEqual(self.guard('画面を直す', session='sess-aud'), ('', 0))
        self.assertEqual(self.guard('画面を直す', session='nobody'), ('', 0))
        self.assertEqual(self.hook('coord-step-guard.py', 'こわれた', session='sess-kid'), ('', 0))


class IdleChildren(Base):
    """仕事の無い担当を、窓口に文が届くたびに出す (閉じるまで毎回・止めない・出した回を残す)"""
    def prompt(self, session='sess-coord'):
        out, code = self.hook('coord-idle-children.py', {'hook_event_name': 'UserPromptSubmit', 'prompt': '続けて', 'cwd': '/'}, session=session)
        self.assertEqual(code, 0)
        return self.answer(out)

    def snap(self, idle):
        write(os.path.join(self.coord, 'dashboard', 'idle-children.json'),
              {'at': time.time(), 'children': 43, 'agents': 47, 'idle': idle, 'open_heads': [], 'branches': {}})

    def rows(self):
        with open(os.path.join(self.coord, 'dashboard', 'idle-children-notices.jsonl'), encoding='utf-8') as f:
            return [json.loads(line) for line in f]

    def test_shows_every_time_until_closed_and_records(self):
        self.snap(['kid-a', 'kid-b'])
        for _ in range(2):  # 1 回で黙らない
            out = self.prompt()
            text = out['hookSpecificOutput']['additionalContext']
            self.assertIn('43 人', text)
            self.assertIn('47', text)
            self.assertIn('kid-a, kid-b', text)
            self.assertNotIn('permissionDecision', out['hookSpecificOutput'])
        self.snap([])  # 閉じた
        self.assertIsNone(self.prompt())
        self.assertIsNone(self.prompt())
        self.assertEqual([r['idle'] for r in self.rows()], [['kid-a', 'kid-b'], ['kid-a', 'kid-b'], []])  # 消えた時刻は 1 行だけ

    def test_silent_for_children_and_without_snapshot(self):
        self.assertIsNone(self.prompt())  # 控えが無い
        self.snap(['kid-a'])
        self.assertIsNone(self.prompt(session='sess-kid'))
        self.assertEqual(self.hook('coord-idle-children.py', 'こわれた'), ('', 0))


class AnswersContext(Base):
    def test_prompt_about_an_answer_gets_the_answer(self):
        out = self.answer(self.hook('coord-answers-context.py', {'hook_event_name': 'UserPromptSubmit', 'prompt': 'item-a の返事は届いた?', 'cwd': '/'})[0])
        text = out['hookSpecificOutput']['additionalContext']
        self.assertIn('案 B で進める', text)
        self.assertIn('10:00:01', text)
        self.assertNotIn('添えた一言の原文', text)  # 本人の原文は引かない

    def test_sending_command_gets_context_without_a_decision(self):
        cmd = 'python3 coord.py send kid --text "item-a の選択はこれから。決まったら通知する"'
        out = self.answer(self.hook('coord-answers-context.py', {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': cmd}, 'cwd': '/'})[0])
        self.assertIn('案 B で進める', out['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('permissionDecision', out['hookSpecificOutput'])

    def test_silent_cases(self):
        grep = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': 'grep 答え dashboard/answers.json | grep item-a'}, 'cwd': '/'}
        self.assertEqual(self.hook('coord-answers-context.py', grep), ('', 0))
        prompt = {'hook_event_name': 'UserPromptSubmit', 'prompt': 'item-a の回答は?', 'cwd': '/'}
        self.assertEqual(self.hook('coord-answers-context.py', prompt, session='sess-kid'), ('', 0))


class DeliveryAck(Base):
    def test_second_delivery_is_flagged(self):
        with open(os.path.join(self.coord, 'dashboard', 'events.jsonl'), 'w') as f:
            f.write(json.dumps({'op': 'add', 'id': 'ev-900001', 'at': '2015-03-09 10:00:03', 'kind': 'coord_send', 'child': 'kid'}) + '\n')
        prompt = {'prompt': f'見出しをそろえて\n[受け取りの番号 ev-900001 / {self.coord}]'}
        self.assertEqual(self.hook('coord-delivery-ack.py', prompt, session='sess-kid'), ('', 0))
        out = self.answer(self.hook('coord-delivery-ack.py', prompt, session='sess-kid')[0])
        self.assertIn('2 度届いた', out['hookSpecificOutput']['additionalContext'])
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')


class ShellGuard(Base):
    def pre(self, command, session='sess-kid'):
        return self.hook('coord-child-status-guard.py', {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': self.root},
                         session=session)

    def test_refusal_is_a_deny_that_says_nothing_ran(self):
        out = self.answer(self.pre('git commit -m "`rm` を直す"')[0])
        reason = out['hookSpecificOutput']['permissionDecisionReason']
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertTrue(reason.startswith('【止めた: この呼び出しは 1 行も実行されていない'))
        self.assertIn('バッククォート', reason)

    def test_plain_commands_other_tools_and_after_run_are_silent(self):
        self.assertEqual(self.pre('ls -la'), ('', 0))
        self.assertEqual(self.hook('coord-child-status-guard.py', {'hook_event_name': 'PreToolUse', 'tool_name': 'Read', 'tool_input': {}}), ('', 0))
        post = {'hook_event_name': 'PostToolUse', 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_response': {'stdout': '', 'interrupted': False}}
        self.assertEqual(self.hook('coord-child-status-guard.py', post), ('', 0))
        self.assertEqual(self.hook('coord-self-reply-guard.py', {'tool_name': 'Bash', 'tool_input': {'command': 'ls'}}), ('', 0))


class InterruptAndCoordination(Base):
    def test_outside_coordination_nothing_is_added(self):
        self.assertEqual(self.hook('coord-interrupt-not-stop.py', {'prompt': '日本語で'}, session='nobody'), ('', 0))

    def test_coordinator_is_told_not_to_end_with_a_question(self):
        out, _ = self.hook('coord-interrupt-not-stop.py', {'prompt': 'ラベルを大きくして'})
        self.assertIn('返事を質問で終えない', out)
        self.assertNotIn('返事を質問で終えない', self.hook('coord-interrupt-not-stop.py', {'prompt': 'ラベルを大きくして'}, session='sess-kid')[0])

    def test_child_gets_its_card_after_the_summary(self):
        write(os.path.join(self.coord, 'dashboard', 'state.json'), {'children': [{'key': 'kid', 'stage': '答え待ち'}], 'todo': [{'id': 'item-a', 'title': '棚のラベル', 'child': 'kid'}]})
        out, _ = self.hook('coord-after-compact.py', {'source': 'compact'}, session='sess-kid')
        self.assertIn('カードの段階: 答え待ち', out)
        self.assertIn('item-a「棚のラベル」', out)
        self.assertEqual(self.hook('coord-after-compact.py', {'source': 'startup'}, session='sess-kid')[0], '')

    def test_is_coordination_session_exit_codes(self):
        self.assertEqual(self.hook('is-coordination-session.py', '', session='sess-kid')[1], 0)
        self.assertEqual(self.hook('is-coordination-session.py', '', session='nobody')[1], 1)
        self.assertEqual(self.hook('is-coordination-session.py', '', session=None)[1], 1)
        os.makedirs(os.path.join(self.root, 'wt', 'sub'))
        self.assertEqual(self.hook('is-coordination-session.py', '', session='nobody', cwd=os.path.join(self.root, 'wt', 'sub'))[1], 0)


class StopHooks(Base):
    def test_coordinator_with_a_queue_is_blocked(self):
        write(os.path.join(self.coord, 'config.json'), {'children': {'kid': 'sess-kid'}, 'coord_queue': 'live'})
        write(os.path.join(self.coord, 'dashboard', 'coord-queue.json'),
              {'at': time.time(), 'rows': [{'kind': 'ask', 'id': 'm-1', 'age_min': 40, 'title': '子の質問 kid: m-1', 'how': 'child-asks done m-1'}]})
        out = self.answer(self.hook('coord-queue-stop.py', {'last_assistant_message': '済みました'})[0])
        self.assertEqual(out['decision'], 'block')
        self.assertIn('m-1', out['reason'])
        self.assertEqual(self.hook('coord-queue-stop.py', {'last_assistant_message': 'x'}, session='nobody'), ('', 0))

    def test_owner_words_left_without_any_text_are_sent_back(self):
        transcript = os.path.join(self.root, 't.jsonl')
        now = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - 60))
        with open(transcript, 'w', encoding='utf-8') as f:
            f.write(hear(now, 'この前の件はどうなった?', uuid='u-1'))
        out = self.answer(self.hook('coord-owner-reply-gate.py', {'transcript_path': transcript, 'last_assistant_message': ''})[0])
        self.assertEqual(out['decision'], 'block')
        self.assertIn('本文を 1 行も', out['reason'])
        self.assertTrue(os.path.exists(os.path.join(self.state, 'gate.log')))
        self.assertEqual(self.hook('coord-owner-reply-gate.py', {'transcript_path': transcript}, session='nobody'), ('', 0))

    def test_answered_owner_words_pass_without_judging(self):
        transcript = os.path.join(self.root, 't.jsonl')
        now = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - 60))
        with open(transcript, 'w', encoding='utf-8') as f:
            f.write(hear(now, 'ダッシュボードからの自動通知です\n報告', uuid='u-1') + say(now, '受け取った'))
        self.assertEqual(self.hook('coord-owner-reply-gate.py', {'transcript_path': transcript, 'last_assistant_message': '受け取った'}), ('', 0))


class Helpers(unittest.TestCase):
    def test_ran_ok_reads_the_tool_response(self):
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import _hook
        self.assertTrue(_hook.ran_ok({'stdout': 'sent', 'stderr': '', 'interrupted': False}))
        # 出力で失敗と読む書き方は実行環境のアダプターの値 (インターフェース runtime.pattern('command_failed'))。ここでは試しの書き方に替えて読み方を見る
        import runtime
        from unittest import mock
        fake = {'command_failed': r'\s*FAILED:'}
        with mock.patch.object(runtime, 'pattern', lambda key: fake.get(key, runtime.NEVER)):
            for resp in ({'stdout': '', 'stderr': 'FAILED: x', 'interrupted': False},
                         {'stdout': 'FAILED: x', 'stderr': ''}, {'stdout': '', 'interrupted': True}, {'stdout': '', 'exit_code': 1}):
                self.assertFalse(_hook.ran_ok(resp), resp)
        # 実行環境が失敗の書き方を持たなければ、出力では見分けず終わりの値だけで見る
        with mock.patch.object(runtime, 'pattern', lambda key: runtime.NEVER):
            self.assertTrue(_hook.ran_ok({'stdout': 'FAILED: x', 'stderr': ''}))
            self.assertFalse(_hook.ran_ok({'stdout': '', 'exit_code': 1}))

    def test_shown_text_drops_quoted_owner_words(self):
        import coord_turn_rules
        self.assertEqual(coord_turn_rules.shown({'r': ['直す (2/17 本人「進めて」)。']}), {'r': ['直す。']})


if __name__ == '__main__':
    unittest.main()
