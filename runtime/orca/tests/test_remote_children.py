"""Orca のアダプター: 別の機械 (ペアリングした Orca のサーバー) で動く担当 (窓口の設定の child_hosts) への振り分け。
サーバーの側の Orca はチャット形式のセッションを持たず、担当は端末で動くエージェントになる。サーバーで動かして分かった形:
送りは orchestration send --to dispatch:<id> (担当の返事の送り手は端末の名前 term_… で届く)、1 行のコマンドは手が空いているときに端末へ打つ、
様子は worktree ps --environment の agents の address の行、窓口の下かは parent.selector。
これが無いと、別の機械の担当は「セッションがどこにも開いていない」と読まれ、送りが預かりに回り、振り返りも流せなかった"""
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
import coord_child_msgs  # noqa: E402
import coord_common as cc  # noqa: E402
import layers  # noqa: E402
import runtime  # noqa: E402

impl = layers.impl('runtime')
TERM = 'term_0a1b2c3d-0000-4000-8000-00000000000a'
DISPATCH = 'ctx_0a1b2c3d4e5f'
FAR_PATH = '/far/ws/kid-far'
CFG = {'children': {'kid-near': '00000000-0000-4000-8000-000000000001', 'kid-far': TERM},
       'child_hosts': {'kid-far': {'host': 'srv-a', 'dispatch': DISPATCH, 'session': TERM, 'path': FAR_PATH}},
       'orca_app': 'orca-app', 'chat_send': '/x/orca-chat-send.mjs', 'orca_cli': 'orca', 'run_id': 'run-a', 'coordinator_worktree': '/w/front'}
PS = {'result': {'worktrees': [{'path': '/w/kid-near', 'agents': [{'paneKey': 'structured-agent-session-00000000-0000-4000-8000-000000000001:1',
                                                                  'state': 'done'}]}]}}


def far_ps(state='working', address=TERM):
    agent = {'address': address, 'state': state, 'stateStartedAt': 5000, 'updatedAt': 6000, 'toolName': 'Bash', 'toolInput': {'command': 'ls'},
             'lastAssistantMessage': '進めています'}
    return {'ok': True, 'result': {'worktrees': [
        {'path': '/far/main', 'isMainWorktree': True, 'agents': []},
        {'path': FAR_PATH, 'parent': {'selector': 'id:repo-m::/w/front'}, 'agents': [agent] if address else []},
        {'path': '/far/ws/stray', 'parent': {'selector': 'id:repo-m::/w/front'}, 'agents': []},
        {'path': '/far/ws/other', 'parent': None, 'agents': []}]}}


