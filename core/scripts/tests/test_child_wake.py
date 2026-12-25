"""手の空いた担当を外から再開させるかの判定 (coord_wake.py) のテスト。
止まる前のフックだけでは、待つ相手を書かずに止まった担当や、書いた待ちがもう済んでいる担当を拾いきれない。
監視が間を置いて担当を見回り、待つ理由が読み取れない担当にだけ直に通知を送ることを確認する。

会話の記録・届いた連絡・worktree の一覧の形はレイヤーのアダプターが読む。ここでは試しのアダプター (一般の形の行をそのまま書いた記録・
「Subject:」の行で件名を分ける連絡) に置き換えて、コアの判定だけを確認する。本物の形での確認は、エージェントと実行環境の
各アダプターのテストにある"""
import glob
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import agent  # noqa: E402
import coord_common  # noqa: E402
import coord_events  # noqa: E402
import coord_wake  # noqa: E402
import layers  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402

T0 = 1_427_446_800


# ---- 試しのアダプター: 記録の 1 行は一般の形の行をそのまま JSON にしたもの ----

def row(t, role, *blocks, finished=(), side=False):
    return {'id': None, 'at': t, 'role': role, 'side': side, 'meta': False, 'summary': False, 'blocks': list(blocks), 'finished': list(finished)}


def say(t, text):
    return row(t, 'assistant', {'type': 'text', 'text': text})


def call(t, command='', id_='c1', self_wake=False):
    return row(t, 'assistant', {'type': 'call', 'id': id_, 'name': 'tool', 'input': {}, 'command': command, 'self_wake': self_wake})


def hear(t, text):
    return row(t, 'user', {'type': 'text', 'text': text})


def result(t, call_id, background=True):
    return row(t, 'user', {'type': 'result', 'call_id': call_id, 'content': '', 'background': background})


def read_row(line):
    return json.loads(line) if line.strip().startswith('{') else None


def delivered_message(text):
    m = re.search(r'^Subject:\s*(.*)$', text, re.M)
    if not m:
        return {'subject': None, 'body': text, 'text': text}
    return {'subject': m.group(1), 'body': text[m.end():].split('[返事]')[0].strip(), 'text': re.sub(r'^Subject:.*$', '', text, flags=re.M)}


def fake_delivered(text):
    """届いた連絡の試しの形。件名が Re: なら返事 (インターフェース runtime.delivered_message の is_reply)"""
    d = delivered_message(text)
    return {**d, 'is_reply': bool(d['subject'] and d['subject'].startswith('Re:'))}


# インターフェース (agent・runtime) の関数を試しのものに替える: (モジュール, 名前, 試しの関数)
FAKE = ((agent, 'transcript_row', read_row),
        (agent, 'side_work_files', lambda p: [('バックグラウンドの作業が動いている', glob.glob(os.path.splitext(p)[0] + '.side/*'))]),
        (runtime, 'worktree_path_pattern', lambda: r'(.*?/worktrees/[^/]+/([^/\s\']+))'),
        (runtime, 'delivered_message', fake_delivered),
        (runtime, 'session_key', lambda s: s),
        (runtime, 'workspace_rows', lambda ps: list(ps)))
REAL = tuple((mod, name, getattr(mod, name)) for mod, name, _ in FAKE)


def patch_all(case, targets):
    for target, name, value in targets:
        p = mock.patch.object(target, name, value)
        p.start()
        case.addCleanup(p.stop)


class FakePorts(unittest.TestCase):
    """coord_wake と coord_common が読むインターフェースを、試しのものに替える。質問を送ったコマンドは「SEND-QUESTION」"""

    def setUp(self):
        patch_all(self, FAKE + ((coord_wake, 'ask_sent', lambda: re.compile('SEND-QUESTION')),))


