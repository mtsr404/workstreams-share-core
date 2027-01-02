"""担当と窓口が打つコマンドを流す前に確認する決まり (coord_send_guard) のテスト。実行環境は試しのアダプター (受信箱へ送る CLI は msg、
worktree の CLI は rt) で差す。実行環境ごとのコマンドの読み方は、そのアダプターのテストにある"""
import json
import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_roles  # noqa: E402
import coord_send_guard as guard  # noqa: E402
import layers  # noqa: E402


def h():
    """見出しの頭の文字列 (値 heading_mark。組み立てと試しのレイヤーで替わるので使う時に読む)"""
    return layers.heading_mark()

# 試しの実行環境: msg send --to run:<id> --type <種類> --subject … --body … [--body-file …] [--thread-id …] / msg reply --id <id> --body …
# worktree を作るのは rt create --name <名前> --prompt …、エージェントを再開させるのは rt launch --at < worktree の道>
RUNTIME = r'''
import os
import re
import shlex

_SEND = re.compile(r'(?:^|[\s;&|(])msg\s+send\b')
_REPLY = re.compile(r'(?:^|[\s;&|(])msg\s+reply\b')


def _words(text):
    try:
        return shlex.split(text)
    except ValueError:
        return None


def _option(words, name):
    for i, w in enumerate(words or []):
        if w == name and i + 1 < len(words):
            return words[i + 1]
        if w.startswith(name + '='):
            return w.split('=', 1)[1]
    return None


def message_command(command):
    command = command or ''
    hit = _SEND.search(command) or _REPLY.search(command)
    if not hit:
        return None
    verb = 'send' if _SEND.search(command) else 'reply'
    tail = command[hit.end():]
    if verb == 'reply':
        tail = tail.split('&&')[0].split(';')[0].split('|')[0]
    words = _words(tail)
    every = _words(command) or command.split()
    kind = re.search(r'--type[ =](\w+)', command)
    return {'verb': verb, 'type': kind.group(1) if kind else None, 'thread': '--thread-id' in command, 'reply_id': _option(words, '--id'),
            'to': _option(every, '--to') or '', 'parsed': words is not None, 'subject': _option(words, '--subject'),
            'body': _option(words, '--body'), 'body_file': _option(words, '--body-file')}


def pattern(key):
    return {'send_or_reply': r'\bmsg\s+(send|reply)\b'}.get(key)


def cmd(key, **kw):
    return {'ask': 'msg send --type question', 'status': 'msg send --type status', 'send': 'msg send', 'worktree_ps': 'rt ps'}.get(key)


def body_options():
    return ((('msg', 'send'), '--body'), (('msg', 'reply'), '--body'), (('rt', 'create'), '--prompt'))


def creates_workspace(command):
    return bool(re.search(r'\brt\s+create\b', command or ''))


def new_workspace(command):
    m = re.search(r'\brt\s+create\b.*--name (\S+)', command or '')
    return {'name': m.group(1), 'repo': '', 'elsewhere': '--far' in command} if m else None


def raw_worktree_note():
    return 'worktree は rt create で作る (試し)'


def launch_target(command, cwd):
    m = re.search(r'\brt\s+launch\s+--at\s+(\S+)', command or '')
    return m.group(1) if m else None


def worktree_name_of(selector, ps):
    return os.path.basename(selector.rstrip('/'))


def open_agent_sessions(ps, name):
    return list((ps or {}).get(name) or [])
'''

CONFIG = {'child_reports': True, 'run_id': 'run-a1', 'script_fixers': ['script-fixer'], 'auditor': 'checker', 'status_children': ['watcher']}
CHILDREN = {'sid-child': 'child-a', 'sid-tool': 'script-fixer', 'sid-auditor': 'checker', 'sid-steward': 'watcher'}
COORD = tempfile.mkdtemp()
os.makedirs(os.path.join(COORD, 'dashboard'))


def tearDownModule():
    shutil.rmtree(COORD, ignore_errors=True)


def find(session_id):
    return (COORD, CONFIG, CHILDREN[session_id]) if session_id in CHILDREN else None


def send(subject, body, extra='', kind='status', to='run:run-a1'):
    return f"msg send --to {to} --type {kind} --subject '{subject}' --body '{body}' {extra}"


