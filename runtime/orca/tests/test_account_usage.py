"""TOKEN-DUE の通知: アカウントごとに今日使った割合が目安を超えたら、1 日 1 回通知する。
目安 (1 日に 1 アカウントが使ってよい割合) はレイヤーの値 (どのレイヤーに置いてもよい) なので、ここでは試しの目安 40% を差す。
実行環境からの使用量の読み方とエージェントのプロセスの見分けは、それぞれのアダプターのテストで確認する"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import layers  # noqa: E402

ca = layers.module('runtime', 'coord_accounts')

DAY0 = time.mktime(time.strptime('2015-03-26', '%Y-%m-%d'))  # その日の 0 時
NOW = DAY0 + 11 * 3600
R1, R2 = 1_427_000_000_000, 1_427_600_000_000  # 週の区切り (ミリ秒。区切りが替わったかだけを見る)


def row(t, **w):
    return {'t': t, 'a': {f'{k}@example.com': {'w': v[0], 'r': v[1]} for k, v in w.items()}}


class UsedToday(unittest.TestCase):
    def test_counts_increase_since_the_reading_before_midnight(self):
        rows = [row(DAY0 - 900, a=(20, R1)), row(DAY0 + 300, a=(27, R1)), row(DAY0 + 5400, a=(41, R1)), row(NOW, a=(58, R1))]
        self.assertEqual(ca.used_today(rows, 'a@example.com', NOW), 38)

    def test_weekly_reset_counts_what_was_used_after_it(self):
        rows = [row(DAY0 - 300, a=(91, R1)), row(DAY0 + 1800, a=(97, R1)), row(DAY0 + 9000, a=(3, R2)), row(NOW, a=(17, R2))]
        self.assertEqual(ca.used_today(rows, 'a@example.com', NOW), 6 + 3 + 14)

    def test_without_earlier_reading_counts_from_first_today(self):
        self.assertEqual(ca.used_today([row(DAY0 + 900, a=(22, R1)), row(NOW, a=(29, R1))], 'a@example.com', NOW), 7)

    def test_no_reading_today_is_unknown(self):
        self.assertIsNone(ca.used_today([row(DAY0 - 900, a=(22, R1))], 'a@example.com', NOW))

    def test_record_keeps_three_days_and_skips_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'u.jsonl')
            ca.record([{'email': 'a@example.com', 'used_pct': 15, 'resets_ms': R1, 'error': None}], NOW - 4 * 86400, path)
            ca.record([{'email': 'a@example.com', 'used_pct': 18, 'resets_ms': R1, 'error': None},
                       {'email': 'c@example.com', 'used_pct': None, 'resets_ms': None, 'error': 'x'}], NOW, path)
            rows = ca.read_log(path)
        self.assertEqual([(r['t'], list(r['a'])) for r in rows], [(int(NOW), ['a@example.com'])])


class Notice(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(ca, 'daily_limit_pct', lambda: 40)
        p.start()
        self.addCleanup(p.stop)

    TOP = [('child-a', {'turns': 2300, 'avg_context': 275_000}), ('child-c', {'turns': 150, 'avg_context': 810_000})]

    def test_rings_once_a_day_for_accounts_over_half(self):
        rows = [{'email': 'a@example.com', 'today': 47, 'used_pct': 76, 'error': None},
                {'email': 'b@example.com', 'today': 9, 'used_pct': 25, 'error': None},
                {'email': 'c@example.com', 'today': None, 'used_pct': None, 'error': 'x'}]
        notified, calls = {}, []
        subject, body = ca.notification(rows, notified, NOW, lambda: calls.append(1) or self.TOP)
        self.assertEqual(subject, 'TOKEN-DUE 1 アカウント')
        self.assertIn('a@example.com: 今日 47% 使った (', body)
        self.assertIn('は今 76%)', body)
        self.assertIn('child-a: 2,300 応答・平均の文脈 28 万', body)
        self.assertNotIn('b@example.com', body)
        self.assertIsNone(ca.notification(rows, notified, NOW + 3600, lambda: self.TOP))  # 同じ日は 1 回
        self.assertIsNotNone(ca.notification(rows, notified, NOW + 86400, lambda: self.TOP))  # 日付が替われば、もう一度通知する
        self.assertEqual(len(calls), 1)

    def test_exactly_half_or_unknown_does_not_ring_and_does_not_read_sessions(self):
        rows = [{'email': 'a@example.com', 'today': 40, 'used_pct': 64, 'error': None}, {'email': 'c@example.com', 'today': None, 'used_pct': None, 'error': 'x'}]
        self.assertIsNone(ca.notification(rows, {}, NOW, lambda: self.fail('目安以下なのに上位を数えた')))

    def test_without_owner_target_never_rings(self):
        rows = [{'email': 'a@example.com', 'today': 83, 'used_pct': 90, 'error': None}]
        with mock.patch.object(ca, 'daily_limit_pct', lambda: None):
            self.assertIsNone(ca.notification(rows, {}, NOW, lambda: self.fail('目安以下なのに上位を数えた')))

    def test_top_sessions_by_today_read(self):
        def usage(name, now_s, window_s):
            self.assertEqual(window_s, 11 * 3600)  # 0 時から
            if name == 'broken':
                raise OSError('x')
            return {'read': {'p': 4, 'q': 11, 'r': 2, 's': 8}.get(name, 0), 'turns': 0 if name == 'idle' else 3, 'avg_context': 1}
        self.assertEqual([n for n, _ in ca.top_sessions(['p', 'q', 'r', 's', 'idle', 'broken'], NOW, usage)], ['q', 's', 'p'])


if __name__ == '__main__':
    unittest.main()
