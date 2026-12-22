"""todo edit で題の欄だけを書き換えたときの注意のテスト (止めはしない)。
題を新しい内容に替えても、決めることと本文が前の内容のまま本人の一覧に出ないよう、今の決めることを添えて見直しを促す"""
import os
import sys
import unittest
from unittest import mock

D = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, D)
import coord_common as cc  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_publish import ItemCommands  # noqa: E402

ITEM = {'title': '印刷の余白の直しと、帳票の合計の桁あふれの直し #104 を release に入れてよいか',
        'decide': '#104 (印刷の余白だけの直し、帳票の内容は変えない) を release に入れてよいか'}


class TitleOnlyEdit(unittest.TestCase):
    def test_title_only_is_warned(self):
        w = cc.title_only_edit_warnings(['title'], '#104 を release に入れてよいか', ITEM)
        self.assertTrue(w and '帳票の内容は変えない' in w[0])

    def test_title_with_decide_passes(self):
        self.assertEqual(cc.title_only_edit_warnings(['title', 'decide'], '前の題', ITEM), [])

    def test_unchanged_title_passes(self):
        self.assertEqual(cc.title_only_edit_warnings(['title'], ITEM['title'], ITEM), [])

    def test_other_field_passes(self):
        self.assertEqual(cc.title_only_edit_warnings(['checked'], '前の題', ITEM), [])



class CalledFromTodoEdit(ItemCommands, unittest.TestCase):
    def test_called_from_todo_edit(self):
        # todo edit は書き換えた欄の名前・前の題・書き換えた後のチケットを渡す
        self.assertEqual(self.add(title='並べ替えを足すか')[0], 0)
        self.assertEqual(self.publish()[0], 0)
        with mock.patch.object(cc, 'title_only_edit_warnings', return_value=['題だけの書き換え (試し)']) as w:
            code, out = self.edit('title', '並べ替えを足すか (直した)')
        self.assertEqual(code, 0, out)
        fields, before, item = w.call_args.args
        self.assertEqual((list(fields), before, item['title']), (['title'], '並べ替えを足すか', '並べ替えを足すか (直した)'))
        self.assertIn('題だけの書き換え (試し)', out)


if __name__ == '__main__':
    unittest.main()
