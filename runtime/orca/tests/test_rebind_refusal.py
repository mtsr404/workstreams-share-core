"""Orca のアダプターのシェル (impl.sh) の runtime_rebind_refusal と、それを使うコアの new-coord.sh の止める文。
このセッションがもう Run の窓口なら、--rebind の無い new-coord.sh は Run を作らずに止まる"""
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
NEW_COORD = os.path.join(ROOT, 'scripts', 'new-coord.sh')


class RebindRefusal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='orca-rebind-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.cli = os.path.join(self.tmp, 'orca')
        # run-current だけを答える試しの orca (run-create が呼ばれたらファイル created を作る)
        with open(self.cli, 'w') as f:
            f.write('#!/bin/bash\n'
                    'if [ "$2" = run-current ]; then echo \'{"result": {"run": {"id": "run-a"}}}\'; exit 0; fi\n'
                    f'touch {self.tmp}/created; echo "{{}}"\n')
        os.chmod(self.cli, os.stat(self.cli).st_mode | stat.S_IEXEC)

    def run_new_coord(self, *extra):
        env = {**os.environ, 'ORCA_CLI_COMMAND': self.cli}
        return subprocess.run(['bash', NEW_COORD, '--dir', os.path.join(self.tmp, 'coord'), '--title', '凡例の作業', '--objective', '凡例を描く',
                               '--worktree', self.tmp, '--port', '1', *extra], capture_output=True, text=True, errors='replace', env=env, timeout=60)

    def test_refuses_with_the_same_words(self):
        r = self.run_new_coord()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stdout.strip(), 'このセッションはもう Run run-a の窓口。新しい Run を作るとそちらの受信箱が読めなくなる。'
                                           '別のセッションで流すか、承知の上なら --rebind')
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'created')))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'coord')))


if __name__ == '__main__':
    unittest.main()
