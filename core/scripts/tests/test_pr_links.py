"""PR の番号を持つ一覧のチケットに、その PR を開くリンクを足すテスト (止める検査ではない)。チケットから PR へ一度で行けるようにする。
PR の URL の形はコードホストのアダプターが持つ。ここでは試しのコードホスト (fakes.CODEHOST) を差す"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import CODEHOST, FakeLayers  # noqa: E402
import coord_common as cc  # noqa: E402

URL = 'https://code.example/{}/pull/{}'


class PrLinks(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(codehost={'impl': CODEHOST})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def test_missing_link_is_added(self):
        s = {'todo': [{'id': 'item-a', 'pr': '305', 'open': None}]}
        self.assertEqual(len(cc.add_pr_links(s, 'org/app')), 1)
        self.assertEqual(s['todo'][0]['open'][0]['path'], URL.format('org/app', 305))

    def test_existing_link_is_kept(self):
        s = {'todo': [{'id': 'item-b', 'pr': '#311', 'open': [{'kind': 'url', 'path': URL.format('org/app', 311)}]}]}
        self.assertEqual(cc.add_pr_links(s, 'org/app'), [])
        self.assertEqual(len(s['todo'][0]['open']), 1)

    def test_link_to_the_same_number_in_another_repo_is_kept(self):
        # 別のリポジトリの同じ番号の PR を開く先に持つチケットへ、窓口のリポジトリの PR を足さない
        s = {'todo': [{'id': 'item-b', 'pr': '#34', 'open': [{'kind': 'url', 'path': URL.format('org/docs-site', 34)}]}]}
        self.assertEqual(cc.add_pr_links(s, 'org/app'), [])
        self.assertEqual(len(s['todo'][0]['open']), 1)

    def test_other_opens_stay_and_link_is_appended(self):
        s = {'todo_waiting': [{'id': 'item-c', 'pr': '#318 #314', 'open': [{'kind': 'file', 'path': '/shot-a.png'}]}]}
        cc.add_pr_links(s, 'org/app')
        self.assertEqual([o['path'] for o in s['todo_waiting'][0]['open']][1:],
                         [URL.format('org/app', 318), URL.format('org/app', 314)])

    def test_no_repo_does_nothing(self):
        s = {'todo': [{'id': 'item-d', 'pr': '7'}]}
        self.assertEqual(cc.add_pr_links(s, None), [])

    def test_no_code_host_does_nothing(self):
        s = {'todo': [{'id': 'item-d', 'pr': '305', 'open': None}]}
        with FakeLayers():
            self.assertEqual(cc.add_pr_links(s, 'org/app'), [])
        self.assertIsNone(s['todo'][0]['open'])

    def test_repo_from_the_worktree_origin(self):
        # worktree の origin の URL を、コードホストのアダプターが「持ち主/リポジトリ」に読む (git を使う)
        with tempfile.TemporaryDirectory() as d:
            with_origin, without = os.path.join(d, 'a'), os.path.join(d, 'b')
            for w in (with_origin, without):
                subprocess.run(['git', 'init', '-q', w], check=True)
            subprocess.run(['git', '-C', with_origin, 'remote', 'add', 'origin', 'https://code.example/org/app.git'], check=True)
            cc._REPO_CACHE.clear()
            self.addCleanup(cc._REPO_CACHE.clear)
            self.assertEqual(cc.repo_of_worktree(with_origin), 'org/app')
            self.assertIsNone(cc.repo_of_worktree(without))
            self.assertIsNone(cc.repo_of_worktree(None))
            cc._REPO_CACHE.clear()
            with FakeLayers():  # コードホストのアダプターが無ければ読めない
                self.assertIsNone(cc.repo_of_worktree(with_origin))

if __name__ == '__main__':
    unittest.main()
