"""一覧の本文が改行の無い長い塊にならないかのテスト。
改行の無い本文は読みにくいので、長い段落は文の終わりで改行する"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common as cc  # noqa: E402

LONG = ('地図の凡例は色の数が多く、見る人が段階の区切りを数え違える場面が続いている。'
        '凡例の色は今 5 色まで使える (色の名前は「赤。」のように句点まで書く決まり)。'
        '確認することは、色の数・並べる向き・文字の太さで、並べる向きを縦にすることは先の見直しで済んでいる。'
        '見本の地図では、色を 3 色まで減らすと数え違いが目に見えて少なかった。')


class BreakSentences(unittest.TestCase):
    def test_long_line_breaks_at_sentence_ends_outside_brackets(self):
        out = cc.break_sentences(LONG).split('\n')
        self.assertEqual(len(out), 4)
        self.assertTrue(all(x.endswith('。') for x in out))
        self.assertIn('(色の名前は「赤。」のように句点まで書く決まり)', out[1])  # 括弧の中の「。」では切らない

    def test_short_lines_tables_code_and_non_text_are_kept(self):
        self.assertEqual(cc.break_sentences('凡例。色。'), '凡例。色。')
        table = '| 色 | 段階 |\n|---|---|\n| ' + 'う。' * 100 + ' | 赤 |'
        self.assertEqual(cc.break_sentences(table), table)
        code = '```\n' + 'え。' * 100 + '\n```'
        self.assertEqual(cc.break_sentences(code), code)
        self.assertIsNone(cc.break_sentences(None))
        self.assertEqual(cc.break_sentences(['凡例']), ['凡例'])

    def test_list_items_are_kept_and_indent_is_kept(self):
        for line in ('- ' + LONG, '  - ' + LONG, '1. ' + LONG, '・' + ' ' + LONG):
            self.assertEqual(cc.break_sentences(line), line)
        self.assertTrue(all(x.startswith('  ') for x in cc.break_sentences('  ' + LONG).split('\n')))

    def test_only_the_long_paragraph_is_broken(self):
        text = '■ 確認すること: 凡例の並び\n\n背景: ' + LONG
        out = cc.break_sentences(text).split('\n')
        self.assertEqual(out[:3], ['■ 確認すること: 凡例の並び', '', '背景: 地図の凡例は色の数が多く、見る人が段階の区切りを数え違える場面が続いている。'])


class EditWraps(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-a', 'kind': 'action', 'title': '凡例の並び'}]}, f)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'ANSWERS', os.path.join(tmp.name, 'answers.json')),
                  mock.patch.object(coord, 'item_errors', return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def test_edit_of_why_checked_reply_is_wrapped_and_title_is_not(self):
        for field in ('why', 'checked', 'reply', 'title'):
            with contextlib.redirect_stdout(io.StringIO()):
                coord.todo_edit(argparse.Namespace(id='item-a', field=field, value=LONG, json=False, show=True))
        with open(self.state) as f:
            t = json.load(f)['todo'][0]
        for field in ('why', 'checked', 'reply'):
            self.assertEqual(t[field].count('\n'), 3, field)
        self.assertNotIn('\n', t['title'])


if __name__ == '__main__':
    unittest.main()
