"""ダッシュボードの「議事録のトピック」のテスト: 議事録から拾ったトピックを本人が 1 行ずつ選ぶ画面の読み取り・押した結果・窓口への通知"""
import importlib.util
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
import coord_common  # noqa: E402
import coord_topics  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# チャットの呼び名はレイヤーの値 chat_name (どのレイヤーに置いてもよい)。ここは試しの呼び名「チャネル」
FAKE = FakeLayers(project={'layer.json': {'chat_name': 'チャネル'}})


def setUpModule():
    FAKE.__enter__()


def tearDownModule():
    FAKE.__exit__(None, None, None)


SAMPLE = """# 2015-04-15 のトピック (会議 2 本と チャネル 07:10:00〜20:10:00)

各行に、トピック・話した人・原文の時刻・出どころがある。
出どころの会議: 週次 = 週次の進み確認 10:30 / 在庫会 = 在庫表の作り直し 09:15

## 会議

1. 本人の質問: 締めの日を月末にそろえるか — 本人 / 週次 00:13:40・00:14:05
2. 在庫表の列の名前を短くする — Pさん / 在庫会 00:03:18
3. 倉庫の写真のフォルダを決めてほしい — Qさん / チャネル #倉庫 17:25:10
4. 棚卸しの手順書の版を上げる — 本人 / 在庫会 00:31:02〜00:34:50
5. 次の週次で予算の枠を話す — Rさん / 週次 00:40:11

## チャネル

6. 新しいラベルの見本が届いた — Sさん / #資材 13:20:44

## 出ていないもの

- Tさんの発注の締め切り
"""


class Parse(unittest.TestCase):
    def test_groups_by_meeting_in_time_order_and_chat_last(self):
        day = coord_topics.parse(SAMPLE, '2015-04-15')
        self.assertEqual(day['title'], '2015-04-15 のトピック (会議 2 本と チャネル 07:10:00〜20:10:00)')
        self.assertEqual([(g['name'], g['when'], [r['n'] for r in g['rows']]) for g in day['groups']],
                         [('在庫表の作り直し', '09:15', [2, 4]), ('週次の進み確認', '10:30', [1, 5]), ('チャネル', '', [3, 6])])
        self.assertEqual(day['missing'], ['Tさんの発注の締め切り'])

    def test_row_fields_and_owner_called_anata(self):
        rows = {r['n']: r for g in coord_topics.parse(SAMPLE, '2015-04-15')['groups'] for r in g['rows']}
        self.assertEqual(rows[1], {'id': '2015-04-15#1', 'n': 1, 'text': 'あなたの質問: 締めの日を月末にそろえるか', 'who': 'あなた', 'source': '00:13:40・00:14:05',
                                   'context': {}, 'context_missing': list(coord_topics.CONTEXT_PARTS)})  # 「文脈:」の行を持たない行は、4 つの部分が全部欠けになる
        self.assertEqual(rows[3]['source'], '#倉庫 17:25:10')  # 会議の節の チャネル の行は チャネル にまとめ、頭の「チャネル」は落とす


