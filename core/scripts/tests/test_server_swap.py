"""画面のサーバーの入れ替わり (restart.sh server): 同じプロセスのまま新しいコードで始め直し、待ち受けを閉じない。
間に来た答えは断られず、1 件も失われず、2 重にもならない。新しいコードが壊れていれば、前の版を動かしたままにする。
本物の restart.sh と server.py を、一時の窓口のフォルダで動かす"""
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_whole_loop import Loop  # noqa: E402


class Swap(Loop, unittest.TestCase):
    LAYERS = {}
    test_loop = None  # 一周は test_whole_loop が見る

    def path(self, *names):
        return os.path.join(self.dir, *names)

    def restart(self, what='server'):
        r = subprocess.run(['bash', self.path('restart.sh'), what], cwd=self.dir, env=self.env, capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout + r.stderr

    def pid(self):
        with open(self.path('dashboard', 'server.pid')) as f:
            return int(f.read())

    def call(self, path, body=None):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', json.dumps(body).encode() if body else None, {'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def edit(self, name, a, b):
        with open(self.path(*name), encoding='utf-8') as f:
            src = f.read()
        self.assertIn(a, src)
        with open(self.path(*name), 'w', encoding='utf-8') as f:
            f.write(src.replace(a, b, 1))

    def test_swap_keeps_the_port_open_and_loses_nothing(self):
        self.wait(lambda: os.path.exists(self.path('dashboard', 'server.swap')), 'サーバーの用意')
        before, failed, sent, stop = self.pid(), [], [], threading.Event()

        def press(k):
            n = 0
            while not stop.is_set():
                n += 1
                try:
                    self.call('/api/answer', {'question_id': f'q-{k}-{n}', 'choices': ['Red'], 'note': '', 'press': f'p-{k}-{n}'})
                    sent.append(f'p-{k}-{n}')
                    self.call('/api/state')
                except Exception as e:  # noqa: BLE001
                    failed.append(repr(e))
                time.sleep(0.01)
        self.edit(('dashboard', 'server.py'), "'入れ替わった' if fd", "'新しいコードに入れ替わった' if fd")
        threads = [threading.Thread(target=press, args=(k,)) for k in range(4)]
        for t in threads:
            t.start()
        code, out = self.restart()
        time.sleep(0.3)
        stop.set()
        for t in threads:
            t.join(60)
        self.assertEqual((code, failed), (0, []), out)
        self.assertIn('入れ替えた', out)
        self.assertEqual(self.pid(), before)
        with open(self.path('dashboard', 'server.log'), encoding='utf-8') as f:
            self.assertIn('新しいコードに入れ替わった', f.read())
        with open(self.path('dashboard', 'answers.json'), encoding='utf-8') as f:
            got = [a['press'] for a in json.load(f)]
        self.assertGreater(len(sent), 8)
        self.assertEqual(sorted(got), sorted(sent))
        # 続けてもう 1 回できる。落ちて立ち上がり直した物とは数えない
        self.assertIn('入れ替えた', self.restart()[1])
        self.assertFalse(os.path.exists(self.path('dashboard', 'crash.log')))

    def test_broken_new_code_leaves_the_old_server_running(self):
        self.wait(lambda: os.path.exists(self.path('dashboard', 'server.swap')), 'サーバーの用意')
        before = self.pid()
        self.edit(('coord_press.py',), 'import hashlib\n', 'import hashlib (\n')
        code, out = self.restart()
        self.assertEqual(code, 1, out)
        self.assertIn('読み込めない', out)
        self.assertEqual(self.pid(), before)
        self.assertIn('state', self.call('/api/state'))

    def test_a_server_that_cannot_swap_is_stopped_and_started(self):
        self.wait(lambda: os.path.exists(self.path('dashboard', 'server.swap')), 'サーバーの用意')
        before = self.pid()
        os.unlink(self.path('dashboard', 'server.swap'))  # 入れ替われない前の版
        code, out = self.restart()
        self.assertEqual(code, 0, out)
        self.assertIn('起動した', out)
        self.assertNotEqual(self.pid(), before)


if __name__ == '__main__':
    unittest.main()
