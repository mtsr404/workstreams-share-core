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

    def test_flags_are_shown_on_chat_and_state(self):
        self.post({'where': 'chat', 'pair_at': '2031-03-04 09:50:00', 'kind': 'wrong'})
        self.post({'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer'})
        with urllib.request.urlopen(self.base + '/api/chat', timeout=30) as r:
            chat = json.load(r)
        self.assertEqual(chat['flags']['2031-03-04 09:50:00'][0]['kind'], 'wrong')
        with urllib.request.urlopen(self.base + '/api/state', timeout=30) as r:
            st = json.load(r)
        self.assertEqual(st['item_flags']['item-a'][0]['kind'], 'not_answer')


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
