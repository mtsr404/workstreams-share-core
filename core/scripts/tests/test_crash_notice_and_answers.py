"""落ちたプロセスの再起動の通知・閉じた担当への送り・本人の答えの最新の引き方を確認する。
1. 常駐の仕組みが落ちたプロセスを再起動したら、その起動を窓口へ通知する (すぐ起き直るので、固まりを見る SERVER-DOWN・SYNC-DOWN の監視には映らない)
2. 本人の答えを担当の質問への返事で渡すときも、振り返り (retro) を送るときも、セッションが閉じた担当へは送らない
3. 窓口が本人の答えの有無を書く前に、answers.json の最新の答えを添えて見せる (古い記憶のまま、答えの出た質問を未回答と書かないため)
常駐の仕組み・PC の起動の時刻 (machine) と、 worktree の一覧・返事 (runtime) は試しのアダプターを差す。
本物のアダプターでの同じ確認は、それぞれのアダプター (PC・実行環境) のテストにある"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TEMPLATE)
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402

# 試しの PC: 常駐の仕組みの呼び名は svc、PC の起動の時刻は rt-boot の答え「boot=<秒>」から読む
MACHINE = '''
import re
import subprocess

WORDS = {'machine': 'PC-x', 'service_manager': 'svc'}


def boot_time_s(run=subprocess.run):
    r = run(['rt-boot'], capture_output=True, text=True, timeout=10)
    m = re.search(r'boot=(\\d+)', r.stdout or '')
    return int(m.group(1)) if m else None
'''

# 試しの実行環境: worktree の一覧は rt ps (答えは {"open": [開いているセッション]})、返事は rt reply
RUNTIME = '''
import json
import subprocess


def read_open_session_keys(cli_path=None):
    r = subprocess.run(['rt', 'ps'], capture_output=True, text=True, timeout=30)
    return set(json.loads(r.stdout)['open']) if r.returncode == 0 else None


def reply(cfg, msg_id, body, sender=None, timeout=60):
    r = subprocess.run(['rt', 'reply', '--id', msg_id, '--body', body])
    return r.returncode == 0, r.stdout
'''

PS = {'open': ['sess-k']}
CFG = {'children': {'child-k': 'sess-k', 'child-gone': 'sess-gone'}, 'runtime_cli': 'rt', 'run_id': 'r1'}


def is_ps(cmd):
    return cmd[:2] == ['rt', 'ps']


ANSWERS = [
    {'question_id': 'item-k', 'choices': [], 'note': '凡例の枠を細くしてね', 'at': '2015-03-14 14:00:01',
     'processed_at': '2015-03-14 14:00:02', 'relayed_at': '2015-03-14 14:00:02', 'relayed_to': ['child-k']},
    {'question_id': 'scale-choice-old', 'choices': ['B'], 'note': '', 'at': '2015-03-14 14:00:05'},
    {'question_id': 'item-k', 'choices': ['枠は今のまま (推し)'], 'note': '', 'at': '2015-03-14 14:00:09',
     'processed_at': '2015-03-14 14:00:10', 'relayed_at': '2015-03-14 14:00:10', 'relayed_to': ['child-k']},
]
STATE = {'todo': [{'id': 'item-k'}, {'id': 'item-n'}], 'questions': [{'id': 'scale-choice-old', 'status': 'closed'}]}


def stamp(t):
    """秒の値を answers.json の時刻の書き方にする (試しの時刻は T0 からの足し算で作る)"""
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))


class CrashNotice(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(machine={'impl': MACHINE})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        p = mock.patch.object(cc, 'boot_time_s', return_value=1)  # PC の起動はずっと前 (再起動の直後の起動とは見ない)
        p.start()
        self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        self.told = []

    def boot(self, name='server', now=None, **kw):
        return cc.note_boot(name, now_s=now or time.time(), dash=self.dash, notify=lambda s, b: self.told.append((s, b)), launched_by_service=True,
                            last_exit=kw.pop('last_exit', -15), tail=kw.pop('tail', ['Traceback (most recent call last):', 'KeyError: x']))

    def intent(self, name='server', age=0):
        p = cc.launch_intent_path(name, self.dash)
        with open(p, 'w') as f:
            f.write('1')
        os.utime(p, (time.time() - age, time.time() - age))
        return p

    def test_boot_from_restart_sh_is_silent_and_consumes_the_mark(self):
        p = self.intent()
        self.assertIsNone(self.boot())
        self.assertFalse(os.path.exists(p))
        self.assertEqual(self.told, [])

    def test_boot_without_mark_is_a_crash_and_tells_coordinator(self):
        subject, body = self.boot()
        self.assertEqual(subject, 'PROC-CRASHED server')
        self.assertIn('ダッシュボード (server.py) が落ち、svc が再起動した', body)
        self.assertIn('終わりの値 -15', body)
        self.assertIn('KeyError: x', body)
        self.assertIn('answers pending', body)
        self.assertEqual(len(self.told), 1)

    def test_stale_mark_does_not_hide_a_crash(self):
        p = self.intent(age=cc.LAUNCH_INTENT_FRESH_S + 5)
        self.assertIsNotNone(self.boot())
        self.assertFalse(os.path.exists(p))

    def test_crash_loop_tells_once_per_10_minutes_with_count(self):
        t0 = time.time()
        self.boot(now=t0)
        self.assertIsNone(self.boot(now=t0 + 10))
        self.assertIsNone(self.boot(now=t0 + 20))
        _, body = self.boot(now=t0 + cc.CRASH_NOTICE_EVERY_S + 1)
        self.assertEqual(len(self.told), 2)
        self.assertIn('3 回目', body)
        with open(os.path.join(self.dash, 'crash.log')) as f:
            self.assertEqual(len(f.read().splitlines()), 4)

    def test_boot_outside_the_service_manager_is_silent(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('COORD_SERVICE_LABEL', None)
            self.assertIsNone(cc.note_boot('server', dash=self.dash, notify=lambda s, b: self.told.append(s)))
        self.assertEqual(self.told, [])
        with mock.patch.dict(os.environ, {'COORD_SERVICE_LABEL': 'local.coord.r1.server'}):
            self.assertIsNotNone(cc.note_boot('server', dash=self.dash, notify=lambda s, b: self.told.append(s), last_exit=9, tail=[]))

    # restart.sh が常駐の仕組みに載せるときプロセスに COORD_SERVICE_LABEL を渡すことは、PC のアダプターのテストで見る

    def test_server_and_sync_are_counted_apart(self):
        self.boot('server')
        self.boot('sync')
        self.assertEqual([s for s, _ in self.told], ['PROC-CRASHED server', 'PROC-CRASHED sync'])

    def test_restart_sh_writes_the_mark_before_launch(self):
        with open(os.path.join(TEMPLATE, 'restart.sh'), encoding='utf-8') as f:
            sh = f.read()
        launch = sh[sh.index('\nlaunch() {'):sh.index('\nunlaunch()')]  # 起動の意図の記録 (launch-intent) はコアが書き、常駐の仕組みへ載せるのはアダプター (service_launch)
        self.assertLess(launch.index('launch-intent-$name'), launch.index('service_launch'))

    def test_crash_subject_is_sent_now_not_digested(self):
        import sync_live
        self.assertTrue('PROC-CRASHED sync'.startswith(sync_live.urgent_subjects()))


class GoneOnReplyAndRetro(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(runtime={'impl': RUNTIME}, personal={'layer.json': {'retro_command': '/retro'}})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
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
            if is_ps(cmd):
                return mock.Mock(stdout=json.dumps(PS), stderr='', returncode=0)
            return mock.Mock(stdout='', stderr='', returncode=0)
        with mock.patch.object(cc.subprocess, 'run', side_effect=run), mock.patch.object(coord.subprocess, 'run', side_effect=run), \
                mock.patch.object(coord.coord_events, 'add'), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                code = fn()
            except SystemExit as e:
                code = e.code
        return code, [c for c in calls if not is_ps(c)], out.getvalue() + err.getvalue()

    def test_reply_to_gone_childs_question_is_held(self):
        code, sends, out = self.run_cmd(lambda: coord.carry({'reply_to': 'm-c3'}, '【本人の答え】選択: B', 1, 'child-gone'))
        self.assertEqual(code, 4)
        self.assertEqual(sends, [])
        held = [r['text'] for r in cc.peek_outbox('child-gone')]
        self.assertEqual(len(held), 1)
        self.assertTrue(held[0].startswith('【本人の答え】選択: B'))
        self.assertIn('d1-child-gone', held[0])  # 返事の道にも決定の id と記録の付け方を添える
        self.assertIn('child archive child-gone', out)

    def test_reply_to_open_childs_question_is_sent(self):
        code, sends, _ = self.run_cmd(lambda: coord.carry({'reply_to': 'm-c3'}, '選択: B', 1, 'child-k'))
        self.assertEqual(code, 0)
        self.assertEqual(sends[0][:4], ['rt', 'reply', '--id', 'm-c3'])

    def test_retro_to_gone_child_stops_with_a_hint(self):
        with mock.patch.object(coord, 'chat_send') as send:
            code, _, out = self.run_cmd(lambda: coord.child_retro(argparse.Namespace(key='child-gone')))
        self.assertNotEqual(code, 0)
        send.assert_not_called()
        self.assertIn('child archive child-gone', out)

    def test_unreadable_ps_warns_and_still_sends(self):
        def run(cmd, **kw):
            if is_ps(cmd):
                return mock.Mock(stdout='', stderr='down', returncode=1)
            return mock.Mock(stdout='', stderr='', returncode=0)
        with mock.patch.object(cc.subprocess, 'run', side_effect=run), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(coord.hold_if_gone(CFG, 'child-gone', CFG['children']['child-gone'], 'x'))
        self.assertIn('確認せずに送る', out.getvalue())


class LatestAnswers(unittest.TestCase):
    def test_the_reply_gets_the_choice_and_time(self):
        text = cc.answers_context('item-k の返事はまだ来ていないはず', ANSWERS, STATE)
        last = ANSWERS[2]
        self.assertIn(f"[2] {last['at'][5:]} 選択「枠は今のまま (推し)」、{last['relayed_at'][5:-3]} に child-k へ渡した", text)
        self.assertLess(text.index('[2]'), text.index('[0]'))  # 新しい順

    def test_owner_comment_is_counted_not_quoted(self):
        text = cc.answers_context('item-k はどれを選んだ?', ANSWERS, STATE)
        self.assertNotIn('凡例の枠を細くしてね', text)
        self.assertIn('コメント 10 字', text)

    def test_unanswered_and_closed_items(self):
        text = cc.answers_context('item-n と scale-choice-old の回答は?', ANSWERS, STATE)
        self.assertIn('item-n: 本人の答えは answers.json に無い。チケットは一覧', text)
        self.assertIn('scale-choice-old: 答え 1 件、チケットは前の形の質問 (closed)', text)
        self.assertIn('まだ担当へ渡していない、未処理', text)

    def test_silent_when_not_about_answers_or_no_known_id(self):
        self.assertIsNone(cc.answers_context('item-k の枠を太くした', ANSWERS, STATE))
        self.assertIsNone(cc.answers_context('item-z を選んだか?', ANSWERS, STATE))

    def test_cli_latest_and_show(self):
        with tempfile.TemporaryDirectory() as d:
            ans, st = os.path.join(d, 'answers.json'), os.path.join(d, 'state.json')
            for path, obj in ((ans, ANSWERS), (st, STATE)):
                with open(path, 'w') as f:
                    json.dump(obj, f)
            with mock.patch.object(coord, 'ANSWERS', ans), mock.patch.object(coord, 'STATE', st), contextlib.redirect_stdout(io.StringIO()) as out:
                coord.answers_latest(argparse.Namespace(ids=[], text='item-k の回答を見る', n=3))
                coord.answers_show(argparse.Namespace(idx=[0]))
                coord.answers_latest(argparse.Namespace(ids=[], text=None, n=2))
        o = out.getvalue()
        self.assertIn('item-k: 答え 2 件', o)
        self.assertIn('記述: 凡例の枠を細くしてね', o)  # show は窓口だけが読むので、コメントも全文を出す
        self.assertIn('最新の答え 2 件 (全 3 件)', o)


class CommentedRows(unittest.TestCase):
    """本人のコメントが付いた待ちのチケット: 渡した先の担当と、その担当が今何をしているか"""
    NOW = time.mktime(time.strptime('2015-03-14 16:00:03', '%Y-%m-%d %H:%M:%S'))

    def rows(self, live, relayed_at=None):
        relayed_at = relayed_at or stamp(self.NOW - 10 * 60)
        state = {'todo_waiting': [{'id': 'q1', 'title': '凡例の枠', 'child': 'child-k', 'waiting_since': stamp(self.NOW - 11 * 60)},
                                  {'id': 'q2', 'title': '返事の付かない待ち', 'child': 'child-k'}]}
        answers = [{'question_id': 'q1', 'choices': [], 'note': '線を細く', 'at': stamp(self.NOW - 11 * 60), 'relayed_at': relayed_at, 'relayed_to': ['child-k']}]
        return cc.commented_waiting_rows(state, answers, live, self.NOW)

    def test_shows_where_it_went_and_the_childs_look_and_report(self):
        rows = self.rows({'child-k': {'working': True, 'last_report': {'at': stamp(self.NOW - 5 * 60)[:16], 'text': 'q1: 線を引き直している'}}})
        self.assertEqual([r['id'] for r in rows], ['q1'])  # コメントが付いていないチケットは並べない
        r = rows[0]
        self.assertEqual((r['relayed_to'], r['looks'], r['comment']), (['child-k'], {'child-k': 'working'}, '線を細く'))
        self.assertEqual(r['report']['text'], 'q1: 線を引き直している')

    def test_report_about_another_item_is_not_shown(self):
        r = self.rows({'child-k': {'working': True, 'last_report': {'at': '2015-03-13 18:10', 'text': '週の締めの報告'}}})[0]
        self.assertIsNone(r['report'])
        self.assertFalse(r['maybe_stalled'])

    def test_maybe_stalled_after_30_minutes_when_idle_or_gone(self):
        old = stamp(self.NOW - 31 * 60)
        self.assertTrue(self.rows({'child-k': {'working': False}}, old)[0]['maybe_stalled'])
        self.assertTrue(self.rows({'child-k': {'gone': True}}, old)[0]['maybe_stalled'])
        self.assertFalse(self.rows({'child-k': {'working': True}}, old)[0]['maybe_stalled'])
        self.assertFalse(self.rows({'child-k': {'working': False}})[0]['maybe_stalled'])  # 10 分では出さない

    def test_relayed_to_written_as_text_and_unknown_child(self):
        state = {'todo_waiting': [{'id': 'q1', 'title': 't', 'child': 'child-k'}]}
        answers = [{'question_id': 'q1', 'choices': [], 'note': 'x', 'at': stamp(self.NOW - 30 * 60), 'relayed_to': "['a', 'b']"}]
        r = cc.commented_waiting_rows(state, answers, {'a': {'working': False}}, self.NOW)[0]
        self.assertEqual(r['looks'], {'a': 'idle', 'b': 'unknown'})

    def test_server_state_view_passes_waiting_light(self):
        sys.path.insert(0, os.path.join(TEMPLATE, 'dashboard'))
        import server
        view, _, _, _ = server.state_view({'todo': [], 'todo_waiting': [{'id': 'q1', 'title': 't', 'why': '重い本文', 'images': [1]}]}, [])
        self.assertEqual(view['todo_waiting'], [{'id': 'q1', 'title': 't', 'task': None, 'child': None, 'waiting_since': None, 'waiting_reason': None}])


class CommentFollowups(unittest.TestCase):
    """コメントを担当へ渡した後: 30 分動きが無ければ担当へ催促し、さらに 30 分で窓口へ急ぎの通知を出す。下位のエージェントが動いていれば作業中と数える"""
    T0 = time.mktime(time.strptime('2015-03-14 16:00:03', '%Y-%m-%d %H:%M:%S'))
    STATE = {'todo_waiting': [{'id': 'q1', 'title': '凡例の枠', 'child': 'child-k'}]}
    ANSWERS = [{'question_id': 'q1', 'choices': [], 'note': '線を細く', 'at': stamp(T0 - 60), 'relayed_at': stamp(T0), 'relayed_to': ['child-k']}]

    def run_at(self, minutes, live, busy=None, seen=None):
        return cc.comment_followups(self.STATE, self.ANSWERS, live, busy or (lambda c: None), self.T0 + minutes * 60, seen)

    def test_remind_at_30_then_escalate_30_later(self):
        seen, idle = {}, {'child-k': {'working': False}}
        self.assertEqual(self.run_at(29, idle, seen=seen), ([], []))
        remind, esc = self.run_at(31, idle, seen=seen)
        self.assertEqual([c for c, _ in remind], ['child-k'])
        self.assertIn('q1', remind[0][1])
        self.assertEqual(esc, [])
        self.assertEqual(self.run_at(40, idle, seen=seen), ([], []))  # 催促は 1 回
        remind, esc = self.run_at(62, idle, seen=seen)
        self.assertEqual(remind, [])
        self.assertEqual(esc[0][0], 'COMMENT-STALL q1')
        self.assertIn('担当へ催促済み', esc[0][1])
        self.assertEqual(self.run_at(90, idle, seen=seen), ([], []))  # 通知も 1 回

    def test_subagent_work_counts_as_working(self):
        seen = {}
        remind, esc = self.run_at(45, {'child-k': {'working': False}}, busy=lambda c: '裏の処理が続いている', seen=seen)
        self.assertEqual((remind, esc), ([], []))
        remind, esc = self.run_at(121, {'child-k': {'working': False}}, busy=lambda c: '裏の処理が続いている', seen=seen)
        self.assertEqual(remind, [])
        self.assertIn('作業中', esc[0][1])  # 渡してから 2 時間を過ぎたら、作業中でも窓口へ通知する

    def settled_in(self, decision_mark=None, report=None):
        """決定の記録 (と担当の報告) を置いた試しの dashboard で、片が付いたチケットを数える"""
        import json as _json
        import tempfile as _tempfile
        dash = _tempfile.mkdtemp()
        self.addCleanup(__import__('shutil').rmtree, dash, ignore_errors=True)
        row = {'id': 'd0001-child-k', 'child': 'child-k', 'answer_idx': 1, 'question_id': 'q1', 'note': '線を細く', 'answered_at': stamp(self.T0 - 60)}
        if decision_mark:
            row['mark'] = decision_mark
        import coord_decisions
        with open(os.path.join(dash, coord_decisions.DECISIONS_FILE), 'w', encoding='utf-8') as f:
            _json.dump([row], f, ensure_ascii=False)
        if report:
            os.makedirs(os.path.join(dash, 'reports'))
            with open(os.path.join(dash, 'reports', 'child-k.jsonl'), 'w', encoding='utf-8') as f:
                f.write(_json.dumps({'at': stamp(self.T0 + 600), 'text': report}, ensure_ascii=False) + '\n')
        return lambda rows: cc.settled_comments(rows, dash)

    def test_no_remind_when_the_child_settled_it(self):
        """本人が「いらない」と答え、担当が coord-decision mark --none を付けたか、「<決定の id> 済み」を報告したチケットには催促しない"""
        idle = {'child-k': {'working': False}}
        for settled in (self.settled_in({'kind': 'none', 'reason': '作らないと答えた'}), self.settled_in(report='d0001-child-k 済み: 作らないので閉じた')):
            got = cc.comment_followups(self.STATE, self.ANSWERS, idle, lambda c: None, self.T0 + 62 * 60, {}, settled=settled)
            self.assertEqual(got, ([], []))
        # 後に回す印は片が付いていない。今までどおり催促する
        remind, _ = cc.comment_followups(self.STATE, self.ANSWERS, idle, lambda c: None, self.T0 + 31 * 60, {}, settled=self.settled_in({'kind': 'later'}))
        self.assertEqual([c for c, _ in remind], ['child-k'])

    def test_remade_item_is_forgotten(self):
        seen = {}
        self.run_at(31, {'child-k': {'working': False}}, seen=seen)
        self.assertTrue(seen)
        cc.comment_followups({'todo_waiting': []}, self.ANSWERS, {}, lambda c: None, self.T0 + 3600, seen)
        self.assertEqual(seen, {})

    def test_sync_live_sends_and_notifies(self):
        import sync_live
        sent, told = [], []
        with tempfile.TemporaryDirectory() as d:
            state, answers = os.path.join(d, 's.json'), os.path.join(d, 'a.json')
            for path, obj in ((state, self.STATE), (answers, self.ANSWERS)):
                with open(path, 'w') as f:
                    json.dump(obj, f)
            with mock.patch.object(sync_live, 'STATE', state), mock.patch.object(sync_live, 'ANSWERS', answers), \
                    mock.patch.object(sync_live, 'COMMENT_SEEN', os.path.join(d, 'seen.json')):
                sync_live.watch_comments({'child-k': {'working': False}}, self.T0 + 31 * 60, send=lambda c, t: sent.append(c), notify=lambda s, b: told.append(s), busy=lambda c: None)
                sync_live.watch_comments({'child-k': {'working': False}}, self.T0 + 62 * 60, send=lambda c, t: sent.append(c), notify=lambda s, b: told.append(s), busy=lambda c: None)
        self.assertEqual((sent, told), (['child-k'], ['COMMENT-STALL q1']))
        self.assertTrue('COMMENT-STALL q1'.startswith(sync_live.urgent_subjects()))


class AfterReboot(unittest.TestCase):
    """PC を再起動した直後に常駐の仕組みが立ち上げたプロセスは、落ちた後の再起動と分けて、再起動に伴う起動として通知する"""

    def setUp(self):
        fl = FakeLayers(machine={'impl': MACHINE})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def test_boot_within_15_minutes_is_after_reboot(self):
        with tempfile.TemporaryDirectory() as d:
            told = []
            now = 1_426_500_000
            r = cc.note_boot('server', now_s=now, dash=d, notify=lambda s, b: told.append((s, b)), launched_by_service=True, boot_s=now - 120, tail=[])
            self.assertEqual(r[0], 'PROC-AFTER-REBOOT server')
            self.assertIn('PC-x が', r[1])
            self.assertIn('に起動し、svc が ダッシュボード (server.py) を立ち上げた', r[1])
            self.assertIn('coord.py answers pending', r[1])
            told.clear()
            r = cc.note_boot('sync', now_s=now, dash=d, notify=lambda s, b: told.append((s, b)), launched_by_service=True, boot_s=now - 3600, tail=[], last_exit=1)
            self.assertEqual(r[0], 'PROC-CRASHED sync')  # PC の起動から 1 時間たっていれば、落ちたプロセスの再起動と見る

    def test_boot_s_is_read_by_the_machine_layer(self):
        # 本物の読み方は PC のアダプターのテストで見る
        run = lambda *a, **k: mock.Mock(stdout='boot=1426000123\n')  # noqa: E731
        self.assertEqual(cc.boot_time_s(run=run), 1426000123)
        self.assertIsNone(cc.boot_time_s(run=lambda *a, **k: mock.Mock(stdout='')))
        with FakeLayers():
            self.assertIsNone(cc.boot_time_s(run=run))  # PC のアダプターが無ければ分からない


if __name__ == '__main__':
    unittest.main()
