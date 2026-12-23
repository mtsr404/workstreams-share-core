"""コードホストのアダプター GitHub: インターフェース (codehost) の問い合わせを gh の argv にし、gh の答えをインターフェースの一般の形にする所。
gh の argv と答えの形は、ここで確認する (コアのテストは試しのアダプターでインターフェースの一般の形だけを見る)"""
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import codehost  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('codehost')


def gh(stdout, code=0):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return mock.Mock(returncode=code, stdout=json.dumps(stdout), stderr='')
    run.calls = calls
    return run


class Argv(unittest.TestCase):
    def test_pr_view_asks_the_right_repo(self):
        run = gh({'state': 'MERGED', 'mergedAt': '2015-03-28T06:00:00Z', 'baseRefName': 'main'})
        pr = codehost.pr_view('45', run=run, repo='org/app2', fields='state,merged_at,base')
        self.assertEqual(run.calls[0], ['gh', 'pr', 'view', '45', '--repo', 'org/app2', '--json', 'state,mergedAt,baseRefName'])
        self.assertEqual(pr, {'state': 'merged', 'merged_at': '2015-03-28T06:00:00Z', 'base': 'main'})

    def test_pr_list_reads_head_and_author_login(self):
        run = gh([{'number': 123, 'headRefName': 'a', 'title': 't', 'author': {'login': 'm'}}])
        rows = codehost.pr_list(run=run, repo='org/app', state='open', limit=200, fields='number,head,title,author')
        self.assertEqual(run.calls[0][:3], ['gh', 'pr', 'list'])
        self.assertIn('headRefName', run.calls[0][run.calls[0].index('--json') + 1])
        self.assertEqual(rows, [{'number': 123, 'head': 'a', 'title': 't', 'author': 'm'}])

    def test_pr_list_reads_conflict(self):
        run = gh([{'number': 1, 'isDraft': False, 'mergeable': 'CONFLICTING'}, {'number': 2, 'isDraft': False, 'mergeable': 'MERGEABLE'}])
        rows = codehost.pr_list(run=run, repo='org/app', fields='number,draft,conflict')
        self.assertIn('number,isDraft,mergeable', run.calls[0])
        self.assertEqual([p['conflict'] for p in rows], [True, False])

    def test_run_list_reads_workflow_name(self):
        run = gh([{'workflowName': 'Weekly docs', 'conclusion': 'failure', 'status': 'completed', 'createdAt': '2015-03-30T06:00:07Z', 'url': 'u1'}])
        rows = codehost.run_list(run=run, repo='org/app', branch='release', limit=60, fields='workflow,conclusion,created_at,url,status')
        self.assertEqual(run.calls[0][:3], ['gh', 'run', 'list'])
        self.assertEqual(run.calls[0][run.calls[0].index('--branch') + 1], 'release')
        self.assertEqual(rows, [{'workflow': 'Weekly docs', 'status': 'completed', 'conclusion': 'failure', 'created_at': '2015-03-30T06:00:07Z', 'url': 'u1'}])

    def test_unreadable_is_none(self):
        self.assertIsNone(codehost.run_list(run=gh([], code=1), repo='org/app'))


class Urls(unittest.TestCase):
    def test_pr_url(self):
        self.assertEqual(codehost.pr_url('org/app', 1001), 'https://github.com/org/app/pull/1001')
        self.assertTrue(impl.PR_URL.fullmatch('https://github.com/org/app2/pull/97'))


class RunIds(unittest.TestCase):
    """文の中のワークフローの回の番号 (インターフェース codehost.run_id_pattern)"""

    def test_url_and_long_numbers_are_runs(self):
        pat = codehost.run_id_pattern()
        self.assertEqual(pat.findall('nightly 12345678901 で通った'), ['12345678901'])
        self.assertEqual(pat.findall('nightly 123456789012 で通った'), ['123456789012'])
        self.assertEqual(pat.findall('https://github.com/org/app/actions/runs/123/job/4'), ['123'])

    def test_short_numbers_and_paths_are_not_runs(self):
        pat = codehost.run_id_pattern()
        self.assertEqual(pat.findall('PR 1234 と 1426000000 秒'), [])
        self.assertEqual(pat.findall('v/12345678901 abc12345678901'), [])


class RecentWork(unittest.TestCase):
    """担当へ回す前に、もう済んだ PR・コミットが無いかを突き合わせる処理 (coord_common.recent_prs_all・base_commits) が読むインターフェース"""

    def test_pr_list_with_body_for_every_state(self):
        run = gh([{'number': 7, 'title': '題', 'body': '本文', 'state': 'MERGED', 'mergedAt': '2015-05-12T01:00:00Z', 'baseRefName': 'dev'}])
        rows = codehost.pr_list(run=run, repo='org/app', state='all', limit=200, fields='number,title,body,state,merged_at,base')
        self.assertEqual(run.calls[0], ['gh', 'pr', 'list', '--repo', 'org/app', '--state', 'all', '--limit', '200', '--json',
                                        'number,title,body,state,mergedAt,baseRefName'])
        self.assertEqual(rows, [{'number': 7, 'state': 'merged', 'merged_at': '2015-05-12T01:00:00Z', 'base': 'dev', 'title': '題', 'body': '本文'}])

    def test_branch_commits_reads_the_remote_branch_without_merges(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout='a1b2c3d\t2015-05-12\t題 A\nb2c3d4e\t2015-05-11\t題\tB\n', stderr='')
        self.assertEqual(codehost.branch_commits('/repo', 'dev', limit=300, run=run),
                         [{'sha': 'a1b2c3d', 'day': '2015-05-12', 'subject': '題 A'}, {'sha': 'b2c3d4e', 'day': '2015-05-11', 'subject': '題\tB'}])
        self.assertEqual(calls[0], ['git', '-C', '/repo', 'log', 'origin/dev', '-n', '300', '--no-merges', '--format=%h%x09%ad%x09%s', '--date=short'])

    def test_branch_commits_unreadable_is_none(self):
        self.assertIsNone(codehost.branch_commits('/repo', 'dev', run=lambda cmd, **kw: mock.Mock(returncode=128, stdout='', stderr='x')))



