"""実行環境のアダプター Orca: 窓口どうしでコンテナを融通するとき (コアの coord_resources) の、 worktree ・タブ・Run・通知の読み方。
worktree ps・tab list・orchestration run-current|send の答えをインターフェースの一般の形にする所を確認する。
分類と選び方そのものはコアの tests/test_coord_resources.py が試しのアダプターで確認する"""
import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_resources as cr  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('runtime')
NOW = 1_800_000_000.0
H = 3600


def ms(seconds_ago):
    return int((NOW - seconds_ago) * 1000)


def agent(state, ago):
    return {'paneKey': 'structured-agent-session-fake:1', 'state': state, 'stateStartedAt': ms(ago), 'updatedAt': ms(ago)}


def wt(path, *agents, main=False, last_activity_ago=None):
    return {'path': path, 'isMainWorktree': main, 'agents': list(agents),
            'lastActivityAt': ms(last_activity_ago) if last_activity_ago is not None else None}


class Runner:
    def __init__(self, worktrees=(), tabs=(), send_ok=True):
        self.wts, self.tabs, self.send_ok = list(worktrees), list(tabs), send_ok
        self.calls = []

    def __call__(self, cmd, timeout=60):
        self.calls.append(cmd)
        if cmd[1:3] == ['worktree', 'ps']:
            return 0, json.dumps({'ok': True, 'result': {'worktrees': self.wts}}), ''
        if cmd[1:3] == ['tab', 'list']:
            return 0, json.dumps({'ok': True, 'result': {'tabs': self.tabs}}), ''
        if cmd[1:3] == ['orchestration', 'send']:
            return 0, json.dumps({'ok': self.send_ok}), ''
        if cmd[1:3] == ['orchestration', 'run-current']:
            return 0, json.dumps({'ok': True, 'result': {'run': {'id': 'run-self'}}}), ''
        raise AssertionError(f'試しの答えを用意していないコマンド: {cmd}')


class Worktrees(unittest.TestCase):
    def test_agents_state_and_times_become_busy_and_last_active(self):
        r = Runner([wt('/w/idle/', agent('done', 3 * H)), wt('/w/busy', agent('working', 10 * H)), wt('/w/blocked', agent('blocked', 10 * H)),
                    wt('/w/none'), wt('/repo', main=True, last_activity_ago=10 * H)])
        got = cr.runtime_worktrees(r)
        self.assertEqual(got['/w/idle'], {'main': False, 'busy': False, 'last_active_s': NOW - 3 * H})
        self.assertTrue(got['/w/busy']['busy'])
        self.assertTrue(got['/w/blocked']['busy'])
        self.assertIsNone(got['/w/none']['last_active_s'])
        self.assertEqual(got['/repo'], {'main': True, 'busy': False, 'last_active_s': NOW - 10 * H})
        self.assertAlmostEqual(cr.idle_seconds(got['/w/idle'], NOW), 3 * H, delta=1)
        self.assertEqual(cr.idle_seconds(got['/w/busy'], NOW), 0)

    def test_tabs_of_every_worktree_with_loaded_or_active(self):
        r = Runner(tabs=[{'url': 'http://localhost:18240/a', 'loaded': False}, {'url': 'http://localhost:18240/b', 'active': True}, {}])
        self.assertEqual(cr.browser_pages(r), [{'url': 'http://localhost:18240/a', 'loaded': False},
                                              {'url': 'http://localhost:18240/b', 'loaded': True}, {'url': '', 'loaded': False}])
        self.assertIn(['tab', 'list', '--worktree', 'all', '--json'], [c[1:] for c in r.calls])

    def test_tab_reason_uses_the_runtime_word(self):
        stacks = {'p-map': {'project': 'p-map', 'working_dir': '/w/map', 'mem_bytes': 1, 'ports': {18106}, 'containers': 2}}
        rows = cr.classify(stacks, [], {}, [{'url': 'http://localhost:18106/main', 'loaded': False}], NOW)
        self.assertIn(f"{impl.WORDS.get('view') or '本人のタブ'}で開いている (1 枚)", rows[0]['reasons'])

    def test_run_current_and_status_to_another_coordinator(self):
        r = Runner()
        self.assertEqual(cr.current_run(r), 'run-self')
        self.assertTrue(impl.notify('run-peer', 'RECLAIMED peer-pr', '地図の担当のコンテナを止めた', runner=r)[0])
        send = r.calls[-1]
        self.assertEqual((send[send.index('--to') + 1], send[send.index('--subject') + 1], send[send.index('--body') + 1]),
                         ('run:run-peer', 'RECLAIMED peer-pr', '地図の担当のコンテナを止めた'))
        self.assertFalse(impl.notify('run-peer', 's', 'b', runner=Runner(send_ok=False))[0])


if __name__ == '__main__':
    unittest.main()
