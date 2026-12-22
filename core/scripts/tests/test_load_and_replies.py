"""監視の通知のうち 2 つを確認する (どちらも通知の仕方だけで、作業を止める検査ではない)。
1. PC の負荷: 15 分平均が目安を上回ったまま 30 分を超えたら、窓口へ 1 回だけ通知する。目安を下回ったら数え直す
2. 担当の報告の依頼: 報告より後に窓口が返事を送った担当 (coord.py send か実行環境の返事のコマンド) は、処理待ち (BUSY-DUE) に数えない。
   監視が自動で送った文は窓口の返事に数えない"""
import os
import sys
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord  # noqa: E402
import coord_busy  # noqa: E402
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402


class LoadAlert(unittest.TestCase):
    def test_high_for_30_minutes_tells_once_and_resets_when_low(self):
        n = {}
        t0 = 1_000_000.0
        self.assertIsNone(sync_live.load_alert(27.5, n, t0))
        self.assertIsNone(sync_live.load_alert(27.5, n, t0 + 28 * 60))
        key, subject, body = sync_live.load_alert(27.5, n, t0 + 33 * 60)
        self.assertEqual(key, 'load_high')
        self.assertTrue(subject.startswith('LOAD-HIGH 15 分平均 27.5'))
        self.assertIn('33 分続いている', body)
        n['load_high'] = t0 + 33 * 60  # 通知を送れたときに notify_host が書く送った時刻
        self.assertIsNone(sync_live.load_alert(26.0, n, t0 + 80 * 60))  # 下がるまで 1 回だけ
        self.assertIsNone(sync_live.load_alert(4.0, n, t0 + 81 * 60))
        self.assertEqual(n, {})  # 目安を下回ると送った時刻が消え、次に高くなったときはまた通知する

    def test_short_spike_is_silent(self):
        n = {}
        sync_live.load_alert(35.0, n, 0)
        sync_live.load_alert(2.0, n, 300)
        self.assertIsNone(sync_live.load_alert(35.0, n, 2100))  # 一度下がると、30 分は 0 から数える

    def test_threshold_is_a_layer_value(self):
        # 目安は PC のコアの数で変わるので、レイヤーの値 load15_high で替えられる
        with FakeLayers(machine={'layer.json': {'load15_high': 45}}):
            n = {}
            sync_live.load_alert(42.0, n, 0)
            self.assertIsNone(sync_live.load_alert(42.0, n, 33 * 60))
            sync_live.load_alert(48.0, n, 34 * 60)
            self.assertIsNotNone(sync_live.load_alert(48.0, n, 66 * 60))

    def test_host_alerts_carries_it_and_it_is_urgent(self):
        n = {'load_high_since': 0}
        alerts = sync_live.host_alerts(10 ** 12, 'ok', n, 2400, load15=22.5)
        self.assertEqual([a[0] for a in alerts], ['load_high'])
        self.assertTrue('LOAD-HIGH 15 分平均 22.5'.startswith(sync_live.urgent_subjects()))


def report(at, text):
    return {'at': at, 'text': text}


ASK = '注記を足した。窓口に頼むこと: 本人に見せる順を決めて'


