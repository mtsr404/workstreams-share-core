"""押した物の番号と、押した時に見えていた内容 (coord_press): 送り直しで 2 重に受け取らない・本人の答えは必ず受け取り、
見ていた内容が今と違う時の選択は、承認・決定に数えずに窓口へ渡す。サーバーの本物の受け口に送って見る"""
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
import coord_ask_gates  # noqa: E402
import coord_common  # noqa: E402
import coord_owner_words  # noqa: E402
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
        self.refused, self.told = os.path.join(os.path.dirname(self.state), 'refused.jsonl'), []
        P._KEPT.clear()
        self.real_notify = self.server.notify_answer
        for target, name, value in ((P, 'REFUSED', self.refused), (P, 'SEEN_DIR', self.state + '.seen'), (self.server, 'notify_answer', lambda *a, **k: None), (self.server, 'notify_coordinator', lambda s, b, **k: self.told.append((s, b)) or True), (self.server, 'LOWERED', self.state + '.lowered'),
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

    def late(self, n=-1):
        return self.rows()[n].get('late') or {}

    def note(self, n=-1):
        rows = self.rows()
        return P.late_note(len(rows) + n if n < 0 else n, rows[n], coord_common.read_json(self.state, {}))

    def test_changed_content_is_taken_but_is_not_a_choice(self):
        """答えは必ず受け取る。選んだ物は choices に入れないので、承認・決定として読まれない"""
        seen = self.shown()['state']['todo'][0]['press_seen']
        for k, changed in enumerate(({'why': '3 色に変えた'}, {'options': [{'label': '足す', 'description': '黄'}]}, {'reply': '青に直した'}, {'pr': '42'}, {'how': '選ぶ'})):
            self.put(item(**changed))
            self.write(answers=[])
            self.assertEqual(self.send('/api/answer', self.body(f'p-{k}', seen=seen, note='青が見づらい'))[0], 200, changed)
            row = self.rows()[0]
            self.assertEqual((row['choices'], row['note'], row['late']['why'], row['late']['choices'], row['late']['fields']), (['コメント'], '青が見づらい', 'changed', ['足す'], list(changed)))
            self.assertEqual(row['body_hash'], coord_common.item_body_hash(item()))  # 見ていた内容の指紋
            self.assertFalse(coord_ask_gates.approves(row))
            self.assertFalse(coord_common.is_decided_answer(row))
            self.assertEqual([t['id'] for t in self.shown()['state']['todo']], [])  # 球は窓口の側。本人の一覧には残さない
        self.assertFalse(os.path.exists(self.refused))

    def test_a_choice_without_words_also_leaves_the_list(self):
        body = self.body()
        self.put(item(why='3 色に変えた'))
        self.send('/api/answer', body)
        waiting = coord_common.read_json(self.state, {})['todo_waiting']
        self.assertEqual([t['id'] for t in waiting], ['item-a'])
        self.assertIn('足す', waiting[0]['waiting_reason'])

    def test_the_coordinator_sees_what_the_owner_saw(self):
        body = self.body()
        self.put(item(why='3 色に変えた', pr_head={'heads': {'41': B}}))
        body['press_seen']['heads'] = {'41': A}
        self.send('/api/answer', body)
        for text in ('本人が選んだ物: 足す', '承認・決定に数えない', 'why: 見ていた「2 色では足りない」 → 今「3 色に変えた」', f'見ていた {A[:9]} → 今 {B[:9]}', 'answers adopt 0', '本人に同じ答えを求めない'):
            self.assertIn(text, self.note())
        with open(P.seen_path(self.late()['seen'])) as f:
            self.assertEqual(json.load(f)['why'], '2 色では足りない')
        row = self.rows()[0]
        self.assertIn('前の内容を見て選んだ', coord_common.relay_text('凡例', row, ''))
        self.assertIn('足す', coord_common.answer_line(0, row))
        self.assertIn('足す (前の内容を見て選んだ', coord_owner_words.answer_text(row))
        self.assertIsNone(coord_common.auto_relay_child({'id': 'item-a', 'kind': 'question', 'child': 'c'}, {**row, 'note': '青が'}, {'c': 's'}, []))

    def test_notice_carries_the_difference(self):
        body = self.body()
        self.put(item(why='3 色に変えた'))
        self.real_notify(0, {**self.body(seen=body['press_seen']), 'at': '2031-03-04 10:00:01', **P.late_entry('changed', body, coord_common.read_json(self.state, {}))})
        self.assertIn('今「3 色に変えた」', self.told[0][1])

    def adopt(self, seen=None, now=None, more=(), compared='本文の言い回しだけが違い、選ぶ物は同じ'):
        old, new = item(**(seen or {})), item(**(now or {'why': '2 色だと足りない'}))
        self.put(old)
        body = self.body()
        self.put(new)
        self.write(answers=[])
        self.send('/api/answer', body)
        rows = [*self.rows(), *more]
        errors = P.adopt_errors(rows[0], P.any_item(coord_common.read_json(self.state, {}), 'item-a'), rows, compared)
        return errors, rows[0]

    def test_adopt_only_when_the_choice_still_means_the_same(self):
        errors, row = self.adopt()
        self.assertEqual(errors, [])
        P.adopt(row, '本文の言い回しだけが違い、選ぶ物は同じ')
        self.assertEqual((row['choices'], P.picked_late(row)), (['足す'], ''))
        self.assertTrue(P.adopt_errors(row, item(), [row], '本文の言い回しだけが違う'))  # 2 回目
        for now in ({'decide': '色を減らすか'}, {'pr': '42'}, {'approval': ['plan']}, {'how': '選ぶ'}, {'options': [{'label': '足す', 'description': '黄'}]}, {'options': [{'label': '足さない'}]}):
            self.assertTrue(self.adopt(now=now)[0], now)
        heads = lambda sha: {'pr_head': {'heads': {'41': sha}}}  # noqa: E731
        self.assertEqual(self.adopt(heads(A), {**heads(A), 'why': '別'})[0], [])
        self.assertIn('コミット', self.adopt(heads(A), {**heads(B), 'why': '別'})[0][0])
        self.assertTrue(self.adopt(now={**heads(B), 'why': '別'})[0])  # 見ていた時にコミットの記録が無かった
        self.assertTrue(self.adopt(compared='同じ')[0])
        self.assertTrue(self.adopt(more=[{'question_id': 'item-a', 'choices': ['足さない'], 'at': '2031-03-04 10:00:05'}])[0])

    def test_adopt_needs_the_record_of_what_was_seen(self):
        body = self.body()
        self.put(item(why='別'))
        self.send('/api/answer', body)
        os.remove(P.seen_path(self.late()['seen']))
        row = self.rows()[0]
        self.assertIn('記録が無い', P.adopt_errors(row, item(why='別'), [row], '本文の言い回しだけが違う')[0])
        self.assertIsNone(P.seen_path({'stamp': '../../state'}))

    def test_it_says_which_fields_changed(self):
        """違った欄を残す。図は、内容の並びが同じでファイルの時刻だけが動いたことが分かる"""
        fig = self.state + '.png'
        with open(fig, 'w') as f:
            f.write('x')
        os.utime(fig, (1000, 1000))
        base = {'images': [{'path': fig, 'caption': '凡例'}], 'pr_head': {'heads': {'41': A}}}
        self.put(item(**base))
        seen, got, want = self.shown()['state']['todo'][0]['press_seen'], [], []

        def press(now, then=seen):
            self.put(item(**now))
            self.write(answers=[])
            self.send('/api/answer', self.body('p-1', seen=then))
            got.append(self.late()['fields'])
        for f in (*P.coord_item_checks.BODY_FIELDS, *P.SEEN_FIELDS):
            press({**base, f: ['別'] if f != 'images' else [{'path': fig, 'caption': '別'}]})
            want.append([f])
        press({**base, 'pr_head': {'heads': {'41': B}}})
        os.utime(fig, (2000, 2000))
        press(base)
        press(base, {k: v for k, v in seen.items() if k != 'parts'})  # 欄ごとの指紋の無い、前の画面から
        self.assertEqual(got, [*want, ['heads:41'], ['image_times'], []])

    def test_what_could_not_be_taken_is_logged(self):
        """受け取れなかった物は 0 件のはず。あれば数えられるように残す"""
        self.assertEqual(self.send('/api/answer', {'question_id': 'item-a', 'choices': [], 'note': ' '})[0], 400)
        self.assertEqual([(r['code'], r['item']) for r in coord_common.read_jsonl(self.refused)], [(400, 'item-a')])

    def test_the_field_marks_do_not_decide(self):
        """欄ごとの指紋は記録のためだけ。違っていても、判定に使う指紋が同じなら受け取る"""
        body = self.body()
        body['press_seen']['parts'] = {'why': '違う'}
        self.assertEqual(self.send('/api/answer', body)[0], 200)

    def test_an_answer_to_the_old_commit_does_not_approve_the_new_one(self):
        self.put(item(pr_head={'heads': {'41': A}}))
        body = self.body()
        self.put(item(pr_head={'heads': {'41': B}}))
        self.send('/api/answer', body)
        self.assertEqual((self.rows()[0]['choices'], self.late()['fields']), (['コメント'], ['heads:41']))
        self.write(answers=[])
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

    def test_closed_item_or_another_answer_is_taken_beside_it(self):
        body = self.body()
        self.put(questions=[item(status='closed')])
        self.send('/api/answer', body)
        self.assertEqual((self.late()['why'], self.rows()[0]['choices']), ('closed', ['コメント']))
        self.put(item())
        self.write(answers=[{'question_id': 'item-a', 'choices': ['足さない'], 'note': '', 'at': '2031-03-04 10:00:05'}])
        self.send('/api/answer', self.body('p-3'))
        self.assertEqual(([a['choices'] for a in self.rows()], self.late()['why']), ([['足さない'], ['コメント']], 'answered'))
        self.put(item())
        self.assertEqual(self.send('/api/answer', self.body('p-4', last_at='2031-03-04 10:00:05'))[0], 200)  # その答えを見た上で押した
        self.assertEqual(self.rows()[-1]['choices'], ['足す'])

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

    def test_flag_on_a_rewritten_reply_carries_the_reply_the_owner_saw(self):
        for now in (item(reply='黄を足した'), {k: v for k, v in item().items() if k != 'reply'}):
            self.put(item())
            body = self.flag('p-' + str(len(self.told)))
            self.put(now)
            self.told.clear()
            self.assertEqual(self.send('/api/chat/flag', body)[0], 200)
            time.sleep(0.2)
            self.assertIn('赤に直した', self.told[0][1])
            self.assertIn('見ていた間に', self.told[0][1])
            F.close(F.read_rows(self.flags)[-1]['id'])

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