class FakeOrca:
    """CLI の呼び出しを受けて記録し、決めた答えを返す (_run と subprocess.run の両方の形)"""

    def __init__(self, ps=None, ps_code=0, send_ok=True, listed=True):
        self.calls, self.bodies = [], []
        self.ps, self.ps_code, self.send_ok, self.listed = ps if ps is not None else far_ps(), ps_code, send_ok, listed
        self.newest = None

    def answer(self, argv):
        self.calls.append(list(argv))
        if argv[1:3] == ['worktree', 'ps'] and '--environment' in argv:
            return self.ps_code, json.dumps(self.ps), ''
        if argv[1:3] == ['worktree', 'ps']:
            return 0, json.dumps(PS), ''
        if argv[1:3] == ['agent', 'list']:
            rows = [{'orcaSessionId': 'aaaa0000-0000-4000-8000-00000000000f', 'worktreeId': f'repo-z::{FAR_PATH}', 'updatedAt': 1}] if self.listed else []
            return 0, json.dumps({'ok': True, 'result': {'agents': rows}}), ''
        if argv[1:3] == ['agent', 'read']:
            return 0, json.dumps({'ok': True, 'result': {'state': 'done', 'entries': [
                {'kind': 'message', 'role': 'user', 'text': '──── From: 窓口\n続きをお願いします'},
                {'kind': 'message', 'role': 'assistant', 'text': '読みました。進めます'},
                {'kind': 'message', 'role': 'assistant', 'text': '', 'tools': [{'name': 'Bash'}]}]}}), ''
        if argv[1:3] == ['orchestration', 'worker-list']:
            rows = [{'dispatchId': 'ctx_newer0000001', 'terminal': None, 'workspace': 'repo-z::/far/ws/other'},
                    {'dispatchId': self.newest or DISPATCH, 'terminal': TERM, 'workspace': f'repo-z::{FAR_PATH}'},
                    {'dispatchId': DISPATCH, 'terminal': TERM, 'workspace': f'repo-z::{FAR_PATH}'}]
            return 0, json.dumps({'ok': True, 'result': {'workers': rows}}), ''
        if argv[1:3] == ['orchestration', 'send']:
            with open(argv[argv.index('--body-file') + 1], encoding='utf-8') as f:
                self.bodies.append(f.read())
            return (0, '{"ok":true}', '') if self.send_ok else (1, '{"ok":false}', 'refused')
        return 0, '{"ok":true}', ''

    def run(self, argv, **kw):
        code, out, err = self.answer(argv)
        return mock.Mock(returncode=code, stdout=out, stderr=err)

    def patch(self, test):
        for p in (mock.patch.dict(impl._REMOTE_PS, clear=True),
                  mock.patch.object(impl, '_run', side_effect=lambda argv, runner=None, timeout=60: self.answer(argv)),
                  mock.patch.object(impl.subprocess, 'run', side_effect=self.run), mock.patch.object(cc.subprocess, 'run', side_effect=self.run)):
            p.start()
            test.addCleanup(p.stop)
        return self

    def made(self, verb):
        return [c for c in self.calls if c[1:3] == verb]


