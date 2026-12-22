"""担当と窓口が打つ Orca のコマンド (orca orchestration send / reply・orca agent launch・orca terminal create・orca worktree create) を、
Orca のアダプターの読み方 (impl.py の message_command・launch_target・worktree_name_of・open_agent_sessions・creates_workspace・body_options) で
コアの coord_send_guard が読めるかのテスト。決まりそのもの (窓口に頼むこと・30 分に 1 通・番号で指さない・下書き・書いて残す文の検査など) は、
試しの実行環境で確認するコアの tests/test_send_guard.py にある"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock

SKILL = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
os.environ['WORKSTREAMS_SKILL'] = SKILL
for p in (os.path.join(SKILL, 'scripts'), os.path.join(SKILL, 'scripts', 'coord-template')):
    if p not in sys.path:
        sys.path.insert(0, p)
import coord_roles  # noqa: E402
import coord_send_guard as guard  # noqa: E402

CONFIG = {'child_reports': True, 'run_id': 'run_p', 'tool_children': ['worker-b'], 'auditor': 'aud-c'}
CHILDREN = {'sid-child': 'worker-a', 'sid-tool': 'worker-b', 'sid-auditor': 'aud-c'}


CHILDREN['sid-keeper'] = 'keeper-d'
CONFIG['status_children'] = ['keeper-d']
COORD = tempfile.mkdtemp()
atexit.register(shutil.rmtree, COORD, True)
os.makedirs(os.path.join(COORD, 'dashboard'))


def find(session_id):
    return (COORD, CONFIG, CHILDREN[session_id]) if session_id in CHILDREN else None


def send(subject, body, extra=''):
    return f"orca orchestration send --to run:run_p --type status --subject '{subject}' --body '{body}' {extra}--json"


def scratch(test):
    """テストごとの一時のフォルダ。終わったら消す"""
    d = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, d, ignore_errors=True)
    return d


class Decision(unittest.TestCase):
    """Orca の送り文の書き方 (--type= の形・--thread-id・reply・--body-file・宛先の書き方) が違っても、
    コアの status の扱いに同じように届くか。扱いの内容はコアの tests/test_send_guard.py が見る"""

    def setUp(self):
        self.saved = []
        path = os.path.join(COORD, 'dashboard', guard.STATUS_SENT)
        if os.path.exists(path):
            os.remove(path)
        self.tmp = scratch(self)

    def decide(self, command, sid='sid-child', now=None):
        return guard.decision(command, sid, find=find, save=lambda d, c, t: self.saved.append((d, c, t)), now=now)

    def body_file(self, text):
        path = os.path.join(self.tmp, f'b{len(os.listdir(self.tmp))}.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
        return path

    def test_progress_goes_to_reports_and_work_line_passes(self):
        reason, _ = self.decide(send('凡例: 色の修正を始めた', '色を 5 つに減らして描き直している。'))
        self.assertIn('カードに書いた', reason)
        self.assertEqual(self.saved, [(COORD, 'worker-a', '凡例: 色の修正を始めた\n色を 5 つに減らして描き直している。')])
        self.assertEqual(self.decide(send('notify: 列の案', '窓口に頼むこと: 表の列の並びをどちらにするか決めてほしい')), (None, None))

    def test_replies_and_other_types_pass(self):
        self.assertEqual(self.decide(send('Re: 凡例', '描き終えた', '--thread-id msg_7 ')), (None, None))
        self.assertEqual(self.decide("orca orchestration send --to run:run_p --type question --subject 'q' --body 'z 探した決定: 無し (z)' --json"), (None, None))
        self.assertEqual(self.decide("orca orchestration reply --id msg_7 --body 'z'"), (None, None))
        reason, _ = self.decide("orca orchestration reply --id msg_7 --body '凡例を描き直した。\n窓口に頼むこと: なし' --json")
        self.assertIn('カードに書いた', reason)

    def test_another_run_is_named_with_the_runtimes_word(self):
        self.assertIn('ほかの窓口の宛先', self.decide("orca orchestration send --to run:run_q --type status --subject s --body b --json")[0])

    def test_unreadable_body_is_refused_without_saving(self):
        reason, text = self.decide('orca orchestration send --to run:run_p --type status --subject "凡例" --body "$(cat /tmp/notes-q.md)" --json')
        self.assertIn('coord-report', reason)
        self.assertIsNone(text)
        self.assertEqual(self.saved, [])
        # <<'EOF' で本文を渡す形も、窓口に頼むことの行を読めれば受信箱へ届く
        heredoc = "orca orchestration send --to run:run_p --type status --subject s --body \"$(cat <<'EOF'\n列の案を 2 つ作った\n窓口に頼むこと: どちらかを選んでほしい\nEOF\n)\" --json"
        self.assertEqual(self.decide(heredoc), (None, None))

    def test_type_equals_form(self):
        self.assertIsNotNone(self.decide("orca orchestration send --to run:run_p --type=status --subject s --body b --json")[0])

    def test_body_from_file_is_read(self):
        path = self.body_file('凡例を足した。\n窓口に頼むこと: なし')
        reason, text = self.decide(f"orca orchestration send --to run:run_p --type status --subject 's' --body-file {path} --json")
        self.assertIn('カードに書いた', reason)
        self.assertIn('凡例を足した', text)
        path = self.body_file('凡例を足した。\n窓口に頼むこと: なし')
        reason, _ = self.decide(f'F={path}; orca orchestration send --to run:run_p --type status --subject s --body "$(cat $F)" --json')
        self.assertIn('カードに書いた', reason)

    def test_variable_destination_is_the_coordinator(self):
        reason, _ = self.decide(send('凡例', '凡例の色を 4 つにそろえ終えた。窓口に頼むこと: なし').replace('run:run_p', '"$RUN"'))
        self.assertIn('カードに書いた', reason)
        self.assertEqual(self.decide(send('s', 'b').replace('run:run_p', 'term:elsewhere')), (None, None))



WT_ROOT = '/w/.orca/worktrees/proj'


def ps_with(**agents):
    """引数: worktree ごとに、Orca の答えに載せるエージェントの本数"""
    return {'result': {'worktrees': [{'path': '/w', 'agents': [{'paneKey': 'structured-agent-session-claude_m0:p', 'agentType': 'claude'}]}] + [
        {'path': f'{WT_ROOT}/{name}', 'worktreeId': f'proj::{WT_ROOT}/{name}', 'identity': {'key': f'wt2:{name}'}, 'displayName': f'{name} の見出し',
         'branch': f'refs/heads/dev/{name}',
         'agents': [{'paneKey': f'structured-agent-session-claude_{i}:p', 'agentType': 'claude', 'state': 'working', 'conversationName': f'{name} の話'}
                    for i in range(n)]} for name, n in agents.items()]}}


LAUNCH_CHILDREN = {'pane-a': '/desk', 'pane-b': '/desk'}


class ParallelLaunch(unittest.TestCase):
    def refuse(self, command, cwd=f'{WT_ROOT}/desk-wt', coords=None, **agents):
        return guard.parallel_launch_refusal(command, cwd, children=LAUNCH_CHILDREN, ps=ps_with(**agents), coords=coords or {})

    def test_coordinator_workplace_with_an_open_tab_is_refused(self):
        coords = {'desk-old': '/w/desk-old/.scratch/coord'}
        command = f'orca agent launch --agent claude --worktree path:{WT_ROOT}/desk-old --prompt "/wrapup"'
        # 値 retro_command・retro_output を置くと、断る文に「その出力を置いてから閉じる」の案内が入る
        values = {'retro_command': '/wrapup', 'retro_output': 'notes/wrapup-q.md'}
        with unittest.mock.patch.object(guard.layers, 'value', lambda key, default=None: values.get(key, default)):
            reason = self.refuse(command, coords=coords, **{'desk-old': 1})
        self.assertIn('窓口の worktree ', reason)
        self.assertIn('そのセッションへ入力する', reason)
        self.assertIn('振り返りの結果を notes/wrapup-q.md に残したらそのセッションを閉じる', reason)
        # 2 つの値を置かなければ、案内は閉じることだけ
        with unittest.mock.patch.object(guard.layers, 'value', lambda key, default=None: default):
            reason = self.refuse(command, coords=coords, **{'desk-old': 1})
        self.assertIn('済んだらそのセッションを閉じる', reason)
        self.assertNotIn('振り返り', reason)
        # エージェントが 0 本なら再開させてよい
        self.assertIsNone(self.refuse(f'orca agent launch --agent claude --worktree path:{WT_ROOT}/desk-old', coords=coords, **{'desk-old': 0}))

    def test_the_last_active_tab_is_named(self):
        ps = ps_with(**{'pane-a': 2})
        old, new = ps['result']['worktrees'][1]['agents']
        old.update(conversationName='表の下書き', state='done', stateStartedAt=2000)
        new.update(conversationName='表の仕上げ', state='working', stateStartedAt=7000)
        reason = guard.parallel_launch_refusal(f'orca agent launch --agent claude --worktree path:{WT_ROOT}/pane-a', f'{WT_ROOT}/desk-wt',
                                               children=LAUNCH_CHILDREN, ps=ps, coords={})
        self.assertIn('「表の仕上げ」', reason)
        self.assertNotIn('下書き', reason)

    def test_coordinator_workplaces_come_from_the_registry_and_absorbed_coordinators(self):
        root = scratch(self)
        coord = os.path.join(root, 'desk-wt', '.scratch', 'q', 'coord')
        os.makedirs(coord)
        absorbed = os.path.join(root, 'desk-merged', '.scratch', 'desk-merged', 'coord')  # フォルダだけが記録に残り、 worktree の方は無い
        with open(os.path.join(coord, 'config.json'), 'w') as f:
            json.dump({'children': {'pane-a': 'p'}, 'archived_coords': [absorbed]}, f)
        reg = os.path.join(root, 'run_p.json')
        with open(reg, 'w') as f:
            json.dump({'coord_dir': coord, 'coordinator_worktree': os.path.join(root, 'desk-wt')}, f)
        self.assertEqual(sorted(coord_roles.coordinator_worktrees([reg])), ['desk-merged', 'desk-wt'])

    def test_launch_into_a_child_with_an_open_session_is_refused(self):
        # 担当の worktree へ --prompt つきで再開させる形
        reason = self.refuse(f'orca agent launch --agent claude --worktree path:{WT_ROOT}/pane-b --prompt "次へ" --json', **{'pane-b': 1})
        self.assertIn('2 つ目のセッションを立てない', reason)
        self.assertIn(f'か別の{guard.layers.child_word()}', reason)  # 担当の呼び名は値の語
        self.assertIsNotNone(self.refuse(f'orca terminal create --worktree path:{WT_ROOT}/pane-b --command "claude --resume r"', **{'pane-b': 1}))

    def test_every_selector_form_is_resolved(self):
        for sel in (f'path:{WT_ROOT}/pane-a', f'id:proj::{WT_ROOT}/pane-a', 'identity:wt2:pane-a', 'name:pane-a の見出し', 'branch:dev/pane-a'):
            self.assertIsNotNone(self.refuse(f'orca agent launch --agent claude --worktree {sel}', **{'pane-a': 1}), sel)
        self.assertIsNotNone(self.refuse(f'cd {WT_ROOT}/pane-a && orca agent launch --agent claude', **{'pane-a': 1}))
        self.assertIsNotNone(self.refuse('orca agent launch --agent claude', cwd=f'{WT_ROOT}/pane-a/web', **{'pane-a': 1}))

    def test_allowed_cases(self):
        self.assertIsNone(self.refuse(f'orca agent launch --agent claude --worktree path:{WT_ROOT}/pane-a', **{'pane-a': 0}))  # 動いているエージェントが無い
        self.assertIsNone(self.refuse(f'orca agent launch --agent claude --worktree path:{WT_ROOT}/stray', stray=1))  # 窓口の担当の一覧に無い worktree
        self.assertIsNone(self.refuse(f'orca terminal create --worktree path:{WT_ROOT}/pane-a --command "make serve"', **{'pane-a': 1}))  # 再開させるのが AI でなくサーバー
        self.assertIsNone(self.refuse(f'orca worktree create --name pane-c --agent claude', **{'pane-a': 1}))  # まだ無い worktree を作る
        self.assertIsNone(self.refuse('orca orchestration send --to q --type status --body "orca agent launch の使い方を聞く"', cwd=f'{WT_ROOT}/pane-a', **{'pane-a': 1}))  # 本文に書いただけのコマンド



class ChildMakesNoWorktree(unittest.TestCase):
    """担当のセッションが worktree を足すコマンドを止める。窓口の一覧に載らない worktree は誰も片付けない"""

    def find(self, sid):
        return {'sid-child': ('/desk', {'auditor': 'aud-c'}, 'worker-e'), 'sid-aud': ('/desk', {'auditor': 'aud-c'}, 'aud-c')}.get(sid)

    def test_child_creating_a_worktree_is_refused(self):
        for cmd in ('orca worktree create --repo path:/src/q --name y --json', 'cd /src/q && git worktree add ../y -b y', 'git -C /src/q worktree add /tmp/y'):
            self.assertIn('worktree を自分で作らない', guard.worktree_create_refusal(cmd, 'sid-child', self.find) or '', cmd)

    def test_allowed(self):
        self.assertIsNone(guard.worktree_create_refusal('orca worktree create --name y', None, self.find))  # 担当の一覧に無いセッション (窓口)
        self.assertIsNone(guard.worktree_create_refusal('orca worktree create --name y', 'sid-other', self.find))  # どの窓口にも属さない
        self.assertIsNone(guard.worktree_create_refusal('orca worktree create --name y', 'sid-aud', self.find))  # 名前が config の auditor と同じ
        self.assertIsNone(guard.worktree_create_refusal('git worktree list', 'sid-child', self.find))
        self.assertIsNone(guard.worktree_create_refusal('git clone --shared /src/q /tmp/dup', 'sid-child', self.find))
        self.assertIsNone(guard.worktree_create_refusal('orca orchestration send --body "orca worktree create をお願いする"', 'sid-child', self.find))

    def test_git_worktree_add_is_refused_outside_children_too(self):
        """git で直に足す worktree は、どのセッションから打っても止め、orca の作り方を案内する。担当に限らない"""
        for sid in (None, 'sid-other', 'sid-aud'):
            for cmd in ('git worktree add ../y -b y', 'cd /src/q && git -C /src/q worktree add /tmp/y main'):
                self.assertIn('orca worktree create', guard.worktree_create_refusal(cmd, sid, self.find) or '', (sid, cmd))
        self.assertIsNone(guard.worktree_create_refusal('git worktree list', None, self.find))
        self.assertIsNone(guard.worktree_create_refusal('git worktree remove ../y', 'sid-other', self.find))
        self.assertIsNone(guard.worktree_create_refusal('echo "git worktree add はここでは打たない"', 'sid-other', self.find))



class WrongRun(unittest.TestCase):
    """宛先の Run が担当の属する Run と違えば止める。宛先は run:<id>・orca_session_id:<id>・シェルの変数の 3 通りで書ける"""

    def find(self, sid):
        return ('/desk', {'run_id': 'run_p'}, 'worker-f') if sid == 'sid-child' else None

    def test_question_or_status_to_another_run_is_refused(self):
        for kind in ('question', 'status'):
            reason = guard.wrong_run_refusal(f'orca orchestration send --to run:run_q --type {kind} --subject s --body b', 'sid-child', self.find)
            self.assertIn('run:run_p', reason or '', kind)

    def test_allowed(self):
        self.assertIsNone(guard.wrong_run_refusal('orca orchestration send --to run:run_p --type question --body b', 'sid-child', self.find))
        self.assertIsNone(guard.wrong_run_refusal('orca orchestration send --to orca_session_id:z --type status --body b', 'sid-child', self.find))
        self.assertIsNone(guard.wrong_run_refusal('orca orchestration send --to run:run_q --type question --body b', 'sid-other', self.find))
        self.assertIsNone(guard.wrong_run_refusal('orca orchestration send --to run:run_q --type worker_done --body b', 'sid-child', self.find))
        self.assertIsNone(guard.wrong_run_refusal('orca orchestration send --to run:$RUN --type question --body b', 'sid-child', self.find))
        self.assertIsNone(guard.wrong_run_refusal('orca orchestration send --to "run:${RUN}" --type question --body b', 'sid-child', self.find))



class EmptyPrompt(unittest.TestCase):
    """$(cat <パス>) で渡す本文のファイルを確認する。無いか空白だけなら止め、長さは見ない"""

    def setUp(self):
        self.dir = scratch(self)

    def write(self, name, n):
        p = os.path.join(self.dir, name)
        with open(p, 'w') as f:
            f.write('い' * n)
        return p

    def cmd(self, path):
        return f'orca worktree create --repo path:/src/q --name worker-g --agent claude --json --prompt "$(cat {path})"'

    def test_missing_or_empty_file_is_refused(self):
        self.assertIn('が無い', guard.empty_body_file_refusal(self.cmd(os.path.join(self.dir, 'missing.md'))))
        self.assertIn('が空', guard.empty_body_file_refusal(self.cmd(self.write('zero.md', 0))))
        blank = os.path.join(self.dir, 'spaces.md')
        with open(blank, 'w') as f:
            f.write(' \n\n')
        self.assertIn('が空', guard.empty_body_file_refusal(self.cmd(blank)))
        self.assertIn('が無い', guard.empty_body_file_refusal(self.cmd('missing.md'), cwd=self.dir))  # 相対のパスは cwd を起点に引く

    def test_send_bodies_from_a_missing_file_are_refused(self):
        none = os.path.join(self.dir, 'missing.txt')
        for command in (f'orca orchestration send --to term:t9 --type handoff --subject y --body "$(cat {none})" --json',
                        f'orca orchestration reply --id msg_7 --body "$(cat {none})"',
                        f'python3 coord.py send worker-g --text "$(cat {none})"',
                        f'./coord.py send worker-g --text "表の案:\n$(cat {none})\n(以上)"'):  # 文の中ほどで読む形
            self.assertIn('が無い', guard.empty_body_file_refusal(command), command)
        self.assertIn('送る文', guard.empty_body_file_refusal(f'python3 coord.py send worker-g --text "$(cat {none})"'))

    def test_path_in_a_variable_set_in_the_same_command_is_checked(self):
        """変数に入れたパスも、同じ行で値が決まっていればそのファイルを確認する ($F と ${F} の 2 通り)"""
        none = os.path.join(self.dir, 'memo.txt')
        for command in (f'F={none}; orca orchestration send --to term:t9 --type question --subject s --body "$(cat $F)"',
                        f'F={none} && orca orchestration send --to term:t9 --subject s --body "$(cat ${{F}})"'):
            self.assertIn('が無い', guard.empty_body_file_refusal(command), command)
        ok = self.write('filled.txt', 7)
        self.assertIsNone(guard.empty_body_file_refusal(f'F={ok}; orca orchestration send --to term:t9 --subject s --body "$(cat $F)"'))
        # 先に同じ行で書いたファイルは通る。内容の分からない $G は確認しようがないので素通し
        self.assertIsNone(guard.empty_body_file_refusal(f"F={none}; cat > $F <<'EOF'\n内容\nEOF\norca orchestration send --to term:t9 --subject s --body \"$(cat $F)\""))
        self.assertIsNone(guard.empty_body_file_refusal('orca orchestration send --to term:t9 --subject s --body "$(cat $G)"'))

    def test_file_written_earlier_in_the_same_command_is_allowed(self):
        q = os.path.join(self.dir, 'draft.txt')
        for head in (f"cat > {q} <<'EOF'\n内容\nEOF\n", f'echo 内容 > "{q}"; ', f'printf z | tee {q} >/dev/null && '):
            self.assertIsNone(guard.empty_body_file_refusal(head + f'orca orchestration send --to term:t9 --subject s --body "$(cat {q})"'), head)
        # 送った後に書く形と、名前の違うファイルを書く形は、送る時点で無いので止まる
        self.assertIn('が無い', guard.empty_body_file_refusal(f'orca orchestration send --to term:t9 --body "$(cat {q})"; echo z > {q}'))
        self.assertIn('が無い', guard.empty_body_file_refusal(f'echo z > {q}.old; orca orchestration send --to term:t9 --body "$(cat {q})"'))

    def test_allowed(self):
        self.assertIsNone(guard.empty_body_file_refusal(self.cmd(self.write('brief.md', 120))))  # 120 字でも止まらない
        self.assertIsNone(guard.empty_body_file_refusal(self.cmd(self.write('long.md', 900))))
        ok = self.write('filled.txt', 7)
        self.assertIsNone(guard.empty_body_file_refusal(f'orca orchestration send --to term:t9 --body "$(cat {ok})"'))
        self.assertIsNone(guard.empty_body_file_refusal('orca worktree create --name worker-g --prompt "頼む内容を直に書いた"'))  # 引数そのものが本文
        self.assertIsNone(guard.empty_body_file_refusal('orca worktree create --name worker-g --prompt "$(cat $F)"'))  # 値の決まっていない変数
        self.assertIsNone(guard.empty_body_file_refusal('cat missing.md'))
        none = os.path.join(self.dir, 'missing.txt')
        self.assertIsNone(guard.empty_body_file_refusal(f'orca orchestration send --to term:t9 --subject "$(cat {none})" --body 内容'))  # 件名の欄は確認しない
        self.assertIsNone(guard.empty_body_file_refusal(f'python3 other.py send --text "$(cat {none})"'))


class CoordReplyIsRecorded(unittest.TestCase):
    """record_coord_reply: 窓口のセッションの reply を、返した相手 (受付の記録の msg_id か thread_id で引く) を付けて
    events.jsonl に kind coord_send の行として足す"""
    def setUp(self):
        self.dir = scratch(self)
        os.makedirs(os.path.join(self.dir, 'dashboard'))
        tpl = os.path.join(SKILL, 'scripts', 'coord-template')  # 組み立てたフォルダの窓口のスクリプト
        for name in os.listdir(tpl):
            if name.endswith('.py'):
                os.symlink(os.path.join(tpl, name), os.path.join(self.dir, name))
        self.events = os.path.join(self.dir, 'dashboard', 'events.jsonl')
        with open(self.events, 'w') as f:
            f.write(json.dumps({'op': 'add', 'id': 'ev-900001', 'at': '2015-03-30 10:00:01', 'kind': 'child_ask', 'child': 'worker-a',
                                'msg_id': 'msg_q01'}) + '\n')
            f.write(json.dumps({'op': 'add', 'id': 'ev-900002', 'at': '2015-03-30 10:00:02', 'kind': 'child_flag', 'child': 'worker-h',
                                'msg_id': 'msg_q03', 'thread_id': 'msg_q02'}) + '\n')
        self.find = lambda sid: self.dir if sid == 'sid-coord' else None

    def rows(self):
        with open(self.events) as f:
            return [json.loads(x) for x in f if x.strip()]

    def test_reply_to_a_child_question_is_recorded(self):
        cmd = 'orca orchestration reply --id msg_q01 --body "凡例は 4 色にする。それで描き直して"'
        self.assertEqual(guard.record_coord_reply(cmd, 'sid-coord', find=self.find), 'ev-000003')
        row = self.rows()[-1]
        self.assertEqual((row['kind'], row['child'], row['reply_to'], row['via']), ('coord_send', 'worker-a', 'msg_q01', 'reply'))
        self.assertIn('4 色', row['body'])
        guard.record_coord_reply(cmd, 'sid-coord', find=self.find)  # 2 回目は行を足さない
        self.assertEqual(len(self.rows()), 3)

    def test_reply_in_a_thread_and_from_a_body_file(self):
        body = os.path.join(self.dir, 'b.txt')
        with open(body, 'w') as f:
            f.write('読んだ。列を 3 つに減らして')
        guard.record_coord_reply(f'orca orchestration reply --id msg_q02 --body-file {body} >/dev/null; cd /w', 'sid-coord', find=self.find)
        self.assertEqual((self.rows()[-1]['child'], self.rows()[-1]['body']), ('worker-h', '読んだ。列を 3 つに減らして'))

    def test_not_recorded_for_others(self):
        for cmd, sid in (('orca orchestration reply --id msg_q01 --body "z"', 'sid-child'),  # 打ったのが担当
                         ('orca orchestration reply --id msg_q99 --body "z"', 'sid-coord'),  # 記録に無い msg_id
                         ('orca orchestration reply --id msg_q01 --body "$(cat f)"', 'sid-coord')):  # 本文がファイルの中で読めない
            guard.record_coord_reply(cmd, sid, find=self.find)
        self.assertEqual(len(self.rows()), 2)


class BacktickInDoubleQuotes(unittest.TestCase):
    """"…" の中に `…` を書くと、送る前にシェルがコマンドとして走らせてしまう。その形を止める"""
    SEND = 'orca orchestration send --to run:RUN --type question --body '

    def test_backtick_in_an_orca_send_is_refused(self):
        self.assertIn('バッククォート', guard.backtick_refusal(self.SEND + '"手順: `make a`・`make b` の順に打つ"'))
        self.assertTrue(guard.backtick_refusal('git commit -m "`ls` の出力を足す"'))
        self.assertTrue(guard.backtick_refusal('python3 coord.py todo edit y --field why --value "`b`"'))

    def test_safe_forms_pass(self):
        self.assertIsNone(guard.backtick_refusal(self.SEND + "'手順 `make a` を打つ'"))
        self.assertIsNone(guard.backtick_refusal(self.SEND + '"$(cat /tmp/msg-q.txt)"'))
        self.assertIsNone(guard.backtick_refusal(self.SEND + '"逃がした \\`b\\` はただの字"'))
        self.assertIsNone(guard.backtick_refusal('echo "`whoami`"'))  # echo は送り文ではないので対象外
        self.assertIsNone(guard.backtick_refusal("python3 coord.py y <<'EOF'\n\"`b`\"\nEOF"))  # <<'EOF' の本文はシェルが展開しない

    def test_cat_written_inside_single_quotes_is_only_text(self):
        """'…' の中の $(cat …) はシェルが展開しないので、ファイルの有無は見ない"""
        self.assertIsNone(guard.empty_body_file_refusal(self.SEND + "'内容は \"$(cat <ファイル>)\" の形で渡す'"))
        self.assertTrue(guard.empty_body_file_refusal(self.SEND + '"$(cat /nonexistent/msg-q.txt)"'))


class CoordinatorSessionAddress(unittest.TestCase):
    """--to orca_session_id:<窓口のセッション> の宛先を、run 宛てと同じく窓口への送り文として扱う (区切りの _ と - の両方)"""

    def setUp(self):
        self.saved = []
        path = os.path.join(COORD, 'dashboard', guard.STATUS_SENT)
        if os.path.exists(path):
            os.remove(path)
        p = unittest.mock.patch.object(coord_roles, 'coordinator_session', return_value='claude_00000000_0000_4000_8000_000000000001')
        p.start()
        self.addCleanup(p.stop)

    def decide(self, to):
        cmd = f"orca orchestration send --to {to} --type status --subject 's' --body '数え終えた。\n窓口に頼むこと: なし' --json"
        return guard.decision(cmd, 'sid-child', find=find, save=lambda d, c, t: self.saved.append((d, c, t)))

    def test_session_address_of_the_coordinator_is_checked(self):
        for to in ("'orca_session_id:claude_00000000_0000_4000_8000_000000000001'", 'orca_session_id:00000000-0000-4000-8000-000000000001'):
            reason, _ = self.decide(to)
            self.assertIn('カードに書いた', reason or '', to)

    def test_question_checks_also_apply_to_the_session_address(self):
        """セッション宛ての question にも、run 宛てと同じ本文の確認 (チケットを番号で指すなど) が効く"""
        cmd = ("orca orchestration send --to 'orca_session_id:claude_00000000_0000_4000_8000_000000000001' --type question "
               "--subject 's' --body '表の 15 番を先に直したい' --json")
        reason, _ = guard.decision(cmd, 'sid-child', find=find, save=lambda d, c, t: None)
        self.assertIsNotNone(reason)

    def test_other_sessions_are_not_the_coordinator(self):
        self.assertEqual(self.decide('orca_session_id:claude_00000000_0000_4000_8000_000000000002'), (None, None))


if __name__ == "__main__":
    unittest.main()