class ReadyGate(unittest.TestCase):
    """coord-ci-watch が監視の前に呼ぶ ready_gate。push の直後に ready にすると、draft のときの内容の回が ready の少し後に 1 つだけ立つことがある"""
    PUSH, READY = '2099-01-01T10:00:00Z', '2099-01-01T10:00:01Z'

    def fake(self, runs, push=PUSH, ready=READY, draft=False):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            path = cmd[2] if cmd[:2] == ['gh', 'api'] else ''
            if cmd[:3] == ['gh', 'pr', 'view']:
                out = json.dumps({'isDraft': draft, 'headRefOid': 'abc123', 'headRefName': 'me/fix'})
            elif '/timeline' in path:
                out = (ready or '') + '\n'
            elif '/activity' in path:
                out = (push or '') + '\n'
            elif '/actions/runs' in path:
                out = ''.join(f'{n}\t{t}\n' for n, t in runs)
            else:
                return mock.Mock(returncode=1, stdout='', stderr='')
            return mock.Mock(returncode=0, stdout=out, stderr='')
        run.calls = calls
        return run

    def gate(self, run):
        clock = [0.0]

        def sleep(s):
            clock[0] += s
        return impl.ready_gate('12', run=run, sleep=sleep, now=lambda: clock[0], wait_s=60, poll_s=20)

    def test_push_right_before_ready_needs_a_second_run(self):
        run = self.fake([('PR Test', '2099-01-01T10:00:05Z'), ('Preview', '2099-01-01T10:00:05Z')])
        msg = self.gate(run)
        self.assertIn('READY RUN MISSING: PR #12', msg)
        self.assertIn('1 秒前に push', msg)
        self.assertIn('gh pr ready 12 --undo && gh pr ready 12', msg)
        self.assertIn('refs%2Fheads%2Fme%2Ffix', ' '.join(c[2] for c in run.calls if '/activity' in ' '.join(c)))
        self.assertIn('head_sha=abc123', ' '.join(c[2] for c in run.calls if '/actions/runs' in ' '.join(c)))

    def test_push_right_before_ready_passes_once_the_ready_run_exists(self):
        run = self.fake([('PR Test', '2099-01-01T10:00:05Z'), ('PR Test', '2099-01-01T10:00:08Z')])
        self.assertIsNone(self.gate(run))

    def test_plain_ready_needs_one_run_after_ready(self):
        old_push = '2099-01-01T09:00:00Z'
        self.assertIsNone(self.gate(self.fake([('PR Test', '2099-01-01T10:00:06Z')], push=old_push)))
        msg = self.gate(self.fake([('PR Test', '2099-01-01T09:00:05Z')], push=old_push))
        self.assertIn('ready の後の回が無い', msg)

    def test_draft_never_ready_or_unreadable_do_not_stop(self):
        self.assertIsNone(self.gate(self.fake([], draft=True)))
        self.assertIsNone(self.gate(self.fake([], ready='')))

        def broken(cmd, **kw):
            return mock.Mock(returncode=1, stdout='', stderr='')
        self.assertIsNone(self.gate(broken))



class PrCommand(unittest.TestCase):
    def test_kinds_and_numbers(self):
        self.assertEqual(impl.pr_command('gh pr ready 12'), ('ready', '12'))
        self.assertEqual(impl.pr_command('cd /w && gh pr merge 12 --merge'), ('merge', '12'))
        self.assertEqual(impl.pr_command('gh pr create --draft --title t'), ('create', None))
        self.assertEqual(impl.pr_command('gh pr ready'), ('ready', None))
        self.assertIsNone(impl.pr_command('gh pr view 12'))

    def test_back_to_draft_is_not_ready(self):
        self.assertIsNone(impl.pr_command('gh pr ready 12 --undo'))
        self.assertEqual(impl.pr_command('gh pr ready 12 --undo && gh pr ready 12'), ('ready', '12'))



class Cost(unittest.TestCase):
    """Actions の費用と上限: 答えの行 (gh の --jq を当てた文) を日ごとの額にする"""
    def run_lines(self, *lines, code=0):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(returncode=code, stdout='\n'.join(lines) + '\n', stderr='')
        run.calls = calls
        return run

    def test_days_are_summed(self):
        run = self.run_lines('ok', '2015-03-01 0', '2015-03-02 1.5', '2015-03-02 0.25')
        self.assertEqual(codehost.ci_cost('org', 2015, 3, run=run), {'2015-03-01': 0.0, '2015-03-02': 1.75})
        self.assertEqual(run.calls[0][:3], ['gh', 'api', '/organizations/org/settings/billing/usage?year=2015&month=3'])
        self.assertIn('"\\(.date[:10]) \\(.netAmount)"', run.calls[0][-1])

    def test_a_month_without_cost_is_not_a_failure(self):
        self.assertEqual(codehost.ci_cost('org', 2015, 3, run=self.run_lines('ok')), {})
        self.assertIsNone(codehost.ci_cost('org', 2015, 3, run=self.run_lines(code=1)))

    def test_budget(self):
        self.assertEqual(codehost.ci_budget('org', run=self.run_lines('40')), 40.0)
        self.assertIsNone(codehost.ci_budget('org', run=self.run_lines('')))


if __name__ == '__main__':
    unittest.main()
