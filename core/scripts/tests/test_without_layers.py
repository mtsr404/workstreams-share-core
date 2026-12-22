"""レイヤーが 1 つも無い組み立てでも、窓口はコアだけで動く。
テンプレートを一時のフォルダにコピー、layers/ を空にして (実行環境・PC・コードホスト・エージェント・プロジェクト・個人のどれも無い)、
全部のモジュールの読み込み・タスクの追加と閉じる・画面のサーバー・restart.sh の起動と停止を動かす"""
import glob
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
CENTRAL = os.path.normpath(os.path.join(TEMPLATE, '..', '..', 'central'))


class WithoutAnyLayer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='coord-no-layers-')
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)  # 組み立ての途中で落ちてもフォルダを残さない
        cls.dir = os.path.join(cls.tmp, 'coord')
        shutil.copytree(TEMPLATE, cls.dir, ignore=shutil.ignore_patterns('__pycache__', 'tests'))
        lay = os.path.join(cls.dir, 'layers')
        shutil.rmtree(lay, True)
        os.makedirs(lay)
        os.makedirs(os.path.join(cls.dir, 'dashboard'), exist_ok=True)
        cfg = {'title': '試し', 'run_id': 'run_no_layers', 'port': 0,  # 画面のサーバーは OS が選んだ番号で再開させ、dashboard/server.port から読む
               
               'chat_send': '/usr/bin/false', 'owner_names': [], 'children': {}, 'ledger_sections': {'unassigned': '担当がいないもの'},
               'ledger_central_root': CENTRAL, 'ledger_central_home': os.path.join(cls.tmp, 'ledger')}
        json.dump(cfg, open(os.path.join(cls.dir, 'config.json'), 'w'), ensure_ascii=False)
        json.dump({'ledger': {'unassigned': []}, 'todo': [], 'children': []}, open(os.path.join(cls.dir, 'dashboard', 'state.json'), 'w'))
        json.dump([], open(os.path.join(cls.dir, 'dashboard', 'answers.json'), 'w'))
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith(('COORD_', 'WORKSTREAMS_'))}
        cls.env['COORD_REGISTRY_DIR'] = os.path.join(cls.tmp, 'registry')
        cls.env['HOME'] = cls.tmp  # 持ち主の家のフォルダを見ない
        cls.env['COORD_LAYERS_DIR'] = lay  # 組み立てたフォルダのレイヤーを見ない
        cls.env['COORD_LEDGER_PORT'] = '0'  # 中央は OS が選んだ番号で再開させ、窓口は daemon.json から番号を読む
        # 中央は node 24 以上で動く。PC に入っている node の場所は持ち主の PC の事情なので、試しを動かす PC の node を渡す (コアの前提)
        sys.path.insert(0, TEMPLATE)
        import layers
        cls.env['COORD_CENTRAL_NODE'] = layers.tool('node')
        sys.path.remove(TEMPLATE)

    @classmethod
    def tearDownClass(cls):
        subprocess.run([sys.executable, '-c', 'import ledger_central as l; l._stop(l.central_home(), wait_s=30)'], cwd=cls.dir, env=cls.env,
                       capture_output=True, timeout=60)

    def run_py(self, *args, timeout=120):
        return subprocess.run([sys.executable, *args], cwd=self.dir, env=self.env, capture_output=True, text=True, timeout=timeout)

    def test_every_module_imports(self):
        mods = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(self.dir, '*.py')))
        r = self.run_py('-c', 'import importlib, sys\nfor m in sys.argv[1:]: importlib.import_module(m)', *mods)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])

    def test_ledger_add_and_close(self):
        r = self.run_py('coord.py', 'ledger', 'add', '--section', 'unassigned', '--id', 'L-1', '--what', '試しの行', '--from', '試し',
                        '--needs', '閉じられること', '--status', '着手', '--to', 'coord')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_py('coord.py', 'ledger', 'done', 'L-1', '--note', '済んだ', '--verified', '試しで確認した')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_dashboard_serves(self):
        # 0 を渡すと OS が番号を選び、サーバーが dashboard/server.port に書く。その番号へ頼む (空き番号を先に取って閉じてから渡すと、間に別のプロセスに取られうる)
        port_file = os.path.join(self.dir, 'dashboard', 'server.port')
        if os.path.exists(port_file):
            os.remove(port_file)
        p = subprocess.Popen([sys.executable, os.path.join(self.dir, 'dashboard', 'server.py'), '0'], cwd=os.path.join(self.dir, 'dashboard'),
                             env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.time() + 60
            port = None
            while port is None:
                if p.poll() is not None:
                    self.fail('画面のサーバーが起動の途中で終わった: ' + p.stderr.read().decode('utf-8', 'replace')[-4000:])
                if time.time() > deadline:
                    self.fail('画面のサーバーが 60 秒たっても server.port を書かなかった')
                try:
                    with open(port_file) as f:
                        port = int(f.read().strip())
                except (OSError, ValueError):
                    time.sleep(0.1)
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=60) as res:
                self.assertEqual(res.status, 200)
                json.loads(res.read())
        finally:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(10)

    def test_restart_starts_and_stops_the_server(self):
        try:
            r = subprocess.run(['bash', os.path.join(self.dir, 'restart.sh'), 'server'], cwd=self.dir, env=self.env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('server.py', r.stdout)
        finally:
            r = subprocess.run(['bash', os.path.join(self.dir, 'restart.sh'), 'off'], cwd=self.dir, env=self.env,
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'dashboard', 'server.pid')))

    def test_layer_shell_defaults(self):
        r = subprocess.run(['bash', '-c', '. ./layers.sh; echo "$(coord_python)"; runtime_run_create_id x'],
                           cwd=self.dir, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        first, run = r.stdout.splitlines()
        self.assertEqual(first, 'python3')  # セッションの環境変数の名前はインターフェース runtime.session_env が決める (restart.sh が読む)
        self.assertTrue(run.startswith('local-'))


if __name__ == '__main__':
    unittest.main()