class Wake(FakePorts):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'sess.jsonl')
        self.config = {'children': {'child-b': 'sid-b', 'auditor-a': 'sid-au'}, 'auditor': 'auditor-a'}
        self.state = {'children': [{'key': 'child-b', 'stage': '棚ラベルの書式'}], 'todo': [], 'todo_drafts': []}
        self.seen = {}

    def write(self, *rows):
        with open(self.path, 'w', encoding='utf-8') as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        last = max(r['at'] for r in rows)
        os.utime(self.path, (last, last))

    def due(self, now, answers=(), asks=(), live=None, ci=lambda pr: False, judge='{"wake": false}', processes=()):
        return self.due3(now, answers, asks, live, ci, judge, processes)[:2]

    def due3(self, now, answers=(), asks=(), live=None, ci=lambda pr: False, judge='{"wake": false}', processes=()):
        return coord_wake.wake_due(self.config, self.state, list(answers), live or {}, now, asks, paths_of=lambda c: [self.path] if c == 'child-b' else [],
                                   ci=ci, ask=lambda prompt: judge, seen=self.seen, processes=list(processes))

    def test_copied_headers_match_coord_common(self):
        """フックが読む coord_wake.from_coord と CLOSED_STAGES は coord_common のコピー。片方だけ替えると窓口からの文の見分けが黙ってずれる"""
        self.assertTrue(coord_wake.from_coord().match(coord_common.COORD_HEADER))
        self.assertTrue(coord_wake.from_coord().match(coord_common.AUTO_HEADER))
        self.assertEqual(tuple(coord_wake.CLOSED_STAGES), tuple(coord_common.CLOSED_STAGES))

    def test_stop_without_a_wait_is_woken_in_5_to_10_minutes(self):
        self.write(hear(T0 - 600, '窓口からです。ラベルの雛形を 3 種そろえる'), say(T0, '雛形の 3 種を窓口へ渡しました。次の手は返事を読んでから考えます。'))
        self.assertEqual(self.due(T0 + 120), ([], []))  # 手が空いて 300 秒たつまでは見ない
        wake, _ = self.due(T0 + 300)
        self.assertEqual([c for c, _ in wake], ['child-b'])
        self.assertIn('止まる理由が見えない', coord_wake.wake_text(wake[0][1]))
        self.assertTrue(coord_wake.wake_text(wake[0][1]).endswith(f'続けられる作業を続けるか、答えが要るなら {coord_wake.ask_kind()} を出す'))

    def test_card_wait_until_holds_until_the_time_then_wakes_once(self):
        """カードに wait-until を書いた担当は、その時刻までは起こさず、時刻が来たら 1 度だけ起こす"""
        at = time.strftime('%Y-%m-%d %H:%M', time.localtime(T0 + 3600))
        self.state['children'][0]['wait_until'] = f'{at} 機械の負荷が下がるのを待つ'
        self.write(say(T0, '組み立ては負荷が下がってから流します。'))
        self.assertEqual(self.due(T0 + 900), ([], []))
        self.assertEqual(self.due(T0 + 3000), ([], []))
        wake, _ = self.due(T0 + 3600 + 60)
        self.assertEqual([c for c, _ in wake], ['child-b'])
        self.assertIn(f'カードに書いた待つ時刻 {at} になった (機械の負荷が下がるのを待つ)', wake[0][1])
        self.assertEqual(self.due(T0 + 3600 + 120)[0], [])  # 同じ時刻では 2 度起こさない (後はいつもの判定と間隔で見る)

    def test_card_wait_until_wakes_a_child_whose_conversation_was_summarized(self):
        """止まった後に会話が要約になっても、要約の行を最後の発言に数えず、カードの時刻で起こす"""
        at = time.strftime('%Y-%m-%d %H:%M', time.localtime(T0 + 3600))
        self.state['children'][0]['wait_until'] = f'{at} 朝の確認'
        summary = {**hear(T0 + 1200, 'これまでの要約\n窓口からです。作業はここでやめる'), 'summary': True}
        self.write(hear(T0 - 60, '窓口からです。朝に確認する'), say(T0, '朝まで待ちます。'), summary)
        tail = coord_wake.transcript_tail(self.path)
        self.assertEqual((tail['role'], tail['at'], tail['heard'], tail['text']), ('assistant', T0, T0 - 60, '朝まで待ちます。'))
        self.assertEqual(coord_common.tail_of_file(self.path)[0], 'assistant')
        self.assertEqual(self.due(T0 + 3000), ([], []))
        self.assertEqual([c for c, _ in self.due(T0 + 3600 + 60)[0]], ['child-b'])

    def test_card_wait_until_does_not_wake_a_child_that_moved_after_the_time_or_is_held(self):
        at = time.strftime('%Y-%m-%d %H:%M', time.localtime(T0 + 3600))
        self.state['children'][0]['wait_until'] = f'{at} 朝の確認'
        self.write(call(T0 + 3700, 'cli SEND-QUESTION'), say(T0 + 3800, '確認して、窓口に尋ねました。'))  # 時刻の後に動いて質問を出した
        self.assertEqual(self.due(T0 + 3800 + 900), ([], []))
        self.seen.clear()
        self.state['children'][0]['stage'] = '保留: 本人の都合'
        self.write(say(T0, '負荷待ちです。'))
        self.assertEqual(self.due(T0 + 3600 + 60), ([], []))  # 保留の担当は時刻が来ても起こさない

    def test_card_wait_until_too_far_is_not_a_reason_to_stop(self):
        tail = {'role': 'assistant', 'at': T0, 'heard': T0 - 60, 'heard_text': '', 'asked': 0, 'background': 0, 'text': '待ち'}
        far = time.strftime('%Y-%m-%d %H:%M', time.localtime(T0 + 3 * 86400))
        card = {'key': 'child-b', 'stage': '組み立て', 'wait_until': f'{far} 来週の会議'}
        self.assertNotEqual((coord_wake.may_stop({'children': [card]}, [], 'child-b', tail, now_s=T0) or ('',))[0], 'wait_until')
        card['wait_until'] = '2015-13-40 09:00 読めない日付'
        self.assertIsNone(coord_wake.wait_until(card))

    def test_card_wait_until_lets_the_child_stop(self):
        future = time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + 3600))
        tail = {'role': 'assistant', 'at': T0, 'heard': T0 - 60, 'heard_text': '', 'asked': 0, 'background': 0, 'text': '負荷待ち'}
        card = {'key': 'child-b', 'stage': '組み立て', 'wait_until': f'{future} 機械の負荷'}
        kind, detail = coord_wake.may_stop({'children': [card]}, [], 'child-b', tail)
        self.assertEqual(kind, 'wait_until')
        self.assertIn(future, detail)
        card['wait_until'] = '2015-03-01 09:00 過ぎた時刻'
        self.assertNotEqual((coord_wake.may_stop({'children': [card]}, [], 'child-b', tail) or ('',))[0], 'wait_until')

    def test_question_waiting_and_listed_item_are_not_woken(self):
        self.write(hear(T0 - 600, '窓口からです。余白の幅を窓口に確認してから進める'), call(T0 - 60, 'cli SEND-QUESTION'), say(T0, '尋ねておきました。'))
        self.assertEqual(self.due(T0 + 900), ([], []))  # 質問の返事待ち
        self.write(say(T0, '見本を置きました。'))
        self.state['todo'] = [{'id': 'item-a', 'child': 'child-b', 'revised_at': '2015-03-27 10:00'}]
        self.assertEqual(self.due(T0 + 900), ([], []))  # 本人の一覧にチケットがある

    def test_open_item_named_in_the_text_or_card_lets_the_child_stop(self):
        """窓口が書き起こしたチケットや、名前が替わる前の担当のチケットは child の欄で結べない。本文かカードに開いたチケットの id があれば止まってよい
        (閉じた担当の振り返り: 本文にチケットの id を書いても「出していない」と 2 回差し戻された)"""
        self.state['todo'] = [{'id': 'shelf-docs-a', 'child': 'old-name', 'revised_at': '2015-03-27 10:00'}]
        tail = {'text': '本人の答え待ち: shelf-docs-a。答えが来たら PR を立てる', 'role': 'assistant', 'at': T0, 'asked': 0, 'heard': 0, 'heard_text': '', 'background': 0}
        self.assertEqual(coord_wake.may_stop(self.state, [], 'child-b', tail)[0], 'listed')
        card = {'key': 'child-b', 'stage': '本人の答え待ち (shelf-docs-a)'}
        quiet = dict(tail, text='本人の答えを待つ')
        self.assertEqual(coord_wake.may_stop({**self.state, 'children': [card]}, [], 'child-b', quiet)[0], 'listed')
        # 答えたチケット・id の一部だけの一致・一覧に無い id は理由にしない
        answered = [{'question_id': 'shelf-docs-a', 'choices': ['作る'], 'at': '2015-03-27 11:00'}]
        self.assertIsNone(coord_wake.may_stop(self.state, answered, 'child-b', tail))
        self.assertIsNone(coord_wake.may_stop(self.state, [], 'child-b', dict(tail, text='本人の答え待ち: shelf-docs-a-2')))
        self.assertIsNone(coord_wake.may_stop(self.state, [], 'child-b', dict(tail, text='本人の答え待ち: other-item')))
        # 待ちと書いていない行で触れただけ・閉じたチケット・本人に見えない待ちのチケットも理由にしない
        self.assertIsNone(coord_wake.may_stop(self.state, [], 'child-b', dict(tail, text='shelf-docs-a は別の担当のチケット。次は表を作る')))
        closed = {**self.state, 'todo': [dict(self.state['todo'][0], status='done')]}
        self.assertIsNone(coord_wake.may_stop(closed, [], 'child-b', tail))
        hidden = {**self.state, 'todo': [], 'todo_waiting': [dict(self.state['todo'][0])]}
        self.assertIsNone(coord_wake.may_stop(hidden, [], 'child-b', tail))

    def test_waiting_for_a_coordinator_notice_with_its_message_id_lets_the_child_stop(self):
        """窓口が「済んだら通知する」と返した通知待ちは「waiting: 窓口 <受信箱の id> <何の通知>」で止まってよい。
        id はこのセッションに届いた連絡のもので、止まってから 6 時間まで。本人を含む欄・id か「知らせ」の無い欄は今までどおり (閉じた担当の振り返り)"""
        tail = {'role': 'assistant', 'at': T0, 'asked': 0, 'heard': 0, 'heard_text': '', 'background': 0, 'heard_ids': ['m_1a2b3c']}
        with mock.patch.object(coord_wake.runtime, 'pattern', side_effect=lambda k: r'm_[0-9a-f]{6}' if k == 'message_id_written' else None):
            ok = dict(tail, text='入れ替えの順を待つ。\nwaiting: 窓口 m_1a2b3c の入れ替えが済んだ通知')
            self.assertEqual(coord_wake.may_stop(self.state, [], 'child-b', ok, now_s=T0 + 60)[0], 'coord_notice')
            self.assertNotEqual((coord_wake.may_stop(self.state, [], 'child-b', ok, now_s=T0 + 7 * 3600) or ('',))[0], 'coord_notice')  # 6 時間を過ぎた
            self.assertNotEqual((coord_wake.may_stop(self.state, [], 'child-b', dict(ok, heard_ids=[]), now_s=T0) or ('',))[0], 'coord_notice')  # 届いていない id
            for text in ('waiting: 窓口の入れ替えが済んだ通知', 'waiting: 窓口 m_1a2b3c の判断', 'waiting: 本人 m_1a2b3c の答えを窓口が通知する',
                         'waiting: 窓口 m_1a2b3c から本人の答えの通知'):
                self.assertNotEqual((coord_wake.may_stop(self.state, [], 'child-b', dict(tail, text=text), now_s=T0) or ('',))[0], 'coord_notice', text)

    def test_coordinator_ack_does_not_answer_the_question(self):
        # 窓口が受け取っただけの返事 (内容を確認して一覧に出す、の型) は、開いている質問を閉じない
        ask = call(T0 - 120, 'cli SEND-QUESTION')
        ack = hear(T0 - 60, '窓口からです\nSubject: Re: child-b: 余白を利用者が選べるようにするか\n受け取りました。内容を確認して一覧に出します。\n[返事] x')
        self.write(ask, ack, say(T0, '尋ねておきました。'))
        self.assertEqual(self.due(T0 + 900), ([], []))
        answer = hear(T0 - 60, '窓口からです\nSubject: Re: child-b: 余白\n受けた。進めてよい。幅は 2 段階から選べるようにする\n[返事] x')
        self.write(ask, answer, say(T0, '了解です。余白の段階を足します。'))
        self.assertEqual([c for c, _ in self.due(T0 + 900)[0]], ['child-b'])
        # 返っていない質問の控え (dep-asks.json) にあれば、会話の記録に質問が見えなくても再開させない
        self.seen.clear()
        self.assertEqual(self.due(T0 + 900, asks=[{'child': 'child-b'}]), ([], []))

    def test_child_stopped_by_the_owner_is_not_woken_and_the_open_card_is_raised_once(self):
        # 本人の決定で止めた担当は再開させない。カードが開いたままなら 1 度だけ上げる
        self.write(hear(T0 - 300, '窓口からです。\n【本人の言葉】ラベルの件はここまでで十分\n【窓口の補足】作業はここでやめる。残した理由を書いてカードを閉じる'),
                   say(T0, '止めました。カードは窓口にお任せします。'))
        wake, up, forgot = self.due3(T0 + 900)
        self.assertEqual((wake, up, forgot), ([], [], ['child-b']))
        self.assertEqual(self.due3(T0 + 1500), ([], [], []))
        # 決まりごとを伝える文の中の やめる は、作業を止める指示に数えない
        self.seen.clear()
        self.write(hear(T0 - 300, '窓口からです。ラベルに日付を手で書くのはやめる決まりになった'), say(T0, '承知です。手書きの欄を外します。'))
        self.assertEqual([c for c, _ in self.due(T0 + 900)[0]], ['child-b'])

    def test_open_card_is_not_raised_without_the_owners_stop_word_or_with_a_pr(self):
        order = '\n【窓口の補足】作業はここでやめる。カードを閉じる'
        due = lambda **kw: coord_wake.wake_due(self.config, self.state, [], {}, T0 + 900, paths_of=lambda c: [self.path] if c == 'child-b' else [],
                                               ask=lambda p: '{"wake": false}', seen=self.seen, processes=[], **kw)[2]
        # 止める語が窓口の補足だけにある・本人の答えでなくチケットの題にある
        for owner in ('【本人の答え (原文のまま)】\n選択: 3 つ目の棚を足す', '【本人の答え (原文のまま)】\nチケット: 古い棚をやめるか\n選択: 足す', ''):
            self.write(hear(T0 - 300, '窓口からです。\n' + owner + order), say(T0, '止めました。'))
            self.assertEqual(due(), [], owner)
        # 本人が止めても、入れる前の PR があれば出さない。PR が無くなったら 1 度だけ出す
        self.write(hear(T0 - 300, '窓口からです。\n【本人の答え (原文のまま)】\nチケット: 棚を足すか\n選択: やめる' + order), say(T0, '止めました。'))
        self.assertEqual([due(has_pr=lambda c: True), due(has_pr=lambda c: False), due(has_pr=lambda c: False)], [[], ['child-b'], []])

    def test_coordinator_told_to_wait_is_not_woken_even_after_a_wake_notice(self):
        # 窓口が閉じずに待つ相手を指して返したら、再開の通知の後でも再開させない
        self.write(call(T0 - 600, 'cli SEND-QUESTION'),
                   hear(T0 - 300, '窓口からです\nSubject: Re: 見本の刷り出し\n閉じない。刷り出しのフォルダは本人に伝えた。このまま待って (待つ相手: 本人が見本を手に取ること)'),
                   hear(T0 - 200, 'ダッシュボードからの自動通知です (本人の指示ではありません)。\nCHILD-WAKE\n試しの再開の文。棚 3 の件で手が止まって 9 分'),
                   say(T0, '返事のとおり、本人が見本を手に取るまで待ちます。'))
        self.assertEqual(self.due(T0 + 900)[0], [])
        # 待つ相手を書いていない返事なら再開させる
        self.seen.clear()
        self.write(call(T0 - 600, 'cli SEND-QUESTION'), hear(T0 - 300, '窓口からです\nSubject: Re: 見本の刷り出し\n見た。刷り出しは足りている'), say(T0, '手を置きます。'))
        self.assertEqual([c for c, _ in self.due(T0 + 900)[0]], ['child-b'])

    def test_background_work_counts_until_it_reports_the_end(self):
        # 結果が background の呼び出しは、finished が届くまで待つ理由として数える
        self.write(call(T0 - 60, id_='bg'), result(T0 - 59, 'bg'), say(T0, 'バックグラウンドの作業が見本を刷っているところです。'))
        self.assertEqual(self.due(T0 + 900), ([], []))
        self.write(call(T0 - 60, id_='bg'), result(T0 - 59, 'bg'), say(T0, 'バックグラウンドの作業が見本を刷っているところです。'),
                   row(T0 + 600, 'user', finished=['bg']), say(T0 + 610, '刷り上げた。'))
        self.assertEqual([c for c, _ in self.due(T0 + 1500)[0]], ['child-b'])
        # background でない結果は待つ理由にしない
        self.seen.clear()
        self.write(call(T0 - 60, id_='fg'), result(T0 - 59, 'fg', background=False), say(T0, '刷りました。'))
        self.assertEqual([c for c, _ in self.due(T0 + 900)[0]], ['child-b'])

    def test_scheduled_wake_and_side_rows(self):
        p = self.path
        self.write(call(T0, self_wake=True), say(T0, '印刷機が空くまで手を置く'), row(T0 + 5, 'assistant', {'type': 'text', 'text': '脇の行'}, side=True))
        tail = coord_wake.transcript_tail(p)
        self.assertEqual((tail['scheduled'], tail['text'], tail['at']), (T0, '印刷機が空くまで手を置く', T0))

    def test_waiting_on_the_owner_without_a_question_is_woken_even_with_other_waits(self):
        # 本人の返事とほかの人の目通しの両方を待つと書いても、本人への質問が出ていなければ再開させる
        text = '残りは 2 件で、どちらも待ちです。\n- **本人の返事**: ラベルの角を丸くするか。ここで尋ねています。\n- **担当者 C の目通し**: 刷った見本の色味を見てもらう件。'
        self.write(hear(T0 - 600, '窓口からです。続けて'), say(T0, text))
        wake, _ = self.due(T0 + 300, judge='{"wake": false}')
        self.assertIn(f'{coord_wake.ask_kind()} で窓口に出す', wake[0][1])
        self.seen.clear()
        self.write(call(T0 - 60, 'cli SEND-QUESTION'), say(T0, text))
        self.assertEqual(self.due(T0 + 300), ([], []))  # 質問が出ていれば再開させない
        self.seen.clear()
        self.write(say(T0, text))
        self.state['todo'] = [{'id': 'item-a', 'child': 'child-b'}]
        self.assertEqual(self.due(T0 + 300), ([], []))  # 本人の一覧にチケットがあれば再開させない
        # バックグラウンドの作業が動いている間は再開させない (本人の決めが要るのは、その作業が済んでからの話)
        self.seen.clear()
        self.state['todo'] = []
        self.write(call(T0 - 60, id_='impl'), result(T0 - 59, 'impl'), say(T0, 'バックグラウンドの作業が見本を刷っています。配る前に、本人の決めが要ります。'))
        self.assertEqual(self.due(T0 + 300), ([], []))

    def test_waits_on_owner_wording(self):
        # 決まった答えを述べただけの文は、待ちの文と見ない
        self.assertFalse(coord_wake.waits_on_owner('本人の答えで紙は厚手と決まった。刷り機の空きを待っています。'))
        self.assertTrue(coord_wake.waits_on_owner('刷り増しは、本人の決めを聞いてからにします。'))
        # 打ち消した待ち・済んだ答え・かぎ括弧の中・別の行の待ちは数えない
        done = ('本人の答えを待っているものは無い。上の「本人の返事待ち」は書き損じでした。\n'
                '- 紙の件は、本人が 前の週の会で「厚手にする」と答えています。\n'
                '残る待ちは、監査役の 3 点の目通しのみです。')
        self.assertFalse(coord_wake.waits_on_owner(done))
        # 待つ語が別の行にしか無い説明は数えない
        self.assertFalse(coord_wake.waits_on_owner('本人の返事が短いと欄が空いて見える件を直しました。\n\n'
                                                   '残る待ちは、監査役の 3 点の目通しのみです。'))
        # 待ちを書いた見出しに続く箇条書きは、その見出しの内容として読む
        self.assertTrue(coord_wake.waits_on_owner('残りは 2 件で、どちらも待ちです。\n\n- **本人の返事**: ラベルの角を丸くするか\n- 担当者 C の目通し'))
        self.assertFalse(coord_wake.waits_on_owner('片付けたのは 2 点です。\n- 本人の返事の転記\n- 監査役の指摘の反映\n\n刷り機の空きを待っています。'))
        # 対照: 本人を待つ書き方は数える (どれも 1 文)
        for text in ('紙の厚みは本人の返事待ち。', '本人の承認が出たら刷り増しにかかります。', '色は本人が決めてから刷ります。', '角の形はあなたの判断が要ります。',
                     '本人の答え待ちが 2 点残っています。'):
            self.assertTrue(coord_wake.waits_on_owner(text), text)

    def test_closed_card_and_working_session_are_not_woken(self):
        self.write(say(T0, '見本を置きました。'))
        self.assertEqual(self.due(T0 + 900, live={'child-b': {'working': True}}), ([], []))
        self.state['children'][0]['phase'] = 'done'
        self.assertEqual(self.due(T0 + 900), ([], []))

    def test_own_running_work_keeps_it_busy(self):
        self.write(say(T0, '見本を置きました。'))
        # バックグラウンドの作業が書き出すファイルが新しい (アダプターの side_work_files)
        side = os.path.splitext(self.path)[0] + '.side'
        os.makedirs(side)
        with open(os.path.join(side, 'out'), 'w') as f:
            f.write('x')
        now = time.time()
        self.assertEqual(coord_wake.busy_reason('child-b', self.path, now), 'バックグラウンドの作業が動いている')
        os.utime(os.path.join(side, 'out'), (now - 900, now - 900))
        self.assertIsNone(coord_wake.busy_reason('child-b', self.path, now))
        # worktree で始まったばかりのプロセスは忙しさに数え、何時間も動くものは数えない
        test = (120, '/bin/sh -c cd /home/u/worktrees/shop/child-b && make check')
        self.assertIn('プロセス', coord_wake.busy_reason('child-b', self.path, now, [test]))
        self.assertIsNone(coord_wake.busy_reason('child-b', self.path, now, [(3 * 3600, test[1])]))
        self.assertIsNone(coord_wake.busy_reason('child-b', self.path, now, [(120, '/bin/sh -c cd /home/u/worktrees/shop/child-b-x && x')]))

    def test_long_commands_of_others_are_not_searched(self):
        """パスの形を探す時間はコマンドの長さの 2 乗で伸びる。担当の名前の無い長いコマンド 1 つで、監視の 1 周が何分も止まっていた"""
        self.write(say(T0, '見本を置きました。'))
        searched = []

        class Mark:
            def finditer(self, command):
                searched.append(command)
                return iter(())
        with mock.patch.object(coord_wake.re, 'compile', return_value=Mark()):
            coord_wake.busy_reason('child-b', self.path, time.time(), [(120, 'cut ' + '/x' * 9000), (120, 'cd /w/child-b')])
            # 名前のある長いコマンドも、名前を含む語だけに当てる。パスになりえない長さの語には当てない
            coord_wake.busy_reason('child-b', self.path, time.time(), [(120, 'cut ' + '/x' * 9000 + ' --dir=/w/child-b/out'), (120, 'echo child-b' + 'x' * 9000)])
        self.assertEqual(searched, ['/w/child-b', '/w/child-b/out'])

    def test_ci_wait_is_checked_with_the_code_host(self):
        self.write(say(T0, 'PR #321 の検査が終わったら刷り直しに移ります。'))
        self.assertEqual(self.due(T0 + 900, ci=lambda pr: True, judge='{"wake": true}'), ([], []))  # 検査がまだ動いていれば、モデルの判定に回さずに通す
        wake, _ = self.due(T0 + 900, ci=lambda pr: False)
        self.assertIn('#321', wake[0][1])

    def test_other_waits_are_judged_by_a_cheap_model_once(self):
        self.write(say(T0, '仕入れ係の目通しを待っています。'))
        calls = []
        ask = lambda prompt: calls.append(prompt) or '{"wake": true, "why": "仕入れ係に頼んだ記録が見当たらず、手を止めてよい訳が無い"}'  # noqa: E731
        wake, _, _ = coord_wake.wake_due(self.config, self.state, [], {}, T0 + 900, (), paths_of=lambda c: [self.path], ask=ask, seen=self.seen, processes=[])
        self.assertIn('仕入れ係', wake[0][1])
        coord_wake.wake_due(self.config, self.state, [], {}, T0 + 2000, (), paths_of=lambda c: [self.path], ask=ask, seen=self.seen, processes=[])
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.due(T0 + 900, judge='読めない返り'), ([], []))  # 判定の答えが読めなければ再開させない

    def test_at_most_twice_in_30_minutes_then_one_line_to_the_coordinator(self):
        self.write(say(T0, '見本を置きました。'))
        first, _ = self.due(T0 + 300)
        self.assertEqual(len(first), 1)
        self.assertEqual(self.due(T0 + 600), ([], []))  # 前に再開させて 10 分たっていない
        self.write(say(T0, '見本を置きました。'), hear(T0 + 400, 'ダッシュボードからの自動通知です'), say(T0 + 500, 'ローカルを見直します。'))
        second, _ = self.due(T0 + 900)
        self.assertEqual(len(second), 1)
        wake, up = self.due(T0 + 1500)
        self.assertEqual((wake, [c for c, _ in up]), ([], ['child-b']))
        self.assertEqual(self.due(T0 + 2100), ([], []))  # 上げるのは 1 度だけ
        # 待つ理由が見えたら、続けて再開させた数を 0 に戻す
        self.write(call(T0 + 2200, 'cli SEND-QUESTION'), say(T0 + 2210, '尋ねておきました。'))
        self.due(T0 + 2600)
        self.assertEqual(self.seen['children']['child-b']['streak'], 0)

    def test_sync_live_sends_directly_and_records_events(self):
        self.write(say(T0, '見本を置きました。'))
        sent, told = [], []
        dash = os.path.join(self.tmp.name, 'dash')
        os.makedirs(dash)
        events = os.path.join(dash, 'events.jsonl')
        with mock.patch.object(sync_live, 'DASH', dash), mock.patch.object(sync_live, 'ANSWERS', os.path.join(dash, 'answers.json')), \
                mock.patch.object(coord_events, 'EVENTS', events), mock.patch.object(coord_common, 'transcript_paths', lambda c, roots=None: [self.path] if c == 'child-b' else []):
            woke, up = sync_live.wake_children(self.config, self.state, {}, [], T0 + 300, send=lambda *a: sent.append(a) or True,
                                               notify=lambda *a: told.append(a), processes=[], agents={}, ps=[])
        self.assertEqual((woke, up, told), (['child-b'], [], []))
        self.assertEqual(sent[0][:2], ('child-b', 'CHILD-WAKE'))
        with open(events, encoding='utf-8') as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([(r['kind'], r['child'], r['verdict'], r['sent']) for r in rows], [('child_wake', 'child-b', 'wake', True)])
        self.assertNotIn('queue', rows[0])  # 窓口の順番待ちには積まない

    def test_parallel_session_is_raised_once_not_woken(self):
        # 同じ worktree の 2 つ目のセッションが 1 日以上止まったまま (一覧はアダプターが一般の形にしたもの)
        rows = [{'name': 'child-b', 'path': '/w/child-b', 'agents': [
                    {'sid': 's-0000000001', 'state': 'done', 'since_s': T0 - 31 * 3600, 'title': '値ラベルの桁区切りの見直し'},
                    {'sid': 's-0000000002', 'state': 'working', 'since_s': T0 - 60, 'title': ''}]},
                {'name': 'child-d', 'path': '/w/child-d', 'agents': [{'sid': 's-0000000003', 'state': 'done', 'since_s': 0, 'title': ''}]}]
        agents = coord_wake.worktree_agents(rows)
        self.config['children']['child-d'] = 'sid-d'
        got = coord_wake.parallel_due(self.config, T0, self.seen, paths_of=lambda c: [], agents=agents)
        self.assertEqual([(c, m) for c, _, m in got], [('child-b', 31 * 60)])
        self.assertIn('値ラベルの桁区切りの見直し', got[0][1])
        # 1 度出したら、分に丸めた値が変わる時刻 (T0 + 330 など) でも 2 度目は出さない
        for later in (T0 + 30, T0 + 300, T0 + 330, T0 + 3599):
            self.assertEqual(coord_wake.parallel_due(self.config, later, self.seen, paths_of=lambda c: [], agents=agents), [], later)
        # 閉じた 2 つ目は、会話の記録があっても上げない
        one = {'child-b': agents['child-b'][1:]}
        self.seen.clear()
        self.assertEqual(coord_wake.parallel_due(self.config, T0, self.seen, paths_of=lambda c: [], agents=one), [])
        # 止まって 30 分たたない 2 つ目・動いている 2 つ目は出さない
        busy = {'child-b': [dict(agents['child-b'][0], since_s=T0 - 600), agents['child-b'][1]]}
        self.assertEqual(coord_wake.parallel_due(self.config, T0, {}, paths_of=lambda c: [], agents=busy), [])

    def test_workspace_shape_is_raised_once(self):
        # worktree の崩れ 3 種 (マージ済みのブランチ・別のリポジトリにある孫の worktree ・2 つのセッション) を拾う。PR と既定のブランチは試しの関数が返す
        pane = {'sid': 's', 'state': 'done', 'since_s': 0, 'title': ''}
        rows = [{'name': 'child-a', 'path': '/w/repo-a/child-a', 'repo': 'repo-a', 'branch': 'fix/label-edge', 'id': 'i-a', 'agents': [pane, pane]},
                {'name': 'child-a-sub', 'path': '/w/repo-b/child-a-sub', 'repo': 'repo-b', 'parent_id': 'i-a', 'branch': 'x', 'agents': []},
                {'name': 'child-b', 'path': '/w/repo-a/child-b', 'repo': 'repo-a', 'branch': 'me/child-b', 'id': 'i-b', 'agents': [pane]},
                {'name': 'child-c', 'path': '/w/repo-b/child-c', 'repo': 'repo-b', 'branch': 'feat/child-c', 'id': 'i-c', 'agents': []}]
        calls = []

        def prs(path, branch):
            calls.append(path)
            return [{'number': 432, 'state': 'merged', 'base': 'main'}] if path.endswith(('child-a', 'child-c')) else [{'number': 1, 'state': 'open', 'base': 'trunk'}]
        config = {'children': {'child-a': 'a', 'child-b': 'b', 'child-c': 'c'}}

        def to_main(row, prs_, default_of):  # 試しのレイヤーの登録 WORKSPACE_SHAPE_CHECKS: 既定のブランチが main でないリポジトリで main 宛ての PR
            return ['main から切ったブランチ'] if any(p['base'] == 'main' for p in prs_) and default_of(row['path']) != 'main' else []
        with mock.patch.object(coord_wake, 'branch_prs', lambda path, branch, run: prs(path, branch)), \
                mock.patch.object(coord_wake, 'layer_hooks', lambda name: [to_main] if name == 'WORKSPACE_SHAPE_CHECKS' else []), \
                mock.patch.object(coord_wake, 'default_branch', lambda path, run: 'main' if 'repo-b' in path else 'trunk'):
            got = dict(coord_wake.shape_due(config, rows, T0, self.seen, lambda c: c in ('child-a', 'child-c')))
            self.assertEqual(sorted(got), ['child-a', 'child-c'])
            # レイヤーの登録は、 worktree の行・ブランチの PR・既定のブランチの引き方を受ける (既定のブランチが main の repo-b では足さない)
            self.assertNotIn('main から切ったブランチ', ' '.join(got['child-c']))
            self.assertIn('マージ済みのブランチ', ' '.join(got['child-c']))
            text = ' '.join(got['child-a'])
            for part in ('マージ済みのブランチ', 'main から切ったブランチ', '孫の worktree /w/repo-b/child-a-sub (別のリポジトリ repo-b)', 'セッションが 2 つ'):
                self.assertIn(part, text)
            self.assertEqual(sorted(calls), ['/w/repo-a/child-a', '/w/repo-b/child-c'])  # PR を読むのは手の空いた担当のブランチだけ
            self.assertEqual(coord_wake.shape_due(config, rows, T0 + 300, self.seen, lambda c: c in ('child-a', 'child-c')), [])  # 同じ崩れは 1 度だけ
            self.assertEqual(len(calls), 2)  # 一度読んだ PR は 6 時間のあいだ読み直さない
            # 閉じた担当 (phase done) のブランチがマージ済みなのは普通なので出さない
            self.assertEqual([c for c, _ in coord_wake.shape_due(config, rows, T0, {}, lambda c: c in ('child-a', 'child-c'), closed={'child-c'})], ['child-a'])

    def test_parallel_session_from_transcripts_when_sessions_cannot_be_read(self):
        other = os.path.join(self.tmp.name, '0000abcd.jsonl')
        with open(other, 'w', encoding='utf-8') as f:
            f.write(json.dumps(say(T0 - 5400, '値ラベルの試し刷りを渡しました。')) + '\n')
        self.write(say(T0 - 60, '値ラベルを刷っています。'))
        got = coord_wake.parallel_due({'children': {'child-b': 'x'}}, T0, {}, paths_of=lambda c: [self.path, other], agents=None)
        self.assertEqual(got, [('child-b', '会話記録 0000abcd', 90)])
        self.assertEqual(coord_wake.parallel_sessions('child-b', lambda c: [self.path, other], T0)[0][2], T0 - 5400)

    def test_child_states_counts_running_work_as_working(self):
        live = {'child-b': {'last_at_ms': (T0 - 3600) * 1000, 'last_text': '見本を置きました。'}}
        idle = coord_common.child_states(self.config, live, T0)
        self.assertEqual(idle['child-b']['state'], '手が空いて待っている')
        busy = coord_common.child_states(self.config, live, T0, busy=lambda c: '刷り機が動いている')
        self.assertEqual(busy['child-b']['state'], '作業中')

    def test_long_last_line_still_gives_the_last_message(self):
        # 最後の 1 行が 400 KB を超える記録でも、最後の行の送り手が読める
        self.write(say(T0, '見本を置きました。'), hear(T0 + 10, 'x' * 500_000))
        self.assertEqual(coord_common.tail_of_file(self.path)[0], 'user')

    def test_without_an_agent_layer_nothing_is_read(self):
        self.write(say(T0, '見本を置きました。'))
        with mock.patch.object(layers, 'impl', lambda kind: None):
            patch_all(self, REAL)  # インターフェースを本物に戻し、どのレイヤーのアダプターも無いものにする
            self.assertEqual(coord_wake.transcript_tail(self.path)['role'], None)
            self.assertIsNone(coord_wake.busy_reason('child-b', self.path, time.time()))
            self.assertEqual(coord_wake.worktree_agents({'x': 1}), {})


