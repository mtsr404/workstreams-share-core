"""ダッシュボードの server.py を監視する sync_live.watch_server のテスト。
答えなくなった server.py は、画面を開いた人が気づく前に監視が再起動し、再起動が続くときは回数を区切って窓口へ通知する"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402
import sync_live  # noqa: E402


class WatchServer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (('SERVER_WATCH_LOG', os.path.join(tmp.name, 'server-watch.log')),):
            p = mock.patch.object(sync_live, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(sync_live, 'load_config', return_value={'port': 8123})
        p.start()
        self.addCleanup(p.stop)
        self.restarts = []

    def restart(self, **kw):
        self.restarts.append(kw.get('timeout'))
        return True, '起動した: server.py'

    def watch(self, state, now, ok, living=False, load=None):
        self.timeouts = getattr(self, 'timeouts', [])

        def probe(port, timeout):
            self.timeouts.append(timeout)
            return ok, 'HTTP 200' if ok else 'URLError no listener'
        busy = (lambda: coord_common.machine_busy(load=load, cpus=8)) if load is not None else (lambda: (False, 3.0))
        return sync_live.watch_server(state, now, probe=probe, alive=lambda: (4321, living), restart=self.restart, busy=busy, running=lambda: False)

    def test_restarts_after_two_misses_and_says_whether_it_hung(self):
        state = {}
        self.assertIsNone(self.watch(state, 0, False))  # 1 回だけの失敗は、起動し直している途中のこともあるので待つ
        subject, body = self.watch(state, 60, False)
        self.assertEqual(subject, 'SERVER-RESTARTED')
        self.assertIn('落ちた', body)
        self.assertEqual(len(self.restarts), 1)
        self.assertIsNone(self.watch(state, 120, True))
        self.watch(state, 180, False)
        subject, body = self.watch(state, 240, False, living=True)
        self.assertIn('ハング', body)
        with open(sync_live.SERVER_WATCH_LOG) as f:
            self.assertEqual(len(f.readlines()), 2)

    def test_stops_restarting_when_it_keeps_dying(self):
        state = {}
        for i in range(3):
            self.watch(state, i * 120, False)
            self.watch(state, i * 120 + 60, False)
        subject, body = (self.watch(state, 400, False) or self.watch(state, 460, False))
        self.assertEqual(subject, 'SERVER-DOWN')
        self.assertEqual(len(self.restarts), 3)

    def test_down_after_the_cap_is_told_once_until_it_answers(self):
        """再起動の上限に達した後は、SERVER-DOWN を 1 度だけ出し、server.py がまた答えるまで繰り返さない"""
        state = {}
        for i in range(3):
            self.watch(state, i * 120, False)
            self.watch(state, i * 120 + 60, False)
        told = [self.watch(state, 400 + k * 10, False) for k in range(12)]
        self.assertEqual([t[0] for t in told if t], ['SERVER-DOWN'])
        self.assertIsNone(self.watch(state, 600, True))  # 答えが戻ると、通知済みの記録も消える
        self.watch(state, 610, False)
        self.assertEqual(self.watch(state, 620, False)[0], 'SERVER-DOWN')  # 記録が消えた後にまた落ちれば、もう 1 度通知する
        with open(sync_live.SERVER_WATCH_LOG) as f:
            self.assertEqual(sum('これ以上は再起動しない' in x for x in f), 2)


class BusyMachine(WatchServer):
    """PC の負荷が高いとき (1 分平均が CPU の数の 2 倍を超える) は、プロセスの残っている server.py を急いで再起動しない。
    負荷が高いと答えが遅れるだけのことが多いので、待ち時間を延ばし、失敗の回数も多めに見る"""

    def test_busy_waits_longer_and_needs_more_misses_when_alive(self):
        state = {}
        for k in range(3):
            self.assertIsNone(self.watch(state, k * 50, False, living=True, load=90))
        self.assertEqual(self.restarts, [])
        self.assertEqual(set(self.timeouts), {sync_live.SERVER_BUSY_PROBE_TIMEOUT_S})  # 待ちも延ばす
        subject, body = self.watch(state, 150, False, living=True, load=90)  # 失敗が 4 回続いたところで再起動する
        self.assertEqual(subject, 'SERVER-RESTARTED')
        self.assertIn('1 分平均 90', body)
        self.assertEqual(len(self.restarts), 1)

    def test_slow_answer_under_load_resets(self):
        state = {}
        self.watch(state, 0, False, living=True, load=90)
        self.watch(state, 50, False, living=True, load=90)
        self.assertIsNone(self.watch(state, 100, True, load=90))
        self.assertEqual(state['fails'], 0)
        self.assertEqual(self.restarts, [])

    def test_dead_process_is_restarted_quickly_even_when_busy(self):
        state = {}
        self.watch(state, 0, False, living=False, load=90)
        self.assertEqual(self.watch(state, 50, False, living=False, load=90)[0], 'SERVER-RESTARTED')

    def test_normal_load_uses_short_wait(self):
        self.assertEqual(coord_common.machine_busy(load=12, cpus=8), (False, 12))
        self.assertEqual(coord_common.machine_busy(load=17, cpus=8), (True, 17))
        state = {}
        self.watch(state, 0, False, living=True, load=4)
        self.assertEqual(self.watch(state, 5, False, living=True, load=4)[0], 'SERVER-RESTARTED')
        self.assertEqual(set(self.timeouts), {sync_live.SERVER_PROBE_TIMEOUT_S})  # つながらない (時間切れでない) ときは長く待ち直さない


class SlowButAlive(WatchServer):
    """混んでいるかの見分けが外れても (1 分平均が閾値の下)、生きているサーバーが長い待ちで答えれば、ハングとみなさない"""

    def watch_slow(self, state, now, living=True):
        self.timeouts = []

        def probe(port, timeout):
            self.timeouts.append(timeout)
            if timeout >= sync_live.SERVER_BUSY_PROBE_TIMEOUT_S:
                return True, 'HTTP 200'
            return False, 'TimeoutError timed out'
        return sync_live.watch_server(state, now, probe=probe, alive=lambda: (4321, living), restart=self.restart,
                                      busy=lambda: coord_common.machine_busy(load=15, cpus=8), running=lambda: False)

    def test_live_server_answering_slowly_is_not_restarted(self):
        state = {}
        for k in range(6):
            self.assertIsNone(self.watch_slow(state, k * 60))
        self.assertEqual(self.restarts, [])
        self.assertEqual(state['fails'], 0)
        self.assertEqual(self.timeouts, [sync_live.SERVER_PROBE_TIMEOUT_S, sync_live.SERVER_BUSY_PROBE_TIMEOUT_S])
        with open(sync_live.SERVER_WATCH_LOG) as f:
            lines = f.readlines()
        self.assertEqual(len(lines), 6)
        self.assertIn('遅かった', lines[0])
        self.assertIn('1 分平均 15', lines[0])

    def test_dead_server_is_not_asked_twice(self):
        state = {}
        self.watch_slow(state, 0, living=False)
        self.assertEqual(self.timeouts, [sync_live.SERVER_PROBE_TIMEOUT_S])  # プロセスが無ければ長く待たない
        self.assertEqual(self.watch_slow(state, 60, living=False)[0], 'SERVER-RESTARTED')


class RestartIsNotKilled(unittest.TestCase):
    """再起動のコマンド (restart.sh server) の扱い。待ちの時間を過ぎても止めずに走らせておき、走っている間は次を始めない。
    時間を過ぎた回も 1 回に数える。起動の途中で止めると server.py が上がらないまま、再起動だけが繰り返されるため"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (('SERVER_WATCH_LOG', os.path.join(tmp.name, 'w.log')), ('SERVER_RESTART_OUT', os.path.join(tmp.name, 'r.out'))):
            p = mock.patch.object(sync_live, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(sync_live, 'load_config', return_value={'port': 8123})
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(sync_live.RESTARTING, {}, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_timeout_leaves_restart_running_and_is_not_killed(self):
        proc = mock.Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired(['restart.sh'], 300)
        proc.poll.return_value = None
        done, out = sync_live.restart_server(timeout=300, popen=lambda *a, **k: proc)
        self.assertIsNone(done)
        self.assertIn('殺さずに走らせたまま', out)
        proc.kill.assert_not_called()
        proc.terminate.assert_not_called()
        self.assertTrue(sync_live.restart_running())
        proc.poll.return_value = 0
        self.assertFalse(sync_live.restart_running())
        self.assertEqual(sync_live.RESTARTING, {})

    def test_still_running_restart_counts_and_cap_holds(self):
        state, calls = {}, []

        def restart(**kw):
            calls.append(kw['timeout'])
            return None, '走っている'
        running = {'v': False}
        for k in range(20):
            sync_live.watch_server(state, k * 10, probe=lambda port, timeout: (False, 'no answer'), alive=lambda: (1, True),
                                   restart=restart, busy=lambda: (False, 3.0), running=lambda: running['v'])
        self.assertEqual(len(calls), sync_live.SERVER_RESTARTS_PER_HOUR)  # 終わっていない回も数えるので、1 時間の上限で止まる
        self.assertEqual(calls[0], sync_live.SERVER_RESTART_TIMEOUT_S)

    def test_no_second_restart_while_one_runs(self):
        calls = []
        r = sync_live.watch_server({'fails': 5}, 0, probe=lambda port, timeout: (False, 'x'), alive=lambda: (1, True),
                                   restart=lambda **kw: calls.append(1) or (True, ''), busy=lambda: (False, 1.0), running=lambda: True)
        self.assertIsNone(r)
        self.assertEqual(calls, [])

    def test_busy_restart_waits_longer(self):
        calls = []
        state = {}
        for k in range(4):
            sync_live.watch_server(state, k * 70, probe=lambda port, timeout: (False, 'x'), alive=lambda: (1, True),
                                   restart=lambda **kw: calls.append(kw['timeout']) or (True, ''), busy=lambda: (True, 100.0), running=lambda: False)
        self.assertEqual(calls, [sync_live.SERVER_BUSY_RESTART_TIMEOUT_S])


class SnapshotDeadline(unittest.TestCase):
    """sync_live.snapshot は、実行環境の CLI が遅くても締め切りの時刻で結果を出す。
    締め切りまでに読めなかった担当は前回の値を使い、stale の欄に読めなかったことを書く"""

    def test_slow_child_and_ps_do_not_block(self):
        import threading
        import time as _t
        # 遅い担当と ps は、テストが終わるまで返さない (実時間の長さに頼らず、締め切りで先に返すことを確認する)
        release = threading.Event()
        self.addCleanup(release.set)

        def tail(sid):
            if sid == 'sid-late':
                release.wait(60)
            return {'items': [], 'working': sid == 'sid-quick'}
        prev = {'children': {'worker-late': {'working': True, 'last_at': '07:40'}}}
        with mock.patch.object(sync_live, 'load_config', return_value={'children': {'worker-quick': 'sid-quick', 'worker-late': 'sid-late'}}), \
                mock.patch.object(sync_live, 'tail', side_effect=tail), \
                mock.patch.object(sync_live, 'agent_states', side_effect=lambda: release.wait(60) and {}), \
                mock.patch.object(sync_live, 'container_usage', return_value={'ratio': 0.25}), \
                mock.patch.object(sync_live, 'read_reports', return_value=[]), \
                mock.patch('sys.stdout'):
            t0 = _t.time()
            data, raw = sync_live.snapshot(deadline_s=2, previous=prev)
            self.assertLess(_t.time() - t0, 30)  # 遅い呼び出しの終わり (60 秒) を待たない
        self.assertTrue(data['children']['worker-quick']['working'])
        self.assertEqual(data['children']['worker-late']['last_at'], '07:40')
        self.assertIn('秒で読めなかった', data['children']['worker-late']['stale'])
        self.assertNotIn('worker-late', raw)  # 本人が担当へ直に書いた文 (raw) は、今回読めた担当の分だけを返す
        self.assertEqual(data['containers'], {'ratio': 0.25})


if __name__ == '__main__':
    unittest.main()