class Decide(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, 'topics')
        os.makedirs(self.dir)
        for name, text in (('2015-04-15.md', SAMPLE), ('2015-04-14.md', SAMPLE.replace('2015-04-15', '2015-04-14')), ('notes.md', '# x')):
            with open(os.path.join(self.dir, name), 'w') as f:
                f.write(text)
        self.cfg = {'topics_dir': self.dir}
        self.decisions = os.path.join(tmp.name, 'topic-decisions.json')
        self.comments = os.path.join(tmp.name, 'topic-comments.json')
        self.research = os.path.join(tmp.name, 'topic-research.json')
        self.replies = os.path.join(tmp.name, 'topic-replies.json')

    def view(self):
        return coord_topics.view(self.cfg, self.decisions, self.comments, self.research, self.replies)

    def rows(self):
        return {r['id']: r for d in self.view()['days'] for g in d['groups'] for r in g['rows']}

    def test_count_and_old_day_hidden_when_all_decided(self):
        v = self.view()
        self.assertEqual([d['date'] for d in v['days']], ['2015-04-15', '2015-04-14'])
        self.assertEqual(v['undecided'], 12)
        for n in range(1, 7):
            coord_topics.decide(self.cfg, f'2015-04-14#{n}', 'pass', self.decisions)
        v = self.view()
        self.assertEqual([d['date'] for d in v['days']], ['2015-04-15'])  # 全部の行を押し終えた前の日は一覧から消える
        self.assertEqual(v['undecided'], 6)

    def test_decide_undo_and_routed(self):
        before, found = coord_topics.decide(self.cfg, '2015-04-15#4', 'raise', self.decisions)
        self.assertIsNone(before)
        self.assertEqual(found[2]['text'], '棚卸しの手順書の版を上げる')
        coord_topics.routed('2015-04-15#4', '手順書の担当', self.decisions)
        d = self.rows()['2015-04-15#4']['decision']
        self.assertEqual((d['choice'], d['routed'], d['source']), ('raise', '手順書の担当', '在庫表の作り直し 00:31:02〜00:34:50'))
        before, _ = coord_topics.decide(self.cfg, '2015-04-15#4', None, self.decisions)
        self.assertEqual(before['choice'], 'raise')
        with self.assertRaises(KeyError):
            coord_topics.routed('2015-04-15#4', 'x', self.decisions)  # 押すのを取り消した行には、振り先を書けない
        with self.assertRaises(ValueError):
            coord_topics.decide(self.cfg, '2015-04-15#4', 'someday', self.decisions)
        with self.assertRaises(KeyError):
            coord_topics.decide(self.cfg, '2015-04-15#99', 'pass', self.decisions)

    def test_bundle_is_press_only_and_coordinator_routes_several(self):
        # 「後でまとめる」のボタンは印を付けるだけで、まとめ方と時期は窓口が決める。振り先は複数の行へ一度に書ける
        coord_topics.decide(self.cfg, '2015-04-15#2', 'bundle', self.decisions)
        coord_topics.decide(self.cfg, '2015-04-15#4', 'bundle', self.decisions)
        coord_topics.decide(self.cfg, '2015-04-15#6', 'pass', self.decisions)
        with self.assertRaises(KeyError):
            coord_topics.routed(['2015-04-15#2', '2015-04-15#6'], 'x', self.decisions, bundle='b')  # 窓口へ通知しないボタン (pass) を押した行には、振り先を書けない
        coord_topics.routed(['2015-04-15#2', '2015-04-15#4'], '手順書の担当', self.decisions, bundle='棚卸し')
        rows = self.rows()
        self.assertEqual({(rows[i]['decision']['bundle'], rows[i]['decision']['routed']) for i in ('2015-04-15#2', '2015-04-15#4')},
                         {('棚卸し', '手順書の担当')})

    def test_later_comes_back_at_nine(self):
        # later を押した行は次の朝 9 時まで未決の数に入らず、その時刻を過ぎると未決に戻る
        coord_topics.decide(self.cfg, '2015-04-15#1', 'later', self.decisions)
        with open(self.decisions) as f:
            data = json.load(f)
        self.assertEqual(data['2015-04-15#1']['until'], coord_topics.next_morning(time.localtime()))
        self.assertTrue(data['2015-04-15#1']['until'].endswith(f' {coord_common.morning_hour():02d}:00:00'))  # 既定の朝は 9 時ちょうど
        self.assertEqual(coord_common.morning_hour(), 9)
        self.assertEqual(self.rows()['2015-04-15#1']['decision']['choice'], 'later')
        self.assertEqual(self.view()['undecided'], 11)
        data['2015-04-15#1']['until'] = '2003-04-05 06:00:01'
        with open(self.decisions, 'w') as f:
            json.dump(data, f)
        self.assertIsNone(self.rows()['2015-04-15#1']['decision'])
        self.assertEqual(self.view()['undecided'], 12)

    def test_research_result_comes_back_to_the_row(self):
        coord_topics.decide(self.cfg, '2015-04-15#3', 'research', self.decisions)
        coord_topics.routed('2015-04-15#3', '倉庫の担当', self.decisions)
        self.assertEqual(self.rows()['2015-04-15#3']['decision']['routed'], '倉庫の担当')
        with self.assertRaises(KeyError):
            coord_topics.research_result('2015-04-15#2', '結果', decisions_path=self.decisions, research_path=self.research)  # research を押していない行には結果を書けない
        with self.assertRaises(ValueError):
            coord_topics.research_result('2015-04-15#3', ' ', decisions_path=self.decisions, research_path=self.research)
        coord_topics.research_result('2015-04-15#3', 'フォルダは来週の週次で決める', '倉庫の担当', self.decisions, self.research)
        row = self.rows()['2015-04-15#3']
        self.assertIsNone(row['decision'])  # 結果が届いたら、本人が読んでから改めて選ぶ
        self.assertEqual([(x['text'], x['by']) for x in row['research']], [('フォルダは来週の週次で決める', '倉庫の担当')])

    def test_comments_and_done_note(self):
        coord_topics.add_comment(self.cfg, '2015-04-15#1', '  在庫会でも出た話  ', self.comments)
        with self.assertRaises(ValueError):
            coord_topics.add_comment(self.cfg, '2015-04-15#1', ' ', self.comments)
        with self.assertRaises(KeyError):
            coord_topics.add_comment(self.cfg, '2015-04-15#99', 'x', self.comments)
        coord_topics.decide(self.cfg, '2015-04-15#6', 'done', self.decisions, extra={'note': 'あなたが朝に済ませた'})
        rows = self.rows()
        self.assertEqual([c['text'] for c in rows['2015-04-15#1']['comments']], ['在庫会でも出た話'])
        self.assertEqual(rows['2015-04-15#6']['decision']['note'], 'あなたが朝に済ませた')

    def test_skipped_section_is_read_but_not_numbered_rows(self):
        text = SAMPLE.replace('## 出ていないもの', '## トピックにしなかったもの\n\n- 天気の話 (本人)\n- 8. 外したが番号の残った行 — 誰 / チャネル 12:00:01\n\n## 出ていないもの')
        day = coord_topics.parse(text, '2015-04-15')
        self.assertEqual(day['skipped'], ['天気の話 (あなた)', '8. 外したが番号の残った行 — 誰 / チャネル 12:00:01'])
        self.assertNotIn(8, [r['n'] for g in day['groups'] for r in g['rows']])

    def test_default_dir_is_next_to_coordinator(self):
        # 議事録の担当の既定の名前はレイヤーの値 intake_steward (どのレイヤーに置いてもよい)。ここは試しの値を差す
        with mock.patch.object(coord_topics.layers, 'value', lambda k, d=None: 'intake' if k == 'intake_steward' else d):
            self.assertEqual(coord_topics.topics_dir({'coordinator_worktree': '/w/app/coord-main/'}), '/w/app/intake/.scratch/topics')
        self.assertEqual(coord_topics.topics_dir({'coordinator_worktree': '/w/p/coord-main', 'intake_steward': 'reader'}), '/w/p/reader/.scratch/topics')