class RemoteRouting(unittest.TestCase):
    def test_a_busy_chat_child_gets_the_text_queued_behind_its_turn(self):
        ps = far_ps(address=None)
        ps['result']['worktrees'][1]['agents'] = [{'paneKey': 'structured-agent-session-aaaa0000-0000-4000-8000-00000000000f:1', 'state': 'working', 'address': TERM}]
        fake = FakeOrca(ps=ps).patch(self)
        self.assertEqual(impl.queue_turn(CFG, TERM, '- 影は付けない')[0], 0)
        sent = fake.made(['agent', 'send'])[0]
        self.assertEqual((sent[sent.index('--id') + 1], sent[sent.index('--text') + 1], sent[sent.index('--environment') + 1], '--now' in sent),
                         ('orca_session_id:aaaa0000-0000-4000-8000-00000000000f', '- 影は付けない', 'srv-a', False))
        self.assertIsNone(impl.queue_turn(CFG, CFG['children']['kid-near'], 'x')[0])  # 同じ機械の担当は、今までの送り方
        with mock.patch.object(impl, '_run', return_value=(1, '{"ok":false,"error":{"code":"gone","message":"chat is closed"}}', '')), mock.patch.object(impl, 'remote_ps', return_value=ps['result']['worktrees']):
            self.assertEqual(impl.queue_turn(CFG, TERM, 'x'), (1, 'chat is closed'))
        FakeOrca().patch(self)
        self.assertIsNone(impl.queue_turn(CFG, TERM, 'x')[0])  # 端末の形の担当

    def test_only_a_far_child_is_held_until_idle(self):
        self.assertEqual([impl.hold_until_idle(CFG, s) for s in (TERM, CFG['children']['kid-near'])], [True, False])

    def test_far_child_is_not_told_to_write_to_a_run_its_server_does_not_know(self):
        how = '返事は orca orchestration send --to run:run_1a2b --type status --subject "x" で送る'
        plain = '返事は orca orchestration send --type status --subject "x" で送る'
        ps = far_ps(address=None)
        ps['result']['worktrees'][1]['agents'] = [{'paneKey': 'structured-agent-session-aaaa0000-0000-4000-8000-00000000000f:1', 'state': 'working', 'address': TERM}]
        fake = FakeOrca(ps=ps).patch(self)
        impl.queue_turn(CFG, TERM, how)
        sent = fake.made(['agent', 'send'])[0]
        self.assertEqual(sent[sent.index('--text') + 1], plain)
        bodies = []

        def run(argv, runner=None, timeout=None):
            if '--body-file' in argv:
                with open(argv[argv.index('--body-file') + 1], encoding='utf-8') as f:
                    bodies.append(f.read())
            return 0, '{"ok":true}', ''
        with mock.patch.object(impl, '_run', run):
            impl.remote_send(CFG, impl.remote_children(CFG)[impl.session_key(TERM)], how)
        self.assertEqual(bodies, [plain])

    def test_remote_children_reads_child_hosts(self):
        r = impl.remote_children(CFG)
        self.assertEqual(list(r), [impl.session_key(TERM)])
        self.assertEqual(r[impl.session_key(TERM)], {'child': 'kid-far', 'host': 'srv-a', 'dispatch': DISPATCH, 'terminal': TERM, 'path': FAR_PATH})
        self.assertEqual(impl.remote_children('orca'), {})  # CLI の場所だけを渡されたときは無い

    def test_reply_from_the_far_terminal_maps_to_the_child(self):
        self.assertEqual(coord_child_msgs.child_handles(CFG)[TERM], 'kid-far')  # 担当の返事は送り手が端末の名前のまま届く

    def test_send_goes_to_the_dispatch_not_chat_send(self):
        orca = FakeOrca().patch(self)
        code, _ = runtime.send_to_session(CFG, TERM, '窓口からです。\n手順 2 を進めてください', queue=True, tmp_dir=tempfile.gettempdir())
        self.assertEqual(code, 0)
        argv = orca.made(['orchestration', 'send'])[0]
        self.assertEqual(argv[argv.index('--to') + 1], f'dispatch:{DISPATCH}')
        self.assertEqual(argv[argv.index('--type') + 1], 'handoff')
        self.assertEqual(argv[argv.index('--subject') + 1], '窓口からです。')
        self.assertEqual(argv[argv.index('--run') + 1], 'run-a')
        self.assertNotIn('--interrupt', argv)
        self.assertEqual(orca.bodies, ['窓口からです。\n手順 2 を進めてください'])
        self.assertFalse(any('orca-chat-send.mjs' in ' '.join(c) for c in orca.calls))

    def test_send_between_steps_also_goes_to_the_dispatch(self):
        orca = FakeOrca().patch(self)
        code, _ = runtime.send_between_steps(CFG, TERM, '窓口からです。\n角を丸める', subject='角の答え', tmp_dir=tempfile.gettempdir())
        self.assertEqual(code, 0)
        argv = orca.made(['orchestration', 'send'])[0]
        self.assertEqual(argv[argv.index('--to') + 1], f'dispatch:{DISPATCH}')
        self.assertNotIn('--interrupt', argv)

    def test_send_follows_the_newest_dispatch_of_the_child(self):
        orca = FakeOrca().patch(self)
        orca.newest = 'ctx_followup0001'  # worker_done の後の送りで Orca が作った続きの仕事
        runtime.send_to_session(CFG, TERM, '窓口からです', tmp_dir=tempfile.gettempdir())
        argv = orca.made(['orchestration', 'send'])[0]
        self.assertEqual(argv[argv.index('--to') + 1], 'dispatch:ctx_followup0001')

    def test_interrupt_and_refusal(self):
        orca = FakeOrca(send_ok=False).patch(self)
        code, out = runtime.send_to_session(CFG, TERM, '止めてください', queue=False, tmp_dir=tempfile.gettempdir())
        self.assertNotEqual(code, 0)
        self.assertIn('--interrupt', orca.made(['orchestration', 'send'])[0])
        self.assertIn('refused', out)

    def test_open_keys_include_the_far_child_when_its_terminal_is_listed(self):
        FakeOrca().patch(self)
        keys = runtime.read_open_session_keys(CFG)
        self.assertIn(impl.session_key(TERM), keys)
        self.assertIn('00000000-0000-4000-8000-000000000001', keys)
        self.assertFalse(cc.session_gone(TERM, keys))

    def test_far_child_without_its_terminal_is_gone(self):
        FakeOrca(ps=far_ps(address=None)).patch(self)
        self.assertTrue(cc.session_gone(TERM, runtime.read_open_session_keys(CFG)))

    def test_unreachable_server_counts_as_open_and_state_unknown(self):
        orca = FakeOrca(ps_code=1).patch(self)
        self.assertFalse(cc.session_gone(TERM, runtime.read_open_session_keys(CFG)))
        with mock.patch.object(impl, 'worktree_ps', return_value=PS):
            st = runtime.session_states(CFG)
        self.assertIsNone(st[TERM]['state'])  # 様子は分からないで残す (無いと監視が閉じた担当と読む)
        self.assertEqual(len([c for c in orca.made(['worktree', 'ps']) if '--environment' in c]), 1)  # 答えを短い間だけ使い回す

    def test_states_come_from_the_far_ps(self):
        FakeOrca(ps=far_ps(state='blocked')).patch(self)
        with mock.patch.object(impl, 'worktree_ps', return_value=PS):
            st = runtime.session_states(CFG)
        self.assertEqual((st[TERM]['state'], st[TERM]['since_ms'], st[TERM]['tool']), ('blocked', 5000, 'Bash'))
        self.assertEqual(st['00000000-0000-4000-8000-000000000001']['state'], 'done')

    def test_chat_view_reads_the_far_transcript(self):
        orca = FakeOrca().patch(self)
        view = runtime.chat_view(CFG, TERM, 300)
        argv = orca.made(['agent', 'read'])[0]
        self.assertEqual(argv[3], 'orca_session_id:aaaa0000-0000-4000-8000-00000000000f')
        self.assertEqual(argv[argv.index('--environment') + 1], 'srv-a')
        self.assertEqual(argv[argv.index('--limit') + 1], '100')  # agent read の上限
        self.assertTrue(view['working'])  # 端末の state (worktree ps) を見る
        self.assertEqual([m['role'] for m in view['messages']], ['user', 'assistant'])

    def test_chat_view_falls_back_to_the_last_message(self):
        FakeOrca(listed=False).patch(self)
        view = runtime.chat_view(CFG, TERM)
        self.assertEqual([m['text'] for m in view['messages']], ['進めています'])

    def test_one_line_command_is_typed_into_the_idle_terminal(self):
        orca = FakeOrca(ps=far_ps(state='done')).patch(self)
        code, _ = runtime.send_command(CFG, TERM, '/compact')
        self.assertEqual(code, 0)
        typed = orca.made(['terminal', 'send'])[0]
        self.assertEqual(typed[typed.index('--environment') + 1], 'srv-a')
        self.assertEqual(typed[typed.index('--terminal') + 1], TERM)
        self.assertEqual(typed[typed.index('--text') + 1], '/compact')
        self.assertEqual(typed[typed.index('--wait-submit') + 1], '15')
        self.assertEqual(orca.made(['orchestration', 'send']), [])  # コマンドはメールにしない

    def test_command_is_not_typed_while_working_or_blocked(self):
        for state in ('working', 'blocked'):
            with self.subTest(state=state):
                orca = FakeOrca(ps=far_ps(state=state)).patch(self)
                code, out = runtime.send_to_session(CFG, TERM, '/look-back', tmp_dir=tempfile.gettempdir())
                self.assertEqual(code, 1)
                self.assertIn('作業中', out)
                self.assertEqual(orca.made(['terminal', 'send']), [])

    def test_command_is_not_typed_when_the_server_does_not_answer(self):
        orca = FakeOrca(ps_code=1).patch(self)
        code, out = runtime.send_command(CFG, TERM, '/compact')
        self.assertEqual(code, 1)
        self.assertEqual(orca.made(['terminal', 'send']), [])

    def test_reset_and_cancel_are_refused_without_calling_orca(self):
        orca = FakeOrca().patch(self)
        started, why = runtime.send_command_then_file_when_idle(CFG, TERM, '/clear', 5, '/x/body.txt', io.StringIO())
        self.assertFalse(started)
        self.assertIn('会話を空にしていない', why)
        self.assertFalse(runtime.cancel_question(CFG, TERM)[0])
        self.assertIsNone(runtime.agent_conversation_id(CFG, TERM))
        self.assertEqual(orca.calls, [])

    def test_remote_worktrees_read_the_parent_selector(self):
        FakeOrca().patch(self)
        with mock.patch.object(layers, 'value', side_effect=lambda k, d=None: {} if k == 'remote_hosts' else d):
            rows = runtime.remote_worktrees(CFG)
        self.assertEqual([(r['path'], r['parent'], r['has_session']) for r in rows],
                         [(FAR_PATH, '/w/front', True), ('/far/ws/stray', '/w/front', False), ('/far/ws/other', '', False)])


