"""担当を閉じるとき、その担当が持つ開いた PR を、受け持つ人のいない状態にしない。
受け持つ人がいない PR は誰にも動かされずに止まる。閉じる操作は止めずに、次の 2 つで拾う:
archive の時点で窓口のスクリプトが PR のタスクを足すか付け替えて 1 件ずつ伝え、監視は 1 日 1 回、--pr のタスクが無い PR を窓口へ伝える"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fakes import CODEHOST, FakeLayers, codehost_opt  # noqa: E402
from test_movers import Base, coord, cm  # noqa: E402
import layers  # noqa: E402
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402

REAL_ARCHIVE_OPEN_PRS = coord.archive_open_prs  # Base が空の関数に差し替える前の実物を取っておく
REPOS = {'': 'acme/shop', 'docs': 'acme/shop-docs'}  # 試しのプロジェクトのリポジトリ (layers の repos)

PR103 = {'ref': '#103', 'head': 'dev/child-a', 'title': '凡例の色', 'author': 'dev'}
DOCS17 = {'ref': 'docs#17', 'head': 'fix/legend-note', 'title': 'note', 'author': 'dev'}

_REPOS_PATCH = mock.patch.object(cc, 'pr_repos', lambda: dict(REPOS))
# 試しのコードホスト (fakes.CODEHOST: argv は ['ch', <kind>, ...]、答えはインターフェースの一般の欄の名前)
_LAYERS = FakeLayers(codehost={'impl': CODEHOST})


def setUpModule():
    _REPOS_PATCH.start()
    _LAYERS.__enter__()


def tearDownModule():
    _LAYERS.__exit__(None, None, None)
    _REPOS_PATCH.stop()


def fake_run(prs_by_repo, branch='', reflog=''):
    def run(cmd, **kw):
        if cmd[:2] == ['ch', 'pr_list']:
            repo = codehost_opt(cmd, 'repo')
            rows = prs_by_repo.get(repo)
            return mock.Mock(returncode=0 if rows is not None else 1, stdout=json.dumps(rows or []), stderr='')
        if 'branch' in cmd:
            return mock.Mock(returncode=0, stdout=branch + '\n', stderr='')
        if 'reflog' in cmd:
            return mock.Mock(returncode=0, stdout=reflog, stderr='')
        raise AssertionError(cmd)
    return run


class Refs(unittest.TestCase):
    def test_pr_ref_forms(self):
        for v, want in (('103', '#103'), ('#103', '#103'), ('shop#103', '#103'), ('docs#17', 'docs#17'),
                        ('shop-docs#17', 'docs#17'), ('acme/shop-docs#17', 'docs#17'), ('x#1', None), ('', None)):
            self.assertEqual(cc.pr_ref(v), want, v)
        self.assertEqual(cc.pr_repo_num('docs#17'), ('acme/shop-docs', '17'))
        self.assertEqual(cc.pr_repo_num('103'), ('acme/shop', '103'))

    def test_docs_pr_is_looked_up_in_docs(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout=json.dumps({'state': 'merged', 'merged_at': '2015-03-21T06:00:00Z', 'base': 'main'}))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cc.pr_state('docs#17', dash=d, run=run)['state'], 'merged')
            self.assertEqual(cc.pr_state('#17', dash=d, run=run)['state'], 'merged')  # コピーは別に持つ
        self.assertEqual([(c[:3], codehost_opt(c, 'repo')) for c in calls], [(['ch', 'pr_view', '17'], 'acme/shop-docs'), (['ch', 'pr_view', '17'], 'acme/shop')])

    def test_merged_docs_row_closes(self):
        state = {'ledger': {'docs': [{'id': 'P-docs17', 'pr': 'docs#17', 'status': 'docs#17 のマージ待ち'}]}}
        done = cc.close_rows_on_merged_pr(state, '2015-03-21 21:30', pr=lambda n: {'state': 'merged', 'base': 'main', 'merged_at': '2015-03-21'} if n == 'docs#17' else None)
        self.assertEqual(done, [('P-docs17', 'docs#17 (main 2015-03-21)', True)])

    def test_open_prs_and_branches(self):
        run = fake_run({'acme/shop': [{'number': 103, 'head': 'a', 'title': 't', 'author': 'm'}],
                        'acme/shop-docs': [{'number': 17, 'head': 'b', 'title': 'u', 'author': 'm'}]},
                       branch='dev/now', reflog='checkout: moving from dev/old to dev/now\ncheckout: moving from ffee0011 to dev/old\ncommit: x\n')
        self.assertEqual([p['ref'] for p in cc.open_prs(run=run)], ['#103', 'docs#17'])
        self.assertEqual(cc.worktree_branches('/w', run=run), ['dev/now', 'dev/old'])
        stuck = cc.open_prs(run=fake_run({'acme/shop': [{'number': n, 'head': 'h', 'draft': d, 'conflict': c} for n, d, c in ((1, False, True), (2, True, True), (3, False, False))],
                                          'acme/shop-docs': [{'number': 1, 'head': 'h', 'draft': False, 'conflict': True}]}))
        self.assertEqual([p['ref'] for p in cc.stuck_prs({}, stuck)], ['#1', 'docs#1'])
        self.assertEqual([p['ref'] for p in cc.stuck_prs({'ledger': {'on_hold': [{'id': 'H', 'status': 'docs#1 を待つ'}]}}, stuck)], ['#1'])
        self.assertIsNone(cc.open_prs(run=fake_run({'acme/shop': []})))  # docs が読めなければ None


class LedgerPrArg(Base):
    def test_add_and_set_accept_docs(self):
        self.run_cmd(coord.ledger_add, section='unassigned', id='R1', what='w', from_='f', needs='n', status='s', revisit=None, show_at=None, to='coord', pr='docs#17')
        self.assertEqual(self.rows()['R1']['pr'], 'docs#17')
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(coord.ledger_add, section='unassigned', id='R2', what='w', from_='f', needs='n', status='s', revisit=None, show_at=None, to='coord', pr='foo#1')
        self.assertIn('docs#40 と書く', str(e.exception))  # 案内の文の書き方の例の番号はコアが持つ


class Archive(Base):
    def archive(self, prs, **kw):
        with mock.patch.object(coord, 'archive_open_prs', return_value=prs), mock.patch.object(coord, 'retro_done', return_value=True), \
                mock.patch.object(coord.coord_decisions, 'read_rows', return_value=[]):
            return self.run_cmd(coord.child_archive, keys=['child-a'], done=False, note='', decisions_checked=None, **kw)

    def test_open_pr_without_row_gets_a_coordinator_row(self):
        out = self.archive({'child-a': [PR103, DOCS17]})
        rows = self.rows()
        self.assertEqual(rows['P-pr103']['pr'], '#103')
        self.assertEqual(rows['P-pr103']['mover']['kind'], 'coord')
        self.assertEqual(rows['P-pr103']['mover']['handed_from'], 'child-a')
        self.assertEqual(rows['P-docs17']['pr'], 'docs#17')
        self.assertIn('開いた #103 (dev/child-a) に --pr のタスクが無かったので [unassigned] P-pr103 を足した (動かす人: coord)', out)
        self.assertIn(f'{layers.child_word()}のカードを 1 枚外した', out)  # 止めない

    def test_row_held_by_the_child_moves_with_hand_rows_to(self):
        self.add('P-mine', to='child:child-a')
        s = self.read()
        next(r for _, r in cm.open_rows(s) if r['id'] == 'P-mine')['pr'] = '#103'
        for sec in s['ledger'].values():
            for r in sec:
                r['pr'] = '#103'
        self.write(s)
        self.sent.clear()
        out = self.archive({'child-a': [PR103]}, hand_rows_to='helper')
        self.assertEqual(self.rows()['P-mine']['mover']['name'], 'helper')
        self.assertNotIn('P-pr103', self.rows())  # 既存のタスクを付け替えたので、新しいタスクは作らない
        self.assertIn(f'{layers.child_word()}のカードを 1 枚外した', out)

    def test_row_already_held_by_someone_else_is_left(self):
        self.add('P-coord', to='coord')
        s = self.read()
        for sec in s['ledger'].values():
            for r in sec:
                r['pr'] = '#103'
        self.write(s)
        out = self.archive({'child-a': [PR103]})
        self.assertEqual(set(self.rows()), {'P-coord'})
        self.assertNotIn('--pr のタスクが無かった', out)

    def test_code_host_unreadable_is_told_not_stopped(self):
        out = self.archive(None)
        self.assertIn(f"開いた PR を {coord.codehost.word('code_host')} から読めなかった", out)
        self.assertIn(f'{layers.child_word()}のカードを 1 枚外した', out)

    def test_branches_include_history(self):
        cfg = {'coordinator_worktree': '/w/coord-main', 'branch_prefix': 'dev/'}
        run = fake_run({'acme/shop': [{'number': 200, 'head': 'dev/old-legend', 'title': 't', 'author': 'm'},
                                      {'number': 7, 'head': 'dev/spare', 'title': 't', 'author': 'm'}],
                        'acme/shop-docs': []},
                       branch='dev/child-d', reflog='checkout: moving from dev/old-legend to dev/child-d\n')
        with mock.patch.object(coord.coord_common, 'resolve_worktree', return_value='/w/child-d'):
            got = REAL_ARCHIVE_OPEN_PRS(['child-d'], cfg, run=run)
        self.assertEqual([p['ref'] for p in got['child-d']], ['#200'])


class DailyNotice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.seen = os.path.join(tmp.name, 'seen.json')
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'ledger': {'unassigned': [{'id': 'P-pr103', 'pr': '#103'}]}}, f)
        p = mock.patch.object(sync_live, 'STATE', self.state)
        p.start()
        self.addCleanup(p.stop)

    def t(self, stamp):
        return time.mktime(time.strptime(stamp, '%Y-%m-%d %H:%M'))

    def test_once_a_day_after_9_lists_only_prs_without_rows(self):
        sent = []
        notify = lambda subject, body: sent.append((subject, body))  # noqa: E731
        prs = [PR103, DOCS17]
        self.assertIsNone(sync_live.notify_unowned_prs(self.t('2015-03-22 08:58'), prs, notify, self.seen))
        got = sync_live.notify_unowned_prs(self.t('2015-03-22 09:03'), prs, notify, self.seen)
        self.assertEqual([p['ref'] for p in got], ['docs#17'])
        self.assertTrue(sent[0][0].startswith('PR-NO-ROW 開いた PR で --pr のタスクが無いもの 1 本'))
        self.assertIn('--pr docs#17 --to coord', sent[0][1])
        self.assertIn('--section docs', sent[0][1])
        self.assertIsNone(sync_live.notify_unowned_prs(self.t('2015-03-22 14:20'), prs, notify, self.seen))
        self.assertEqual(len(sent), 1)
        sync_live.notify_unowned_prs(self.t('2015-03-23 09:40'), prs, notify, self.seen)
        self.assertEqual(len(sent), 2)

    def test_silent_when_all_have_rows_and_retries_when_code_host_fails(self):
        sent = []
        with mock.patch.object(cc, 'open_prs', return_value=None):
            self.assertIsNone(sync_live.notify_unowned_prs(self.t('2015-03-22 09:03'), None, lambda *a: sent.append(a), self.seen))
        self.assertFalse(os.path.exists(self.seen))  # 取得に失敗した日は済みの記録を残さない
        self.assertEqual(sync_live.notify_unowned_prs(self.t('2015-03-22 09:12'), [PR103], lambda *a: sent.append(a), self.seen), [])
        self.assertEqual(sent, [])


if __name__ == '__main__':
    unittest.main()
