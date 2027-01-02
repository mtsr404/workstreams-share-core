"""チケットの本文の下に出す、変更ごとの足した行・消した行の数え方 (coord_lines)。リポジトリは一時のフォルダに作る"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_common  # noqa: E402
import coord_lines as cl  # noqa: E402
import coord_press  # noqa: E402

RULE = {'base': 'origin/print', 'test': ['(^|/)tests/'], 'tool': ['^tools/'], 'skip': [r'\.lock$', '^made/']}


class Lines(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.far, self.dir = os.path.join(t.name, 'far'), os.path.join(t.name, 'near')
        fl = FakeLayers(project={'layer.json': {'repos': {'': 'shelf/labels', 'box': 'shelf/box'}, 'line_counts': RULE}})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        os.mkdir(self.far)
        self.git('init', '-q', '-b', 'print')
        self.git('config', 'uploadpack.allowAnySHA1InWant', 'true')
        self.start = self.commit({'label.py': 'a\nb\nc\n'})
        subprocess.run(['git', 'clone', '-q', self.far, self.dir], check=True)
        self.state = os.path.join(self.dir, 'state.json')

    def git(self, *args):
        return subprocess.run(['git', '-C', self.far, '-c', 'user.name=x', '-c', 'user.email=x@example.com', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, branch=None, start=None):
        if branch:
            self.git('checkout', '-q', '-b', branch, start or 'print')
        for name, text in files.items():
            path = os.path.join(self.far, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'x')
        return self.git('rev-parse', 'HEAD')

    def record(self, *items, head=lambda n: None, opened=dict):
        with open(self.state, 'w', encoding='utf-8') as f:
            json.dump({'todo': [{'published_at': '2015-04-12 09:00:00', **t} for t in items]}, f)
        return self.again(head, opened)

    def again(self, head=lambda n: None, opened=dict):
        done = cl.record(self.state, head, opened)
        with open(self.state, encoding='utf-8') as f:
            return done, {t['id']: t.get('pr_lines') for t in json.load(f)['todo']}

    def test_code_and_tests_are_counted_apart_and_made_files_are_left_out(self):
        sha = self.commit({'label.py': 'a\nB\nc\nd\n', 'tests/label.py': '1\n2\n', 'tools/a.sh': '1\n', 'x.lock': '1\n', 'made/a.py': '1\n'}, 'one')
        self.git('checkout', '-q', 'print')
        self.commit({'other.py': '1\n2\n3\n'})  # PR の後に元のブランチへ入った行は数えない
        _, got = self.record({'id': 'q', 'pr': '11', 'pr_commits': {'11': sha}}, {'id': 'no-pr'}, {'id': 'far', 'pr': 'box#3'})
        self.assertEqual((got['q']['main'], got['q']['test'], got['q']['tool']), ([2, 1], [2, 0], [1, 0]))
        self.assertEqual((got['no-pr'], got['far']), (None, None))

    def test_total_counts_a_stacked_pr_once(self):
        one = self.commit({'one.py': '1\n'}, 'one')
        two = self.commit({'two.py': '1\n2\n'}, 'two', 'one')
        other = self.commit({'three.py': '1\n2\n3\n'}, 'three', 'print')
        _, got = self.record({'id': 'q', 'pr': ['12', '11', '13'], 'pr_commits': {'11': one, '12': two, '13': other}})
        self.assertEqual({n: r['main'][0] for n, r in got['q']['rows'].items()}, {'#11': 1, '#12': 2, '#13': 3})
        self.assertEqual(got['q']['main'], [6, 0])

    def test_a_change_without_a_pr_is_counted_from_the_commit_in_the_ticket(self):
        one = self.commit({'one.py': '1\n'}, 'one')
        two = self.commit({'two.py': '1\n2\n'}, 'two', 'print')
        checked = f'- 聞くコミット: {one} (#11。先に入れる)\n- 聞くコミット: {two} (棚の印。PR はまだ無い)'
        _, got = self.record({'id': 'q', 'pr': '11', 'pr_commits': {'11': one}, 'checked': checked}, {'id': 'r', 'checked': checked.split('\n')[1]})
        self.assertEqual({n: r['main'][0] for n, r in got['q']['rows'].items()}, {'#11。先に入れる': 1, '棚の印': 2})
        self.assertEqual(list(got['r']['rows']), ['棚の印'])

    def test_lines_of_another_open_pr_in_the_history_are_left_out(self):
        low = self.commit({'low.py': '1\n2\n3\n'}, 'low')
        high = self.commit({'high.py': '1\n'}, 'high', 'low')
        apart = self.commit({'apart.py': '1\n'}, 'apart', 'print')
        item = {'id': 'q', 'pr': '12', 'pr_commits': {'12': high}}
        _, got = self.record(item, opened=lambda: {low: '11', high: '12', apart: '13'})
        self.assertEqual((got['q']['main'], got['q']['first'], list(got['q']['rows'])), ([1, 0], ['11'], ['#12']))
        _, got = self.record({'id': 'q', 'pr': '11', 'pr_commits': {'11': low}}, opened=lambda: {low: '11', high: '12'})
        self.assertEqual(got['q']['main'], [3, 0])  # 上に重ねた PR は、下の PR の行を減らさない
        self.assertNotIn('main', self.record(item, opened=lambda: None)[1]['q'])
        _, got = self.record(item, {'id': 'r', 'pr': '11', 'pr_commits': {'11': low}}, opened=dict)  # 下の PR が、まだ push していないコミットを聞いている
        self.assertEqual((got['q']['main'], got['r']['main']), ([1, 0], [3, 0]))

    def test_the_commit_asked_about_wins_over_the_pushed_one(self):
        old = self.commit({'one.py': '1\n2\n'}, 'one')
        new = self.commit({'one.py': '1\n'})
        for line in (f'聞くコミット: {new} (PR #11。まだ push していない)', f'**聞くコミット:** {new}'):
            _, got = self.record({'id': 'q', 'pr': '11', 'pr_head': {'heads': {'11': old}}, 'checked': line}, opened=lambda: {old: '11'})
            self.assertEqual((got['q']['heads'], got['q']['main']), ({'11': new}, [1, 0]), line)

    def test_a_commit_of_an_option_is_counted_under_its_name_once(self):
        one = self.commit({'one.py': '1\n'}, 'one')
        item = {'id': 'q', 'pr': '11', 'pr_commits': {'11': one}, 'checked': f'- 聞くコミット: {one} (#11)', 'options': [{'label': '棚の印', 'commit': one}]}
        self.assertEqual(list(self.record(item)[1]['q']['rows']), ['棚の印'])

    def test_lines_already_in_are_not_counted(self):
        """同じ PR を、元のブランチと自分のブランチの両方に取り込んだ後"""
        dep = self.commit({'dep.py': '1\n2\n3\n'}, 'dep')
        self.commit({'one.py': '1\n'}, 'one')
        self.git('merge', '-q', '--no-ff', '-m', 'x', 'dep')
        sha = self.git('rev-parse', 'HEAD')
        self.git('checkout', '-q', 'print')
        self.commit({'other.py': '1\n'})
        self.git('merge', '-q', '--no-ff', '-m', 'x', 'dep')
        _, got = self.record({'id': 'q', 'pr': ['11', '12'], 'pr_commits': {'11': sha, '12': dep}})
        self.assertEqual((list(got['q']['rows']), got['q']['main']), (['#11'], [1, 0]))

    def test_counted_again_only_when_the_commit_or_the_showing_changes(self):
        one = self.commit({'one.py': '1\n'}, 'one')
        two = self.commit({'two.py': '1\n'})
        item = {'id': 'q', 'pr': '11'}
        done, got = self.record(item, head=lambda n: one)
        self.assertEqual((done, got['q']['main']), (['q'], [1, 0]))
        self.assertEqual(self.again(lambda n: two)[0], [])
        _, got = self.record({**item, 'pr_lines': got['q'], 'pr_commits': {'11': two}})
        self.assertEqual(got['q']['main'], [2, 0])

    def test_no_total_when_one_pr_cannot_be_counted(self):
        one = self.commit({'one.py': '1\n'}, 'one')
        _, got = self.record({'id': 'q', 'pr': ['11', '12'], 'pr_commits': {'11': one, '12': 'f' * 40}})
        self.assertNotIn('main', got['q'])
        self.assertEqual(self.again()[0], [])  # すぐには数え直さない

    def test_lines_do_not_change_what_an_answer_points_to(self):
        item = {'id': 'q', 'title': '棚の札', 'pr': '11'}
        self.assertEqual(coord_press.shown(item), coord_press.shown({**item, 'pr_lines': {'main': [1, 2]}, 'lines_plan': {'main': [1, 2]}}))
        self.assertNotIn('pr_lines', coord_common.draft_content({**item, 'pr_lines': {'main': [1, 2]}}))


if __name__ == '__main__':
    unittest.main()
