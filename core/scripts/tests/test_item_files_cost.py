"""チケットのファイルの一覧を出す item_files は、正規表現を文ごとに作り直さない。
作り直すたびにレイヤーの値のファイルの時刻を確認するので、チケットが増えると一覧の取得が秒単位で遅くなる"""
import os
import sys
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_item_checks as cic  # noqa: E402


class ItemFilesCost(unittest.TestCase):
    def test_patterns_are_built_once_per_item(self):
        item = {'title': '題 a.pdf', 'decide': '決めること b.md', 'why': '説明 ' * 50 + '/tmp/x/c.png と d.csv', 'how': 'e.txt', 'checked': 'f.html',
                'options': [{'label': 'g.zip', 'description': 'h.docx i.pptx'}, {'label': 'j.xlsx', 'description': 'k.tsv'}]}
        with mock.patch.object(cic, 'abs_file', wraps=cic.abs_file) as a, mock.patch.object(cic, 'bare_file', wraps=cic.bare_file) as b:
            cic.item_files(item)
        self.assertLessEqual(a.call_count, 1)
        self.assertLessEqual(b.call_count, 1)


if __name__ == '__main__':
    unittest.main()
