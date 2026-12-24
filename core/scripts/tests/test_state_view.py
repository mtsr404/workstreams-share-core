"""/api/state が画面へ送る内容を絞るテスト: 閉じたチケットは数だけにし、開いたチケットからは画面で使わない確認の記録を外す。
閉じたチケットは /api/done が表の列と最後の答えだけで返す"""
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
DASHBOARD = os.path.join(TEMPLATE, 'dashboard')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakes import FakeLayers  # noqa: E402

spec = importlib.util.spec_from_file_location('dashboard_server_view', os.path.join(DASHBOARD, 'server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

BIG = 'x' * 20000


def sample_state():
    return {
        'updated_at': '2015-03-28 09:40',
        'summary': '週の表の直し',
        'todo': [{'id': 'item-open', 'title': '凡例の並べ方', 'task': 'kid-v', 'why': '色が多い', 'options': [{'label': '案 1'}],
                  'scenario_answers': BIG, 'coldread': {'text': BIG}, 'evidence': [BIG]}],
        'children': [{'key': 'kid-v', 'title': '担当 V'}],
        'ledger': {'unassigned': [{'id': 'L-a', 'what': '表を詰める'}]},
        'questions': [{'id': f'shut-{i}', 'title': f'済んだ質問 {i}', 'task': 'kid-v', 'closed_note': '済', 'why': BIG} for i in range(24)],
        'ledger_done': [{'id': f'old-{i}', 'what': BIG} for i in range(7)],
        'pending_rules': [{'what': BIG}],
        'scheduled_checks': [{'what': BIG}],
    }


def sample_answers():
    return ([{'question_id': f'shut-{i}', 'choices': ['案 1'], 'note': f'返し {i}', 'at': '2015-03-28 08:10'} for i in range(24)]
            + [{'question_id': 'item-open', 'choices': ['コメント'], 'note': '幅だけ先に', 'at': '2015-03-28 09:30'}])


class StateView(unittest.TestCase):
    def test_closed_items_and_unused_sections_are_not_sent(self):
        view, answers, total, done = server.state_view(sample_state(), sample_answers())
        # todo_waiting は題と待ちの理由に絞って渡す。本人がコメントしたチケットがいまどこにあるかを画面に出すため
        # ledger_health は一覧の頭の帯の途中と誤りの数 (サーバーが数えて足す)
        self.assertEqual(set(view), {'todo', 'children', 'ledger', 'updated_at', 'todo_waiting', 'ledger_health', 'task_gaps'})
        self.assertEqual(done, 24)
        self.assertEqual(total, 25)
        self.assertEqual([a['question_id'] for a in answers], ['item-open'])

    def test_open_item_keeps_what_the_page_shows_and_drops_check_records(self):
        view, *_ = server.state_view(sample_state(), sample_answers())
        item = view['todo'][0]
        self.assertEqual((item['id'], item['title'], item['why'], item['options']), ('item-open', '凡例の並べ方', '色が多い', [{'label': '案 1'}]))
        for k in ('scenario_answers', 'coldread', 'evidence'):
            self.assertNotIn(k, item)

    def test_source_state_is_not_changed(self):
        st = sample_state()
        server.state_view(st, sample_answers())
        self.assertIn('scenario_answers', st['todo'][0])
        self.assertEqual(len(st['questions']), 24)

    def test_view_is_much_smaller_than_state(self):
        st, ans = sample_state(), sample_answers()
        view, answers, *_ = server.state_view(st, ans)
        whole = len(json.dumps({'state': st, 'answers': ans}))
        self.assertLess(len(json.dumps({'state': view, 'answers': answers})) * 20, whole)

    def test_done_rows_carry_only_table_columns_and_last_answer(self):
        ans = sample_answers() + [{'question_id': 'shut-0', 'choices': ['案 2'], 'note': '幅を戻した', 'at': '2015-03-28 08:50'}]
        rows = server.done_rows(sample_state(), ans)
        self.assertEqual(len(rows), 24)
        self.assertEqual(set(rows[0]), set(server.DONE_KEYS) | {'answer'})
        self.assertEqual(rows[0]['answer'], {'choices': ['案 2'], 'note': '幅を戻した'})
        self.assertEqual(rows[1]['title'], '済んだ質問 1')

    def test_done_row_without_answer(self):
        st = sample_state()
        st['questions'].append({'id': 'item-bare', 'title': '答えの無い質問'})
        self.assertIsNone(server.done_rows(st, [])[-1]['answer'])

    def test_page_does_not_use_hidden_fields_or_dropped_sections(self):
        # 画面が読む欄まで送らないと、チケットが空で表示される。送らない欄の名前が画面のコードに無いことを見る
        page = open(os.path.join(DASHBOARD, 'index.html'), encoding='utf-8').read()
        for k in server.coord_common.HEAVY_ITEM_KEYS:
            self.assertNotRegex(page, rf'\b{re.escape(k)}\b', k)
        used = set(re.findall(r'\bstate\.([a-z_]+)', page))
        sent = set(server.STATE_VIEW_KEYS) | {'ledger_health', 'request_band'}  # ledger_health と request_band はサーバーが数えて足す
        self.assertLessEqual(used, sent, used - sent)


class ZoomFrames(unittest.TestCase):
    def test_only_dashboard_images_pass(self):
        self.assertEqual(server.clean_frames({'frames': [{'src': '/api/img?path=/a.png', 'caption': ' a\n b '}], 'at': 9}), ([{'src': '/api/img?path=/a.png', 'caption': 'a b'}], 0, ''))
        ok = {'frames': [{'src': '/api/img?path=/a.png'}]}
        self.assertEqual(server.clean_frames({**ok, 'item': 'item-r14'})[2], 'item-r14')
        for bad_item in ('a b', '../x', '"x', 'x' * 81, 3):
            self.assertEqual(server.clean_frames({**ok, 'item': bad_item})[2], '')
        for bad in ({}, [], {'frames': []}, {'frames': [{'src': 'https://example.com/a.png'}]}, {'frames': [{'src': 'file:///x'}]}, {'frames': ['x']}, {'frames': [{'src': '/api/img?x'}] * 101}):
            self.assertIsNone(server.clean_frames(bad))


class StateApi(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = {n: os.path.join(tmp.name, f) for n, f in (('STATE', 'state.json'), ('ANSWERS', 'answers.json'), ('LOWERED', 'lowered.json'), ('LIVE', 'live.json'))}
        json.dump(sample_state(), open(paths['STATE'], 'w'))
        json.dump(sample_answers(), open(paths['ANSWERS'], 'w'))
        for name, value in paths.items():
            p = mock.patch.object(server, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(server, 'load_config', return_value={'title': '表の窓口'})
        p.start()
        self.addCleanup(p.stop)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=60) as r:
            return json.load(r)

    def test_state_api_sends_counts_instead_of_closed_items(self):
        body = self.get('/api/state')
        self.assertNotIn('questions', body['state'])
        self.assertNotIn('ledger_done', body['state'])
        self.assertEqual((body['done_count'], body['answers_total']), (24, 25))
        self.assertEqual([a['question_id'] for a in body['answers']], ['item-open'])
        self.assertEqual(body['state']['todo'][0]['id'], 'item-open')

    def test_done_api_returns_closed_items_with_answers(self):
        rows = self.get('/api/done')['rows']
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows[5]['answer']['note'], '返し 5')
        self.assertNotIn('why', rows[5])


if __name__ == '__main__':
    unittest.main()
