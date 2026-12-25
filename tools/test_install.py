"""install.py: 受け取った人の clone から入れ、新しい commit が来たら入れ直し、同じなら何もせず、前の版へ戻せる。
本物のフォルダ・ローカルで変えた clone は上書きしない。フックの登録は 2 度足さない。

偽のホーム (HOME) の中で、このリポジトリのコピーを共有のリポジトリ (bare) にし、それを clone して流す。
npm は何もしない偽物、テストは --no-tests で飛ばす (組み立てたスキルのテストは dev の検査が流す)"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PUBLIC, 'core', 'scripts', 'coord-template'))
import own_tmp  # noqa: E402

own_tmp.start()  # 試しの組み立てが撮る画面なども、終わりに消える所に入れる


def read(path):
    with open(path, encoding='utf-8') as f:
        return f.read()


def git(d, *args):
    return subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Install(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='ws-install-test-')
        cls.home = os.path.join(cls.tmp, 'home')
        os.makedirs(cls.home)
        # 共有のリポジトリのコピー: git が知っているファイル (まだ commit していない新しいファイルも) だけ
        work = os.path.join(cls.tmp, 'work')
        files = subprocess.run(['git', '-C', PUBLIC, 'ls-files', '--cached', '--others', '--exclude-standard', '-z', '.'],
                               capture_output=True, text=True, check=True).stdout.split('\0')
        for rel in filter(None, files):
            src = os.path.join(PUBLIC, rel)
            if os.path.isfile(src):
                os.makedirs(os.path.dirname(os.path.join(work, rel)), exist_ok=True)
                shutil.copy2(src, os.path.join(work, rel))
        git(work, 'init', '-q', '-b', 'main')
        git(work, 'add', '-A')
        git(work, 'commit', '-q', '-m', '1')
        cls.origin = os.path.join(cls.tmp, 'origin.git')
        subprocess.run(['git', 'clone', '-q', '--bare', work, cls.origin], check=True)
        cls.work = work
        cls.clone = os.path.join(cls.home, 'src', 'workstreams')
        subprocess.run(['git', 'clone', '-q', cls.origin, cls.clone], check=True)
        # 何もしない npm と node (中央の記録の依存は入れない)
        cls.bin = os.path.join(cls.tmp, 'bin')
        os.makedirs(cls.bin)
        for name, body in (('node', 'echo v24.0.0'), ('npm', 'exit 0'), ('old-node', 'echo v22.11.0')):
            p = os.path.join(cls.bin, name)
            with open(p, 'w') as f:
                f.write(f'#!/bin/sh\n{body}\n')
            os.chmod(p, 0o755)
        cls.env = {**os.environ, 'HOME': cls.home, 'WORKSTREAMS_INSTALL_HOME': os.path.join(cls.home, '.workstreams-install'),
                   'WORKSTREAMS_INSTALL_NO_RESTART': '1'}
        cls.env.pop('COORD_REGISTRY_DIR', None)
        cls.env.pop('CLAUDE_CONFIG_DIR', None)
        cls.personal = os.path.join(cls.home, 'my-layer')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_install(self, *args):
        r = subprocess.run([sys.executable, os.path.join(self.clone, 'tools', 'install.py'), *args], env=self.env,
                           capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def skill(self):
        return os.path.join(self.home, '.claude', 'skills', 'workstreams')

    def settings_hooks(self):
        return json.dumps(json.loads(read(os.path.join(self.home, '.claude', 'settings.json')))['hooks'], ensure_ascii=False)

    def test_flow(self):
        # init: 個人のレイヤーに見本が写り、node はこの試しの偽物を指す
        rc, out = self.run_install('init', '--personal', self.personal)
        self.assertEqual(rc, 0, out)
        layer_path = os.path.join(self.personal, 'layer.json')
        with open(layer_path, encoding='utf-8') as f:
            layer = json.load(f)
        self.assertEqual(layer['skill_dir'], '~/.claude/skills/workstreams')
        layer['tools']['node'] = os.path.join(self.bin, 'node')
        with open(layer_path, 'w', encoding='utf-8') as f:
            json.dump(layer, f)
        # 窓口が 1 つ登録されている
        coord = os.path.join(self.home, 'coord')
        os.makedirs(os.path.join(coord, 'dashboard'))
        os.makedirs(os.path.join(self.home, '.workstreams-registry'))
        for path, data in ((os.path.join(coord, 'config.json'), {'run_id': 'r1'}), (os.path.join(coord, 'dashboard', 'state.json'), {}),
                           (os.path.join(self.home, '.workstreams-registry', 'r1.json'), {'coord_dir': coord})):
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f)

        # 中央の記録の engines (>=24) より古い node なら、組み立てる前に理由を出して止まる
        layer['tools']['node'] = os.path.join(self.bin, 'old-node')
        with open(layer_path, 'w', encoding='utf-8') as f:
            json.dump(layer, f)
        rc, out = self.run_install('update')
        self.assertEqual(rc, 1, out)
        self.assertIn('node が古い', out)
        self.assertIn('v22.11.0', out)
        layer['tools']['node'] = os.path.join(self.bin, 'node')
        with open(layer_path, 'w', encoding='utf-8') as f:
            json.dump(layer, f)

        # 並べるだけでは何も変えない
        rc, out = self.run_install('update')
        self.assertIn('UPDATE_DRY_RUN', out)
        self.assertFalse(os.path.lexists(self.skill()))

        # 入れる: リンク・フックの登録・窓口のスクリプトと中央の記録の場所
        rc, out = self.run_install('update', '--apply', '--no-tests')
        self.assertEqual(rc, 0, out)
        self.assertIn('UPDATE_APPLIED', out)
        self.assertTrue(os.path.islink(self.skill()))
        first = os.path.realpath(self.skill())
        self.assertTrue(os.path.isfile(os.path.join(self.skill(), 'SKILL.md')))
        hooks = self.settings_hooks()
        self.assertIn(os.path.join(self.skill(), 'layers', 'agent', 'hooks', 'coord-queue-stop.py'), hooks)
        self.assertNotIn('WORKSTREAMS_HOOKS', hooks)
        self.assertTrue(os.path.isfile(os.path.join(coord, 'coord.py')))
        self.assertEqual(json.loads(read(os.path.join(coord, 'config.json')))['ledger_central_root'], os.path.join(self.skill(), 'central'))

        # 同じ版なら何もしない
        rc, out = self.run_install('update', '--apply', '--no-tests')
        self.assertIn('UPDATE_SAME', out)

        # 共有のリポジトリに新しい commit が来たら入れ直す。フックは 2 度足さない
        with open(os.path.join(self.work, 'README.md'), 'a', encoding='utf-8') as f:
            f.write('\n追記\n')
        git(self.work, 'commit', '-q', '-am', '2')
        git(self.work, 'push', '-q', self.origin, 'main')
        rc, out = self.run_install('update', '--apply', '--no-tests')
        self.assertEqual(rc, 0, out)
        self.assertIn('1 commit 進む', out)
        second = os.path.realpath(self.skill())
        self.assertNotEqual(first, second)
        self.assertIn('追記', read(os.path.join(self.skill(), 'README.md')))
        self.assertEqual(self.settings_hooks(), hooks)

        # 前の版へ戻す
        rc, out = self.run_install('rollback')
        self.assertEqual(rc, 0, out)
        self.assertEqual(os.path.realpath(self.skill()), first)
        rc, out = self.run_install('update', '--apply', '--no-tests')  # 戻した後の次の update は最新に戻る
        self.assertIn('UPDATE_APPLIED', out)
        self.assertNotEqual(os.path.realpath(self.skill()), first)

        # ローカルで変えた clone は取り直さない
        with open(os.path.join(self.clone, 'README.md'), 'a', encoding='utf-8') as f:
            f.write('ローカル\n')
        rc, out = self.run_install('update', '--apply', '--no-tests')
        self.assertEqual(rc, 1)
        self.assertIn('ローカルの変更がある', out)
        git(self.clone, 'checkout', '--', 'README.md')

        # スキルの場所に本物のフォルダがあれば上書きしない
        os.remove(self.skill())
        os.makedirs(self.skill())
        with open(os.path.join(self.skill(), 'mine.txt'), 'w'):
            pass
        rc, out = self.run_install('update', '--apply', '--no-tests')
        self.assertEqual(rc, 1)
        self.assertIn('本物のフォルダ', out)
        self.assertTrue(os.path.isfile(os.path.join(self.skill(), 'mine.txt')))

    def test_init_on_linux_drops_mac_machine_adapter(self):
        # Linux (WSL2 を含む) では、見本の PC のアダプター (Mac 用) を外す。ほかのアダプターは残す
        personal = os.path.join(self.tmp, 'linux-layer')
        env = {**self.env, 'WORKSTREAMS_INSTALL_PLATFORM': 'linux', 'WORKSTREAMS_INSTALL_HOME': os.path.join(self.tmp, 'linux-install')}
        r = subprocess.run([sys.executable, os.path.join(self.clone, 'tools', 'install.py'), 'init', '--personal', personal],
                           env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('machine (Mac 用) を外した', r.stdout)
        with open(os.path.join(personal, 'layer.json'), encoding='utf-8') as f:
            adapters = json.load(f)['adapters']
        self.assertNotIn('machine', adapters)
        self.assertEqual(adapters.get('runtime'), 'orca')

    def test_daily_script_finds_tools_under_the_short_path_of_cron(self):
        # cron は短い PATH で動く。schedule を流したときの PATH が書かれていなければ、自分のフォルダに入れた node が見つからない
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location('ws_install', os.path.join(HERE, 'install.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        place = tempfile.mkdtemp(dir=self.tmp)
        odd = os.path.join(place, "it's a (bin)")  # 空白・引用符・括弧のあるフォルダ
        shutil.copytree(self.bin, odd)
        with mock.patch.dict(os.environ, {'WORKSTREAMS_INSTALL_HOME': place, 'PATH': odd + ':/usr/bin:/bin'}):
            script = mod.daily_script(['/bin/sh', '-c', 'node; echo "$0"', 'a b'])
        out = subprocess.run(['/bin/sh', script], env={'HOME': self.home, 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.split('\n')[:2]), (0, ['v24.0.0', 'a b']), out.stderr)

    def test_init_refuses_folder_inside_bigger_repository(self):
        inner = os.path.join(self.tmp, 'big')
        os.makedirs(os.path.join(inner, 'sub'))
        git(inner, 'init', '-q')
        rc, out = self.run_install('init', '--personal', os.path.join(self.tmp, 'p2'), '--project', os.path.join(inner, 'sub'))
        self.assertNotEqual(rc, 0)
        self.assertIn('clone の根ではない', out)


if __name__ == '__main__':
    unittest.main()