STRUCT = 'structworker_0a1b2c3d-0000-4000-8000-00000000000b'
CHAT_ID = 'cccc0000-0000-4000-8000-00000000000c'
CHAT_CFG = dict(CFG, children={'kid-chat': STRUCT}, child_hosts={'kid-chat': {'host': 'srv-a', 'dispatch': DISPATCH, 'session': STRUCT, 'path': FAR_PATH}})


def chat_ps(state='done'):
    """チャットの形で立った担当の行 (worker-start の受け取りの mode が structured のとき。address は会話の id)"""
    agent = {'address': f'orca_session_id:{CHAT_ID}', 'orcaSessionId': CHAT_ID, 'state': state, 'stateStartedAt': 7000,
             'paneKey': f'structured-agent-session-{CHAT_ID}:pane-1', 'lastAssistantMessage': '書きました'}
    return {'ok': True, 'result': {'worktrees': [{'path': FAR_PATH, 'parent': {'selector': 'id:repo-m::/w/front'}, 'agents': [agent]}]}}


class ChatShapedChild(unittest.TestCase):
    """サーバーの Orca の既定がチャットなら、担当はチャットの形で立つ。担当の名前は受け取りの terminal (structworker_…)、会話の id は一覧の行から引く"""

    def test_reply_sender_maps_to_the_child(self):
        self.assertEqual(coord_child_msgs.child_handles(CHAT_CFG)[STRUCT], 'kid-chat')

    def test_found_by_path_and_open(self):
        FakeOrca(ps=chat_ps()).patch(self)
        self.assertFalse(cc.session_gone(STRUCT, runtime.read_open_session_keys(CHAT_CFG)))
        with mock.patch.object(impl, 'worktree_ps', return_value=PS):
            self.assertEqual(runtime.session_states(CHAT_CFG)[STRUCT]['state'], 'done')

    def test_command_goes_into_the_chat_input(self):
        orca = FakeOrca(ps=chat_ps()).patch(self)
        code, _ = runtime.send_to_session(CHAT_CFG, STRUCT, '/look-back', tmp_dir=tempfile.gettempdir())
        self.assertEqual(code, 0)
        sent = orca.made(['agent', 'send'])[0]
        self.assertEqual(sent[3:5], [f'orca_session_id:{CHAT_ID}', '/look-back'])
        self.assertEqual(sent[sent.index('--environment') + 1], 'srv-a')
        self.assertEqual(orca.made(['terminal', 'send']), [])

    def test_chat_view_reads_by_the_chat_id(self):
        orca = FakeOrca(ps=chat_ps(), listed=False).patch(self)
        runtime.chat_view(CHAT_CFG, STRUCT)
        self.assertEqual(orca.made(['agent', 'read'])[0][3], f'orca_session_id:{CHAT_ID}')