class OpenPr(unittest.TestCase):
    """カードの閉じ忘れを上げる前に見る、入れる前の PR"""

    def test_queued_open_or_unreadable_pr_counts(self):
        rows = [{'name': 'child-b', 'path': '/w/child-b', 'branch': 'shelf'}]
        with mock.patch.object(coord_wake, 'workspace_rows', lambda ps: rows), mock.patch.object(coord_wake, 'main_branches', lambda: ['trunk']):
            for prs, want in (([{'state': 'open'}], True), ([{'state': 'merged'}], False), ([], False), (None, True)):
                with mock.patch.object(coord_wake, 'branch_prs', lambda *a, prs=prs: prs):
                    self.assertIs(coord_wake.has_open_pr('child-b', {}, T0, {}), want, prs)
                    self.assertIs(coord_wake.has_open_pr('child-b', {}, T0, {}, queued={'child-b'}), True)
            self.assertIs(coord_wake.has_open_pr('child-b', None, T0, {}), True)  # 一覧が読めない


class StopOrderWording(unittest.TestCase):
    """質問の形の件名 (カードを閉じるか) と、打ち消しの本文 (閉じない) は、止める指示に数えない"""

    def test_question_subject_and_negation_are_not_a_stop_order(self):
        text = ('窓口からです\nSubject: Re: child-a: カードを閉じるか、別の棚も任せるか\n'
                '閉じない。棚 2 の値ラベルもこの担当に回すので、カードは本人の返事待ちの段階にした。')
        self.assertFalse(coord_wake.stop_order(text))
        with mock.patch.object(runtime, 'delivered_message', fake_delivered):
            self.assertFalse(coord_wake.stop_order('窓口からです\nSubject: Re: child-a: カードを閉じるか\n受領'))  # 件名は見ない

    def test_real_stop_order_still_counts(self):
        self.assertTrue(coord_wake.stop_order('本人の答え: 打ち切り。作業はここでやめる。カードを閉じる'))
        self.assertTrue(coord_wake.stop_order('値ラベルの束はすべて閉じてよい'))
        self.assertTrue(coord_wake.stop_order(f'数が多いので、この{layers.child_word()}を閉じる。先に控えを書く'))
        self.assertTrue(coord_wake.stop_order(f'この{layers.child_word()}は閉じてよい'))
        # 閉じてよいのがほかの物 (PR・タブ・要求) か、担当を閉じるときの手順の説明
        for text in ('まとめた元の PR 5 本は、入った後に閉じてよいです。', '開いたタブは閉じてよい。', '要求 r-7 は済み。閉じてよい。',
                     f'{layers.child_word()}を閉じるときの控えの置き場を直す', f'残りがあるまま{layers.child_word()}を閉じると、タスクが作られない'):
            self.assertFalse(coord_wake.stop_order(text), text)
        # 閉じてよいのは 1 件だけで、担当がまだほかの仕事を持っている
        self.assertFalse(coord_wake.stop_order('#654 の見本は受けた。これは閉じてよい。今持っているのは price-tag (本人の答え待ち)'))
        # 末尾に自動で添えられる記録の欄の文は読まない
        self.assertFalse(coord_wake.stop_order('受けた。\n\n【今の記録 (自動で添えた欄)】\n- 行 R7: 待ち / 作業はここでやめる / 進める人 窓口'))


