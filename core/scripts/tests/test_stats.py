"""統計のページ (stats.html) の数を積む coord_stats のテスト (トークンの消費量などの統計を表示する)"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_stats  # noqa: E402
import coord_tokens  # noqa: E402
from fakes import FakeLayers  # noqa: E402

CONFIG = {'run_id': 'run-a', 'coordinator_worktree': '/w/front-a/', 'children': {'child-a': 'sid-a', 'auditor-a': 'sid-b', 'fixer-a': 'sid-c'},
          'auditor': 'auditor-a', 'script_fixers': ['fixer-a'], 'token_due': {'avg_context': 250_000}}
NOW = time.mktime(time.strptime('2015-03-17 15:40', '%Y-%m-%d %H:%M'))


# 試しの実行環境: 受信箱の答えは {"messages": [一般の形のメッセージ]}。送り手は口の一般の形 session:<id>、窓口の受信箱は口の一般の形 run:<id>
# (本物の受信箱の読み方は実行環境のアダプターのテスト)
FAKE_RUNTIME = '''
import json
import subprocess


def inbox(where, limit, to=None, timeout=120, run=None):
    return json.loads((run or subprocess.run)(['fake-inbox', str(limit)], capture_output=True, text=True, timeout=timeout).stdout)['messages']
'''


def message(subject, sender, created, type_='status', to='run:run-a'):
    return {'subject': subject, 'from_handle': f'session:{sender}' if sender else 'session:unknown', 'type': type_, 'to_handle': to, 'created_at': created}


class Inbox(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(runtime={'impl': FAKE_RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def test_counts_by_hour_and_sender_kind(self):
        # 受信箱の時刻 (UTC) を、ローカルの時間の鍵にする。ローカルを UTC に決めて、置いた PC のタイムゾーンに依らない形で確認する
        with mock.patch.dict(os.environ, {'TZ': 'UTC'}):
            time.tzset()
            self.addCleanup(time.tzset)
            self._counts_by_hour_and_sender_kind()

    def _counts_by_hour_and_sender_kind(self):
        # 「ANSWER 」で始まる件名は本人の答え (ダッシュボードの server.py から届く)。送り手が担当に無いものは自動の通知。
        # 窓口の受信箱 (run:<id>) に宛てていないものは数えない
        rows = [message('ANSWER item-a', 'sid-z', '2015-03-17T06:00:01Z'),
                message('child-a: 凡例を足した', 'sid-a', '2015-03-17T06:00:02Z'),
                message('child-a: 色を 3 つにした', 'sid-a', '2015-03-17T06:00:03Z'),
                message('auditor-a: 見た', 'sid-b', '2015-03-17T06:00:04Z'),
                message('child-a: 軸の名前はどれ?', 'sid-a', '2015-03-17T07:00:01Z', 'question'),
                message('fixer-a: 並べ替えを直した', 'sid-c', '2015-03-17T07:00:02Z'),
                message('定時の通知', None, '2015-03-17T07:00:03Z'),
                message('別の窓口あて', 'sid-a', '2015-03-17T07:00:04Z', to='run:run-b'),
                message('担当あて', 'sid-a', '2015-03-17T07:00:05Z', to='session:sid-a')]
        run = mock.Mock(return_value=mock.Mock(stdout=json.dumps({'messages': rows})))
        counts = coord_stats.inbox_by_hour(CONFIG, run=run)
        self.assertEqual(counts, {'2015-03-17 06': {'owner_answer': 1, 'child_status': 2, 'auditor': 1},
                                  '2015-03-17 07': {'child_ask': 1, 'tool_child': 1, 'auto': 1}})

    def test_unreadable_inbox_is_none(self):
        self.assertIsNone(coord_stats.inbox_by_hour(CONFIG, run=mock.Mock(side_effect=OSError('実行環境の CLI が無い'))))
        with FakeLayers():  # 実行環境のアダプターが無ければ受信箱は無い
            self.assertIsNone(coord_stats.inbox_by_hour(CONFIG, run=mock.Mock(return_value=mock.Mock(stdout='{}'))))


class Update(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def by_hour(self, name, since_s, now_s):
        self.calls.append((name, time.strftime('%Y-%m-%d %H:%M', time.localtime(since_s))))
        return {'2015-03-17 15': {'read': 250, 'sub_read': 7, 'turns': 4, 'context': 90}}

    @staticmethod
    def usage_of(name, now_s):
        return {'read': 600 if name == 'child-a' else 0, 'turns': 5 if name == 'child-a' else 0, 'avg_context': 1, 'main_read': 0, 'subagents': []}

    def update(self, stats, now_s=NOW, inbox=None):
        return coord_stats.update(stats, CONFIG, now_s, by_hour=self.by_hour, usage_of=self.usage_of,
                                  inbox=lambda c: inbox if inbox is not None else {'2015-03-17 15': {'owner_answer': 3}})

    def test_first_run_goes_back_14_days_and_fills_hours(self):
        # 初回は 14 日の頭 (今日を含めて 14 日目の 0 時) から測る
        stats = self.update({})
        self.assertEqual({since for _, since in self.calls}, {'2015-03-04 00:00'})
        self.assertEqual([n for n, _ in self.calls], ['front-a', 'child-a', 'auditor-a', 'fixer-a'])
        hour = stats['hours']['2015-03-17 15']
        self.assertEqual(hour['inbox'], {'owner_answer': 3})
        self.assertEqual(hour['tokens']['child-a']['read'], 250)
        self.assertEqual([s['name'] for s in stats['sessions']], ['child-a'])  # 最後の 1 時間に動きのあったセッションに限る
        self.assertEqual(stats['coordinator'], 'front-a')
        self.assertEqual(stats['limits']['avg_context'], 250_000)  # config の閾値
        self.assertEqual(stats['updated_at'], '2015-03-17 15:40')

    def test_later_runs_remeasure_from_the_previous_hour(self):
        stats = self.update({})
        self.calls.clear()
        self.update(stats, NOW + 600)
        self.assertEqual({since for _, since in self.calls}, {'2015-03-17 14:00'})

    def test_old_hours_are_dropped_and_inbox_failure_keeps_counts(self):
        stats = {'hours': {'2015-02-27 11': {'inbox': {'owner_answer': 5}}, '2015-03-17 15': {'inbox': {'child_status': 6}}}, 'measured_at_s': NOW - 600, 'tokens_backfilled': True}
        stats = coord_stats.update(stats, CONFIG, NOW, by_hour=self.by_hour, usage_of=self.usage_of, inbox=lambda c: None)
        self.assertNotIn('2015-02-27 11', stats['hours'])
        self.assertEqual(stats['hours']['2015-03-17 15']['inbox'], {'child_status': 6})

    def test_stats_from_before_the_backfill_go_back_once(self):
        # 積み直しのフラグ (tokens_backfilled) が無い stats.json は、前の測りがあっても 1 度だけ 14 日の頭から測る
        self.update({'hours': {}, 'measured_at_s': NOW - 600})
        self.assertEqual({since for _, since in self.calls}, {'2015-03-04 00:00'})

    def test_one_unreadable_record_does_not_stop_the_rest(self):
        def by_hour(name, since_s, now_s):
            if name == 'child-a':
                raise OSError('読めない')
            return {'2015-03-17 15': {'read': 2, 'sub_read': 0, 'turns': 1, 'context': 2}}
        stats = coord_stats.update({}, CONFIG, NOW, by_hour=by_hour, usage_of=self.usage_of, inbox=lambda c: {})
        self.assertNotIn('child-a', stats['hours']['2015-03-17 15']['tokens'])
        self.assertIn('front-a', stats['hours']['2015-03-17 15']['tokens'])


class ServerStats(unittest.TestCase):
    def test_api_stats_returns_the_file_without_owner_names(self):
        spec = importlib.util.spec_from_file_location('coord_server_stats', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        handler = server.Handler.__new__(server.Handler)
        handler.path = '/api/stats'
        sent = {}
        handler._json = lambda code, body: sent.update(code=code, body=body)
        with mock.patch.object(server, 'read_json', return_value={'updated_at': 'x', 'sessions': []}), \
                mock.patch.object(server, 'replace_owner_names', side_effect=lambda x: {**x, 'replaced': True}):
            handler.do_GET()
        self.assertEqual(sent['code'], 200)
        self.assertTrue(sent['body']['replaced'])


if __name__ == '__main__':
    unittest.main()
