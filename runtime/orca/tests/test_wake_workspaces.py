"""実行環境のアダプター Orca の worktree の一覧 (worktree ps の答え) を、インターフェースの workspace_rows で一般の形にして、
コアの coord_wake の「1 つの worktree に並行のセッション」と「子の worktree の形の崩れ」の判定まで通して確認する。
PR と既定のブランチの問い合わせ (インターフェース codehost) は試しの関数に置き換え、コードホストのアダプターに頼らない"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_wake  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('runtime')
T0 = 1_428_480_000


class Workspaces(unittest.TestCase):
    def setUp(self):
        self.config = {'children': {'child-b': 'sess-b', 'aud': 'sess-aud'}, 'auditor': 'aud'}
        self.seen = {}

    def test_workspace_rows(self):
        ps = {'result': {'worktrees': [{'path': '/w/app/child-a/', 'repo': 'app', 'branch': 'refs/heads/x', 'worktreeInstanceId': 'i', 'parentWorktreeInstanceId': 'p',
                                        'agents': [{'paneKey': 'structured-agent-session-claude_1a2b3c4d_x:p', 'agentType': 'claude', 'state': 'done',
                                                    'stateStartedAt': 5000, 'conversationName': 't'},
                                                   {'paneKey': 'y', 'parentPaneKey': 'p', 'agentType': 'claude'}, {'paneKey': 'z', 'agentType': 'shell'}]}]}}
        self.assertEqual(impl.workspace_rows(ps), [{'name': 'child-a', 'path': '/w/app/child-a/', 'branch': 'x', 'repo': 'app', 'id': 'i', 'parent_id': 'p',
                                                    'agents': [{'sid': 'claude_1a2b3c4d_x', 'state': 'done', 'since_s': 5.0, 'title': 't'}]}])

    def test_delivered_message(self):
        d = impl.delivered_message('──── From: X (status) ────\nSubject: Re: 件名\n本文\n[Reply: orca orchestration reply --id m]\n────')
        self.assertEqual((d['subject'], d['body']), ('Re: 件名', '本文'))
        self.assertNotIn('Subject', d['text'])
        self.assertEqual(impl.normalize_message({'id': 'c', 'createdAt': 'x'})['created_at'], 'x')

    def test_parallel_session_is_raised_once_not_woken(self):
        # 同じ worktree に 2 つ目のセッションがあり、片方が 26 時間止まっている
        ps = {'result': {'worktrees': [{'path': '/w/child-b', 'agents': [
            {'paneKey': 'structured-agent-session-claude_1a2b3c4d_x:p', 'agentType': 'claude', 'state': 'done', 'stateStartedAt': (T0 - 26 * 3600) * 1000,
             'conversationName': '帳票の余白の詰め'},
            {'paneKey': 'structured-agent-session-claude_5e6f7a8b_x:p', 'agentType': 'claude', 'state': 'working', 'stateStartedAt': (T0 - 90) * 1000},
            {'paneKey': 'x', 'parentPaneKey': 'p', 'agentType': 'claude', 'state': 'done', 'stateStartedAt': 0}]},  # 親のある行 (下位のエージェント) は数に入れない
            {'path': '/w/child-d', 'agents': [{'paneKey': 'structured-agent-session-claude_2:p', 'agentType': 'claude', 'state': 'done', 'stateStartedAt': 0}]}]}}
        agents = coord_wake.worktree_agents(ps)
        self.config['children']['child-d'] = 'sess-d'
        got = coord_wake.parallel_due(self.config, T0, self.seen, paths_of=lambda c: [], agents=agents)
        self.assertEqual([(c, m) for c, _, m in got], [('child-b', 26 * 60)])
        self.assertIn('帳票の余白の詰め', got[0][1])
        # 通知は 1 度に限る。T0 + 390 のように分の境目をまたぐ時刻でも、もう出さない
        for later in (T0 + 45, T0 + 240, T0 + 390, T0 + 3540):
            self.assertEqual(coord_wake.parallel_due(self.config, later, self.seen, paths_of=lambda c: [], agents=agents), [], later)
        # 片方のセッションが無くなれば、前に通知した記録があっても通知しない
        one = {'child-b': agents['child-b'][1:]}
        self.seen.clear()
        self.assertEqual(coord_wake.parallel_due(self.config, T0, self.seen, paths_of=lambda c: [], agents=one), [])
        # 30 分たっていない・動いている 2 つ目は出さない
        busy = {'child-b': [dict(agents['child-b'][0], since_s=T0 - 900), agents['child-b'][1]]}
        self.assertEqual(coord_wake.parallel_due(self.config, T0, {}, paths_of=lambda c: [], agents=busy), [])

    def test_workspace_shape_is_raised_once(self):
        # 崩れの 3 つの形: マージ済みの hotfix のブランチ (main 宛て)、リポジトリの違う孫の worktree、セッションが 2 つ
        pane = lambda st: {'paneKey': 'structured-agent-session-claude_x:p', 'agentType': 'claude', 'state': st}  # noqa: E731
        ps = {'result': {'worktrees': [
            {'path': '/w/app/child-a', 'repo': 'app', 'branch': 'refs/heads/hotfix/label-size', 'worktreeInstanceId': 'i-a',
             'agents': [pane('done'), pane('done')]},
            {'path': '/w/ops/child-a-sub', 'repo': 'ops', 'parentWorktreeInstanceId': 'i-a', 'branch': 'refs/heads/x', 'agents': []},
            {'path': '/w/app/child-b', 'repo': 'app', 'branch': 'refs/heads/work/child-b', 'worktreeInstanceId': 'i-b', 'agents': [pane('working')]},
            {'path': '/w/ops/child-c', 'repo': 'ops', 'branch': 'refs/heads/feat/c', 'worktreeInstanceId': 'i-c', 'agents': []}]}}
        calls = []

        # PR と既定のブランチはコードホストに聞く (インターフェース codehost)。ここでは Orca の一覧の読み方と判定の流れだけを見るので、一般の形で返す
        def prs(path, branch, run):
            calls.append(path)
            return [{'number': 309, 'state': 'merged', 'base': 'main'}] if path.endswith(('child-a', 'child-c')) else [{'number': 1, 'state': 'open', 'base': 'develop'}]

        def default(path, run):
            return 'main' if '/ops/' in path else 'develop'
        config = {'children': {'child-a': 'sess-a', 'child-b': 'sess-b', 'child-c': 'sess-c'}}
        idle = lambda c: c in ('child-a', 'child-c')  # noqa: E731
        with mock.patch.object(coord_wake, 'branch_prs', prs), mock.patch.object(coord_wake, 'default_branch', default):
            got = dict(coord_wake.shape_due(config, ps, T0, self.seen, idle))
            self.assertEqual(sorted(got), ['child-a', 'child-c'])
            self.assertIn('マージ済みのブランチ', ' '.join(got['child-c']))
            text = ' '.join(got['child-a'])
            # 製品の流れに固有の崩れ (PR の宛て先の決まり) はプロジェクトのレイヤーの登録で、ここでは見ない
            for part in ('マージ済みのブランチ', '孫の worktree /w/ops/child-a-sub (別のリポジトリ ops)', 'セッションが 2 つ'):
                self.assertIn(part, text)
            self.assertEqual(sorted(calls), ['/w/app/child-a', '/w/ops/child-c'])  # PR を問い合わせるのは手の空いている子のブランチに限る
            self.assertEqual(coord_wake.shape_due(config, ps, T0 + 420, self.seen, idle), [])  # 同じ崩れは 1 度だけ
            self.assertEqual(len(calls), 2)  # 一度読んだ PR は 6 時間のあいだ問い合わせ直さない
            # phase が done の子は、マージ済みのブランチのままふりかえり (retro) を待つのが通常なので通知しない
            self.assertEqual([c for c, _ in coord_wake.shape_due(config, ps, T0, {}, idle, closed={'child-c'})], ['child-a'])
            self.assertEqual(len(coord_wake.shape_due(config, ps, T0, {}, idle)), 2)


if __name__ == '__main__':
    unittest.main()
