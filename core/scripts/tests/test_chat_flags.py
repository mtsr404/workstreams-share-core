"""窓口の返事の差し戻しのボタン (coord_chat_flags) のテスト。
窓口に伝える種類は、答えになっていない・違うものが入っている・返事が無いの 3 つ。
押すと本人の文とその時の返事の全文が窓口へ届き、窓口が chat-flag done で閉じるまで 15 分ごとに知らせ直す。返事を待つ組は 10 分で窓口に知らせる。
押した数は種類ごと・日ごとに統計のページへ出し、同じ種類が 1 日 3 回を超えたら朝の報告に出す"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_chat  # noqa: E402
import coord_chat_flags as F  # noqa: E402

T0 = time.mktime(time.strptime('2031-03-04 10:00:00', '%Y-%m-%d %H:%M:%S'))


def at(s):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(T0 + s))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'chat-flags.jsonl')

    def add(self, kind='not_answer', where='chat', s=0, **kw):
        args = dict(pair_at=at(-600), said='PR の動画はどこにある？', reply='確認しています', reply_at=at(-300)) if where == 'chat' else dict(item_id='item-a', title='凡例の案', said='これは違う', reply='直した')
        if kind == 'no_reply':
            args['reply'] = None
        args.update(kw)
        return F.add(kind, where, now_s=T0 + s, path=self.path, **args)


class AddTest(Base):
    def test_first_press_makes_a_flag_and_keeps_said_and_reply(self):
        f, how = self.add()
        self.assertEqual(how, 'new')
        self.assertEqual((f['said'], f['reply'], f['kind']), ('PR の動画はどこにある？', '確認しています', 'not_answer'))
        self.assertTrue(f['id'].startswith('cf-'))

    def test_pressing_again_does_not_make_a_second_flag(self):
        f1, _ = self.add()
        f2, how = self.add(s=5)
        self.assertEqual((f2['id'], how), (f1['id'], 'same'))
        self.assertEqual(len([f for f in F.merged(F.read_rows(self.path)).values() if not f["done"]]), 1)

    def test_note_after_press_is_added_to_the_same_flag(self):
        # スマホの中継は id を返さないので、一言は同じ組・同じ種類で送る
        f1, _ = self.add()
        f2, how = self.add(s=30, note='動画の場所を聞いている')
        self.assertEqual((f2['id'], how), (f1['id'], 'note'))
        self.assertEqual(F.merged(F.read_rows(self.path))[f1['id']]['notes'][0]['note'], '動画の場所を聞いている')

    def test_other_kind_on_same_pair_is_a_new_flag(self):
        self.add()
        _, how = self.add('wrong', s=5)
        self.assertEqual(how, 'new')

    def test_kind_must_match_whether_there_is_a_reply(self):
        with self.assertRaises(ValueError):
            self.add('no_reply', reply='返事あり')  # 返事のある組に「返事が無い」は押せない
        with self.assertRaises(ValueError):
            self.add('not_answer', reply=None)
        with self.assertRaises(ValueError):
            self.add('no_reply', where='item')
        with self.assertRaises(ValueError):
            self.add('bogus')

    def test_closed_flag_lets_the_owner_press_again(self):
        f1, _ = self.add()
        F.close(f1['id'], now_s=T0 + 60, path=self.path)
        f2, how = self.add(s=120)
        self.assertEqual(how, 'new')
        self.assertNotEqual(f1['id'], f2['id'])


class CloseAndViewTest(Base):
    def test_close_shows_answered_tag_with_answer_time(self):
        f, _ = self.add()
        F.close(f['id'], answer_at=at(400), now_s=T0 + 420, path=self.path)
        tag = F.view(self.path)['chat'][at(-600)][0]
        self.assertEqual((tag['done_at'], tag['answer_at'], tag['label']), (at(420), at(400), '答えになっていない'))

    def test_close_twice_or_unknown_is_refused(self):
        f, _ = self.add()
        F.close(f['id'], path=self.path)
        with self.assertRaises(ValueError):
            F.close(f['id'], path=self.path)
        with self.assertRaises(KeyError):
            F.close('cf-none', path=self.path)

    def test_item_flags_are_keyed_by_item(self):
        self.add(where='item')
        self.assertIn('item-a', F.view(self.path)['item'])

    def test_notice_carries_said_reply_note_and_how_to_close(self):
        f, _ = self.add(note='場所を聞いた')
        subject, body = F.notice(f)
        self.assertTrue(subject.startswith(f"CHAT-FLAG {f['id']}"))
        for part in ('PR の動画はどこにある？', '確認しています', '場所を聞いた', f"chat-flag done {f['id']}", '> PR の動画はどこにある？'):
            self.assertIn(part, body)


class RenotifyTest(Base):
    def test_renotify_after_15_minutes_until_closed_and_at_most_4_times(self):
        f, _ = self.add()
        self.assertEqual(F.due_renotify(T0 + 14 * 60, self.path), [])
        self.assertEqual([x['id'] for x in F.due_renotify(T0 + 15 * 60, self.path)], [f['id']])
        self.assertEqual(F.due_renotify(T0 + 20 * 60, self.path), [])  # 知らせてから 15 分たつまで出さない
        for k in range(2, 5):
            self.assertEqual(len(F.due_renotify(T0 + 15 * 60 * k, self.path)), 1)
        self.assertEqual(F.due_renotify(T0 + 15 * 60 * 6, self.path), [])  # 4 回で止める

    def test_closed_flag_is_not_renotified(self):
        f, _ = self.add()
        F.close(f['id'], path=self.path)
        self.assertEqual(F.due_renotify(T0 + 3600, self.path), [])


class CountTest(Base):
    def test_summary_counts_by_day_and_kind_and_median_minutes(self):
        f1, _ = self.add()
        f2, _ = self.add('wrong', s=10)
        self.add('no_reply', s=20, pair_at=at(-100))
        F.close(f1['id'], now_s=T0 + 600, path=self.path)
        F.close(f2['id'], now_s=T0 + 1210, path=self.path)
        sm = F.summary(T0 + 2000, path=self.path)
        self.assertEqual(sm['days'][at(0)[:10]], {'not_answer': 1, 'wrong': 1, 'no_reply': 1})
        self.assertEqual(sm['open'], 1)
        self.assertEqual(sm['median_fix_min'], 15.0)

    def test_report_line_only_when_a_kind_is_over_3_in_a_day(self):
        self.assertIsNone(F.report_line('2031-03-03', {'not_answer': 3, 'wrong': 1}))
        line = F.report_line('2031-03-03', {'not_answer': 4})
        self.assertIn('答えになっていない 4 回', line)
        self.assertIn('03/03', line)

    def test_day_counts(self):
        self.add()
        self.add('wrong')
        self.assertEqual(F.day_counts(at(0)[:10], self.path), {'not_answer': 1, 'wrong': 1})


class WaitingPairsTest(unittest.TestCase):
    def pair(self, s, reply=None):
        return {'at': at(s), 'said': '動画はどこ', 'reply': reply}

    def test_only_pairs_without_reply_between_10_minutes_and_6_hours(self):
        pairs = [self.pair(-5 * 60), self.pair(-11 * 60), self.pair(-12 * 60, reply='ある'), self.pair(-7 * 3600)]
        got = F.waiting_pairs(pairs, T0)
        self.assertEqual([p['at'] for p in got], [at(-11 * 60)])

    def test_told_and_flagged_pairs_are_skipped(self):
        pairs = [self.pair(-11 * 60), self.pair(-20 * 60)]
        self.assertEqual(F.waiting_pairs(pairs, T0, told={at(-11 * 60)}, flagged={at(-20 * 60)}), [])

    def test_quote_line_drops_the_source_head(self):
        _, body = F.wait_notice([{'at': at(-11 * 60), 'said': '【スマホから (本人)】\n動画はどこ', 'reply': None}], T0)
        self.assertIn('> 動画はどこ', body)
        self.assertNotIn('> 【', body)

    def test_wait_notice_gives_the_quote_line(self):
        subject, body = F.wait_notice([self.pair(-11 * 60)], T0)
        self.assertTrue(subject.startswith('CHAT-WAIT'))
        self.assertIn('> 動画はどこ', body)


class OwedTest(Base):
    """答え直しを求めた文の前の、まだ答えていない元のコメント"""
    ASK = '凡例は何色にするの？\n縮尺はどこに置く？\n題は短くできる？\n印刷もできるの？'

    def rows(self, *notes):
        return [{'question_id': 'item-a', 'choices': r[0] if r else [], 'note': n, 'at': at(s)} for s, n, *r in notes]

    def kinds(self, *notes, flags=()):
        return [(c['kind'], c['note']) for c in F.owed_comments('item-a', self.rows(*notes), flags)]

    def test_the_question_comes_with_the_words_that_send_the_reply_back(self):
        self.assertEqual(self.kinds((0, self.ASK), (750, '答えになっていない', ['コメント'])), [('question', self.ASK), ('again', '答えになっていない')])

    def test_sending_back_twice_goes_to_the_first_question(self):
        got = self.kinds((-900, '前の話？'), (0, self.ASK), (300, '答えになってないよ'), (600, '最初の質問に答えてください'))
        self.assertEqual(got, [('question', self.ASK), ('again', '答えになってないよ'), ('again', '最初の質問に答えてください')])

    def test_ordinary_comments_stay_alone(self):
        for note in ('青にして', '質問に答えられない人はどうする？', '回答の案が無い', 'AI が質問に答えた数も出して', '返事が無いときの色は？'):
            self.assertEqual(self.kinds((0, self.ASK), (300, note)), [], note)
        self.assertEqual(self.kinds((0, '答えになっていない')), [])

    def test_a_choice_in_between_ends_the_question(self):
        self.assertEqual(self.kinds((0, self.ASK), (100, '', ['足す']), (300, '答えになっていない')), [])
        self.assertEqual(self.kinds((0, self.ASK), (300, '答えになっていない', ['足す'])), [])

    def test_pressing_before_the_next_comment_keeps_the_question_until_it_is_answered(self):
        f, _ = self.add(where='item', s=100)
        self.assertEqual([k for k, _ in self.kinds((0, self.ASK), (300, '色の話だけでいい'), flags=[f])], ['question', 'again'])
        self.assertEqual(self.kinds((0, self.ASK), (300, '色の話だけでいい'), flags=[F.close(f['id'], now_s=T0 + 200, path=self.path)]), [])
        self.assertEqual([k for k, _ in self.kinds((0, self.ASK), (300, '色の話だけでいい'), flags=[F.close(f2['id'], now_s=T0 + 400, path=self.path) for f2 in [self.add(where='item', s=150)[0]]])], ['question', 'again'])

    def test_notice_carries_the_whole_question_every_time(self):
        asked = F.owed_comments('item-a', self.rows((0, self.ASK), (750, '答えになっていない')))
        self.add(where='item', said='答えになっていない', asked=asked, s=900)
        kept = list(F.merged(F.read_rows(self.path)).values())[0]
        for again in (False, True):
            body = F.notice(kept, again=again)[1]
            self.assertIn(f'元の質問 (原文、{at(0)[5:16]}): {self.ASK}', body)
            self.assertIn(f'答え直しを求める文 (原文、{at(750)[5:16]}): 答えになっていない', body)
            self.assertIn('元の質問・コメントの全部に答え直す', body)


def load_server():
    spec = importlib.util.spec_from_file_location('dashboard_server_flags', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    return server


class ServerTest(unittest.TestCase):
    """押した物を受ける道 /api/chat/flag: 本人の文と返事は画面から来た値でなくサーバーの記録から引き、窓口へ知らせる"""

    @classmethod
    def setUpClass(cls):
        cls.server = load_server()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        self.flags, self.state, self.answers = (os.path.join(d, x) for x in ('chat-flags.jsonl', 'state.json', 'answers.json'))
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-a', 'title': '凡例の案', 'reply': '赤に直した'}, {'id': 'item-b', 'title': '返事なし'}]}, f)
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-a', 'choices': [], 'note': '青にして', 'at': '2031-03-04 09:00:00'}], f)
        self.pairs = [{'at': '2031-03-04 09:50:00', 'said': '動画はどこ？', 'reply': '探しています', 'reply_at': '2031-03-04 09:51:00', 'reports': []},
                      {'at': '2031-03-04 09:55:00', 'said': '返事まだ？', 'reply': None, 'reply_at': None, 'reports': []}]
        self.sent = []
        for target, name, value in ((self.server, 'STATE', self.state), (self.server, 'ANSWERS', self.answers), (F, 'FLAGS', self.flags)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        for target, name, value in ((self.server.coord_chat, 'view', lambda **kw: {'pairs': self.pairs, 'total': 2}),
                                    (self.server, 'notify_coordinator', lambda s, b: self.sent.append((s, b))),
                                    (self.server, 'load_config', lambda: {'title': 't'})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), self.server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def post(self, body):
        req = urllib.request.Request(self.base + '/api/chat/flag', data=json.dumps(body).encode(), method='POST', headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def wait_sent(self, n):
        for _ in range(50):
            if len(self.sent) >= n:
                return
            time.sleep(0.05)

    def test_chat_flag_uses_the_reply_on_record_and_notifies(self):
        code, got = self.post({'where': 'chat', 'pair_at': '2031-03-04 09:50:00', 'kind': 'not_answer', 'reply': '画面の古い返事'})
        self.assertEqual((code, got['how']), (200, 'new'))
        self.wait_sent(1)
        self.assertIn('探しています', self.sent[0][1])
        self.assertNotIn('画面の古い返事', self.sent[0][1])
        self.assertIn('動画はどこ？', self.sent[0][1])

    def test_note_on_the_same_pair_is_sent_as_a_note(self):
        self.post({'where': 'chat', 'pair_at': '2031-03-04 09:55:00', 'kind': 'no_reply'})
        code, got = self.post({'where': 'chat', 'pair_at': '2031-03-04 09:55:00', 'kind': 'no_reply', 'note': '急ぎ'})
        self.assertEqual((code, got['how']), (200, 'note'))
        self.wait_sent(2)
        self.assertTrue(self.sent[1][0].startswith('CHAT-FLAG-NOTE'))

    def test_wrong_kind_or_unknown_pair_is_refused(self):
        self.assertEqual(self.post({'where': 'chat', 'pair_at': '2031-03-04 09:50:00', 'kind': 'no_reply'})[0], 400)
        self.assertEqual(self.post({'where': 'chat', 'pair_at': '2031-03-04 01:02:03', 'kind': 'wrong'})[0], 404)
        self.assertEqual(self.sent, [])

    def test_item_flag_takes_reply_and_latest_comment_from_records(self):
        code, _ = self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'wrong'})
        self.assertEqual(code, 200)
        self.wait_sent(1)
        body = self.sent[0][1]
        for part in ('凡例の案', '青にして', '赤に直した', 'todo edit item-a --field reply'):
            self.assertIn(part, body)
        self.assertEqual(self.post({'where': 'item', 'item_id': 'item-b', 'kind': 'wrong'})[0], 404)  # 返事の無いチケット

    def test_item_flag_and_state_carry_the_question_before_the_words_that_sent_it_back(self):
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-a', 'choices': [], 'note': '何色にするの？', 'at': '2031-03-04 09:00:00'},
                       {'question_id': 'item-a', 'choices': ['コメント'], 'note': '答えになっていない', 'at': '2031-03-04 09:12:00'}], f)
        with urllib.request.urlopen(self.base + '/api/state', timeout=30) as r:
            owed = json.load(r)['owed']
        self.assertEqual([(c['kind'], c['note']) for c in owed['item-a']], [('question', '何色にするの？'), ('again', '答えになっていない')])
        self.assertEqual(list(owed), ['item-a'])
        self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer'})
        self.wait_sent(1)
        self.assertIn('何色にするの？', self.sent[0][1])
        self.assertIn('答えになっていない', self.sent[0][1])

    def test_flags_are_shown_on_chat_and_state(self):
        self.post({'where': 'chat', 'pair_at': '2031-03-04 09:50:00', 'kind': 'wrong'})
        self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer'})
        with urllib.request.urlopen(self.base + '/api/chat', timeout=30) as r:
            chat = json.load(r)
        self.assertEqual(chat['flags']['2031-03-04 09:50:00'][0]['kind'], 'wrong')
        with urllib.request.urlopen(self.base + '/api/state', timeout=30) as r:
            st = json.load(r)
        self.assertEqual(st['item_flags']['item-a'][0]['kind'], 'not_answer')


    def lowered(self):
        with open(self.state) as f:
            st = json.load(f)
        return [t['id'] for t in st['todo']], {t['id']: t for t in st.get('todo_waiting') or []}

    def test_flag_takes_the_item_off_the_list_and_notes_go_to_the_reason(self):
        code, got = self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer'})
        self.assertEqual((code, got['lowered']), (200, True))
        shown, waiting = self.lowered()
        self.assertEqual(shown, ['item-b'])
        self.assertIn(got['id'], waiting['item-a']['waiting_reason'])
        self.assertEqual(waiting['item-a']['flag_wait']['place'], 1)
        self.wait_sent(1)
        self.assertIn('一覧の元の場所へ戻る', self.sent[0][1])
        self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer', 'note': '色の話をしている'})
        self.assertIn('色の話をしている', self.lowered()[1]['item-a']['waiting_reason'])
        with urllib.request.urlopen(self.base + '/api/state', timeout=30) as r:
            st = json.load(r)['state']
        self.assertEqual([t['id'] for t in st['todo']], ['item-b'])

    def test_chat_flags_and_items_already_answered_are_not_moved(self):
        self.assertFalse(self.post({'where': 'chat', 'pair_at': '2031-03-04 09:50:00', 'kind': 'not_answer'})[1]['lowered'])
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-a', 'choices': ['赤'], 'note': '', 'at': '2031-03-04 09:00:00'}], f)
        code, got = self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer'})
        self.assertEqual((code, got['lowered']), (200, False))
        self.assertEqual(self.lowered(), (['item-a', 'item-b'], {}))
        self.wait_sent(2)
        self.assertNotIn('一覧から下げてある', self.sent[1][1])

    def test_closed_item_is_not_moved(self):
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'questions': [{'id': 'item-a', 'title': '凡例の案', 'reply': '赤に直した', 'status': 'closed'}]}, f)
        self.assertFalse(self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'wrong'})[1]['lowered'])
        self.assertEqual(self.lowered(), ([], {}))

    def test_flag_is_kept_when_the_list_cannot_be_written(self):
        with mock.patch.object(F, 'lower_item', side_effect=OSError('x')):
            code, got = self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer'})
        self.assertEqual((code, got['lowered']), (200, False))
        self.wait_sent(1)
        self.assertEqual(len(F.read_rows(self.flags)), 1)


class LowerAndRestoreTest(Base):
    """差し戻したチケットを一覧から下げ、答え直したら元の場所へ戻す (コマンドは本物の coord.py を試しのフォルダで流す)"""

    def setUp(self):
        super().setUp()
        import coord
        self.coord = coord
        self.state, self.answers = os.path.join(self.dir, 'state.json'), os.path.join(self.dir, 'answers.json')
        self.write([self.item('item-x'), self.item('item-a'), self.item('item-y')])
        self.put([])
        for target, name, value in ((coord, 'STATE', self.state), (coord, 'ANSWERS', self.answers), (F, 'FLAGS', self.path)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def item(iid, **kw):
        return {'id': iid, 'title': f'{iid} の題', 'reply': '赤に直した', 'status': 'open', 'child': 'child-a', 'kind': 'question', **kw}

    def write(self, todo, **kw):
        with open(self.state, 'w') as f:
            json.dump({'todo': todo, 'questions': [], 'children': [], **kw}, f)

    def put(self, rows):
        with open(self.answers, 'w') as f:
            json.dump(rows, f)

    def read(self):
        with open(self.state) as f:
            return json.load(f)

    def press(self, kind='not_answer', s=0):
        flag, _ = self.add(kind, where='item', reply='赤に直した', s=s)
        st = self.read()
        with open(self.answers) as f:
            self.assertTrue(F.lower_item(st, flag, json.load(f)))
        self.write(st.pop('todo'), **{k: v for k, v in st.items() if k not in ('questions', 'children')})
        return flag['id']

    def rewrite(self, reply, **wait):
        st = self.read()
        t = st['todo_waiting'][0]
        t['reply'] = reply
        t['flag_wait'].update(wait)
        self.write(st.pop('todo'), todo_waiting=st['todo_waiting'])

    def done(self, fid):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                self.coord.chat_flag_cmd(argparse.Namespace(sub='done', id=fid, answer_at=None, note='', all=False))
            except SystemExit as e:
                return e.code or 0, out.getvalue() + err.getvalue()
        return 0, out.getvalue() + err.getvalue()

    def is_open(self, fid):
        return not F.merged(F.read_rows(self.path))[fid]['done']

    def test_done_puts_it_back_to_the_same_place(self):
        # 同じ担当の開いた質問が 2 つ一覧にあっても戻る
        fid = self.press()
        self.assertEqual([t['id'] for t in self.read()['todo']], ['item-x', 'item-y'])
        self.rewrite('凡例は 3 色です。赤は遅れ、青は予定どおりを表します。')
        code, out = self.done(fid)
        self.assertEqual(code, 0, out)
        self.assertIn('一覧へ戻した', out)
        st = self.read()
        self.assertEqual([t['id'] for t in st['todo']], ['item-x', 'item-a', 'item-y'])
        self.assertEqual(st['todo_waiting'], [])
        back = st['todo'][1]
        self.assertTrue(back['revised_at'])
        self.assertFalse({'flag_wait', 'waiting_since', 'waiting_reason'} & set(back))
        self.assertFalse(self.is_open(fid))

    def test_same_reply_or_progress_reply_stays_down_and_open(self):
        fid = self.press()
        for reply, why in (('赤に直した', '同じ文'), ('担当に確認させています', '作業中の通知')):
            self.rewrite(reply)
            code, out = self.done(fid)
            self.assertNotEqual(code, 0)
            self.assertIn(why, out)
            self.assertEqual([t['id'] for t in self.read()['todo']], ['item-x', 'item-y'])
            self.assertTrue(self.is_open(fid))
        self.rewrite('担当に確認させています', show=True)  # 窓口が答えだと言い切った返事
        self.assertEqual(self.done(fid)[0], 0)
        self.assertEqual(len(self.read()['todo']), 3)

    def test_two_flags_need_both_done(self):
        a, b = self.press(), self.press('wrong', s=5)
        self.rewrite('凡例は 3 色です。')
        self.assertIn('まだある', self.done(a)[1])
        self.assertEqual(len(self.read()['todo']), 2)
        self.assertIn('一覧へ戻した', self.done(b)[1])
        self.assertEqual(len(self.read()['todo']), 3)

    def test_choice_made_while_it_was_down_is_not_asked_again(self):
        fid = self.press()
        self.put([{'question_id': 'item-a', 'choices': ['赤'], 'note': '', 'at': at(60)}])
        self.rewrite('凡例は 3 色です。')
        self.assertIn('戻していない', self.done(fid)[1])
        st = self.read()
        self.assertEqual(([t['id'] for t in st['todo']], len(st['todo_waiting'])), (['item-x', 'item-y'], 1))
        self.assertFalse(self.is_open(fid))

    def test_item_closed_meanwhile_only_closes_the_flag(self):
        fid = self.press()
        self.write(self.read()['todo'])
        self.assertEqual(self.done(fid)[0], 0)
        self.assertEqual([t['id'] for t in self.read()['todo']], ['item-x', 'item-y'])
        self.assertFalse(self.is_open(fid))

    def test_item_revised_after_a_choice_can_be_lowered(self):
        self.write([self.item('item-a', revised_at=at(-100))])
        self.put([{'question_id': 'item-a', 'choices': ['赤'], 'note': '', 'at': at(-200)}])
        self.press()
        self.assertEqual(self.read()['todo'], [])

    def test_note_sent_after_done_goes_to_the_closed_flag(self):
        f, _ = self.add(where='item')
        F.close(f['id'], now_s=T0 + 60, path=self.path)
        late, how = self.add(where='item', s=61, note='書いていた一言')
        self.assertEqual((late['id'], how), (f['id'], 'note'))
        self.assertIn('閉じてある', F.note_notice(late, '書いていた一言')[1])
        self.assertFalse(F.lower_item(self.read(), late, []))


class CommandAndNoticeTest(Base):
    def test_chat_flag_done_takes_answer_time_from_the_pair(self):
        import coord
        f, _ = self.add()
        pairs = [{'at': at(-600), 'said': 'x', 'reply': '答え直した', 'reply_at': at(90)}]
        with mock.patch.object(F, 'FLAGS', self.path), mock.patch.object(coord_chat, 'view', lambda **kw: {'pairs': pairs}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            coord.chat_flag_cmd(argparse.Namespace(sub='done', id=f['id'], answer_at=None, note='', all=False))
        self.assertIn('答え直した', out.getvalue())
        self.assertEqual(F.merged(F.read_rows(self.path))[f['id']]['done']['answer_at'], at(90))

    def test_sync_notices_renotify_and_wait(self):
        import sync_notices
        self.add()
        subject, _ = sync_notices.chat_flag_notification(T0 + 16 * 60, path=self.path)
        self.assertTrue(subject.startswith('CHAT-FLAG-AGAIN'))
        self.assertIsNone(sync_notices.chat_flag_notification(T0 + 17 * 60, path=self.path))
        data = {'events': [[at(-15 * 60), 'owner', '返事まだ？']], 'files': {}}
        notified = {}
        with mock.patch.object(sync_notices.time, 'time', return_value=T0):
            got = sync_notices.chat_wait_notification(notified, T0, data=data, flags_path=self.path)
        self.assertTrue(got[0].startswith('CHAT-WAIT'))
        self.assertIsNone(sync_notices.chat_wait_notification(notified, T0 + 60, data=data, flags_path=self.path))  # 同じ組は 1 回

    def test_night_report_line(self):
        import coord_night
        lines = coord_night.summary_lines({'tidy': {'chat_flags': {'day': '2031-03-03', 'counts': {'wrong': 5}}}})
        self.assertTrue(any('違うものが入っている 5 回' in x for x in lines))
        lines = coord_night.summary_lines({'tidy': {'chat_flags': {'day': '2031-03-03', 'counts': {'wrong': 2}}}})
        self.assertFalse(any('差し戻した窓口の返事' in x for x in lines))


if __name__ == '__main__':
    unittest.main()
