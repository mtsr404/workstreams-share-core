"""server.py が監視 (sync_live.py) を監視する。両方が落ちて live.json が古いまま誰も気づかない、を防ぐ"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, os.path.join(TEMPLATE, 'dashboard'))
sys.path.insert(0, TEMPLATE)
import server  # noqa: E402


class WatchSync(unittest.TestCase):
    def run_watch(self, state, ages, ok=True, load=None):
        told, restarts = [], []
        results = []
        busy = (lambda: server.coord_common.machine_busy(load=load, cpus=8)) if load is not None else (lambda: (False, 1.0))
        for i, a in enumerate(ages):
            results.append(server.watch_sync(state, 10_000 + i * 60, age=lambda now, a=a: a,
                                             restart=lambda timeout: restarts.append(timeout) or (ok, '起動した'),
                                             notify=lambda s, b: told.append((s, b)), busy=busy))
        return results, told, restarts

    def test_fresh_does_nothing(self):
        results, told, restarts = self.run_watch({}, [30, 120, None])
        self.assertEqual((results, told, restarts), ([None, None, None], [], []))

    def test_stale_restarts_and_tells_then_back(self):
        state = {}
        results, told, restarts = self.run_watch(state, [400, 20])
        self.assertEqual(results, ['restarted', None])
        self.assertEqual([s for s, _ in told], ['SYNC-DOWN', 'SYNC-BACK'])
        self.assertIn('6 分', told[0][1])
        self.assertNotIn('down_since', state)

    def test_gives_up_after_three_restarts_and_tells_once(self):
        results, told, restarts = self.run_watch({}, [400, 460, 520, 580, 640], ok=False)
        self.assertEqual(len(restarts), 3)
        self.assertEqual(results[3:], ['gave_up', 'gave_up'])
        self.assertEqual(sum('止めた' in b for _, b in told), 1)


class BusyMachine(WatchSync):
    """PC が混んでいる時 (restart.sh sync が 120 秒で終わらず TimeoutExpired になる)"""

    def test_busy_waits_15_minutes_and_longer_restart(self):
        results, told, restarts = self.run_watch({}, [400, 800, 901], load=90)
        self.assertEqual(results, [None, None, 'restarted'])
        self.assertEqual(restarts, [server.SYNC_BUSY_RESTART_TIMEOUT_S])
        self.assertIn('1 分平均 90', told[0][1])
        _, _, restarts = self.run_watch({}, [400], load=4)
        self.assertEqual(restarts, [server.SYNC_RESTART_TIMEOUT_S])

    def test_restart_timeout_is_reported_not_raised(self):
        with mock.patch.object(server.subprocess, 'run', side_effect=subprocess.TimeoutExpired(['restart.sh', 'sync'], 120)):
            self.assertEqual(server.restart_sync(timeout=120), (False, 'restart.sh sync が 120 秒で終わらなかった'))


class StackBeforeRestart(unittest.TestCase):
    """書かなくなった監視を止める前に、どの処理で待っているかを sync_live.log に残す"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        p = mock.patch.object(server.coord_common, 'DASH', tmp.name)
        p.start()
        self.addCleanup(p.stop)

    def start(self, name):
        path = os.path.join(self.dash, name)
        with open(path, 'w') as f:
            f.write('import faulthandler, signal, sys, time\nfaulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)\n'
                    'def counting_the_shelves():\n    print("ready", flush=True)\n    time.sleep(60)\ncounting_the_shelves()\n')
        with open(os.path.join(self.dash, 'sync_live.log'), 'a') as log:
            p = subprocess.Popen([sys.executable, path], stdout=subprocess.PIPE, stderr=log, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertEqual(p.stdout.readline().strip(), 'ready')
        with open(os.path.join(self.dash, 'sync_live.pid'), 'w') as f:
            f.write(f'{p.pid}\n')
        return p

    def log(self):
        with open(os.path.join(self.dash, 'sync_live.log'), encoding='utf-8') as f:
            return f.read()

    def test_the_waiting_function_is_in_the_log(self):
        p = self.start('sync_live.py')
        self.assertTrue(server.note_sync_stack())
        self.assertIn('起動し直す前のスタック', self.log())
        self.assertIn('in counting_the_shelves', self.log())
        self.assertIsNone(p.poll())

    def test_another_process_with_the_old_pid_is_left_alone(self):
        self.start('other.py')
        self.assertFalse(server.note_sync_stack())
        self.assertEqual(self.log(), '')

    def test_no_pid_file(self):
        self.assertFalse(server.note_sync_stack())

    def test_watch_turns_the_handler_on(self):
        with open(os.path.join(TEMPLATE, 'sync_live.py'), encoding='utf-8') as f:
            self.assertIn('faulthandler.register(signal.SIGUSR1', f.read().split("if __name__ == '__main__':")[-1])


class AnswersWhileRestartingSync(unittest.TestCase):
    """restart.sh sync が終わるのを待つ役は監視のスレッドが持つ。要求に応えるスレッドは待たないので、その間も /api/state に答えられる"""

    def test_requests_are_served_while_watch_waits(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        st = os.path.join(tmp.name, 'state.json')
        for f, v in (('state.json', {'todo': []}), ('answers.json', [])):
            with open(os.path.join(tmp.name, f), 'w') as fh:
                json.dump(v, fh)
        for name, value in (('STATE', st), ('ANSWERS', os.path.join(tmp.name, 'answers.json')), ('LOWERED', os.path.join(tmp.name, 'lowered.json')),
                            ('LIVE', os.path.join(tmp.name, 'live.json'))):
            p = mock.patch.object(server, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(server, 'load_config', return_value={'title': '監視の試し'})
        p.start()
        self.addCleanup(p.stop)
        httpd = server.QuietDisconnectServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow_restart(timeout):
            started.set()
            release.wait(60)  # 要求への答えを確認終えるまで、再起動を終えない
            return True, '起動した'
        watcher = threading.Thread(target=server.watch_sync, args=({}, 10_000),
                                   kwargs={'age': lambda now: 400, 'restart': slow_restart, 'notify': lambda s, b: None, 'busy': lambda: (False, 1.0)})
        watcher.start()
        self.assertTrue(started.wait(30), '監視のスレッドが再起動を始めなかった')
        with urllib.request.urlopen(f'http://127.0.0.1:{httpd.server_address[1]}/api/state', timeout=30) as r:
            self.assertEqual(r.status, 200)
        self.assertTrue(watcher.is_alive())  # 再起動が終わる前に答えが返った
        release.set()
        watcher.join(30)
        self.assertFalse(watcher.is_alive())


class Sigusr1DumpsStacks(unittest.TestCase):
    """SIGUSR1 を受けても止まらず、各スレッドのスタックを server.log に書き出す (何もしないと SIGUSR1 でプロセスが終わる)"""

    def test_real_server_survives_sigusr1_and_dumps_stacks(self):
        """本物の server.py を窓口のコピーで再開させ、SIGUSR1 を送る"""
        import shutil
        import socket
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        coord = os.path.join(tmp, 'coord')
        shutil.copytree(TEMPLATE, coord, ignore=shutil.ignore_patterns('__pycache__', 'layers'))
        # server.py は使ったポートを外へ通知しないので、ポート 0 では起こせない。空きを取って閉じてから渡し、取られて起きなければ理由を出して落とす
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        with open(os.path.join(coord, 'config.json'), 'w') as f:
            json.dump({'title': '監視の試し', 'run_id': 'run-0001', 'port': port, 'children': {}, 'ledger_sections': {}}, f)
        with open(os.path.join(coord, 'dashboard', 'state.json'), 'w') as f:
            json.dump({'todo': [], 'children': []}, f)
        env = {k: v for k, v in os.environ.items() if k != 'COORD_LAYERS_DIR'}
        err = open(os.path.join(tmp, 'stderr.txt'), 'w+')
        self.addCleanup(err.close)
        p = subprocess.Popen([sys.executable, os.path.join(coord, 'dashboard', 'server.py'), str(port)], stdout=subprocess.DEVNULL, stderr=err, env=env)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(5)))
        deadline = time.time() + 60
        while True:
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=5)
                break
            except OSError:
                if p.poll() is not None or time.time() > deadline:
                    err.seek(0)
                    self.fail(f'server.py が起きなかった (終わりの値 {p.poll()}、port {port}): {err.read()[-800:]}')
                time.sleep(0.1)
        p.send_signal(signal.SIGUSR1)
        deadline = time.time() + 30
        dumped = ''
        while 'Current thread' not in dumped and time.time() < deadline and p.poll() is None:
            time.sleep(0.1)
            err.seek(0)
            dumped = err.read()
        self.assertIsNone(p.poll())  # 落ちていない
        self.assertIn('Current thread', dumped)  # 全部のスレッドのスタックが出ている

if __name__ == '__main__':
    unittest.main()
