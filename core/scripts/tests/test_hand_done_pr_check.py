"""ledger hand・child add は、タスクの内容と重なるマージ済みの PR や作業の元のブランチのコミットがあれば、それを並べて止める。
--checked に確認した結果を書けば通す。重なりの数え方 (短すぎる文・タスクが待つ PR・閉じた PR を外す) と、PR とコミットの読み先も確認する"""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import CODEHOST, FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_ledger_cmd  # noqa: E402

PR123 = {'ref': '#123', 'title': '地図の凡例から、色の無い「その他」の欄を外す', 'state': 'merged', 'merged': '2015-06-12', 'base': 'trunk',
         'text': '地図の凡例から、色の無い「その他」の欄を外す 地図の右下の凡例から「その他」の欄を外します。どの色とも結び付かない欄でした。'
                 '色の一覧は、凡例の「すべて」から開けます。凡例を二段階にしたときに外しておくべき欄でした'}
OTHER = {'ref': '#100', 'title': '週の表の列の幅をそろえる', 'text': '週の表の列の幅をそろえる', 'state': 'merged', 'merged': '2015-05-29', 'base': 'trunk'}
ROW = {'id': 'F-row-a', 'what': '地図の凡例の「その他」の欄 (どの色とも結び付かない) を外す。凡例を二段階にしたときに外しておくべきだったもの',
       'needs': '凡例の作り手が直すかを見る。直さなければ担当を立てる'}


class Candidates(unittest.TestCase):
    def test_finished_pr_stops(self):
        lines = cc.done_pr_stop_lines(ROW['what'], [PR123, OTHER])
        self.assertTrue(lines and lines[0].startswith(f"#123 ({cc.codehost.word('pr_merged')} trunk 2015-06-12)"), lines)

    def test_unrelated_or_short_or_known_does_not_stop(self):
        self.assertEqual(cc.done_pr_stop_lines('朝の配信の宛先を一人ふやす件', [PR123, OTHER]), [])
        self.assertEqual(cc.done_pr_stop_lines('その他', [PR123]), [])  # 短すぎる文は突き合わせない
        self.assertEqual(cc.done_pr_stop_lines(ROW['what'] + ' (#123 を trunk に入れる)', [PR123]), [])  # タスクに書いてある PR はタスクが待つ PR
        self.assertEqual(cc.done_pr_stop_lines(ROW['what'], [dict(PR123, state='closed')]), [])  # マージされずに閉じた PR は、済んだ証拠にならない

    def test_base_branch_commit_is_also_checked(self):
        commit = dict(PR123, ref='a1b2c3d', state='commit')
        self.assertIn('trunk のコミット', cc.done_pr_stop_lines(ROW['what'], [], [commit])[0])


