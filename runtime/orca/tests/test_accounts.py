"""Orca のアダプターがアカウントの使用量 (accounts.list の答え) を読み、coord_accounts.read_accounts へ渡すまでを通しで確認する"""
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

impl = layers.impl('runtime')

R1 = 1_800_000_000_000  # 試しの区切りの時刻 (ミリ秒。作り物)


def snap(**weekly):
    """accounts.list の返りの試しの形。最初に渡した鍵のアカウントを、使っているアカウントにする"""
    def rl(v):
        if v is None:
            return {'weekly': None, 'status': 'error', 'error': 'Claude usage updates the next time Claude runs.'}
        return {'weekly': {'usedPercent': v, 'resetsAt': R1}}
    ids = list(weekly)
    return {'claude': {'activeAccountId': ids[0], 'accounts': [{'id': i, 'email': f'{i}@example.com'} for i in ids]},
            'rateLimits': {'claude': rl(weekly[ids[0]]), 'inactiveClaudeAccounts': [{'accountId': i, 'rateLimits': rl(weekly[i])} for i in ids[1:]]}}


def runner(payload):
    return lambda *a, **k: mock.Mock(stdout=payload if isinstance(payload, str) else json.dumps(payload))



class ReadAccounts(unittest.TestCase):
    def test_reads_active_and_inactive_and_marks_unavailable(self):
        accounts, error = ca.read_accounts(runner(snap(p=37, q=100, r=None)))
        self.assertIsNone(error)
        self.assertEqual([(x['email'], x['used_pct'], x['error'] is None) for x in accounts],
                         [('p@example.com', 37, True), ('q@example.com', 100, True), ('r@example.com', None, False)])
        self.assertIn('next time Claude runs', accounts[2]['error'])

    def test_broken_output_is_an_error_not_a_crash(self):
        self.assertEqual(ca.read_accounts(runner('not json'))[0], [])
        self.assertIn('読めない', ca.read_accounts(runner('not json'))[1])
        self.assertIn('読めない', ca.read_accounts(lambda *a, **k: (_ for _ in ()).throw(OSError('no runtime')))[1])


DAY0 = time.mktime(time.strptime('2015-04-09 00:00:01', '%Y-%m-%d %H:%M:%S'))
NOW = DAY0 + 14 * 3600