class WithRuntime(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(runtime={'impl': RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        self.saved = []
        path = os.path.join(COORD, 'dashboard', guard.STATUS_SENT)
        if os.path.exists(path):
            os.remove(path)

    def decide(self, command, sid='sid-child', now=None, finder=find):
        return guard.decision(command, sid, find=finder, save=lambda d, c, t: self.saved.append((d, c, t)), now=now)


class Decision(WithRuntime):
    def test_progress_goes_to_reports(self):
        reason, _ = self.decide(send('凡例の表: 色の順を入れ替えて描き直し開始', '新しい色の表で 4 枚を描き直し中。'))
        self.assertIn('カードに書いた', reason)
        self.assertEqual(self.saved, [(COORD, 'child-a', '凡例の表: 色の順を入れ替えて描き直し開始\n新しい色の表で 4 枚を描き直し中。')])

    def test_coordinator_work_line_passes(self):
        for body in ('ディスクの空きが足りない。\n窓口に頼むこと: 2 GiB 空けてほしい', '止まった。窓口に頼むこと：色の決め方を誰に聞くか決めてほしい'):
            self.assertEqual(self.decide(send('notice: 止まった', body)), (None, None), body)
        self.assertEqual(self.saved, [])

    def test_no_coordinator_work_line_goes_to_reports(self):
        for body in ('数え直した。表も合った。\n窓口に頼むこと: なし', '数え直した。\n窓口に頼むこと:', '色の並べ替えを先へ進めた。\n窓口に頼むこと: 特になし'):
            reason, _ = self.decide(send('notice: 途中', body))
            self.assertIn('カードに書いた', reason, body)
            # 担当がつないだ後ろのコマンドも止まったことと、次から coord-report で残すことを伝える (取り決めの 2 と同じ道)
            self.assertIn('後ろのコマンド', reason, body)
            self.assertIn('coord-report', reason, body)
        for body in ('窓口に頼むこと: なし\n色の一覧を本番に書き込みかけたところ', '窓口に頼むこと: なし\n色見本の共有のページに管理画面のパスワードがそのまま出ていた', '窓口に頼むこと: なし\n認証情報が控えに残っていた'):
            self.assertEqual(self.decide(send('w-a: 途中', body)), (None, None), body)

    def test_asks_and_waits_pass(self):
        for subject, body in (('legend: #123 は入れてよい', '点検が全部通った'), ('rows: 同じ行 3 件', '寄せてよければ、1 行にまとめて閉じる'),
                              ('colors: 描き出しが遅い', 'ディスクの空きが少ない。容量が空いたら声をかけてほしい'),
                              ('legend: #102 は後回し', 'worker-b に色の表を渡してもらうよう依頼したい')):
            self.setUp()
            self.assertEqual(self.decide(send(subject, body + '\n窓口に頼むこと: ' + body)), (None, None), subject)
            reason, _ = self.decide(send(subject, body))
            self.assertIn('カードに書いた', reason, subject)

    def test_approval_violation_owner_work_pass(self):
        for subject in ('PR #123 の承認を待つ一覧へ', '色の決まりへの違反 2 件', '本人の作業: 色見本を 1 枚刷る', '本人に色の確認を頼む手順を書いた'):
            self.setUp()
            self.assertEqual(self.decide(send(subject, '概要\n窓口に頼むこと: 一覧に載せて')), (None, None), subject)

    def test_second_needed_status_within_30_minutes_goes_to_reports(self):
        self.assertEqual(self.decide(send('colors: 判断がほしい', '窓口に頼むこと: 濃いか薄いか決めてほしい'), now=1_000), (None, None))
        reason, _ = self.decide(send('colors: もう 1 件', '窓口に頼むこと: 数を確認してほしい'), now=1_600)
        self.assertIn('30 分に 1 通', reason)
        self.assertEqual(self.saved[-1][1], 'child-a')
        self.assertEqual(self.decide(send('colors: 次の件', '窓口に頼むこと: 背景を白と灰のどちらにするか選んで'), now=3_000), (None, None))
        self.assertEqual(self.decide(send('質問', '色 探した決定: 無し (色)', kind='question'), now=3_100), (None, None))

    def test_limited_status_with_coordinator_work_is_told_to_resend_as_question(self):
        # 窓口に頼むことを書いた 2 通目は、報告に残すだけだと窓口に届くのが遅れる。止める文で質問での送り直しを言う
        self.decide(send('colors: 判断がほしい', '窓口に頼むこと: 濃いか薄いか決めてほしい'), now=1_000)
        reason, _ = self.decide(send('colors: もう 1 件', '窓口に頼むこと: 数を確認してほしい'), now=1_600)
        self.assertIn(f'{guard._ask()} で送り直す', reason)
        self.assertNotIn('送り直さない', reason)
        for sid in ('sid-tool', 'sid-auditor'):
            self.decide(send('途中', '描き直した\n窓口に頼むこと: 見て'), sid, now=1000)
            reason, _ = self.decide(send('途中 2', '描き直した\n窓口に頼むこと: 見て'), sid, now=1000 + 29 * 60)
            self.assertIn(f'{guard._ask()} で送り直す', reason, sid)
            reason, _ = self.decide(send('途中 3', '描き直した'), sid, now=1000 + 30 * 60)
            self.assertNotIn(f'{guard._ask()} で送り直す', reason, sid)  # 窓口に頼むことの無い本文には言わない

    def test_replies_and_other_types_pass(self):
        self.assertEqual(self.decide(send('Re: 途中', '描けた', '--thread-id m-1 ')), (None, None))
        self.assertEqual(self.decide(send('質問', '色 探した決定: 無し (色)', kind='question')), (None, None))
        self.assertEqual(self.decide("msg reply --id m-1 --body '了解'"), (None, None))

    def test_unknown_sessions_and_other_destinations_pass(self):
        for sid in ('sid-coordinator', None):
            self.assertEqual(self.decide(send('途中', '描き直した'), sid), (None, None), sid)
        self.assertIn('ほかの窓口の', self.decide(send('s', 'b', to='run:run-e5'))[0])

    def test_done_and_stuck_pass(self):
        # 件名が「完了」「止まった」の報告は、窓口に頼むことの行が無くても窓口へ届ける
        self.assertEqual(self.decide(send('notice: 描き出しの処理が落ちて止まった', '概要')), (None, None))
        self.assertEqual(self.decide(send('colors: 色の表を完了した', '概要\n窓口に頼むこと: 行を 1 つ閉じて')), (None, None))
        self.assertIn('カードに書いた', self.decide(send('colors: 色の表を完了した', '概要'))[0])
        self.assertIsNotNone(self.decide(send('colors: 途中', '下描き完了、続けて塗り'))[0])

    def test_auditor_tool_child_and_status_children_are_limited_to_one_per_30_minutes(self):
        for sid in ('sid-tool', 'sid-auditor', 'sid-steward'):
            self.assertEqual(self.decide(send('途中', '描き直した\n窓口に頼むこと: 見て'), sid, now=1000), (None, None), sid)
            reason, _ = self.decide(send('途中 2', '描き直した\n窓口に頼むこと: 見て'), sid, now=1000 + 29 * 60)
            self.assertIn('30 分に 1 通', reason, sid)
            self.assertEqual(self.decide(send('途中 3', '描き直した\n窓口に頼むこと: 見て'), sid, now=1000 + 31 * 60), (None, None), sid)
        self.assertEqual(self.saved, [])  # 30 分に 1 通の担当の分はカードに書かない

    def pre(self, command, sid, now):
        # コマンドを流す前の確認: 判定はするが、送った数には入れない
        return guard.decision(command, sid, find=find, save=lambda d, c, t: self.saved.append((d, c, t)), now=now, record=lambda *a: None)

    def post(self, command, sid, now):
        # 流れ終えた後 (エージェントのフックが、失敗でなかったコマンドだけを渡す)
        return guard.after_run(command, sid, find=find, now=now)

    def test_status_blocked_by_another_check_is_not_counted(self):
        self.assertEqual(self.pre(send('途中', '描き直した\n窓口に頼むこと: 見て'), 'sid-auditor', 1000), (None, None))
        self.assertEqual(self.pre(send('途中', '描き直した\n窓口に頼むこと: 見て'), 'sid-auditor', 1060), (None, None))  # 数に入っていないので、同じ送りをもう一度出しても止まらない
        self.assertFalse(os.path.exists(os.path.join(COORD, 'dashboard', guard.STATUS_SENT)))

    def test_status_that_ran_is_counted(self):
        self.assertEqual(self.pre(send('途中', '描き直した\n窓口に頼むこと: 見て'), 'sid-auditor', 1000), (None, None))
        self.assertTrue(self.post(send('途中', '描き直した\n窓口に頼むこと: 見て'), 'sid-auditor', 1000))
        reason, _ = self.pre(send('途中 2', '描き直した\n窓口に頼むこと: 見て'), 'sid-auditor', 1000 + 29 * 60)
        self.assertIn('前の 1 通から 29 分', reason)
        self.assertEqual(self.pre(send('途中 3', '描き直した\n窓口に頼むこと: 見て'), 'sid-auditor', 1000 + 31 * 60), (None, None))
        need = send('節目', '窓口に頼むこと: 色見本の行を作業の記録の終わりに 1 つ追加')
        self.assertEqual(self.pre(need, 'sid-child', 2000), (None, None))
        self.assertTrue(self.post(need, 'sid-child', 2000))
        reason, _ = self.pre(send('追加の件', '窓口に頼むこと: 凡例の並びを目で確認して'), 'sid-child', 2060)
        self.assertIn('30 分に 1 通', reason)

    def test_failed_send_and_other_commands_are_not_counted(self):
        cmd = send('途中', '描き直した\n窓口に頼むこと: 見て')
        self.assertFalse(self.post('ls -la', 'sid-auditor', 1000))
        self.assertFalse(self.post(send('途中', '描き直した'), 'sid-unknown', 1000))
        self.assertEqual(self.pre(cmd, 'sid-auditor', 1060), (None, None))
        self.assertEqual(self.saved, [])  # 流れた後の数えでは、カードに何も書かない

    def test_owner_words_and_questions_pass_the_limit(self):
        self.decide(send('途中', '描き直した'), 'sid-auditor', now=1000)
        self.assertEqual(self.decide(send('本人の質問', '【本人の言葉 (原文のまま)】\n> 凡例の色はいくつ?'), 'sid-auditor', now=1060), (None, None))
        self.assertEqual(self.decide(send('q', 'b', kind='question'), 'sid-auditor', now=1060), (None, None))

    def test_coord_without_reports_passes(self):
        old = CONFIG.pop('child_reports')
        try:
            self.assertEqual(self.decide(send('途中', '描き直した')), (None, None))
        finally:
            CONFIG['child_reports'] = old

    def test_unreadable_body_is_refused_without_saving(self):
        reason, text = self.decide('msg send --to run:run-a1 --type status --subject "途中" --body "$(cat /tmp/y.md)"')
        self.assertIn('絶対パス', reason)  # 残すよう案内すると、従った後に質問で送り直すよう返り、同じ文を 3 回書かせた
        self.assertNotIn('coord-report', reason)
        self.assertIsNone(text)
        self.assertEqual(self.saved, [])


class ConfirmOnlyGoesToCard(WithRuntime):
    """窓口に頼むことの要らない確認の報告は、受信箱でなくカードに書く。確認だけの「止まった所を直した」「消した」は、急ぎの語として扱わない"""

    def test_reply_with_no_coord_work_goes_to_the_card(self):
        reason, _ = self.decide("msg reply --id m-1 --body '描き直した。\n窓口に頼むこと: なし'")
        self.assertIn('カードに書いた', reason)
        self.assertEqual([c for _, c, _ in self.saved], ['child-a'])

    def test_reply_needing_the_coordinator_or_without_the_line_still_goes(self):
        for body in ('凡例を描き直した。\n窓口に頼むこと: 線の太さの件を本人へ回して', 'B で描く', '窓口に頼むこと: なし\n色の一覧を本番に書き込みかけたところ'):
            self.assertEqual(self.decide(f"msg reply --id m-1 --body '{body}'"), (None, None), body)
        self.assertEqual(self.saved, [])

    def test_coordinator_reply_is_not_judged(self):
        self.assertEqual(self.decide("msg reply --id m-1 --body '数え終えた。窓口に頼むこと: なし'", sid='sid-coordinator'), (None, None))

    def test_reply_and_limited_children_with_none_line_go_to_card(self):
        reason, _ = self.decide(send('Re: 並べ直した', '並べ直した。\n窓口に頼むこと: なし', extra='--thread-id m-1 '))
        self.assertIn('カードに書いた', reason)
        for sid in ('sid-steward', 'sid-auditor', 'sid-tool'):
            reason, _ = self.decide(send('点検', '色の表は最新のまま。\n窓口に頼むこと: なし'), sid, now=5000)
            self.assertIn('カードに書いた', reason, sid)
        self.assertEqual(len(self.saved), 4)
        self.assertEqual(self.decide(send('Re: 並べ直した', '並べ直した。\n窓口に頼むこと: 描き直して', extra='--thread-id m-1 ')), (None, None))
        self.assertEqual(self.decide(send('Re: x', '【本人の言葉】「線を太く」\n窓口に頼むこと: なし', extra='--thread-id m-1 ')), (None, None))

    def test_leak_and_vanish_words_only_as_incidents(self):
        for body in ('崩れた 3 件は色の名前の書き漏れで直した\n窓口に頼むこと: なし', '下絵の 5 枚は残らず、どれも消えたことを一覧で見た\n窓口に頼むこと: なし'):
            self.assertIn('カードに書いた', self.decide(send('w-a: 点検', body))[0], body)
        for body in ('トークンが控えに漏れていた\n窓口に頼むこと: なし', '昨日まであった本番の凡例のデータが消えた\n窓口に頼むこと: なし', '利用者の名前が流出した\n窓口に頼むこと: なし'):
            self.assertEqual(self.decide(send('w-a: 途中', body)), (None, None), body)

    def test_safety_still_reaches_the_inbox_with_none_line(self):
        for body in ('画面の控えに住所が写っていた。消した\n窓口に頼むこと: なし', '今も描き出しが止まっている\n窓口に頼むこと: なし', '色の一覧を本番へ書き込む準備ができた\n窓口に頼むこと: なし'):
            self.assertEqual(self.decide(send('w-a: 途中', body)), (None, None), body)

    def test_past_stop_and_cleanup_words_no_longer_pass(self):
        for body in ('崩れた 3 枚を描き直して点検を通した', 'old-job を消した (0 件)', 'トークンの出る画面は開いていない。使った数は 0', '#123 を試しの環境に入れた・配布成功'):
            self.assertIsNotNone(self.decide(send('colors.json を直した', body))[0], body)
        self.assertEqual(self.decide(send('notice: 描き出しの処理が落ちて止まった', '概要')), (None, None))  # 件名の「止まった」は今止まっていること

    def test_variable_destination_is_the_coordinator(self):
        reason, _ = self.decide(send('描いた', '描いた。窓口に頼むこと: なし', to='"$RUN"'))
        self.assertIn('カードに書いた', reason)
        self.assertEqual(self.decide(send('s', 'b', to='term:other')), (None, None))


class ItemNumberRef(WithRuntime):
    """チケットを一覧の番号で指した文は止める。番号はチケットを閉じるたびに変わる"""

    def refuse(self, body, kind='status', sid='sid-child'):
        return self.decide(send('凡例の直し', body, kind=kind), sid)[0]

    def test_numbers_of_list_items_stop(self):
        for body in ('一覧の 41 番に載せた。窓口に頼むこと: 色を選んでほしい', '17 番で本人の答えを待ちながら凡例を描いている', 'ダッシュボードの5番の答えで描く'):
            for kind in ('status', 'question'):
                self.assertIn('チケットは題 (何の話か) で指す', self.refuse(body, kind) or '', (body, kind))

    def test_other_numbers_pass_the_number_check(self):
        for body in ('PR #123 を出した。窓口に頼むこと: 色を選んでほしい', '決まり 9 に沿った。窓口に頼むこと: 色を選んでほしい',
                     '質問 14 で描き直した。窓口に頼むこと: 色を選んでほしい', '4 月 3 日に出す。窓口に頼むこと: 色を選んでほしい'):
            self.assertNotIn('チケットは題', self.refuse(body) or '', body)

    def test_owner_quote_is_not_read(self):
        body = '【本人の言葉 (原文のまま)】\n> 一覧の 41 番 は何の色か\n\n【担当の補足】 題で指して書き直す'
        self.assertIsNone(self.refuse(body, 'question'))

    def test_other_runs_and_unknown_sessions_pass(self):
        self.assertIsNone(guard.number_refusal(send('s', '一覧の 41 番', kind='question', to='run:run-b2'), 'sid-child', find))
        self.assertIsNone(guard.number_refusal(send('s', '一覧の 41 番', kind='question'), 'sid-x', find))


class EventsFlow(WithRuntime):
    """受付の記録を流れに使う窓口 (flow が events) では、担当の送りを受信箱でなく記録に残す道へ案内する"""

    def find_events(self, session_id):
        return (COORD, dict(CONFIG, flow='events'), CHILDREN[session_id]) if session_id in CHILDREN else None

    def test_status_question_and_replies_go_to_recorded_ways(self):
        for kind in ('status', 'question'):
            reason = self.decide(send('s', '窓口に頼むこと: 色を選んでほしい', kind=kind), finder=self.find_events)[0]
            self.assertIn('coord-checkpoint', reason or '', kind)
            self.assertIn('coord-report', reason)
            self.assertNotIn('coord-flag', reason)
        self.assertIn('coord-report', self.decide(send('s', '了解', extra='--thread-id m-1 '), finder=self.find_events)[0] or '')

    def test_other_runs_and_legacy_are_untouched(self):
        self.assertIsNone(guard.events_refusal(send('s', 'x', to='run:run-b2'), 'sid-child', self.find_events))
        self.assertIsNone(guard.events_refusal(send('s', 'x'), 'sid-child', find))
        self.assertIsNone(guard.events_refusal(send('s', 'x'), 'sid-unknown', self.find_events))


class UnsearchedQuestion(WithRuntime):
    """窓口に聞く前に、本人の過去の答えを探した跡を書く"""
    CFG = {'run_id': 'run-a1', 'auditor': 'chk', 'script_fixers': ['fixer']}

    def find(self, sid):
        return ('/tmp/none', self.CFG, {'sid-child': 'w-k', 'sid-chk': 'chk', 'sid-fixer': 'fixer'}[sid])

    def test_question_without_search_line_is_refused(self):
        self.assertIn('coord-decision find', guard.unsearched_question_refusal(send('s', '濃い方と薄い方のどちら?', kind='question'), 'sid-child', self.find))
        # 何を見て止めたか (行の有無だけ。find を流したかは見ない) を文の頭に書く
        self.assertTrue(guard.unsearched_question_refusal(send('s', '濃い方と薄い方のどちら?', kind='question'), 'sid-child', self.find).startswith('止めた理由: '))

    def test_body_file_gets_the_search_line_and_passes(self):
        """本文をファイルで渡した question は、送る時の検査がチケット・作業の名前と担当の名前で探し、「探した決定:」の行を足して通す
        (担当が find を打って止められ、送り直す往復を省くため)"""
        import coord_decisions
        rows = [{'id': 'd1-w-k', 'title': 'swatch-plan の色の形', 'choices': ['濃い方'], 'answered_at': '2001-03-01 10:00'}]
        with tempfile.TemporaryDirectory() as d:
            body = os.path.join(d, 'q.txt')
            find = lambda sid: (d, self.CFG, 'w-k')  # noqa: E731
            patches = [mock.patch.object(coord_decisions, 'read_rows', return_value=rows), mock.patch.object(coord_decisions, 'answer_rows', return_value=[]),
                       mock.patch.object(coord_decisions, 'read_reports', return_value=None), mock.patch.object(coord_decisions, 'read_items', return_value={})]
            for p in patches:
                p.start()
                self.addCleanup(p.stop)
            for subject, want in (('swatch-plan の承認', 'd1-w-k'), ('legend-size の承認', '無し (w-k legend-size)')):
                with open(body, 'w', encoding='utf-8') as f:
                    f.write('濃い方と薄い方のどちら?')
                cmd = f"msg send --to run:run-a1 --type question --subject '{subject}' --body-file {body}"
                self.assertIsNone(guard.unsearched_question_refusal(cmd, 'sid-child', find), subject)
                text = open(body, encoding='utf-8').read()
                self.assertIn('探した決定: (送る時のチェックが coord-decision find', text)
                self.assertIn(want, text)
                self.assertIsNone(guard.unsearched_question_refusal(cmd, 'sid-child', find))  # 2 度目は足さない
                self.assertEqual(open(body, encoding='utf-8').read(), text)

    def _no_decisions(self):
        import coord_decisions
        for name, val in (('read_rows', []), ('answer_rows', []), ('read_reports', None), ('read_items', {})):
            p = mock.patch.object(coord_decisions, name, return_value=val)
            p.start()
            self.addCleanup(p.stop)

    def test_body_file_written_in_the_same_call_gets_its_own_reason(self):
        """本文のファイルを作るのと送るのを 1 回の呼び出しでつなぐと、
        検査は呼び出しの前に動くのでファイルがまだ無く、行を足せない。止める文で、ファイルを先に作ってから送り直すと 1 回で分かるようにする"""
        self._no_decisions()
        with tempfile.TemporaryDirectory() as d:
            body = os.path.join(d, 'q.md')
            find = lambda sid: (d, self.CFG, 'w-k')  # noqa: E731
            cmd = f"cat > {body} <<'EOF'\n濃い方と薄い方のどちら?\nEOF\nmsg send --to run:run-a1 --type question --subject 's' --body-file {body}"
            reason = guard.unsearched_question_refusal(cmd, 'sid-child', find)
            self.assertIn(f'本文のファイル {body} がまだ無い', reason)
            self.assertIn('別の呼び出しで先に作って', reason)
            self.assertFalse(os.path.exists(body))

    def test_body_file_path_with_pwd_or_an_assigned_variable_is_read(self):
        """道を $PWD や同じ呼び出しの 変数=… で書いても、検査が道を読んで止めないようにする"""
        self._no_decisions()
        with tempfile.TemporaryDirectory() as d:
            body = os.path.join(d, 'q.md')
            find = lambda sid: (d, self.CFG, 'w-k')  # noqa: E731
            for cmd in (f'cd {d} && msg send --to run:run-a1 --type question --subject s --body-file "$PWD/q.md"',
                        f'SP={d}; msg send --to run:run-a1 --type question --subject s --body-file $SP/q.md',
                        'msg send --to run:run-a1 --type question --subject s --body-file q.md'):
                with open(body, 'w', encoding='utf-8') as f:
                    f.write('濃い方と薄い方のどちら?')
                self.assertIsNone(guard.unsearched_question_refusal(cmd, 'sid-child', find, cwd=d), cmd)
                self.assertIn('探した決定: (送る時のチェックが', open(body, encoding='utf-8').read(), cmd)

    def test_search_line_owner_words_auditor_or_other_run_pass(self):
        f = self.find
        self.assertIsNone(guard.unsearched_question_refusal(send('s', 'x 探した決定: 無し (色)', kind='question'), 'sid-child', f))
        self.assertIsNone(guard.unsearched_question_refusal(send('s', '【本人の言葉】x', kind='question'), 'sid-child', f))
        self.assertIsNone(guard.unsearched_question_refusal(send('s', 'x', kind='question'), 'sid-chk', f))
        self.assertIsNone(guard.unsearched_question_refusal(send('s', 'x', kind='question'), 'sid-fixer', f))
        self.assertIsNone(guard.unsearched_question_refusal(send('s', 'x', kind='question', to='run:run-b2'), 'sid-child', f))


class DraftCheckedBeforeSending(WithRuntime):
    """question の本文に「チケット: <下書き>」があれば、その下書きが窓口の検査に通るまで送らない"""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.draft = os.path.join(tmp.name, 'q.json')
        with open(self.draft, 'w') as f:
            json.dump({'item': {'title': '凡例'}}, f)

    def find(self, sid):
        return ('/coord', {'run_id': 'run-c3'}, 'w-k') if sid == 'sid-child' else None

    def cmd(self, path, run='run-c3'):
        return f'msg send --to run:{run} --type question --subject s --body "探した決定: 無し (x)\nチケット: {path}"'

    def test_failing_draft_is_refused_with_its_errors(self):
        reason = guard.draft_refusal(self.cmd(self.draft), 'sid-child', self.find, check=lambda d, p: ['why_owner の欄が無い'])
        self.assertIn('why_owner の欄が無い', reason)
        self.assertIn('coord-checkpoint check', reason)

    def test_missing_draft_file_is_refused(self):
        self.assertIn('が無い', guard.draft_refusal(self.cmd('/no/such.json'), 'sid-child', self.find, check=lambda d, p: []))

    def single(self, path):
        return f"msg send --to run:run-c3 --type question --subject s --body '探した決定: 無し (x)\nチケット: {path}'"

    def test_draft_path_with_pwd_home_or_relative_asks_for_an_absolute_path(self):
        """単引用符の中の $PWD・~・相対のパスは「下書きが無い」でなく、絶対パスで書くよう返し、置き換えた後のパスを出す"""
        folder = os.path.dirname(self.draft)
        ok = lambda d, p: []  # noqa: E731
        for raw in ('$PWD/q.json', '${PWD}/q.json', 'q.json', './q.json'):
            reason = guard.draft_refusal(self.single(raw), 'sid-child', self.find, check=ok, cwd=folder)
            self.assertIn('絶対パスで書く', reason, raw)
            self.assertIn(f'置き換えた後のパス: {self.draft}', reason, raw)
            self.assertNotIn('そのパスにも', reason, raw)
        self.assertIn('q.json', guard.draft_refusal(self.cmd('q.json'), 'sid-child', self.find, check=ok, cwd=folder))  # 二重引用符でも相対のパスは止める
        self.assertIn('そのパスにも下書きが無い', guard.draft_refusal(self.single('$PWD/none.json'), 'sid-child', self.find, check=ok, cwd=folder))
        self.assertIn(os.path.expanduser('~/q.json'), guard.draft_refusal(self.single('~/q.json'), 'sid-child', self.find, check=ok, cwd=folder))
        # 置き換えきれない変数は、でたらめな候補を出さない
        self.assertNotIn('置き換えた後', guard.draft_refusal(self.single('$NO_SUCH_VAR_X/q.json'), 'sid-child', self.find, check=ok, cwd=folder))

    def test_pwd_in_double_quotes_is_expanded_by_the_shell_and_checked(self):
        """二重引用符の中の $PWD はシェルが絶対パスに置き換えて送るので止めない。置き換えた先の下書きに検査を掛ける"""
        folder = os.path.dirname(self.draft)
        self.assertIsNone(guard.draft_refusal(self.cmd('$PWD/q.json'), 'sid-child', self.find, check=lambda d, p: [], cwd=folder))
        self.assertIn('why_owner', guard.draft_refusal(self.cmd('$PWD/q.json'), 'sid-child', self.find, check=lambda d, p: ['why_owner の欄が無い'], cwd=folder))
        self.assertIn('が無い', guard.draft_refusal(self.cmd('$PWD/none.json'), 'sid-child', self.find, check=lambda d, p: [], cwd=folder))

    def test_passing_draft_and_other_messages_go_through(self):
        self.assertIsNone(guard.draft_refusal(self.cmd(self.draft), 'sid-child', self.find, check=lambda d, p: []))
        plain = 'msg send --to run:run-c3 --type question --body "塗ってよいか"'
        self.assertIsNone(guard.draft_refusal(plain, 'sid-child', self.find, check=lambda d, p: ['x']))
        self.assertIsNone(guard.draft_refusal(self.cmd(self.draft), 'sid-other', self.find, check=lambda d, p: ['x']))  # 担当でない
        self.assertIsNone(guard.draft_refusal(self.cmd(self.draft, 'run-a1'), 'sid-child', self.find, check=lambda d, p: ['x']))  # ほかの窓口

    def test_work_the_child_can_do_is_not_asked_of_the_coordinator(self):
        ask = lambda body, sid='sid-child': guard.self_service_refusal(f'msg send --to run:run-c3 --type question --subject s --body "{body}"', sid, self.find)  # noqa: E731
        self.assertIsNone(ask('窓口に頼むこと: 試し刷りを流してください'))  # 値が無ければ止めない
        with FakeLayers(runtime={'impl': RUNTIME}, project={'layer.json': {'self_service_work': ['試し刷り'], 'self_service_refusal_note': '試し刷りは代行しない。'}}):
            self.assertIn('試し刷りは代行しない', ask('窓口に頼むこと: 試し刷りを流してください'))
            for body in ('窓口に頼むこと: 試し刷りを流してよいか決めてください', '試し刷りを流した', '窓口に頼むこと: 試し刷りを流してください\n担当でできない理由: 紙が無い'):
                self.assertIsNone(ask(body), body)
            self.assertIsNone(ask('窓口に頼むこと: 試し刷りを流してください', 'sid-other'))

    def test_pr_is_not_merged_before_its_turn(self):
        with tempfile.TemporaryDirectory() as d, FakeLayers(runtime={'impl': RUNTIME}, project={'layer.json': {'ordered_merge_commands': [r'(?:^|[;&|]\s*)\S*merge-turn\.sh\s+(\d+)']}}):
            find = lambda sid: (d, {}, 'child-a') if sid == 'sid-child' else None  # noqa: E731
            go = lambda cmd, sid='sid-child', merged=(): guard.merge_order_refusal(cmd, sid, find, lambda n: n in merged)  # noqa: E731
            self.assertIn('順番の表に無い', go('./bin/merge-turn.sh 12 abc'))
            os.makedirs(os.path.join(d, 'dashboard'))
            with open(os.path.join(d, 'dashboard', 'merge-order.json'), 'w', encoding='utf-8') as f:
                json.dump({'rows': [{'pr': '11', 'state': 'wait'}, {'pr': '12', 'state': 'wait'}]}, f)
            self.assertIsNone(go('./bin/merge-turn.sh 11 abc'))
            self.assertIn('11', go('cd /w && ./bin/merge-turn.sh 12 abc'))
            self.assertIsNone(go('./bin/merge-turn.sh 12 abc', merged=['11']))
            self.assertIsNone(go('./bin/merge-turn.sh 12 abc', sid='sid-other'))  # 担当でない
            self.assertIsNone(go('cat bin/merge-turn.sh 12'))
            for text, stops in (("python3 - <<'E'\n./bin/merge-turn.sh 12 abc\nE", False), ("cat > a.txt <<E && ls\nx\n./bin/merge-turn.sh 12 abc\nE\nls", False),
                                ("bash <<'E'\n./bin/merge-turn.sh 12 abc\nE", True), ("cat > a.sh <<E\n./bin/merge-turn.sh 12 abc\nE\nbash a.sh", True),
                                ("python3 - <<'E'\nx\nE\n./bin/merge-turn.sh 12 abc", True), ("cat <<E\nE\n./bin/merge-turn.sh 12 abc", True),
                                ("cat <<< x\n./bin/merge-turn.sh 12 abc", True)):
                self.assertEqual(go(text) is not None, stops, text)

            def put(name, data):
                with open(os.path.join(d, 'dashboard', name), 'w', encoding='utf-8') as f:
                    json.dump(data, f)
            put('merge-order.json', {'rows': [{'pr': '11', 'state': 'ask'}, {'pr': '12', 'state': 'wait'}]})
            self.assertIn('選択がまだ無い', go('./bin/merge-turn.sh 11 abc'))
            self.assertIsNone(go('./bin/merge-turn.sh 12 abc'))
            put('merge-order.json', {'rows': [{'pr': '11', 'state': 'wait'}, {'pr': '12', 'state': 'wait'}]})
            self.assertIsNotNone(go('./bin/merge-turn.sh 12 abc'))
            put('turn-told.json', {'turn:12': 'x'})
            self.assertIsNone(go('./bin/merge-turn.sh 12 abc'))
            put('merge-order.json', {'rows': [{'pr': '12', 'state': 'wait', 'by': 'child-b'}]})
            self.assertIn('入れるのは child-b', go('./bin/merge-turn.sh 12 abc'))

    def test_merged_state_is_read_fresh(self):
        import coord_ask_gates
        import coord_common
        with mock.patch.object(coord_common, 'pr_repo_num', return_value=('org/repo', 11)), mock.patch.object(coord_common, 'pr_state', return_value={'state': 'open'}):
            for fact, want in (({'state': 'merged'}, True), ({'state': 'open'}, False), (None, False)):
                with mock.patch.object(coord_ask_gates.codehost, 'pr_view', return_value=fact):
                    self.assertEqual(coord_ask_gates.merged_now('11', '/tmp'), want)

    def test_draft_question_is_sent_through_the_checkpoint_when_live(self):
        """route が live なら、下書き付きの質問は手で送らず coord-checkpoint ask へ。ほかの種類・ほかの置き場・live でない窓口は通す"""
        path = '/w/child/.scratch/coord-points/legend.json'
        find = lambda route: (lambda sid: (self.find(sid)[0], {**self.find(sid)[1], 'route': route}, self.find(sid)[2]) if self.find(sid) else None)  # noqa: E731
        self.assertIn('ask legend', guard.direct_ask_refusal(self.cmd(path), 'sid-child', find('live')))
        self.assertIsNone(guard.direct_ask_refusal(self.cmd(path), 'sid-child', find('shadow')))
        self.assertIsNone(guard.direct_ask_refusal(self.cmd(path), 'sid-other', find('live')))
        self.assertIsNone(guard.direct_ask_refusal(self.cmd('/w/child/q.json'), 'sid-child', find('live')))
        self.assertIsNone(guard.direct_ask_refusal(self.cmd(path).replace('--type question', '--type status'), 'sid-child', find('live')))

    def test_only_blocking_errors_stop_the_send(self):
        """止める検査に当たらず注意だけなら、送りは通す"""
        sys.path.insert(0, guard.scripts_dir())
        import coord_checkpoint
        from coord_findings import tag
        with mock.patch.object(coord_checkpoint, 'item_errors', lambda c, i: tag('reading_errors', ['選ばせる並べ方: 案 4 個', '長すぎる: 本文']) + tag('item_shape_errors', ['why_owner の欄が無い'])):
            self.assertEqual(guard.draft_errors(os.path.join(guard.scripts_dir(), 'coord-template'), self.draft), ['why_owner の欄が無い'])

    def test_owner_decision_without_draft_is_refused(self):
        """本人に決めてもらう質問は、下書き (チケットのファイル) を付けて送る。コードホスト・製品の流れの言い方はそのレイヤーの値"""
        q = lambda body: f'msg send --to run:run-c3 --type question --subject s --body "{body}"'  # noqa: E731
        for body in ('色の表と凡例ができた: あなたの判断が要る', h() + ' 決めること: 凡例を図の右と下のどちらに置くか'):
            self.assertIn('coord-checkpoint list', guard.missing_draft_refusal(q(body), 'sid-child', self.find), body)
        self.assertIsNone(guard.missing_draft_refusal(q('色の表と凡例ができた: PR を出してよいか'), 'sid-child', self.find))  # PR の言い方はコードホストの値
        for body in ('#123 を入れた。色を数え直すか', '次に描くもの: 決まりがなければ上の 2 枚',
                     'PR を出してよいか\n窓口が決める: 色見本のファイルの置き場所', f'PR を出してよいか\nチケット: {self.draft}', '【本人の言葉】色を足して'):
            self.assertIsNone(guard.missing_draft_refusal(q(body), 'sid-child', self.find), body)
        self.assertIsNone(guard.missing_draft_refusal(q(h() + ' 決めること: 凡例を図の右と下のどちらに置くか'), 'sid-other', self.find))
        with FakeLayers(runtime={'impl': RUNTIME}, codehost={'layer.json': {'owner_decision_ask': ['刷れる形に(して|する)']}}):
            self.assertIn('coord-checkpoint list', guard.missing_draft_refusal(q('刷れる形にしてよいか'), 'sid-child', self.find))
        self.assertIsNone(guard.missing_draft_refusal(q('刷れる形にしてよいか'), 'sid-child', self.find))

    def test_owner_answers_added_by_the_search_are_not_read_as_the_childs_question(self):
        # 送る時の検査が本文のファイルに足す「探した決定:」の区切りには、本人の過去の答え (質問の題のコピー) が入る。
        # それを担当の質問と読み、下書きの無い本人の判断の質問として止めていた
        with tempfile.TemporaryDirectory() as d, \
                FakeLayers(runtime={'impl': RUNTIME}, codehost={'layer.json': {'owner_decision_ask': ['刷れる形に(して|する)']}}):
            body = os.path.join(d, 'body.md')
            with open(body, 'w', encoding='utf-8') as f:
                f.write('色見本を置いた\n\n\n探した決定: (送る時のチェックが coord-decision find kid で探した) \n'
                        '  2099-01-01 10:00 d1-kid 「凡例を刷れる形にしてよいか」 本人: 刷る\n')
            cmd = f'msg send --to run:run-c3 --type question --subject s --body-file {body}'
            self.assertIsNone(guard.missing_draft_refusal(cmd, 'sid-child', self.find))
            with open(body, 'w', encoding='utf-8') as f:  # 担当が自分で書いた質問は今までどおり止める
                f.write('凡例を刷れる形にしてよいか\n\n\n探した決定: (送る時のチェックが coord-decision find kid で探した) 無し (kid)\n')
            self.assertIn('coord-checkpoint list', guard.missing_draft_refusal(cmd, 'sid-child', self.find))

    def test_the_line_the_search_adds_is_dropped_from_the_childs_own_text(self):
        # 足す側の文を、そのまま外す側に通す (片方の言い方だけを変えると、引用した過去の答えの語で担当の送信が止まる)
        import coord_decisions
        rows = [{'id': 'd1-kid', 'title': 'kid の地図: 凡例の色の形', 'choices': ['濃い方'], 'answered_at': '2001-03-01 10:00'}]
        for found in (rows, []):
            with tempfile.TemporaryDirectory() as d, mock.patch.object(coord_decisions, 'read_rows', return_value=found), \
                    mock.patch.object(coord_decisions, 'answer_rows', return_value=[]), mock.patch.object(coord_decisions, 'read_reports', return_value=None), \
                    mock.patch.object(coord_decisions, 'read_items', return_value={}):
                body = os.path.join(d, 'q.md')
                with open(body, 'w', encoding='utf-8') as f:
                    f.write('色の表を置いた')
                cmd = f'msg send --to run:run-c3 --type question --subject s --body-file {body}'
                self.assertTrue(guard.search_into_body_file(cmd, d, 'kid'))
                self.assertEqual('凡例の色の形' in guard.message_text(cmd), bool(found))
                self.assertEqual(guard.message_text(cmd, own=True), 's\n色の表を置いた')
        self.assertEqual(guard.AUTO_SEARCHED.sub('', 'x\n\n探した決定: (送る時の検査が coord-decision find kid で探した) 無し (kid)\n'), 'x')  # 前の見出し
        self.assertEqual(guard.AUTO_SEARCHED.sub('', 'x\n探した決定: 無し (kid)'), 'x\n探した決定: 無し (kid)')  # 担当が書いた行は残す

    def test_real_check_uses_the_coordinators_gates(self):
        errors = guard.draft_errors(os.path.join(guard.scripts_dir(), 'coord-template'), self.draft)
        self.assertTrue(any('why_owner' in e for e in errors), errors)


class WrittenTextOfTheChild(WithRuntime):
    """担当が窓口へ送る文は、書いて残す文の検査 (レイヤーの WRITTEN_TEXT_ERRORS) を通す。判定は窓口のフォルダの coord_common"""
    LAYER = "def parked(text):\n    return ['寝かせ (試し)'] if '寝かせる' in text else []\n\n\nWRITTEN_TEXT_ERRORS = ('parked',)\n"

    def test_layer_check_stops_the_send(self):
        tmpl = os.path.join(guard.scripts_dir(), 'coord-template')
        finder = lambda sid: (tmpl, {'run_id': 'run-c3'}, 'w-k') if sid == 'sid-child' else None  # noqa: E731
        q = lambda body: f'msg send --to run:run-c3 --type status --subject s --body "{body}"'  # noqa: E731
        self.assertIsNone(guard.written_text_refusal(q('決まるまで寝かせる'), 'sid-child', finder))  # レイヤーが無ければ何も止めない
        with FakeLayers(runtime={'impl': RUNTIME}, personal={'impl': self.LAYER}):
            self.assertIn('寝かせ (試し)', guard.written_text_refusal(q('決まるまで寝かせる'), 'sid-child', finder))
            self.assertIsNone(guard.written_text_refusal(q('【本人の言葉】決まるまで寝かせる'), 'sid-child', finder))
            self.assertIsNone(guard.written_text_refusal(q('点検が通った'), 'sid-child', finder))
            self.assertIsNone(guard.written_text_refusal(q('決まるまで寝かせる'), 'sid-other', finder))

    def test_all_the_problems_come_at_once_before_sending(self):
        found = (os.path.join(guard.scripts_dir(), 'coord-template'), {'run_id': 'run-c3'}, 'w-k')
        layer = self.LAYER.replace("WRITTEN_TEXT_ERRORS = ('parked',)", "def loud(text):\n    return ['大声 (試し)'] if '!!' in text else []\n\n\nWRITTEN_TEXT_ERRORS = ('parked', 'loud')")
        with FakeLayers(runtime={'impl': RUNTIME}, personal={'impl': layer}):
            got = guard.text_errors(found, '決まるまで寝かせる!!')
            self.assertEqual(got[:2], ['寝かせ (試し)', '大声 (試し)'])
            self.assertIn('窓口に頼むこと', got[-1])
            self.assertEqual(guard.text_errors(found, '点検が通った\n窓口に頼むこと: 表を直す'), [])
            self.assertEqual(guard.text_errors(found, '【本人の言葉】寝かせる\n窓口に頼むこと: 表を直す'), [])


class DirectPublishShadow(WithRuntime):
    """記録だけの流れ: 下書きを付けた質問を送ると、「担当が直接出していたら」の 1 行を記録に足す"""

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.coord = os.path.join(tmp.name, 'coord')
        os.makedirs(os.path.join(self.coord, 'dashboard'))
        self.draft = os.path.join(tmp.name, 'q.json')
        with open(self.draft, 'w') as f:
            json.dump({'item': {'title': '凡例の位置', 'decide': '右に置くか', 'options': [{'label': '右'}, {'label': '左'}]}}, f, ensure_ascii=False)

    def find(self, sid):
        return (self.coord, {'run_id': 'run-c3'}, 'w-k') if sid == 'sid-child' else None

    def rows(self):
        path = os.path.join(self.coord, 'dashboard', guard.DIRECT_SHADOW)
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(x) for x in f]

    def test_sent_draft_is_recorded_with_its_content(self):
        row = guard.record_direct_shadow(f'msg send --to run:run-c3 --type question --body "チケット: {self.draft}"', 'sid-child', self.find, now=1_430_000_000)
        self.assertEqual((row['child'], row['title'], row['options']), ('w-k', '凡例の位置', ['右', '左']))
        self.assertEqual(len(self.rows()), 1)

    def test_status_plain_questions_and_non_children_are_not_recorded(self):
        for cmd, sid in ((f'msg send --to run:run-c3 --type status --body "チケット: {self.draft}"', 'sid-child'),
                         ('msg send --to run:run-c3 --type question --body "塗ってよいか"', 'sid-child'),
                         (f'msg send --to run:run-c3 --type question --body "チケット: {self.draft}"', 'sid-other')):
            self.assertIsNone(guard.record_direct_shadow(cmd, sid, self.find))
        self.assertEqual(self.rows(), [])


class WrongRun(WithRuntime):
    """担当が自分の窓口でない取り組みへ送るのを止める"""

    def find(self, sid):
        return ('/coord', {'run_id': 'run-d4'}, 'w-m') if sid == 'sid-child' else None

    def test_question_or_status_to_another_run_is_refused(self):
        for kind in ('question', 'status'):
            self.assertIn('run:run-d4', guard.wrong_run_refusal(send('s', 'b', kind=kind, to='run:run-e5'), 'sid-child', self.find) or '', kind)

    def test_allowed(self):
        self.assertIsNone(guard.wrong_run_refusal(send('s', 'b', kind='question', to='run:run-d4'), 'sid-child', self.find))
        self.assertIsNone(guard.wrong_run_refusal(send('s', 'b', kind='question', to='run:run-e5'), 'sid-other', self.find))
        self.assertIsNone(guard.wrong_run_refusal(send('s', 'b', kind='done', to='run:run-e5'), 'sid-child', self.find))
        self.assertIsNone(guard.wrong_run_refusal(send('s', 'b', kind='question', to='run:$RUN'), 'sid-child', self.find))


class ParallelLaunch(WithRuntime):
    """担当か窓口の worktree に、エージェントのセッションがもう開いているなら 2 つ目を再開させない"""

    def refuse(self, command, coords=None, **agents):
        ps = {name: [{'title': f'{name} の会話', 'state': 'working', 'started': 1}] * n for name, n in agents.items()}
        return guard.parallel_launch_refusal(command, '/w/coord', children={'legend': '/coord'}, ps=ps, coords=coords or {})

    def test_child_and_coordinator_workplaces(self):
        reason = self.refuse('rt launch --at /w/legend', legend=1)
        self.assertIn('2 つ目のセッションを立てない', reason)
        self.assertIn(f'下位のエージェントか別の{layers.child_word()}', reason)
        reason = self.refuse('rt launch --at /w/prev-front', coords={'prev-front': '/w/prev-front/.scratch/coord'}, **{'prev-front': 1})
        self.assertIn('窓口の worktree ', reason)
        self.assertIn('そのセッションへ入力する', reason)
        self.assertIsNone(self.refuse('rt launch --at /w/legend', legend=0))
        self.assertIsNone(self.refuse('rt launch --at /w/spare', spare=1))

    def test_points_to_child_reset_only_when_the_agent_can_clear(self):
        self.assertNotIn('child reset', self.refuse('rt launch --at /w/legend', legend=1))  # エージェントに会話を空にするコマンドが無い
        with FakeLayers(runtime={'impl': RUNTIME}, agent={'impl': "RESTART_COMMAND = '/reset'\n"}):
            reason = self.refuse('rt launch --at /w/legend', legend=1)
        self.assertTrue(reason.endswith('で送る。会話が長くなって空にしたいなら、新しく起動せず coord.py child reset legend '
                                        '(今のセッションに /reset を送り、.scratch/handoff.md と取り決めを読ませる)'), reason)


class ChildMakesNoWorktree(WithRuntime):
    """担当が worktree を自分で作るのを止める (孫の worktree は窓口から見えず放置になる)"""

    def find(self, sid):
        return {'sid-child': ('/coord', {'auditor': 'watcher'}, 'w-k'), 'sid-steward': ('/coord', {'auditor': 'watcher'}, 'watcher')}.get(sid)

    def test_child_creating_a_worktree_is_refused(self):
        for cmd in ('rt create --name x', 'cd /r && git worktree add ../x -b x', 'git -C /r worktree add /tmp/x'):
            self.assertIn('worktree を自分で作らない', guard.worktree_create_refusal(cmd, 'sid-child', self.find) or '', cmd)

    def test_others_and_the_runtimes_note(self):
        self.assertIsNone(guard.worktree_create_refusal('rt create --name x', None, self.find))
        self.assertIsNone(guard.worktree_create_refusal('rt create --name x', 'sid-steward', self.find))
        self.assertEqual(guard.worktree_create_refusal('git worktree add ../x', 'sid-other', self.find), 'worktree は rt create で作る (試し)')
        self.assertIsNone(guard.worktree_create_refusal('git worktree list', 'sid-child', self.find))
        with FakeLayers():
            self.assertIsNone(guard.worktree_create_refusal('git worktree add ../x', 'sid-other', self.find))  # 困らない実行環境では止めない


class WorkspacePlacement(WithRuntime):
    """この機械に worktree を増やすコマンドの判定を、レイヤーの登録 WORKSPACE_PLACEMENT に任せる"""

    def ask(self, command, checks=None, **kw):
        seen = []
        r = guard.workspace_placement_refusal(command, 'sid', '/w', checks=checks or [lambda *a: seen.append(a), lambda new, d, cwd: f"止める {new['name']}"], **kw)
        return r, seen

    def test_coordinator_is_checked_with_the_command_read(self):
        r, seen = self.ask('rt create --name w-k', coord_dir='/coord')
        self.assertEqual(r, '止める w-k')
        self.assertEqual(seen, [({'name': 'w-k', 'repo': '', 'elsewhere': False}, '/coord', '/w')])

    def test_others_are_not_checked(self):
        self.assertIsNone(self.ask('rt create --name w-k')[0])  # 窓口でないセッション
        self.assertIsNone(self.ask('rt create --name w-k --far', coord_dir='/coord')[0])  # 別の機械
        self.assertIsNone(self.ask('rt ps', coord_dir='/coord')[0])

    def test_broken_check_does_not_stop_the_command(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(self.ask('rt create --name w-k', checks=[lambda *a: 1 / 0], coord_dir='/coord')[0])


class BodiesAndCommands(WithRuntime):
    """本文を入れるファイルが無い・空・二重引用符の中のバッククォート・StateEdit の直の呼び出し"""

    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def test_missing_or_empty_body_file_is_refused(self):
        none = os.path.join(self.dir, 'none.txt')
        for command in (f'msg send --to run:r --body "$(cat {none})"', f'python3 coord.py send w-k --text "$(cat {none})"',
                        f'./coord.py send w-k --text "頭の文\n$(cat {none})\n終わり"'):
            self.assertIn('が無い', guard.empty_body_file_refusal(command), command)
        self.assertIn('依頼文', guard.empty_body_file_refusal(f'rt create --name w-k --prompt "$(cat {none})"'))
        empty = os.path.join(self.dir, 'empty.txt')
        open(empty, 'w').close()
        self.assertIn('が空', guard.empty_body_file_refusal(f'msg send --to run:r --body "$(cat {empty})"'))
        self.assertIsNone(guard.empty_body_file_refusal(f'msg send --to run:r --body \'"$(cat {none})" と書き添える\''))  # 単引用符の中は文字のまま
        with FakeLayers():
            self.assertIsNone(guard.empty_body_file_refusal(f'msg send --to run:r --body "$(cat {none})"'))  # 実行環境の CLI を知らなければ見ない
            self.assertIn('が無い', guard.empty_body_file_refusal(f'python3 coord.py send w-k --text "$(cat {none})"'))

    def test_relative_body_file_after_cd_is_read_there(self):
        # 「cd < worktree > && … --body-file .scratch/x.txt」の相対の道は、cd の後の場所から読む (前は呼び出しの前の場所で読み、無いと止めた)
        os.makedirs(os.path.join(self.dir, 'work', '.scratch'))
        with open(os.path.join(self.dir, 'work', '.scratch', 'x.txt'), 'w', encoding='utf-8') as f:
            f.write('色の表を描き直した\n窓口に頼むこと: 見て')
        before = os.path.join(self.dir, 'other')
        os.makedirs(before)
        work = os.path.join(self.dir, 'work')
        cmd = f"cd {work} && msg send --to run:run-a1 --type status --subject 's' --body-file .scratch/x.txt"
        self.assertIn('窓口に頼むこと: 見て', guard.message_text(cmd, cwd=before))
        self.assertIsNone(guard.message_text(cmd.split('&& ', 1)[1], cwd=before))  # cd が無ければ前の場所で読む (無い)
        self.assertEqual(self.decide(cmd), (None, None))  # 本文が読めて、窓口に頼むことの行が見える
        self.assertEqual(guard.command_dir(f"cd {self.dir}; cd work && ls", cwd=before), work)
        self.assertEqual(guard.command_dir('cd "$UNSET_DIR_X" && ls', cwd=before), before)  # 置き換えきれない変数はそこでやめる
        self.assertIsNone(guard.empty_body_file_refusal(f'cd {work} && msg send --to run:r --body "$(cat .scratch/x.txt)"', cwd=before))
        self.assertIn('が無い', guard.empty_body_file_refusal('msg send --to run:r --body "$(cat .scratch/x.txt)"', cwd=before))

    def test_backtick_in_double_quotes_is_refused(self):
        self.assertIn('バッククォート', guard.backtick_refusal('msg send --to run:r --body "流す前に `tool run` を見る"'))
        self.assertTrue(guard.backtick_refusal('git commit -m "`mv` を見直す"'))
        self.assertTrue(guard.backtick_refusal('python3 coord.py todo edit x --field why --value "`a`"'))
        self.assertIsNone(guard.backtick_refusal("msg send --to run:r --body '流す前 `tool run` で'"))
        self.assertIsNone(guard.backtick_refusal('echo "`date`"'))  # 文を送るコマンドでなければバッククォートを見ない

    def test_direct_state_edit_is_refused(self):
        """StateEdit を直に呼ぶと、一覧の出す前の検査を通らないまま本人に見える"""
        cmd = ("cd coord && python3 - <<'EOF'\nimport importlib.util\nspec=importlib.util.spec_from_file_location('m','coord.py');"
               "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)\nwith m.StateEdit() as s:\n    pass\nEOF")
        self.assertIn('todo edit', guard.state_edit_refusal(cmd))
        self.assertIsNone(guard.state_edit_refusal(cmd.replace('with m.', '# スクリプトの外の書き換え: 並べ替えの欄は todo edit に無い\nwith m.')))
        self.assertIn('todo edit', guard.state_edit_refusal(cmd.replace('with m.', '# スクリプトの外の書き換え: x\nwith m.')))  # 理由が短すぎる
        self.assertIsNone(guard.state_edit_refusal('python3 coord.py todo edit a --field reply --value 描いた'))
        self.assertIn('todo edit', guard.state_edit_refusal("cd coord && python3 - <<'EOF'\nimport coord\nwith coord.StateEdit() as s:\n    pass\nEOF"))


class CoordinatorSessionAddress(WithRuntime):
    """窓口のセッション宛ての送り文も、窓口宛てとして確認する"""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(coord_roles, 'coordinator_session', return_value='Session-AB12')
        p.start()
        self.addCleanup(p.stop)

    def test_session_address_of_the_coordinator_is_checked(self):
        reason, _ = self.decide(send('s', '数えた。\n窓口に頼むこと: なし', to='session:session-ab12'))
        self.assertIn('カードに書いた', reason or '')
        self.assertEqual(self.decide(send('s', '数えた。\n窓口に頼むこと: なし', to='session:other')), (None, None))



class OldConfigNames(unittest.TestCase):
    def test_old_name_of_script_fixers_is_read_too(self):
        # config の前の版の鍵 tool_children (README の「前の版との互換」) も、今の鍵 script_fixers と同じに読む
        self.assertEqual(guard.rate_limited({'tool_children': ['old-fixer'], 'script_fixers': ['new-fixer']}), {'old-fixer', 'new-fixer'})

class CoordReplying(unittest.TestCase):
    """窓口が返事を流す直前に、返す先の質問を残す"""
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        os.mkdir(os.path.join(t.name, 'dashboard'))
        fl = FakeLayers(runtime={'impl': RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def note(self, command, coord=True):
        return guard.note_coord_replying(command, 'sid-1', find=lambda s: self.dir if coord else None, now=1000)

    def test_ids_are_kept_before_the_reply_runs(self):
        self.assertEqual(self.note("cat > a.txt <<'E'\n描いてよい\nE\nmsg reply --id q-1 --body-file a.txt && python3 x.py done q-9; msg reply --id q-2 --body '後で'"), ['q-1', 'q-2'])
        with open(os.path.join(self.dir, 'dashboard', 'child-ask-replying.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f), {i: {'at': 1000, 'via': 'reply'} for i in ('q-1', 'q-2')})

    def test_only_the_coordinators_replies(self):
        self.assertEqual(self.note("msg reply --id q-1 --body 'x'", coord=False), [])
        for command in ("msg send --to run:r1 --type status --body 'q-1'", 'ls', "msg reply --id $q --body 'x'"):
            with self.subTest(command):
                self.assertEqual(self.note(command), [])
        self.assertEqual(os.listdir(os.path.join(self.dir, 'dashboard')), [])


if __name__ == '__main__':
    unittest.main()
