"""フック (このレイヤーの hooks/) のテストも、このレイヤーのテストと一緒に動かす
(フックは Claude Code の入出力を受け持つので、コアだけのフォルダには無い)"""
import os
import subprocess
import sys
import unittest

HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'hooks', 'tests')


class Hooks(unittest.TestCase):
    def test_hook_tests_pass(self):
        # フックのテストは 1 本ずつスクリプトとして動かす決まり (python3 tests/test_x.py)。
        # フックのテストはフックのモジュールを読み込み直すので、1 つのプロセスでまとめて読むと読み込みの順に結果が左右される
        names = sorted(n for n in os.listdir(HOOKS) if n.startswith('test_') and n.endswith('.py'))
        self.assertTrue(names, HOOKS)
        for name in names:
            with self.subTest(name):
                r = subprocess.run([sys.executable, os.path.join(HOOKS, name)], capture_output=True, text=True, timeout=900)
                self.assertEqual(r.returncode, 0, r.stderr[-3000:])


if __name__ == '__main__':
    unittest.main()
