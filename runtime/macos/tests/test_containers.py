"""PC のアダプター macOS: コンテナのツール Docker のコマンドと出力の読み方 (コアの coord_resources が machine.container_cmd を通して使う)。
docker ps・docker stats・docker info の出力をスタックごとのメモリにし、docker compose で止める・再開させることを確認する。
分類と選び方そのものはコアの tests/test_coord_resources.py が試しのアダプターで確認する"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_resources as cr  # noqa: E402

GIB = 1024 ** 3


class Runner:
    def __init__(self, ps, stats, mem_total=17_500_000_000):
        self.ps, self.stats, self.mem_total = ps, stats, mem_total
        self.calls = []

    def __call__(self, cmd, timeout=60):
        self.calls.append(cmd)
        if cmd[:2] == ['docker', 'ps']:
            return 0, '\n'.join(self.ps) + '\n', ''
        if cmd[:2] == ['docker', 'stats']:
            return 0, '\n'.join(self.stats) + '\n', ''
        if cmd[:2] == ['docker', 'info']:
            return 0, f'{self.mem_total}\n', ''
        raise AssertionError(f'試しに無いコマンド: {cmd}')


def stack(name, gib, port):
    """試しのスタック: 名前 s-<name> の compose に、メモリを gib 使う worker と、ホストへ port を出す gate の 2 つ"""
    proj, wd = f's-{name}', f'/src/{name}'
    ps = [f'{proj}-worker-1\t{proj}\t{wd}\t7070/tcp', f'{proj}-gate-1\t{proj}\t{wd}\t0.0.0.0:{port}->81/tcp, [::]:{port}->81/tcp']
    stats = [f'{proj}-worker-1\t{gib}GiB / 16GiB', f'{proj}-gate-1\t48MiB / 16GiB']
    return ps, stats


class Containers(unittest.TestCase):
    def test_compose_projects_are_stacks_with_ports_and_memory(self):
        ps, stats = stack('q', 3, 18081)
        r = Runner(ps, stats + ['lone-helper\t2GiB / 16GiB'])  # compose に属さないコンテナも、VM のメモリの使用には数える
        stacks, used = cr.container_stacks(r)
        self.assertEqual(stacks['s-q']['ports'], {18081})
        self.assertEqual(stacks['s-q']['mem_bytes'], 3 * GIB + 48 * 1024 ** 2)
        self.assertEqual(stacks['s-q']['working_dir'], '/src/q')
        self.assertEqual(used, 5 * GIB + 48 * 1024 ** 2)
        self.assertEqual(cr.container_mem_total(r), 17_500_000_000)
        self.assertEqual([c[:2] for c in r.calls], [['docker', 'ps'], ['docker', 'stats'], ['docker', 'info']])

    def test_stop_and_start_are_compose_commands_and_named_in_the_notice(self):
        self.assertEqual(cr.machine.container_cmd('stop_group', 's-q'), ['docker', 'compose', '-p', 's-q', 'stop'])
        row = {'project': 's-q', 'mem_bytes': 3 * GIB, 'child': 'job-q', 'idle_s': 5 * 3600, 'phase': 'done', 'worktree': '/src/q'}
        body = cr.stop_message(row, '試しの窓口')
        self.assertIn('docker compose -p s-q start', body)
        self.assertIn('docker compose -p s-q stop', body)
        self.assertIn(cr.machine.word('container'), body)


class SizesTest(unittest.TestCase):
    """docker stats の大きさの読み方"""
    def test_sizes(self):
        import layers
        impl = layers.impl('machine')
        self.assertEqual(impl.parse_size('2.25GiB'), int(2.25 * GIB))
        self.assertEqual(impl.parse_size('96MiB'), 96 * 1024 ** 2)
        self.assertEqual(impl.parse_size('35kB'), 35_000)
        self.assertEqual(impl.parse_size('--'), 0)  # docker stats が値を出せないときの記号


if __name__ == '__main__':
    unittest.main()
