"""担当の質問 (受信箱の質問の種類) に窓口が返していないものの通知 (CHILD-ASK-DUE) と、担当ごとの状態の通知 (CHILD-IDLE-DUE) のテスト。
担当は質問を送ると答えが来るまで止まるので、返し忘れた質問は時間がたつほど作業を止める。数えて通知すれば、人が受信箱を見回らなくて済む"""
import argparse
import calendar
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import layers  # noqa: E402
import coord  # noqa: E402
import coord_common  # noqa: E402
import coord_wake  # noqa: E402
import sync_live  # noqa: E402
import runtime  # noqa: E402


def ask_kind():
    """担当へ見せる文の質問の種類の名前 (実行環境の言葉。差したレイヤーで変わるので使う時に読む)"""
    return re.escape(runtime.word('ask_kind', '問い'))

NOW = calendar.timegm(time.strptime('2015-04-08T15:00:00', '%Y-%m-%dT%H:%M:%S'))
NAMES = {'sess:sid-a': 'child-a', 'sess:sid-b': 'child-b'}

# 試しの実行環境: 受信箱の送り手の名前は sess:<セッション>、id の書き方は m-…、受信箱を読むコマンドは rt inbox、答えは {"messages": [...]}
RUNTIME = '''
import json

WORDS = {'message_id': 'm-…'}  # 受信箱のメッセージの id の書き方 (id の形の誤りを返す文に出る)


def pattern(key):
    return {'message_id': r'm-[0-9a-z]{12}'}.get(key)  # 受信箱のメッセージの id の形


def session_handle(sid):
    return 'sess:' + sid


import subprocess


def inbox(where, limit, to=None, timeout=120, run=None):
    return json.loads((run or subprocess.run)(['rt', 'inbox', str(limit)], capture_output=True, text=True, timeout=timeout).stdout)['messages']
'''

# 試しのエージェント: 会話の記録は <フォルダ>/< worktree の名前>/*.log、1 行は {"role", "text" か "call", "at"}
AGENT = '''
import calendar
import glob
import json
import os
import time


def transcript_files(worktree_name, roots=None):
    return sorted(p for r in roots or () for p in glob.glob(os.path.join(r, worktree_name, '*.log')))


def transcript_row(line):
    try:
        x = json.loads(line)
    except ValueError:
        return None
    blocks = [{'type': 'call', 'id': 'c', 'name': x['call'], 'input': {}, 'command': '', 'self_wake': False}] if 'call' in x else [{'type': 'text', 'text': x['text']}]
    return {'id': None, 'at': calendar.timegm(time.strptime(x['at'], '%Y-%m-%dT%H:%M:%SZ')), 'role': x['role'], 'side': False, 'meta': False,
            'summary': False, 'blocks': blocks, 'finished': []}
'''


def iso(minutes_ago):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(NOW - minutes_ago * 60))


def question(id_, minutes_ago, frm='sess:sid-a', subject='凡例の位置を選んでほしい'):
    return {'id': id_, 'type': 'question', 'from_handle': frm, 'to_handle': runtime.run_handle('r1'), 'subject': subject, 'created_at': iso(minutes_ago)}


