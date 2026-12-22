"""タスクの PR の番号にリポジトリの別名も添えて持ち、番号が同じでもリポジトリが違う PR が入ったことでタスクを閉じないことを確認する"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402

REPOS = {'': 'org/map-app', 'atlas': 'org/atlas-data'}


def url(repo, n):
    return f'https://host.example/{repo}/pull/{n}'


ITEM = {'id': 'legend-fix', 'child': 'child-a', 'pr': 'atlas #34 (draft)',
        'title': '凡例の色の表 (atlas #34) を足す',
        'open': [{'kind': 'url', 'path': url('org/map-app', 34), 'label': 'PR #34 を開く'}],
        'evidence': [url('org/atlas-data', 34)]}
MERGED_MAIN = {'state': 'merged', 'base': 'main', 'merged_at': '2015-02-02T00:00:00Z'}


class Base(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(cc, 'pr_repos', lambda: dict(REPOS)), mock.patch.object(cc.codehost, 'pr_url', url)):
            p.start()
            self.addCleanup(p.stop)


class PrRef(Base):
    def test_forms(self):
        for v, want in (('atlas #34 (draft)', 'atlas#34'), ('atlas#45', 'atlas#45'), ('atlas-data #67', 'atlas#67'),
                        (url('org/atlas-data', 34), 'atlas#34'), (url('org/map-app', 123), '#123'), ('#200', '#200'), ('200', '#200'),
                        ('#999 (draft)', '#999')):
            self.assertEqual(cc.pr_ref(v), want, v)
        self.assertIsNone(cc.pr_ref('atlas の PR'))

    def test_item_refs_keep_the_repository(self):
        self.assertEqual(cc.item_pr_refs(ITEM), ['atlas#34'])
        self.assertEqual(cc.item_pr_refs({'pr': '', 'title': '地図の配布 #123 を出す'}), ['#123'])
        self.assertEqual(cc.item_pr_refs({'title': '凡例の表を足す #34', 'evidence': [url('org/atlas-data', 34)]}), ['atlas#34'])
        # pr の欄が空で、2 つのリポジトリの URL に同じ番号が出るときは、どちらとも決めずに外す
        self.assertEqual(cc.item_pr_refs({'title': '縮尺を入れる #78', 'open': [{'path': url('org/map-app', 78)}],
                                          'evidence': [url('org/atlas-data', 78)]}), [])


class Rows(Base):
    def test_added_row_is_an_atlas_row(self):
        state = {'todo': [ITEM], 'ledger': {}}
        added = cc.add_pr_rows(state, '2015-04-14 15:20', '2015-04-15 10:00')
        row = state['ledger']['unassigned'][0]
        self.assertEqual((row['id'], row['pr']), ('P-atlas34', 'atlas#34'))
        self.assertIn('P-atlas34', added[0])

    def test_row_written_without_pr_field_counts_as_having_the_pr(self):
        rebuilt = {'id': 'P-atlas34-legend', 'what': 'atlas-data #34 (draft): 凡例の色の表'}
        state = {'todo': [ITEM], 'ledger': {'atlas': [rebuilt]}}
        self.assertEqual(cc.add_pr_rows(state, '2015-04-14 16:40', '2015-04-15 10:00'), [])

    def test_row_is_not_closed_by_the_other_repository(self):
        asked = []

        def pr(n):
            asked.append(n)
            return MERGED_MAIN if n == '34' else {'state': 'open', 'base': 'main'}
        # pr の欄は「#34」だけで、文に atlas #34 がある
        row = {'id': 'P-pr34', 'what': '#34 凡例の色の表 (atlas #34) を足す', 'pr': '#34', 'status': '自動'}
        state = {'ledger': {'unassigned': [row]}}
        self.assertEqual(cc.close_rows_on_merged_pr(state, '2015-04-14 15:20', pr=pr), [])
        self.assertEqual(asked, ['atlas#34'])
        self.assertIn(row, state['ledger']['unassigned'])

    def test_plain_main_rows_still_close(self):
        row = {'id': 'P-pr200', 'what': '縮尺の帯の直し', 'pr': '#200', 'status': '#200 のマージ待ち'}
        state = {'ledger': {'unassigned': [row]}}
        done = cc.close_rows_on_merged_pr(state, '2015-04-14 15:20',
                                          pr=lambda n: {'state': 'merged', 'base': 'main', 'merged_at': '2015-04-13'})
        self.assertEqual([d[0] for d in done], ['P-pr200'])


if __name__ == '__main__':
    unittest.main()
