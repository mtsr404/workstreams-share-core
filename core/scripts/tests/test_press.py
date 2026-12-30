"""押した物の番号と、押した時に見えていた内容 (coord_press): 送り直しで 2 重に受け取らない・内容が変わったチケットへの古い答えを受け取らない・
閉じたチケットや別の答えが届いたチケットを上書きしない。サーバーの本物の受け口に送って見る"""
import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_common  # noqa: E402
import coord_press as P  # noqa: E402
import test_chat_flags as flags  # noqa: E402  (クラスを直に読み込むと、向こうのテストがここでも流れる)

F = flags.F

A, B = 'a' * 40, 'b' * 40


def item(**kw):
    return {'id': 'item-a', 'title': '凡例の案', 'decide': '色を足すか', 'why': '2 色では足りない', 'options': [{'label': '足す'}], 'reply': '赤に直した', 'pr': '41', 'status': 'open', **kw}


class Base(unittest.TestCase):
    setUpClass, setUp0 = classmethod(flags.ServerTest.setUpClass.__func__), flags.ServerTest.setUp

    def setUp(self):
        self.setUp0()
        self.refused = os.path.join(os.path.dirname(self.state), 'refused.jsonl')
        for target, name, value in ((P, 'REFUSED', self.refused), (self.server, 'notify_answer', lambda *a, **k: None), (self.server, 'notify_coordinator', lambda *a, **k: False), (self.server, 'LOWERED', self.state + '.lowered'),
                                    (coord_common, 'PRIORITY', self.state + '.priority')):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.write(answers=[])
        self.put(item())

    def put(self, *todo, **kw):
        self.write(state={'todo': list(todo), 'questions': [], **kw})

    def write(self, state=None, answers=None):
        for path, value in ((self.state, state), (self.answers, answers)):
            if value is not None:
                coord_common.write_json_atomic(path, value)

    def rows(self):
        with open(self.answers) as f:
            return json.load(f)

    def shown(self):
        with urllib.request.urlopen(self.base + '/api/state', timeout=30) as r:
            return json.load(r)

    def send(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method='POST', headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def body(self, press='p-1', seen=None, **kw):
        seen = seen or self.shown()['state']['todo'][0]['press_seen']
        return {'question_id': 'item-a', 'choices': ['足す'], 'note': '', 'press': press, 'pressed_at': '2031-03-04 10:00:00', 'press_seen': seen, 'last_at': '', **kw}


class Answer(Base):
    def test_the_same_press_is_taken_once_even_at_the_same_time(self):
        body, got = self.body(), []
        threads = [threading.Thread(target=lambda: got.append(self.send('/api/answer', body))) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual({c for c, _ in got}, {200})
        self.assertEqual(sum(1 for _, r in got if r.get('dup')), 5)
        self.assertEqual([(a['question_id'], a['press']) for a in self.rows()], [('item-a', 'p-1')])

    def test_written_but_the_reply_was_cut(self):
        """サーバーが書いた後に返事だけが切れた時: 送り直しは受け取り済みと返り、答えは 1 件のまま"""
        body = json.dumps(self.body()).encode()
        s = socket.create_connection(('127.0.0.1', self.httpd.server_address[1]))
        s.sendall(b'POST /api/answer HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
        s.close()  # 返事を受け取らずに切る
        for _ in range(100):
            if self.rows():
                break
            time.sleep(0.05)
        self.assertEqual(self.send('/api/answer', json.loads(body)), (200, {'ok': True, 'dup': True}))
        self.assertEqual(len(self.rows()), 1)

    def test_changed_content_is_refused_and_told_on_the_item(self):
        seen = self.shown()['state']['todo'][0]['press_seen']
        for k, changed in enumerate(({'why': '3 色に変えた'}, {'options': [{'label': '足す', 'description': '黄'}]}, {'reply': '青に直した'}, {'pr': '42'}, {'how': '選ぶ'})):
            self.put(item(**changed))
            code, got = self.send('/api/answer', self.body(f'p-{k}', seen=seen))
            self.assertEqual((code, got['why'], got['error']), (409, 'changed', '押した後に内容が変わりました。見直してください'), changed)
        self.assertEqual(self.rows(), [])
        row = self.shown()['refused']['item-a']
        self.assertEqual((row['why'], row['said'], row['press']), ('changed', '足す', 'p-4'))
        # 見直して答えれば受け取り、理由は消える
        with mock.patch.object(self.server.time, 'strftime', return_value='2031-08-19 10:00:00'):
            self.assertEqual(self.send('/api/answer', self.body('p-new'))[0], 200)
        self.assertEqual(self.shown()['refused'], {})

    def test_a_told_refusal_leaves_when_the_item_is_closed_or_replied(self):
        """済んだチケットの通知が一覧の上に重なり続けないように。窓口へ渡した記録の無い物は、本人の言葉が消えないように残す"""
        at = '2031-08-19 10:00:00'
        s = time.mktime(time.strptime(at, '%Y-%m-%d %H:%M:%S')) + 60

        def left(told=False, answers=(), todo=(), why='changed'):
            if os.path.exists(self.refused):
                os.remove(self.refused)
            P.refuse(why, 'item-a', 'p-1', '青が見づらい', {}, now=at)
            if told:
                P.mark_told('p-1')
            return {k: r['text'] for k, r in P.refused(list(answers), {'todo': list(todo)}, now_s=s).items()}
        self.assertEqual(left(told=True), {})
        self.assertEqual(left(), {'item-a': P.LOST})
        self.assertEqual(left(why='closed'), {'item-a': P.WHY['closed']})
        self.assertEqual(left(told=True, todo=[item()]), {'item-a': P.WHY['changed']})
        self.assertEqual(left(told=True, todo=[item(reply_at='2031-08-19 09:59:59')]), {'item-a': P.WHY['changed']})
        self.assertEqual(left(told=True, todo=[item(reply_at='2031-08-19 10:00:30')]), {})
        for why in P.WHY:  # 後から本人が答えた物は、渡した記録が無くても消える
            self.assertEqual(left(answers=[{'question_id': 'item-a', 'at': '2031-08-19 10:00:30'}], why=why), {})
            self.assertEqual(len(left(answers=[{'question_id': 'item-a', 'at': '2031-08-19 09:00:00'}], why=why)), 1)

    def test_a_refused_answer_is_told_to_the_coordinator_once(self):
        """パソコンの画面で押した分。スマホの分は中継が渡すので、ここでは渡さない。渡せなければ記録を付けない"""
        got, ok = [], [True]
        seen = self.shown()['state']['todo'][0]['press_seen']
        self.put(item(why='3 色に変えた'))

        def press(name, **headers):
            body = json.dumps(self.body(name, seen=seen, note='青が見づらい')).encode()
            req = urllib.request.Request(self.base + '/api/answer', data=body, method='POST', headers={'Content-Type': 'application/json', **headers})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=30)
            e.exception.close()
            self.assertEqual(e.exception.code, 409)
            time.sleep(0.2)
            return [r['told'] for r in coord_common.read_jsonl(self.refused) if r.get('told')]
        with mock.patch.object(self.server, 'notify_coordinator', lambda s, b: got.append((s, b)) or ok[0]):
            self.assertEqual((press('p-1'), press('p-1')), (['p-1'], ['p-1']))
            self.assertEqual(len(got), 1)
            for text in ('item-a', '承認とみなさない', '足す / 青が見づらい'):
                self.assertIn(text, got[0][1])
            self.assertEqual((press('p-2', **{'X-Coord-From': 'phone'}), len(got)), (['p-1'], 1))
            ok[0] = False
            self.assertEqual((press('p-3'), len(got)), (['p-1'], 2))
        self.assertNotIn('一覧に残っている', P.tell_text('スマホ', 'item-a', '足す', 'closed'))

    def test_the_refusal_says_which_fields_changed(self):
        """断った理由を後から 1 つに絞れるように、違った欄を残す。図は、内容の並びが同じでファイルの時刻だけが動いたことが分かる"""
        fig = self.state + '.png'
        with open(fig, 'w') as f:
            f.write('x')
        os.utime(fig, (1000, 1000))
        base = {'images': [{'path': fig, 'caption': '凡例'}], 'pr_head': {'heads': {'41': A}}}
        self.put(item(**base))
        seen, want = self.shown()['state']['todo'][0]['press_seen'], []
        for k, (changed, fields) in enumerate((({f: ['別'] if f != 'images' else [{'path': fig, 'caption': '別'}]}, [f])
                                               for f in (*P.coord_item_checks.BODY_FIELDS, *P.SEEN_FIELDS))):
            self.put(item(**{**base, **changed}))
            self.assertEqual(self.send('/api/answer', self.body(f'p-{k}', seen=seen))[1]['why'], 'changed', fields)
            want.append(fields)
        self.put(item(**{**base, 'pr_head': {'heads': {'41': B}}}))
        self.send('/api/answer', self.body('p-head', seen=seen))
        self.put(item(**base))
        os.utime(fig, (2000, 2000))
        self.send('/api/answer', self.body('p-time', seen=seen))
        self.send('/api/answer', self.body('p-old', seen={k: v for k, v in seen.items() if k != 'parts'}))  # 欄ごとの指紋の無い、前の画面から
        self.assertEqual([r['fields'] for r in coord_common.read_jsonl(self.refused)], [*want, ['heads:41'], ['image_times'], None])

    def test_the_field_marks_do_not_decide(self):
        """欄ごとの指紋は記録のためだけ。違っていても、判定に使う指紋が同じなら受け取る"""
        body = self.body()
        body['press_seen']['parts'] = {'why': '違う'}
        self.assertEqual(self.send('/api/answer', body)[0], 200)

    def test_an_answer_to_the_old_commit_does_not_approve_the_new_one(self):
        self.put(item(pr_head={'heads': {'41': A}}))
        body = self.body()
        self.put(item(pr_head={'heads': {'41': B}}))
        self.assertEqual(self.send('/api/answer', body)[1]['why'], 'changed')
        self.put(item(pr_head={'heads': {'41': A}}))
        self.assertEqual(self.send('/api/answer', self.body('p-2'))[0], 200)

    def test_the_first_record_of_the_commit_is_not_a_change(self):
        """出した直後はコミットの記録がまだ無い。押した後に記録が入っただけなら受け取る"""
        body = self.body()
        self.put(item(pr_head={'heads': {'41': A}}))
        self.assertEqual(self.send('/api/answer', body)[0], 200)

    def test_an_answer_without_a_commit_record_says_so(self):
        """押した画面にコミットの記録がまだ無かった答えは、受け取った上でそう残し、窓口に見せる"""
        with mock.patch.object(P.coord_approved, 'asked_prs', lambda t: ['41'] if t.get('pr') == '41' else []):
            body = self.body()
            self.put(item(pr_head={'heads': {'41': A}}))
            self.assertEqual(self.send('/api/answer', body)[0], 200)
            self.assertEqual(self.send('/api/answer', self.body('p-2', last_at='2031-08-19 10:00:00'))[0], 200)  # 記録が入った後の画面から
        self.assertEqual([a.get('no_commit') for a in self.rows()], [['41'], None])
        self.assertIn('コミットの記録がまだ無かった (PR 41)', P.no_commit_note(self.rows()[0]))
        self.assertEqual(P.no_commit_note(self.rows()[1]), '')

    def test_marks_that_do_not_change_what_the_owner_sees(self):
        body = self.body()
        self.put(item(models=['x'], drafted_at='2031-03-04 09:00:00', priority='早く', edited_by_coord=['why']))
        self.assertEqual(self.send('/api/answer', body)[0], 200)

    def test_closed_item_or_another_answer_is_not_overwritten(self):
        body = self.body()
        self.put(questions=[item(status='closed')])
        self.assertEqual(self.send('/api/answer', body)[1]['why'], 'closed')
        self.put(item())
        self.write(answers=[{'question_id': 'item-a', 'choices': ['足さない'], 'note': '', 'at': '2031-03-04 10:00:05'}])
        self.assertEqual(self.send('/api/answer', self.body('p-3'))[1]['why'], 'answered')
        self.assertEqual([a['choices'] for a in self.rows()], [['足さない']])
        self.assertEqual(self.send('/api/answer', self.body('p-4', last_at='2031-03-04 10:00:05'))[0], 200)  # その答えを見た上で押した

    def test_old_page_without_the_fingerprint_works_as_before(self):
        self.assertEqual(self.send('/api/answer', {'question_id': 'item-a', 'choices': ['足す'], 'note': '', 'seen': ''})[0], 200)
        self.assertNotIn('press', self.rows()[0])


class FlagAndPriority(Base):
    def flag(self, press='p-f', **kw):
        return {'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer', 'press': press, 'press_seen': self.shown()['state']['todo'][0]['press_seen'], **kw}

    def test_flag_is_taken_once_even_after_it_was_answered(self):
        body = self.flag()
        self.assertTrue(self.send('/api/chat/flag', body)[1]['lowered'])
        fid = F.read_rows(self.flags)[0]['id']
        self.assertEqual(self.send('/api/chat/flag', body)[1]['how'], 'dup')
        F.close(fid)
        self.put(item(reply='黄を足した'))  # 答え直して一覧に戻った後に、遅れてもう 1 度届いた
        got = self.send('/api/chat/flag', body)[1]
        self.assertEqual((got['how'], got['lowered']), ('dup', False))
        self.assertEqual(len([r for r in F.read_rows(self.flags) if r.get('kind')]), 1)
        self.assertEqual([t['id'] for t in self.shown()['state']['todo']], ['item-a'])

    def test_note_is_taken_once(self):
        self.send('/api/chat/flag', self.flag())
        note = {'where': 'item', 'item_id': 'item-a', 'kind': 'not_answer', 'note': '色の話', 'press': 'p-n'}
        self.assertEqual([self.send('/api/chat/flag', note)[1]['how'] for _ in range(2)], ['note', 'dup'])

    def test_flag_on_a_rewritten_reply_is_refused(self):
        body = self.flag()
        self.put(item(reply='黄を足した'))
        self.assertEqual(self.send('/api/chat/flag', body)[1]['why'], 'changed')
        self.assertEqual(F.read_rows(self.flags), [])
        self.assertEqual(self.shown()['refused']['item-a']['said'], '答えになっていない')

    def test_late_priority_does_not_undo_a_newer_one(self):
        def press(level, at, key):
            return self.send('/api/priority', {'id': 'item-a', 'level': level, 'press': key, 'pressed_at': at})[0]
        now = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() + 5))
        self.assertEqual(press('high', now, 'p-1'), 200)
        self.assertEqual(press('low', '2015-03-04 10:00:00', 'p-0'), 200)
        self.assertEqual(self.shown()['priority']['item-a']['level'], 'high')


class ReadOnce(Base):
    def test_requests_right_after_a_write_share_one_read_and_never_get_the_old_list(self):
        reads, real = [], self.server.read_json

        def slow(path, default):
            if path == self.state:
                reads.append(1)
                time.sleep(0.2)
            return real(path, default)
        with mock.patch.object(self.server, 'read_json', side_effect=slow):
            for n in range(3):
                self.put(item(title=f'題 {n}'))
                reads.clear()
                got = []
                threads = [threading.Thread(target=lambda: got.append(self.server.read_json_unchanged(self.state, {})['todo'][0]['title'])) for _ in range(5)]
                for t in threads:
                    t.start()
                time.sleep(0.05)
                self.put(item(title=f'題 {n} の次'))  # 読んでいる途中で書き直された
                after = self.server.read_json_unchanged(self.state, {})['todo'][0]['title']
                for t in threads:
                    t.join()
                self.assertEqual(after, f'題 {n} の次')
                self.assertLessEqual(len(reads), 3)


if __name__ == '__main__':
    unittest.main()