class Sources(unittest.TestCase):
    """PR とコミットは、コードホストのインターフェースから読む。アダプターが無ければ突き合わせる物は無い"""

    def test_no_code_host_reads_nothing(self):
        with tempfile.TemporaryDirectory() as d, FakeLayers(), mock.patch.object(cc, 'pr_repos', lambda: {'': 'org/app'}):
            self.assertEqual(cc.recent_prs_all(dash=d), [])
            self.assertEqual(cc.base_commits('/repo', 'trunk'), [])

    def test_recent_prs_of_every_repo_with_a_cache(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            rows = [{'number': 7, 'title': '題', 'body': '本文', 'state': 'merged', 'merged_at': '2015-06-12T01:00:00Z', 'base': 'trunk'}]
            return subprocess.CompletedProcess(argv, 0, json.dumps(rows), '')
        with tempfile.TemporaryDirectory() as d, FakeLayers(codehost={'impl': CODEHOST}), \
                mock.patch.object(cc, 'pr_repos', lambda: {'': 'org/app', 'docs': 'org/docs-site'}):
            prs = cc.recent_prs_all(dash=d, now_s=1000, run=run)
            self.assertEqual([p['ref'] for p in prs], ['#7', 'docs#7'])
            self.assertEqual(prs[0], {'ref': '#7', 'title': '題', 'text': '題 本文', 'state': 'merged', 'merged': '2015-06-12', 'base': 'trunk'})
            self.assertEqual([a[a.index('--repo') + 1] for a in calls], ['org/app', 'org/docs-site'])
            self.assertEqual((calls[0][calls[0].index('--state') + 1], calls[0][calls[0].index('--limit') + 1]), ('all', '200'))
            self.assertEqual(cc.recent_prs_all(dash=d, now_s=1000 + 599, run=run), prs)  # 10 分はコピーを読む
            self.assertEqual(len(calls), 2)

    def test_base_commits_from_the_code_host(self):
        impl = CODEHOST + '''

def branch_commits(path, branch, limit=300, run=None, timeout=30):
    return [{'sha': 'a1b2c3d', 'day': '2015-06-12', 'subject': f'{path} {branch} {limit}'}]
'''
        with FakeLayers(codehost={'impl': impl}):
            self.assertEqual(cc.base_commits('/repo', 'trunk'),
                             [{'ref': 'a1b2c3d', 'title': '/repo trunk 300', 'text': '/repo trunk 300', 'state': 'commit', 'merged': '2015-06-12', 'base': 'trunk'}])
            self.assertEqual(cc.base_commits('', 'trunk'), [])

    def test_base_branch_is_the_layer_value(self):
        with FakeLayers(project={'impl': "BASE_BRANCH = 'trunk'\n"}):
            self.assertEqual(cc.work_base_branch('/repo'), 'trunk')
        with FakeLayers():
            self.assertIsNone(cc.work_base_branch(''))


class Gate(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.state = os.path.join(t.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'ledger': {'found': [dict(ROW)]}, 'children': []}, f, ensure_ascii=False)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', t.name),
                  mock.patch.object(coord, 'load_config', return_value={'children': {'legend-a': 's'}, 'coordinator_worktree': ''}),
                  mock.patch.object(cc, 'recent_prs_all', return_value=[PR123, OTHER]), mock.patch.object(cc, 'base_commits', return_value=[]),
                  mock.patch.object(coord_ledger_cmd, 'hand_rows_to_child')):
            p.start()
            self.addCleanup(p.stop)

    def hand(self, **kw):
        a = argparse.Namespace(row_ids=['F-row-a'], to='child:legend-a', revisit=None, status=None, over_cap=None, checked=None)
        for k, v in kw.items():
            setattr(a, k, v)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.ledger_hand(a)
                return 0, out.getvalue()
            except SystemExit as e:
                return e.code, out.getvalue() + str(e.code)

    def test_hand_to_a_child_stops_and_shows_the_pr(self):
        code, out = self.hand()
        self.assertNotEqual(code, 0)
        self.assertIn('#123', out)
        self.assertIn('--checked', out)
        with open(self.state) as f:
            self.assertNotIn('mover', json.load(f)['ledger']['found'][0])  # 止めたときはタスクの mover を書き換えない

    def test_a_child_name_without_the_prefix_is_checked_too(self):
        code, out = self.hand(to='legend-a')
        self.assertNotEqual(code, 0)
        self.assertIn('#123', out)

    def test_checked_result_lets_it_through(self):
        code, out = self.hand(checked='#123 は凡例の「その他」だけ。表の側の「その他」の列は残る')
        self.assertEqual(code, 0, out)
        self.assertIn('済んでいそうな PR の確認: #123 は凡例の「その他」だけ', out)

    def test_too_short_checked_does_not_let_it_through(self):
        code, _ = self.hand(checked='見た')
        self.assertNotEqual(code, 0)

    def test_hand_to_coordinator_or_person_is_not_checked(self):
        with mock.patch.object(coord_ledger_cmd, 'mover_or_die', return_value={'kind': 'coord'}):
            code, out = self.hand(to='coord')
        self.assertEqual(code, 0, out)

    def test_child_add_stops_too(self):
        a = argparse.Namespace(key='legend-a', title='地図の凡例の「その他」の欄を外す。凡例を二段階にしたときに外しておくべきだったもの', repo='repo-a',
                               tickets='', stage='着手', phase='working', badge='', now='', next='', note='', session=None, area=None, checked=None)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            coord.child_add(a)
        with open(self.state) as f:
            self.assertEqual(json.load(f)['children'], [])


if __name__ == '__main__':
    unittest.main()
