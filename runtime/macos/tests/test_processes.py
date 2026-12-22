"""PC のアダプター macOS: プロセスの一覧と、1 つのプロセスの環境変数を ps で読む (インターフェース machine.process_commands・process_environ。
エージェントのアダプターがアカウントとセッションを引くのに使う)"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import machine  # noqa: E402


class Processes(unittest.TestCase):
    def test_ps_lines_become_pid_and_command(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(stdout='  10 /usr/local/bin/agent --x\n  20 /usr/bin/vim a b\n\n')
        self.assertEqual(machine.process_commands(run), [('10', '/usr/local/bin/agent --x'), ('20', '/usr/bin/vim a b')])
        self.assertEqual(calls, [['ps', '-axo', 'pid=,command=']])

    def test_environ_of_one_process(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(stdout='/usr/local/bin/agent --x HOME=/h A=1\n')
        self.assertEqual(machine.process_environ(run, '10'), '/usr/local/bin/agent --x HOME=/h A=1\n')
        self.assertEqual(calls, [['ps', 'eww', '-o', 'command=', '-p', '10']])

    def test_unreadable_is_empty(self):
        def run(cmd, **kw):
            raise OSError('no ps')
        self.assertEqual(machine.process_commands(run), [])
        self.assertEqual(machine.process_environ(run, '10'), '')


if __name__ == '__main__':
    unittest.main()