class Server(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = os.path.join(tmp.name, 'topics')
        os.makedirs(folder)
        with open(os.path.join(folder, '2015-04-15.md'), 'w') as f:
            f.write(SAMPLE)
        spec = importlib.util.spec_from_file_location('dashboard_server_topics', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.sent = []
        for p in (mock.patch.object(self.server, 'load_config', return_value={'topics_dir': folder}),
                  mock.patch.object(coord_topics, 'DECISIONS', os.path.join(tmp.name, 'd.json')),
                  mock.patch.object(coord_topics, 'COMMENTS', os.path.join(tmp.name, 'c.json')),
                  mock.patch.object(coord_topics, 'RESEARCH', os.path.join(tmp.name, 'r.json')),
                  mock.patch.object(coord_topics, 'REPLIES', os.path.join(tmp.name, 'rp.json')),
                  mock.patch.object(self.server, 'notify_coordinator', side_effect=lambda s, b: self.sent.append((s, b)))):
            p.start()
            self.addCleanup(p.stop)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), self.server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def post(self, body, path='/api/topics/decide'):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def get(self):
        with urllib.request.urlopen(self.base + '/api/topics') as r:
            return json.load(r)

    def wait_sent(self, n):
        for _ in range(100):
            if len(self.sent) >= n:
                return
            threading.Event().wait(0.02)
        self.fail(f'送った数 {len(self.sent)} が {n} にならない')

    def test_raise_notifies_coordinator_once_and_undo_too(self):
        self.assertEqual(self.get()['undecided'], 6)
        self.assertEqual(self.post({'id': '2015-04-15#2', 'choice': 'raise'}), 200)
        self.wait_sent(1)
        self.assertEqual(self.sent[0][0], 'TOPIC-RAISE 4/15 のトピック 2')
        self.assertIn('在庫表の作り直し 00:03:18', self.sent[0][1])
        self.assertEqual(self.post({'id': '2015-04-15#2', 'choice': 'raise'}), 200)  # 同じボタンをもう一度押しても通知し直さない
        self.assertEqual(self.post({'id': '2015-04-15#2', 'choice': None}), 200)
        self.wait_sent(2)
        self.assertEqual([s for s, _ in self.sent], ['TOPIC-RAISE 4/15 のトピック 2', 'TOPIC-UNDO 4/15 のトピック 2'])
        for c in ('pass', 'later', 'done'):
            self.assertEqual(self.post({'id': '2015-04-15#3', 'choice': c}), 200)
        self.assertEqual(self.get()['undecided'], 5)
        self.assertEqual(len(self.sent), 2)  # pass・later・done の 3 つは窓口へ通知しない
        self.assertEqual(self.post({'id': '2015-04-15#3', 'choice': 'someday'}), 400)

    def test_doing_and_not_mine_close_the_row_without_notice(self):
        # doing と not_mine は押した扱いで未決の数から外れ、窓口へは通知しない
        self.assertEqual(self.get()['undecided'], 6)
        self.assertEqual(self.post({'id': '2015-04-15#2', 'choice': 'doing'}), 200)
        self.assertEqual(self.post({'id': '2015-04-15#3', 'choice': 'not_mine'}), 200)
        self.assertEqual(self.get()['undecided'], 4)
        rows = {r['id']: r for g in self.get()['days'][0]['groups'] for r in g['rows']}
        self.assertEqual(rows['2015-04-15#2']['decision']['choice'], 'doing')
        self.assertEqual(rows['2015-04-15#3']['decision']['choice'], 'not_mine')
        threading.Event().wait(0.2)
        self.assertEqual(self.sent, [])
        # 通知するボタン (raise) から切り替えたときは、取り消し (UNDO) を通知する
        self.assertEqual(self.post({'id': '2015-04-15#4', 'choice': 'raise'}), 200)
        self.assertEqual(self.post({'id': '2015-04-15#4', 'choice': 'doing'}), 200)
        self.wait_sent(2)
        self.assertEqual([s for s, _ in self.sent], ['TOPIC-RAISE 4/15 のトピック 4', 'TOPIC-UNDO 4/15 のトピック 4'])

    def test_include_research_bundle_go_to_coordinator(self):
        for i, c in ((1, 'include'), (3, 'research'), (4, 'bundle')):
            self.assertEqual(self.post({'id': f'2015-04-15#{i}', 'choice': c}), 200)
        self.wait_sent(3)
        self.assertEqual(sorted(s for s, _ in self.sent), ['TOPIC-BUNDLE 4/15 のトピック 4', 'TOPIC-INCLUDE 4/15 のトピック 1', 'TOPIC-RESEARCH 4/15 のトピック 3'])
        body = {s.split()[0]: b for s, b in self.sent}
        self.assertIn('窓口が選ぶ', body['TOPIC-INCLUDE'])
        self.assertIn('topics result 2015-04-15/3', body['TOPIC-RESEARCH'])
        self.assertIn('本人に名前や時を聞かない', body['TOPIC-BUNDLE'])

    def test_comment_alone_and_with_a_button(self):
        self.assertEqual(self.post({'id': '2015-04-15#1', 'comment': '在庫会でも出た話'}, '/api/topics/comment'), 200)
        self.assertEqual(self.post({'id': '2015-04-15#1', 'comment': '  '}, '/api/topics/comment'), 400)
        self.wait_sent(1)
        self.assertEqual(self.sent[0][0], 'TOPIC-COMMENT 4/15 のトピック 1')
        self.assertIn('本人のコメント (原文): 在庫会でも出た話', self.sent[0][1])
        # ボタンと同時のコメントはそのボタンの通知に付ける。通知しないボタン (pass) でも、コメントは COMMENT として通知する
        self.assertEqual(self.post({'id': '2015-04-15#2', 'choice': 'raise', 'comment': '週次で決める'}), 200)
        self.assertEqual(self.post({'id': '2015-04-15#3', 'choice': 'pass', 'comment': 'Pさんに任せた'}), 200)
        self.wait_sent(3)
        subjects = [s for s, _ in self.sent]
        self.assertIn('TOPIC-RAISE 4/15 のトピック 2', subjects)
        self.assertIn('TOPIC-COMMENT 4/15 のトピック 3', subjects)
        self.assertTrue(any('週次で決める' in b for s, b in self.sent if s.startswith('TOPIC-RAISE')))
        rows = {r['id']: r for g in self.get()['days'][0]['groups'] for r in g['rows']}
        self.assertEqual([c['text'] for c in rows['2015-04-15#2']['comments']], ['週次で決める'])


class TopicNumberAndWaiting(unittest.TestCase):
    """トピックの番号にシャープを使わない (PR の番号と紛れる)。
    本人がコメントして返事が無い行は、返事が来るまで畳む (本人は更新があった行だけを見る)"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = os.path.join(tmp.name, 'topics')
        os.makedirs(folder)
        with open(os.path.join(folder, '2015-04-15.md'), 'w') as f:
            f.write(SAMPLE)
        self.cfg = {'topics_dir': folder}
        self.paths = {k: os.path.join(tmp.name, f'{k}.json') for k in ('d', 'c', 'r', 'rp')}

    def rows(self):
        p = self.paths
        v = coord_topics.view(self.cfg, p['d'], p['c'], p['r'], p['rp'])
        return v, {r['id']: r for d in v['days'] for g in d['groups'] for r in g['rows']}

    def test_label_and_cli_id_have_no_sharp(self):
        self.assertEqual(coord_topics.label('2015-04-18#3'), '4/18 のトピック 3')
        self.assertEqual(coord_topics.cli_id('2015-04-18#3'), '2015-04-18/3')
        self.assertEqual(coord_topics.canonical_id('2015-04-18/3'), '2015-04-18#3')
        self.assertEqual(coord_topics.canonical_id('2015-04-18#3'), '2015-04-18#3')  # # でつないだ形の id もそのまま受ける
        _, rows = self.rows()
        self.assertEqual(rows['2015-04-15#3']['label'], '4/15 のトピック 3')

    def test_notices_show_label_and_slash_commands(self):
        found = coord_topics.find_row(self.cfg, '2015-04-15#3')
        for kind in ('raise', 'include', 'research', 'bundle', 'comment'):
            subject, body = coord_topics.notice(kind, '2015-04-15#3', found, '/c/coord.py', 'コメント')
            self.assertTrue(subject.endswith(' 4/15 のトピック 3'), subject)
            self.assertNotIn('2015-04-15#3', subject + body)
            self.assertNotRegex(subject + body.replace('#倉庫', ''), r'#\d')
        _, body = coord_topics.notice('comment', '2015-04-15#3', found, '/c/coord.py', 'x')
        self.assertIn('topics reply 2015-04-15/3', body)

    def test_comment_hides_row_until_reply_and_reply_brings_it_back(self):
        v, rows = self.rows()
        self.assertEqual(v['undecided'], 6)
        coord_topics.add_comment(self.cfg, '2015-04-15#1', '締めの日は誰が決める?', self.paths['c'])
        v, rows = self.rows()
        self.assertEqual(rows['2015-04-15#1']['waiting'], '返事待ち')
        self.assertEqual((v['undecided'], v['days'][0]['waiting']), (5, 1))
        time.sleep(1.1)  # コメントと返事の時刻は秒の単位で比べるので、1 秒あける
        coord_topics.reply(self.cfg, '2015-04-15#1', '経理の担当が決める', '窓口', self.paths['rp'])
        v, rows = self.rows()
        self.assertIsNone(rows['2015-04-15#1']['waiting'])
        self.assertEqual(rows['2015-04-15#1']['replies'][0]['text'], '経理の担当が決める')
        self.assertEqual(v['undecided'], 6)
        with self.assertRaises(ValueError):
            coord_topics.reply(self.cfg, '2015-04-15#1', ' ', '', self.paths['rp'])
        with self.assertRaises(KeyError):
            coord_topics.reply(self.cfg, '2015-04-15#99', 'x', '', self.paths['rp'])

    def test_pressed_rows_hide_until_result(self):
        coord_topics.decide(self.cfg, '2015-04-15#2', 'raise', self.paths['d'])
        coord_topics.decide(self.cfg, '2015-04-15#3', 'research', self.paths['d'])
        coord_topics.decide(self.cfg, '2015-04-15#6', 'pass', self.paths['d'])
        _, rows = self.rows()
        self.assertEqual((rows['2015-04-15#2']['waiting'], rows['2015-04-15#3']['waiting']), ('結果待ち', '結果待ち'))
        self.assertIsNone(rows['2015-04-15#6']['waiting'])  # pass は待つものが無い
        coord_topics.routed(['2015-04-15#2', '2015-04-15#3'], '倉庫の担当', self.paths['d'])
        _, rows = self.rows()
        self.assertIsNone(rows['2015-04-15#2']['waiting'])  # raise は振り先が決まれば待ちが終わる
        self.assertEqual(rows['2015-04-15#3']['waiting'], '結果待ち')  # research は結果の返事が来るまで待つ
        time.sleep(1.1)
        coord_topics.reply(self.cfg, '2015-04-15#3', '写真のフォルダを調査している途中', '窓口', self.paths['rp'])
        _, rows = self.rows()
        self.assertIsNone(rows['2015-04-15#3']['waiting'])  # 返事が来たので待ちが終わる

    def test_screen_shows_topics_in_threads_and_counts_unpressed_rows(self):
        # 議事録のトピックは話ごとのスレッドに出す (旧い 1 行ずつの画面は開く道が無いので消した)。切り替えのボタンには押していない行の数を出す
        with open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        self.assertNotIn('id="main-topics"', html)
        self.assertIn("document.getElementById('topics-badge').textContent = d.undecided || ''", html)
        self.assertIn("getElementById('main-threads').hidden = v !== 'topics'", html)
        self.assertIn('const thInMode = r => (r.counts || {}).topics > 0', html)


if __name__ == '__main__':
    unittest.main()