class RemoteThroughCoord(unittest.TestCase):
    """coord.py の流れ (retro・resume の点検・reset) が別の機械の担当でも通る"""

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
        real = layers.value
        p = mock.patch.object(layers, 'value', side_effect=lambda k, d=None: {} if k == 'remote_hosts' else real(k, d))
        p.start()
        self.addCleanup(p.stop)

    def test_retro_is_typed_into_the_idle_far_terminal(self):
        orca = FakeOrca(ps=far_ps(state='done')).patch(self)
        with mock.patch.object(coord, 'retro_command', return_value='/look-back'), mock.patch.object(coord.coord_events, 'add'), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            coord.child_retro(argparse.Namespace(key='kid-far'))
        self.assertIn('kid-far に retro を流した', out.getvalue())
        typed = orca.made(['terminal', 'send'])[0]
        self.assertEqual(typed[typed.index('--text') + 1], '/look-back')

    def test_retro_after_archive_uses_the_host_on_the_card(self):
        orca = FakeOrca(ps=far_ps(state='done')).patch(self)
        cfg = {k: v for k, v in CFG.items() if k not in ('children', 'child_hosts')}
        cfg['children'], cfg['child_hosts'] = {}, {}
        card = {'key': 'kid-far', 'session': TERM, 'host': CFG['child_hosts']['kid-far']}
        with mock.patch.object(coord, 'load_config', return_value=cfg), mock.patch.object(coord, 'read_json', return_value={'children_archived': [card]}), \
                mock.patch.object(coord, 'retro_command', return_value='/look-back'), mock.patch.object(coord.coord_events, 'add'), \
                contextlib.redirect_stdout(io.StringIO()):
            coord.child_retro(argparse.Namespace(key='kid-far'))
        typed = orca.made(['terminal', 'send'])[0]
        self.assertEqual(typed[typed.index('--environment') + 1], 'srv-a')

    def test_resume_counts_far_worktrees_under_the_front(self):
        FakeOrca().patch(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            problems = coord.remote_children_report(CFG)
        self.assertIn('config.json に無い', out.getvalue())
        self.assertEqual(len(problems), 1)  # 親が窓口で config に無い stray だけ。kid-far は載っている・other は親が違う
        self.assertIn('/far/ws/stray', problems[0])

    def test_resume_reports_a_far_child_without_its_terminal(self):
        FakeOrca(ps=far_ps(address=None)).patch(self)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            problems = coord.remote_children_report(CFG)
        self.assertIn('srv-a 1 人 (kid-far)', out.getvalue())
        self.assertTrue(any(FAR_PATH in p and 'エージェントがいない' in p for p in problems))

    def test_reset_is_refused_for_a_far_child(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            coord.child_reset(argparse.Namespace(child='kid-far', dry_run=True))


class SendFirst(unittest.TestCase):
    """登録 REMOTE_SEND_FIRST: 相手の Orca につながるかを添えて先に聞き、答えがあれば Orca では送らない"""

    def send(self, orca, answer):
        asked = []

        def first(cfg, r, body, queue=True, reachable=True):
            asked.append((r['child'], reachable, queue))
            return answer
        with mock.patch.object(impl, '_hooks', lambda name: [first] if name == 'REMOTE_SEND_FIRST' else []):
            return impl.remote_send(CFG, impl.remote_children(CFG)[impl.session_key(TERM)], '窓口からです。\n続き', runner=lambda argv: orca.answer(argv)), asked

    def test_reachable_and_no_answer_sends_by_orca(self):
        orca = FakeOrca()
        (code, _), asked = self.send(orca, None)
        self.assertEqual((code, asked, len(orca.bodies)), (0, [('kid-far', True, True)], 1))

    def test_unreachable_is_told(self):
        orca = FakeOrca(ps_code=1)
        real = orca.answer
        orca.answer = lambda argv: (1, '', 'offline') if argv[1:3] == ['orchestration', 'worker-list'] else real(argv)
        (code, said), asked = self.send(orca, (0, '別の道で届けた'))
        self.assertEqual((code, said, asked, orca.bodies), (0, '別の道で届けた', [('kid-far', False, True)], []))

    def test_a_broken_registration_is_skipped(self):
        def boom(*args, **kw):
            raise RuntimeError('試しの壊れた登録')
        orca = FakeOrca()
        with mock.patch.object(impl, '_hooks', lambda name: [boom]), contextlib.redirect_stderr(io.StringIO()):
            code, _ = impl.remote_send(CFG, impl.remote_children(CFG)[impl.session_key(TERM)], '窓口からです。', runner=lambda argv: orca.answer(argv))
        self.assertEqual((code, len(orca.bodies)), (0, 1))

    def test_unreachable_and_no_answer_is_left_to_orca(self):
        orca = FakeOrca(ps_code=1)
        (code, _), _ = self.send(orca, None)
        self.assertEqual((code, len(orca.bodies)), (0, 1))


if __name__ == '__main__':
    unittest.main()
