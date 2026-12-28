"""直す所を 1 回で出す: PR の今の状態を添える・送る種類ごとのチェック・引用の候補・PR を作る前のチェック"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_decisions as cd  # noqa: E402
import coord_report as cr  # noqa: E402
import coord_send_guard as sg  # noqa: E402
from fakes import CODEHOST, FakeLayers  # noqa: E402

OPEN = {'state': 'open', 'merged_at': None, 'base': 'main'}
MERGED = {'state': 'merged', 'merged_at': '2015-04-12T10:00:00Z', 'base': 'main'}


class PrNow(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dash, self.answers, self.calls = t.name, [], 0
        for p in (FakeLayers(codehost={'impl': CODEHOST}), mock.patch.object(cc, 'pr_repos', lambda: {'': 'org/app'})):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)

    def run_host(self, cmd, **kw):
        self.calls += 1
        got = self.answers.pop(0)
        return mock.Mock(returncode=0 if got else 1, stdout=json.dumps(got) if got else '', stderr='')

    def now(self, at):
        return cc.pr_state_now('203', self.dash, at, self.run_host)

    def test_open_is_read_again_every_time(self):
        self.answers = [OPEN, MERGED]
        self.assertEqual(self.now(1000), (OPEN, None))
        self.assertEqual(self.now(1010), (MERGED, None))  # 5 分のコピーが残っていても読み直す

    def test_merged_is_not_read_again(self):
        self.answers = [MERGED]
        self.now(1000)
        self.assertEqual(self.now(900000), (MERGED, None))
        self.assertEqual(self.calls, 1)

    def test_unreadable_keeps_the_last_state_and_its_time(self):
        self.answers = [OPEN, None, None]
        self.now(1000)
        self.assertEqual(self.now(1010), (OPEN, 1000))
        self.assertEqual(self.now(1020), (OPEN, 1000))  # 続けて読めなくても、時刻は最後に読めた時のまま

    def test_never_read_says_nothing(self):
        self.answers = [None]
        self.assertEqual(self.now(1000), (None, None))

    def test_the_line_says_when_it_was_read(self):
        with mock.patch.object(cc, 'pr_state_now', lambda ref: (OPEN, 1000)):
            [line] = cc.facts_for_text('#201 を待つ', {}, [], {})
        self.assertIn('今は読めなかった', line)
        with mock.patch.object(cc, 'pr_state_now', lambda ref: (OPEN, None)):
            [line] = cc.facts_for_text('#201 を待つ', {}, [], {})
        self.assertNotIn('読めなかった', line)


class SendKinds(unittest.TestCase):
    def errors(self, kind):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sg, 'missing_draft_error', lambda t: 'ASK'), \
                mock.patch.object(sg, 'self_service_error', lambda t: 'SELF'), mock.patch.object(sg, 'rate_limited', lambda c: ()):
            return ' '.join(sg.text_errors((d, {}, 'worker-z'), '棚の表を直した', kind))

    def test_only_the_errors_of_that_kind(self):
        for kind, ask, status in ((None, True, True), (sg._status(), False, True), (sg._ask(), True, False), ('reply', False, False)):
            with self.subTest(kind=kind):
                got = self.errors(kind)
                self.assertEqual(('ASK' in got, '窓口に頼むこと' in got), (ask, status))
                self.assertIn('SELF', got)  # どの種類でも掛かるチェックは残る


class Candidates(unittest.TestCase):
    def test_near_lines_come_first(self):
        text = '棚の色は濃い緑にする\n在庫の数は毎朝 9 時に数える\nMerge branch main\nCo-Authored-By: someone <a@example.com>\n短い\n'
        got = cd.quote_candidates('棚の色を濃い緑にした', [text]).splitlines()[2:]
        self.assertEqual(got[0].strip(), '棚の色は濃い緑にする')
        self.assertFalse([x for x in got if 'Merge' in x or 'Co-Authored' in x or '短い' in x])

    def test_owner_quotes_and_unrelated_lines_are_not_offered(self):
        self.assertEqual(cd.quote_candidates('棚の色を濃い緑にした', ['本人:「棚の色は濃い緑にして」', 'abcdefghijk']), '')

    def test_a_wrong_quote_in_a_file_gets_the_line(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'a.md')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('棚の色は濃い緑にする\n')
            [e] = cd.quote_errors(f'{path}:1', '棚の色を濃い緑にした', None)
            self.assertIn('  棚の色は濃い緑にする', e)
            self.assertEqual(cd.quote_errors(f'{path}:1', '棚の色は濃い緑にする', None), [])

    def test_a_wrong_quote_of_a_commit_gets_the_line(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                return subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@example.com', *a], check=True, capture_output=True, text=True).stdout.strip()
            git('init', '-q', '-b', 'main')
            git('commit', '-q', '--allow-empty', '-m', '棚の色は濃い緑にする (#201)')
            git('update-ref', 'refs/remotes/origin/HEAD', 'HEAD')
            with FakeLayers(codehost={'impl': CODEHOST}):
                [e] = cd.merged_errors(f'#201@{git("rev-parse", "HEAD")}', '棚の色を濃い緑にした', d)
        self.assertIn('  棚の色は濃い緑にする (#201)', e)


class CheckPr(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.body = os.path.join(t.name, 'body.md')
        with open(self.body, 'w', encoding='utf-8') as f:
            f.write('本文')

    def check(self, found, *argv):
        with mock.patch.object(cr.layers, 'impl_value', lambda name, default=None: found):
            return cr.check_pr(list(argv))

    def test_all_errors_at_once(self):
        seen = []
        def fn(*a):
            seen.append(a)
            return [('予告', 'A'), ('本数', 'B')], ['名前']
        code, out = self.check(fn, '--title', '題', '--reason', '別の件', self.body)
        self.assertEqual(code, 1)
        for part in ('直すこと 2 件', '[予告] A', '[本数] B', '見られなかった物: 名前'):
            self.assertIn(part, out)
        self.assertEqual(seen[0][1:], ('題', self.body, '別の件'))

    def test_clean_and_wrong_use(self):
        self.assertEqual(self.check(lambda *a: ([], []), '--title', '題', self.body), (0, '通る'))
        for argv in ((self.body,), ('--title', '題'), ('--title', '題', self.body, 'x'), ('--titel', '題', self.body), ('--title', '題', self.body + '.no')):
            self.assertEqual(self.check(lambda *a: ([], []), *argv)[0], 2, argv)
        self.assertEqual(self.check(None, '--title', '題', self.body)[0], 2)

    def test_a_broken_check_is_not_a_pass(self):
        code, out = self.check(mock.Mock(side_effect=OSError('x')), '--title', '題', self.body)
        self.assertEqual(code, 2)
        self.assertIn('流せなかった', out)


class Options(unittest.TestCase):
    def test_check_refuses_an_unknown_kind(self):
        err = io.StringIO()
        with mock.patch.object(sys, 'argv', ['coord-report', 'check', '--as', 'letter', 'a.txt']), contextlib.redirect_stderr(err):
            self.assertEqual(cr.main(), 2)
        self.assertIn('--as', err.getvalue())


if __name__ == '__main__':
    unittest.main()