class UsageNotice(unittest.TestCase):
    """使用率の監視 (DUE_NOTICES) と統計の欄 (STATS_TILES)。コアの側は試しのアダプターで tests/test_account_usage.py が確認する"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(ca, 'ACCOUNT_LOG', os.path.join(tmp.name, 'u.jsonl')), mock.patch.object(ca, 'ACCOUNT_NOW', os.path.join(tmp.name, 'now.json')),
                  mock.patch.object(ca, 'daily_limit_pct', lambda: 50)):
            p.start()
            self.addCleanup(p.stop)

    def now_file(self):
        with open(ca.ACCOUNT_NOW) as f:
            return json.load(f)

    def test_registered(self):
        self.assertIn(impl.account_usage_notice, impl.DUE_NOTICES)
        self.assertIn(impl.stale_account_notice, impl.DUE_NOTICES)
        self.assertEqual(impl.account_usage_notice.receiver, 'auditor')
        self.assertIn(impl.account_tile, impl.STATS_TILES)

    def test_unreadable_usage_does_not_ring_and_is_shown(self):
        out = impl.account_usage_due({}, {}, NOW, read=lambda: ([], '実行環境からアカウントの使用量を読めない (TimeoutError)'),
                                     sessions_of=lambda names, now_s: self.fail('数を出す前にセッションの使用量を読みに行った'))
        self.assertIsNone(out)
        self.assertEqual(self.now_file()['error'], '実行環境からアカウントの使用量を読めない (TimeoutError)')
        tile = impl.account_tile({}, NOW)
        self.assertEqual((tile['cls'], tile['value']), ('over', '取れない'))
        self.assertIn('使用率が取れない', tile['note'])

    def test_over_half_rings_through_the_record(self):
        acc = lambda w: lambda: ([{'email': 'p@example.com', 'used_pct': w, 'resets_ms': R1, 'error': None}], None)  # noqa: E731
        notified = {}
        self.assertIsNone(impl.account_usage_due({}, notified, DAY0 - 300, read=acc(10)))  # 0 時より前の値
        self.assertIsNone(impl.account_usage_due({}, notified, DAY0 + 3600, read=acc(45)))  # 今日 35%
        out = impl.account_usage_due({}, notified, NOW, read=acc(72), sessions_of=lambda names, now_s: [])  # 今日 62%
        self.assertEqual(out[0], 'TOKEN-DUE 1 アカウント')
        self.assertEqual(self.now_file()['accounts'][0]['today'], 62)
        tile = impl.account_tile({}, NOW)
        self.assertEqual((tile['cls'], tile['label'], tile['value'], tile['unit']), ('over', '今日の使用率 (目安 50%)', '62', '%'))
        self.assertTrue(tile['note'].startswith('p 62% ('))

    def test_tile_reads_the_record_written_by_the_previous_version(self):
        """前の版の記録 (weekly だけで used_pct・window が無い) でも、注は「(<枠> 21%)」の形。None を出さない"""
        import agent
        window = agent.word('usage_window', '枠')
        old = {'at': '2015-04-30 10:00', 'error': None, 'limit_pct': 50,
               'accounts': [{'email': 'p@example.com', 'today': 7, 'weekly': 21, 'error': None},
                            {'email': 'q@example.com', 'today': None, 'weekly': None, 'error': 'x'}]}
        tile = impl.account_tile({}, NOW, now=old)
        self.assertEqual(tile['note'], f'p 7% ({window} 21%) ・ q 取れない ・ 2015-04-30 10:00 時点')
        new = {'at': '2015-04-30 10:00', 'limit_pct': 50, 'accounts': [{'email': 'p@example.com', 'today': 7, 'used_pct': 21, 'window': window}]}
        self.assertEqual(impl.account_tile({}, NOW, now=new)['note'], f'p 7% ({window} 21%) ・ 2015-04-30 10:00 時点')
        bare = {'at': '2015-04-30 10:00', 'accounts': [{'email': 'p@example.com', 'today': 7}]}
        self.assertNotIn('None', impl.account_tile({}, NOW, now=bare)['note'])

    def test_poll_every_ten_minutes(self):
        notified = {}
        with mock.patch.object(impl, 'account_usage_due', return_value=('TOKEN-DUE 1 アカウント', 'x')) as due:
            self.assertEqual(impl.account_usage_notice({}, notified, NOW)[0], 'TOKEN-DUE 1 アカウント')
            self.assertIsNone(impl.account_usage_notice({}, notified, NOW + 60))
            self.assertEqual(due.call_count, 1)


class StaleAccountNotice(unittest.TestCase):
    ACTIVE = '11111111-1111-4111-8111-111111111111'
    OLD = '22222222-2222-4222-8222-222222222222'

    def test_notifies_once_per_pid_and_again_after_restart(self):
        cfg, notified = {'children': {'worker-g': 's-worker-g'}}, {}
        old = [{'pid': '501', 'profile': self.OLD, 'session': 's-worker-g'}]
        first = impl.stale_account_notification(cfg, notified, self.ACTIVE, old)
        self.assertIn('STALE-ACCOUNT', first[0])
        self.assertIn('worker-g', first[1])
        self.assertIsNone(impl.stale_account_notification(cfg, notified, self.ACTIVE, old))
        self.assertIsNone(impl.stale_account_notification(cfg, notified, self.ACTIVE, []))  # 起動し直した
        again = impl.stale_account_notification(cfg, notified, self.ACTIVE, [{'pid': '502', 'profile': self.OLD, 'session': 's-worker-g'}])
        self.assertIsNotNone(again)


class StatsPage(unittest.TestCase):
    def test_page_draws_layer_tiles(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'stats.html'), encoding='utf-8') as f:
            html = f.read()
        self.assertIn('layerTiles()', html)


class StaleAccountChildren(unittest.TestCase):
    """実行環境がアカウントを替えた後も、前のアカウントのまま動いている担当を見つける"""
    ACTIVE = 'account-active-1'
    OLD = 'account-old-2'

    def procs(self):
        return [{'pid': '601', 'profile': self.OLD, 'session': 's-worker-g'}, {'pid': '602', 'profile': self.ACTIVE, 'session': 's-worker-h'},
                {'pid': '603', 'profile': self.OLD, 'session': 's-nobody'}]

    def test_finds_only_children_on_other_account(self):
        got = impl.stale_account_children({'worker-g': 's-worker-g', 'worker-h': 's-worker-h'}, self.ACTIVE, self.procs())
        self.assertEqual(got, [('worker-g', '601', self.OLD)])

    def test_unknown_active_reports_nothing(self):
        self.assertEqual(impl.stale_account_children({'worker-g': 's-worker-g'}, None, self.procs()), [])


if __name__ == '__main__':
    unittest.main()