class WaitingItemStopMessage(unittest.TestCase):
    """担当のチケットが todo_waiting (本人に見えない待ち) にあるとき、止める前の文は作り直して送るよう返す。
    本人の一覧に出ていないチケットには答えが来ないので、待っても進まない"""

    def setUp(self):
        tail = {'text': '値ラベルの下書きは 2 枚そろった。あとは本人の答え待ち', 'role': 'assistant', 'at': T0,
                'asked': 0, 'heard': 0, 'heard_text': '', 'background': 0}
        p = mock.patch.object(coord_wake, 'transcript_tail', lambda path: dict(tail))
        p.start()
        self.addCleanup(p.stop)
        self.state = {'children': [{'key': 'child-e', 'stage': '値ラベルと棚番の対応'}], 'todo': [], 'todo_drafts': [],
                      'todo_waiting': [{'id': 'item-a', 'child': 'child-e', 'title': '値ラベルと棚番の対応: 足す欄',
                                        'waiting_reason': '棚番の振り方を 3 案から 1 つに絞って出し直す'}]}

    def test_waiting_item_is_not_a_reason_to_stop_and_the_message_says_rework(self):
        msg = coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl')
        self.assertIsNotNone(msg)
        for s in ('item-a', '本人には見えていない', '1 つに絞って出し直す', coord_wake.ask_cmd()):
            self.assertIn(s, msg)

    def test_wait_on_the_coordinator_side_lets_it_stop(self):
        """待ちが窓口の側 (順番待ち・差し替え) にあるなら、止めてよい (文を返さない)"""
        for reason in ('作り直しは届いた。値ラベルの刷り直しの写真が窓口の撮り場の順番待ち',
                       '窓口が値ラベルの版をそのまま差し替える'):
            self.state['todo_waiting'][0]['waiting_reason'] = reason
            self.assertIsNone(coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl'), reason)

    def test_wait_outside_the_child_lets_it_stop(self):
        """監査役・スクリプトの直し・担当の側に作るものが無い待ちは、担当の外の待ちとして止めてよい (文を返さない)"""
        for reason in ('監査役の数え方の直し待ち (担当の側に作り直すものは無い)',
                       *(f'{w}の直しが入るまで待つ' for w in layers.scripts_words_read()), '窓口が値ラベルの束を戻す'):
            self.state['todo_waiting'][0]['waiting_reason'] = reason
            self.assertIsNone(coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl'), reason)

    def test_owner_comment_wait_still_asks_for_rework(self):
        self.state['todo_waiting'][0]['waiting_reason'] = '本人の書き込みで値ラベルの色を直すことになった: 直して'
        self.assertIn('item-a', coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl') or '')

    def test_one_child_side_wait_still_asks_for_rework(self):
        self.state['todo_waiting'].append({'id': 'item-b', 'child': 'child-e', 'title': '棚番の表', 'waiting_reason': '窓口の撮り場の順番待ち'})
        self.assertIn('item-a', coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl') or '')

    def test_other_childs_waiting_item_does_not_change_the_message(self):
        self.state['todo_waiting'][0]['child'] = 'child-f'
        msg = coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl')
        self.assertNotIn('item-a', msg or '')


class ContinueWhileWaiting(unittest.TestCase):
    """本人の答えを待つチケットが 1 枚あっても、その答えが要らないタスクが残っていれば止めない"""

    def setUp(self):
        self.tail = {'text': '下書きを出した', 'role': 'assistant', 'at': T0, 'asked': 0, 'heard': 0, 'heard_text': '', 'background': 0}
        p = mock.patch.object(coord_wake, 'transcript_tail', lambda path: dict(self.tail))
        p.start()
        self.addCleanup(p.stop)
        later = time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + 86400))
        self.row = lambda rid, **kw: {'id': rid, 'what': f'{rid} の作業', 'status': '', 'revisit_at': later, 'mover': {'kind': 'child', 'name': 'child-e'}, **kw}
        self.state = {'children': [{'key': 'child-e', 'stage': '組み立て'}], 'todo': [{'id': 'item-a', 'child': 'child-e', 'ledger_row': 'F-asked', 'title': '色を選ぶ'}],
                      'ledger': {'unassigned': [self.row('F-asked'), self.row('F-other')]}}

    def stop(self, text=None):
        return coord_wake.stop_reason(self.state, [], 'child-e', 'x.jsonl', final_text=text)

    def test_a_task_that_does_not_need_the_answer_is_named(self):
        msg = self.stop()
        self.assertIn('F-other', msg)
        self.assertNotIn('F-asked', msg)  # 答えを待つタスクは、続けるように言わない

    def test_nothing_left_lets_it_stop(self):
        self.state['ledger']['unassigned'].pop()
        self.assertIsNone(self.stop())
        self.state['ledger'] = {}
        self.assertIsNone(self.stop())

    def test_tasks_that_wait_for_something_else_are_not_named(self):
        rows = self.state['ledger']['unassigned']
        for kw in ({'blocked_by': [{'on': 'F-asked'}]}, {'pr': '12'}, {'mover': {'kind': 'child', 'name': 'child-f'}}, {'mover': {'kind': 'owner', 'name': 'item-a'}},
                   {'status': 'F-asked の後を待つ'}):
            rows[1] = self.row('F-other', **kw)
            self.assertIsNone(self.stop(), kw)
        self.state['ledger'] = {'on_hold': [self.row('F-other')]}
        self.assertIsNone(self.stop())

    def test_the_child_can_write_what_the_task_waits_for(self):
        self.assertIsNone(self.stop('残り\nF-other: 計測の終わり待ち'))
        self.assertIn('F-other', self.stop('F-other は半分できた\n色の答え待ち'))  # 同じ行に待つ物が無い
        self.assertIn('F-other', self.stop('F-other-2: 計測の終わり待ち'))  # 別の id
        self.state['children'][0]['next'] = 'F-other: 計測の終わり待ち'
        self.assertIsNone(self.stop())

    def test_a_task_reported_done_is_not_named_until_it_is_reopened(self):
        rows = self.state['ledger']['unassigned']
        rows[1]['mover']['handed_at'] = '2015-04-14 10:00'
        said = [('2015-04-14 11:00', 'F-other 済み: 画面で見た')]
        with mock.patch.object(coord_wake.coord_movers, 'child_said', lambda child, dash: said):
            self.assertIsNone(self.stop())
            rows[1]['reopened_at'] = '2015-04-14 12:00'  # 済みの後に指摘が足された
            self.assertIn('F-other', self.stop())
            rows[1].pop('reopened_at')
            said[:] = [('2015-04-14 09:00', 'F-other 済み: 前の分')]  # 持たせる前の報告
            self.assertIn('F-other', self.stop())
            said[:] = [('2015-04-14 11:00', 'F-other-2 済み: 別のタスク')]
            self.assertIn('F-other', self.stop())

    def test_a_question_to_the_coordinator_still_lets_it_stop(self):
        self.state['todo'] = []
        self.tail.update(asked=T0, text='尋ねた')
        self.assertIsNone(self.stop())


class Words(unittest.TestCase):
    def test_scheduled_wake_words(self):
        self.assertTrue(coord_wake.SCHEDULED_WAKE.search('待ち: 夕方の棚卸しに合わせて予約済み'))
        self.assertTrue(coord_wake.SCHEDULED_WAKE.search('正午に再開させる予約を入れた'))
        self.assertIsNone(coord_wake.SCHEDULED_WAKE.search('値ラベルの箱を開ける'))


class ScheduledWait(unittest.TestCase):
    """自分を再開させる予約を入れて止まった担当は、監視 (wake_reason) も再開させない (stop_reason と同じ扱い)。古すぎる予約は待ちにしない"""
    NOW = 1_800_000_000

    def test_watcher_does_not_wake_a_child_that_scheduled_itself(self):
        now = self.NOW
        tail = {'text': '値ラベルを数えた', 'role': 'assistant', 'at': now - 60, 'asked': 0, 'heard': 0, 'heard_text': '', 'background': 0, 'scheduled': now - 600}
        self.assertTrue(coord_wake.scheduled_wait(tail, '', now))
        self.assertIsNone(coord_wake.wake_reason({}, [], 'c', dict(tail, scheduled=coord_wake.time.time() - 600)))
        self.assertTrue(coord_wake.wake_reason({}, [], 'c', dict(tail, scheduled=None)))  # 予約が無ければ再開させる

    def test_card_mentioning_schedule_counts_while_fresh(self):
        tail = {'text': '一区切りついた', 'at': self.NOW - 60}
        self.assertTrue(coord_wake.scheduled_wait(tail, '週明けに起きる予約済み', self.NOW))
        self.assertFalse(coord_wake.scheduled_wait(tail, '棚番を振る', self.NOW))

    def test_old_schedule_is_not_a_wait_forever(self):
        old = self.NOW - coord_wake.SCHEDULED_TRUST_S - 1
        self.assertFalse(coord_wake.scheduled_wait({'text': '', 'at': old, 'scheduled': old}, '', self.NOW))
        self.assertFalse(coord_wake.scheduled_wait({'text': '夜の予約済み', 'at': old}, '', self.NOW))


class NoWaitStopMessage(unittest.TestCase):
    def test_no_wait_message_names_the_card_wait_until_way(self):
        """止まってよい道に、時刻まで待つカードの欄 (coord-report card wait-until) も並べる (書けば止まれるのに、文に無かった)"""
        msg = coord_wake.stop_reason({'children': [{'key': 'child-z', 'stage': '実装'}]}, [], 'child-z', 'x.jsonl') or ''
        self.assertIn('待ち先の無いまま', msg)
        self.assertIn('(d) 決まった時刻まで待つ', msg)
        self.assertIn('card wait-until', msg)


if __name__ == '__main__':
    unittest.main()