class RepliesCloseReports(unittest.TestCase):
    def t(self, stamp):
        return time.mktime(time.strptime(stamp, '%Y-%m-%d %H:%M'))

    def test_reply_after_the_report_is_not_counted(self):
        unread = {'child-a': [report('2015-03-28 07:10', ASK)]}
        now = self.t('2015-03-28 08:00')
        self.assertEqual(len(coord_busy.overdue_reports(now, unread, {}, {}, replies={})), 1)
        self.assertEqual(coord_busy.overdue_reports(now, unread, {}, {}, replies={'child-a': self.t('2015-03-28 07:15')}), [])
        # 報告より前に送った返事は、その報告への返事に数えない
        self.assertEqual(len(coord_busy.overdue_reports(now, unread, {}, {}, replies={'child-a': self.t('2015-03-28 07:05')})), 1)

    def test_only_coordinator_replies_count(self):
        events = [{'kind': 'coord_send', 'child': 'child-a', 'at': '2015-03-28 07:15:01'},
                  {'kind': 'coord_send', 'child': 'child-a', 'at': '2015-03-28 07:35:01', 'auto': True},  # 監視の自動の送り
                  {'kind': 'coord_send', 'child': 'child-b', 'at': '2015-03-28 07:10:01', 'via': 'reply'},
                  {'kind': 'answer', 'child': 'child-a', 'at': '2015-03-28 07:40:01'}]
        got = coord_busy.last_coord_replies(events)
        self.assertEqual(got['child-a'], time.mktime(time.strptime('2015-03-28 07:15:01', '%Y-%m-%d %H:%M:%S')))
        self.assertIn('child-b', got)

    def test_deliver_marks_automatic_sends(self):
        added = []
        cfg = {'children': {'child-a': 'sess-a'}}
        with mock.patch.object(coord, 'load_config', return_value=cfg), mock.patch.object(coord, 'hold_if_gone', return_value=False), \
                mock.patch.object(coord.coord_common, 'hold_for_busy_child', return_value=False), \
                mock.patch.object(coord.coord_events, 'add', side_effect=lambda kind, **kw: added.append(kw)), \
                mock.patch.object(coord, 'chat_send', return_value=0), mock.patch.object(coord, 'read_json', return_value={}), \
                mock.patch.object(coord, 'remember_sent'), mock.patch.object(coord.coord_common, 'note_queued'):
            with mock.patch.dict(os.environ, {'COORD_AUTO_SEND': '1'}):
                coord.deliver('child-a', None, '自動の念押し')
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop('COORD_AUTO_SEND', None)
                coord.deliver('child-a', None, '窓口からの返し')
        self.assertEqual([a.get('auto') for a in added], [True, None])

    def test_send_adds_how_to_reply_under_the_header(self):
        """担当のセッションに打ち込む文には返す宛先が無いので、頭書きの次の行に返すコマンドを足す (閉じた担当の振り返り)"""
        import coord_relay_cmd
        header = coord.coord_common.COORD_HEADER
        how = {'reply_to_coord': 'msg send --to run:{run}'}
        fake = lambda k, **kw: how[k].replace('{run}', kw['run']) if k in how else f'<{k} のコマンド>'  # noqa: E731
        with mock.patch.object(coord_relay_cmd.runtime, 'cmd', side_effect=fake):
            body = coord_relay_cmd.with_reply_hint(coord.coord_common.with_coord_header('表を直して'), {'run_id': 'run-a'})
            self.assertEqual(body.splitlines(), [header, coord_relay_cmd.reply_line('msg send --to run:run-a'), '表を直して'])
            line = coord_relay_cmd.reply_line('msg send --to run:run-a')
            # 済み・進捗を送るコマンドで送らせない (フックが止める)。送るのは窓口に頼むことがある時だけ、無ければ coord-report (取り決めの 2 と同じ)
            self.assertIn('窓口に頼むことがあるときだけ msg send --to run:run-a', line)
            self.assertIn('scripts/coord-report', line)
            self.assertEqual(coord_relay_cmd.with_reply_hint(body, {'run_id': 'run-a'}), body)  # 2 回足さない
            self.assertEqual(coord_relay_cmd.with_reply_hint(f'\n{header}\n表', {'run_id': 'run-a'}).splitlines()[1:3],
                             [header, coord_relay_cmd.reply_line('msg send --to run:run-a')])  # 頭の空行の後の頭書きの下
            self.assertEqual(coord_relay_cmd.with_reply_hint(f'{header}\n表', {}), f'{header}\n表')  # 窓口の run が分からない
            self.assertEqual(coord_relay_cmd.with_reply_hint('表だけ', {'run_id': 'run-a'}), '表だけ')  # 頭書きで始まらない
        # 実行環境が返すコマンドを持たなければ足さない
        with mock.patch.object(coord_relay_cmd.runtime, 'cmd', side_effect=lambda k, **kw: f'<{k} のコマンド>'):
            self.assertEqual(coord_relay_cmd.with_reply_hint(f'{header}\n表', {'run_id': 'run-a'}), f'{header}\n表')

    def test_both_processes_set_the_flag(self):
        for f in ('sync_live.py', os.path.join('dashboard', 'server.py')):
            with open(os.path.join(TEMPLATE, f), encoding='utf-8') as fh:
                src = fh.read()
            main = src[src.index("if __name__ == '__main__':"):]
            self.assertIn("os.environ['COORD_AUTO_SEND'] = '1'", main, f)


if __name__ == '__main__':
    unittest.main()
