"""ダッシュボードのサーバーを試しのフォルダで再開させる、テストの共通の部分 (これ自体にテストは無い)。
窓口のコピーのレイヤーは試しの実行環境だけにする (窓口の受信箱への送りを calls.jsonl に書く)"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
# 試しの実行環境: 窓口の受信箱への通知を、窓口のコピーの隣の calls.jsonl に 1 行ずつ書く
FAKE_RUNTIME = r'''
import json
import os
import subprocess

CALLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'calls.jsonl')


def notify(run_id, subject, body, cfg=None, runner=None, timeout=60):
    with open(CALLS, 'a', encoding='utf-8') as f:
        f.write(json.dumps(['status', run_id, subject, body], ensure_ascii=False) + '\n')
    return True, ''
'''


START_WAIT_S = 30  # server が待ち受けを始めるのを待つ長さ (混んだ PC でも足りる長さ。始まった時点で先へ進む)


def stop(proc):
    """server を止める。止まらなければ kill して、片付けが待ちで落ちないようにする"""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)


class LocalServer(unittest.TestCase):
    PROJECT_VALUES = None  # 窓口のコピーに置く試しのプロジェクトのレイヤーの値 (layer.json)。無ければレイヤー無し

    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp())
        cls.coord = os.path.join(cls.tmp, 'coord')
        # 組み立てたフォルダのレイヤーは写さず、試しの実行環境だけを置く (コアだけのフォルダでも全部の層でも同じ形)
        shutil.copytree(TEMPLATE, cls.coord, ignore=shutil.ignore_patterns('__pycache__', 'layers'))
        os.makedirs(os.path.join(cls.coord, 'layers', 'runtime'))
        with open(os.path.join(cls.coord, 'layers', 'runtime', 'impl.py'), 'w', encoding='utf-8') as f:
            f.write(FAKE_RUNTIME)
        if cls.PROJECT_VALUES:
            os.makedirs(os.path.join(cls.coord, 'layers', 'project'))
            with open(os.path.join(cls.coord, 'layers', 'project', 'layer.json'), 'w', encoding='utf-8') as f:
                json.dump(cls.PROJECT_VALUES, f)
        cls.dash = os.path.join(cls.coord, 'dashboard')
        with open(os.path.join(cls.dash, 'state.json'), 'w') as f:
            json.dump({'todo': [], 'children': [{'key': 'child-a'}]}, f)
        with open(os.path.join(cls.dash, 'answers.json'), 'w') as f:
            json.dump([], f)
        for stale in ('events.jsonl', 'bell.json', 'server.port'):
            if os.path.exists(os.path.join(cls.dash, stale)):
                os.remove(os.path.join(cls.dash, stale))
        cls.server = None
        try:
            cls.start_server()
        except Exception:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise

    @classmethod
    def start_server(cls):
        """server を番号 0 で再開させ、OS が選んだ番号 (server が dashboard/server.port に書く) を読んで、/api/state が答えるまで待つ。
        空きの番号を先に選んで渡すと、bind までの間にほかの処理に取られうるため。起きなければ理由を出して落とす"""
        env = {k: v for k, v in os.environ.items() if k != 'COORD_LAYERS_DIR'}
        log = os.path.join(cls.tmp, 'server.log')
        port_file = os.path.join(cls.dash, 'server.port')
        cls.write_config(0)
        if os.path.exists(port_file):  # 起こし直すとき、前の server の番号を読まない
            os.remove(port_file)
        with open(log, 'w') as out:
            cls.server = subprocess.Popen([sys.executable, os.path.join(cls.dash, 'server.py'), '0'],
                                          stdout=out, stderr=subprocess.STDOUT, env=env)
        end = time.monotonic() + START_WAIT_S
        cls.port = None
        while time.monotonic() < end and cls.server.poll() is None:
            if cls.port is None and os.path.exists(port_file):
                with open(port_file) as f:
                    cls.port = int(f.read().strip())
                cls.write_config(cls.port)  # 画面の中の自分への URL も同じ番号にする
            if cls.port is not None:
                try:
                    urllib.request.urlopen(f'http://127.0.0.1:{cls.port}/api/state', timeout=5).read()
                    return
                except OSError:
                    pass
            time.sleep(0.1)
        stop(cls.server)
        with open(log, encoding='utf-8', errors='replace') as f:
            tail = f.read()[-2000:]
        raise RuntimeError(f'試しの server が {START_WAIT_S} 秒のうちに答え始めなかった (番号 {cls.port}・終わりの値 {cls.server.returncode})。'
                           f'server.log の終わり:\n{tail}')

    @classmethod
    def write_config(cls, port):
        with open(os.path.join(cls.coord, 'config.json'), 'w') as f:
            json.dump({'title': '試し', 'run_id': 'r-test', 'port': port,
                       'children': {'child-a': 'sid-a'}, 'ledger_sections': {}, 'child_reports': True}, f)

    @classmethod
    def tearDownClass(cls):
        if cls.server is not None:
            stop(cls.server)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def post(self, body):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/answer', data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
        return urllib.request.urlopen(req, timeout=5).read()