class OpenChildAsks(unittest.TestCase):
    def rows(self, messages, state=None, done=None):
        return coord_common.open_child_asks(messages, 'r1', state or {}, done or {}, NOW, NAMES)

    def test_unanswered_for_more_than_a_day_rings(self):
        # 26 時間前の質問に、返事・一覧のチケット・担当への送りのどれも付いていない
        rows = self.rows([question('m-000000000001', 26 * 60)])
        self.assertEqual([(r['id'], r['child']) for r in rows], [('m-000000000001', 'child-a')])
        self.assertIn('26 時間', coord_common.child_ask_lines(rows)[0])

    def test_each_way_of_handling_silences_it(self):
        q = question('m-aaaaaaaaaaaa', 60)
        reply = {'id': 'm-bbbbbbbbbbbb', 'type': 'status', 'thread_id': 'm-aaaaaaaaaaaa', 'to_handle': 'sess:sid-a', 'created_at': iso(50)}
        self.assertEqual(self.rows([q, reply]), [])
        self.assertEqual(self.rows([q], state={'todo': [{'id': 'q1', 'reply_to': 'm-aaaaaaaaaaaa'}]}), [])
        self.assertEqual(self.rows([q], state={'questions': [{'id': 'q0', 'reply_to': 'm-aaaaaaaaaaaa', 'status': 'closed'}]}), [])
        self.assertEqual(self.rows([q], done={'m-aaaaaaaaaaaa': {'via': 'send'}}), [])

    def test_young_old_and_other_messages_do_not_ring(self):
        messages = [question('m-young0000000', 20), question('m-old000000000', 4 * 24 * 60),
                    {**question('m-status000000', 60), 'type': 'status'}, {**question('m-other0000000', 60), 'to_handle': runtime.run_handle('r2')}]
        self.assertEqual(self.rows(messages), [])


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        self.state = os.path.join(self.dash, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'questions': []}, f)
        fl = FakeLayers(runtime={'impl': RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        inbox = json.dumps({'messages': [question('m-000000000001', 26 * 60), question('m-ccccccccc000', 90, 'sess:sid-b')]})
        for p in (mock.patch.object(coord_common, 'DASH', self.dash), mock.patch.object(coord, 'STATE', self.state),
                  mock.patch.object(coord, 'load_config', return_value={'run_id': 'r1', 'children': {'child-a': 'sid-a', 'child-b': 'sid-b'}}),
                  mock.patch.object(coord.subprocess, 'run', return_value=mock.Mock(stdout=inbox, stderr='', returncode=0)),
                  # 試しの質問の時刻は NOW を基にしているので、コマンドが読む今の時刻も NOW に止める
                  mock.patch.object(coord.time, 'time', return_value=NOW)):
            p.start()
            self.addCleanup(p.stop)

    def call(self, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.child_asks(argparse.Namespace(**{'sub': None, 'ids': [], 'note': None, 'limit': 50, **kw}))
            except SystemExit:
                return 1, out.getvalue()
        return 0, out.getvalue()

    def test_list_and_done_with_a_reason(self):
        _, out = self.call()
        self.assertRegex(out, rf'片付いていない{re.escape(layers.child_word())}の\s*{ask_kind()}\s*: 2 件')
        self.assertIn('m-000000000001 child-a', out)
        self.assertIn('--note に', self.call(sub='done', ids=['m-000000000001'], note='済み')[1])
        self.assertIn('m-… の形', self.call(sub='done', ids=['0001'], note='本人の画面で選んでもらい、結果を担当に渡した')[1])
        self.assertEqual(self.call(sub='done', ids=['m-000000000001'], note='本人の画面で選んでもらい、結果を担当に渡した')[0], 0)
        self.assertRegex(self.call()[1], rf'片付いていない{re.escape(layers.child_word())}の\s*{ask_kind()}\s*: 1 件')

    def test_send_re_marks_the_question(self):
        args = argparse.Namespace(child='child-a', file=None, text='凡例は左下に置く。続けてください', queue=False, about='other',
                                  owner_words=None, design_approved=None, point=None, points_of=None, re=['m-000000000001'])
        with mock.patch.object(coord, 'deliver', return_value=0) as deliver, mock.patch.object(coord, 'DASH', self.dash), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            coord.send(args)
        self.assertEqual(coord_common.read_child_asks()['m-000000000001']['via'], 'send')
        self.assertIn(coord_wake.reply_line(['m-000000000001']), deliver.call_args[0][2])  # 担当の側で、どの質問への返事かを見分ける行
        args.re = ['bad']
        with contextlib.redirect_stderr(io.StringIO()) as err, mock.patch.object(coord, 'deliver', return_value=0) as deliver, \
                self.assertRaises(SystemExit):
            coord.send(args)
        self.assertRegex(err.getvalue(), rf'--re は{re.escape(layers.child_word())}の\s*{ask_kind()}\s*の id')
        deliver.assert_not_called()


class ChildStates(unittest.TestCase):
    CONFIG = {'children': {'a': 's1', 'b': 's2', 'c': 's3', 'd': 's4', 'e': 's5'}, 'auditor': 'e'}

    def test_states(self):
        ms = lambda minutes_ago: str((NOW - minutes_ago * 60) * 1000)  # noqa: E731
        live = {'a': {'working': True, 'last_at_ms': ms(90)},
                'b': {'working': False, 'last_at_ms': ms(40), 'direct_user_at_ms': ms(60), 'last_text': '凡例の枠を描いた。'},
                'c': {'error': 'session not readable'}}
        tails = {'c': ('assistant', '凡例の位置について窓口の答えを待つ (m-000000000001)', NOW - 31 * 60)}
        states = coord_common.child_states(self.CONFIG, live, NOW, tail_of=lambda k: tails.get(k))
        self.assertEqual(states['a']['state'], '作業中')
        self.assertEqual(states['b']['state'], '手が空いて待っている')
        self.assertEqual((states['c']['state'], states['c']['source']), ('窓口の返事待ち', 'transcript'))
        self.assertEqual(states['d']['state'], '状態が分からない')  # 様子も会話の記録も読めない担当は、手が空いた数にも作業中にも入れない
        self.assertNotIn('e', states)  # config の auditor に書いた担当は除く

    def test_recent_or_answered_children_are_not_idle(self):
        ms = lambda minutes_ago: str((NOW - minutes_ago * 60) * 1000)  # noqa: E731
        live = {'a': {'working': False, 'last_at_ms': ms(10), 'last_text': '描き終えた'},
                'b': {'working': False, 'last_at_ms': ms(60), 'direct_user_at_ms': ms(5), 'last_text': 'x'}}
        states = coord_common.child_states({'children': {'a': 1, 'b': 2}}, live, NOW, tail_of=lambda k: None)
        self.assertEqual((states['a']['state'], states['b']['state']), ('作業中', '作業中'))

    def test_no_time_of_the_last_move_is_not_counted_from_zero(self):
        # 会話を要約した直後は、実行環境に最後の動きの時刻が無い
        ago = lambda m: NOW - m * 60  # noqa: E731
        live = {k: {'working': False, 'last_at_ms': None, 'direct_user_at_ms': None, 'last_text': 'x'} for k in 'abc'}
        live['b']['last_report'] = {'at': time.strftime('%Y-%m-%d %H:%M', time.localtime(ago(90)))}
        states = coord_common.child_states({'children': {'a': 1, 'b': 2, 'c': 3}}, live, NOW, tail_of=lambda k: ('user', '', ago(50)) if k == 'a' else None)
        self.assertEqual([states[k]['state'] for k in 'abc'], ['手が空いて待っている', '手が空いて待っている', '状態が分からない'])
        self.assertEqual((states['a']['since_s'], int(NOW - states['b']['since_s']) // 60, states['c']['since_s']), (ago(50), 90, None))
        body = sync_live.child_idle_notification(states, [], {}, NOW)[1]
        self.assertIn('50 分', body)
        self.assertNotIn('c (', body)

    def test_transcript_tail(self):
        # 呼び出しだけの行はまだ作業の途中なので飛ばし、最後の本文を返す。記録の形はエージェントのアダプターが読む
        # (本物のエージェントの記録での同じ確認は、そのエージェントのアダプターのテストにある)
        with tempfile.TemporaryDirectory() as d, FakeLayers(agent={'impl': AGENT}):
            folder = os.path.join(d, 'wt-k')
            os.makedirs(folder)
            with open(os.path.join(folder, 's.log'), 'w') as f:
                for row in ({'role': 'user', 'text': '凡例を描いて', 'at': '2015-04-08T13:00:00Z'},
                            {'role': 'assistant', 'text': '凡例を三段階にした', 'at': '2015-04-08T13:00:20Z'},
                            {'role': 'assistant', 'call': 'shell', 'at': '2015-04-08T13:00:40Z'}):
                    f.write(json.dumps(row, ensure_ascii=False) + '\n')
            role, text, at = coord_common.transcript_tail_state('wt-k', roots=(d,))
            self.assertEqual((role, text), ('assistant', '凡例を三段階にした'))
            self.assertEqual(at, calendar.timegm(time.strptime('2015-04-08T13:00:20', '%Y-%m-%dT%H:%M:%S')))
            self.assertIsNone(coord_common.transcript_tail_state('nobody', roots=('/nonexistent',)))
        with tempfile.TemporaryDirectory() as d, FakeLayers():
            self.assertIsNone(coord_common.transcript_tail_state('wt-k', roots=(d,)))  # 記録を読むアダプターが無ければ分からない


class Notifications(unittest.TestCase):
    def test_ask_rings_once_an_hour(self):
        rows = [{'id': 'm-000000000001', 'child': 'child-a', 'subject': 's', 'age_min': 1560}]
        notified = {}
        subject, body = sync_live.child_ask_notification(rows, notified, NOW)
        self.assertEqual(subject, 'CHILD-ASK-DUE 1 件')
        self.assertIn('child-asks done', body)
        self.assertIsNone(sync_live.child_ask_notification(rows, notified, NOW + 600))
        self.assertTrue(sync_live.child_ask_notification(rows, notified, NOW + 3601))

    def test_idle_rings_once_per_wait_and_merges_with_asks(self):
        states = {'b': {'state': '手が空いて待っている', 'since_s': NOW - 45 * 60, 'text': '凡例の枠を描いた'},
                  'c': {'state': '窓口の返事待ち', 'since_s': NOW - 33 * 60, 'text': 'x'}, 'a': {'state': '作業中', 'since_s': None, 'text': ''}}
        notified = {}
        subject, body = sync_live.child_idle_notification(states, [{'child': 'c'}], notified, NOW)
        self.assertEqual(subject, 'CHILD-IDLE-DUE 1 人')  # c は CHILD-ASK-DUE に任せる
        self.assertIn('b (手が空いて待っている、45 分)', body)
        self.assertIsNone(sync_live.child_idle_notification(states, [{'child': 'c'}], notified, NOW + 600))

    def test_idle_does_not_suggest_handing_other_work(self):
        # 終わった子は閉じる候補として返す。手の空いた担当に別の作業を回すかの決まりは、レイヤーの値 child_idle_reuse_rule があるときだけ足す
        states = {'b': {'state': '手が空いて待っている', 'since_s': NOW - 45 * 60, 'text': '凡例の枠を描いた'}}
        with FakeLayers():
            _, body = sync_live.child_idle_notification(states, [], {}, NOW)
        self.assertIn('\n終わった担当は閉じる候補として窓口へ返す。同じタスク・同じ PR の続きが止まっているときだけ進めさせ', body)
        self.assertNotIn('次の作業を送る', body)
        values = {'child_idle_reuse_rule': '。試しの決まり (試しの理由', 'child_idle_notification_note': '。試しの注'}
        with FakeLayers(personal={'layer.json': values}):
            _, body = sync_live.child_idle_notification(states, [], {}, NOW)
        self.assertIn('\n終わった担当は閉じる候補として窓口へ返す。試しの決まり (試しの理由。試しの注)。同じタスク', body)

class InboxDown(unittest.TestCase):
    """受信箱を読めない間は質問が 0 件に見えてしまう。3 回 (15 分) 続けて読めなかったら 1 回だけ通知、読めたら数え直す"""

    def test_three_failures_ring_once_and_success_resets(self):
        notified = {}
        self.assertIsNone(sync_live.inbox_fail_notification('TimeoutExpired: 90', notified))
        self.assertIsNone(sync_live.inbox_fail_notification('TimeoutExpired: 90', notified))
        subject, body = sync_live.inbox_fail_notification('TimeoutExpired: 90', notified)
        self.assertEqual(subject, 'CHILD-ASK-CHECK-DOWN')
        self.assertIn(f'{layers.child_word()}の質問の点検が動いていない', body)
        self.assertIn('TimeoutExpired', body)
        self.assertIsNone(sync_live.inbox_fail_notification('x', notified))  # 1 回だけ
        self.assertIsNone(sync_live.inbox_fail_notification(None, notified))
        self.assertNotIn('inbox_fail_count', notified)

    def test_reader_returns_the_reason(self):
        with FakeLayers(runtime={'impl': RUNTIME}), mock.patch.object(sync_live.subprocess, 'run', side_effect=OSError('受信箱の読み手が見つからない')):
            messages, reason = sync_live.inbox_messages()
        self.assertIsNone(messages)
        self.assertIn('受信箱の読み手が見つからない', reason)


class ChildIdleGoesToAuditor(unittest.TestCase):
    def deliver(self, auditor, send_ok=True):
        sent, told = [], []
        with mock.patch.object(sync_live, 'send_to_child', side_effect=lambda *a: sent.append(a) or send_ok), \
                mock.patch.object(sync_live, 'notify_coordinator', side_effect=lambda *a: told.append(a)):
            sync_live.deliver_to_auditor(('CHILD-IDLE-DUE 1 人', 'body'), auditor)
        return sent, told

    def test_goes_to_auditor_not_coordinator(self):
        sent, told = self.deliver('auditor-a')
        self.assertEqual((sent[0][0], told), ('auditor-a', []))

    def test_failed_send_falls_back_to_coordinator(self):
        self.assertEqual(len(self.deliver('auditor-a', send_ok=False)[1]), 1)

    def test_without_auditor_goes_to_coordinator(self):
        sent, told = self.deliver(None)
        self.assertEqual((sent, len(told)), ([], 1))


class TokenNoticeGoesToAuditor(unittest.TestCase):
    def test_token_notice_goes_to_auditor(self):
        # TOKEN-DUE は窓口でなく監査役に届ける
        sent, told = [], []
        with mock.patch.object(sync_live, 'send_to_child', side_effect=lambda *a: sent.append(a) or True), \
                mock.patch.object(sync_live, 'notify_coordinator', side_effect=lambda *a: told.append(a)):
            sync_live.deliver_to_auditor(('TOKEN-DUE 2 件', 'body'), 'auditor-a')
        self.assertEqual((sent[0][:2], told), (('auditor-a', 'TOKEN-DUE 2 件'), []))


class CoordinatorDigest(unittest.TestCase):
    def test_auto_notices_are_held_and_sent_as_one(self):
        # 自動の通知は窓口宛てに 1 通ずつ送らず、ためて 1 通にする (1 時間に何十通も届くと窓口が返せない)
        now_sent = []
        with tempfile.TemporaryDirectory() as dash, mock.patch.object(sync_live, 'DASH', dash), \
                mock.patch.object(sync_live, '_send_to_coordinator_now', side_effect=lambda s, b: now_sent.append(s) or True):
            self.assertTrue(sync_live.notify_coordinator('OWNER-CHAT-DUE 2 件', 'a'))
            sync_live.notify_coordinator('CHILD-ASK-DUE 1 件', 'b')
            sync_live.notify_coordinator('SERVER-DOWN', 'c')
            self.assertEqual(now_sent, ['SERVER-DOWN'])
            # 送れなかったまとめは消えず、次の回に送る
            self.assertIsNone(sync_live.flush_coord_digest(9_990, lambda s, b: False))
            sent = []
            subject = sync_live.flush_coord_digest(10_000, lambda s, b: sent.append((s, b)) or True)
            self.assertTrue(subject.startswith('まとめ 2 件'))
            self.assertIn('OWNER-CHAT-DUE', sent[0][1])
            sync_live.notify_coordinator('DRAFT-DUE 1 件', 'd')
            self.assertIsNone(sync_live.flush_coord_digest(10_600, lambda s, b: sent.append((s, b)) or True))
            self.assertIsNotNone(sync_live.flush_coord_digest(11_900, lambda s, b: sent.append((s, b)) or True))
            self.assertEqual(len(sent), 2)


if __name__ == '__main__':
    unittest.main()
