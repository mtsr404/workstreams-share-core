"""本人の言葉の原文をリポジトリに写さない: 引用の形の見分け (coord_owner_quotes)・coord-decision mark --in の止め・本人の言葉を担当へ渡す欄の 1 行"""
import argparse
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, HERE)
import coord_common as cc  # noqa: E402
import coord_decisions as cd  # noqa: E402
import coord_owner_quotes as oq  # noqa: E402
from fakes import FakeLayers  # noqa: E402

DEC = 'd' + '987'  # 決定の番号の形 (コアの coord_decisions が作る形)
OQ, DAY, HM = '本人' + '「', '3/' + '14', '09:' + '2x'  # 引用の例の日付と時刻 (この検査のテストだけが引用の形を持つ。字面に経緯のメモの形を残さない)


class Shapes(unittest.TestCase):
    def test_quotes_are_found(self):
        for line in (f'# {DAY} の{OQ}凡例は右上」から', f'本人 {DEC}「色は 4 色まで」', f'本人の答え ({DAY} {HM})「後でいい」',
                     '本人:「縮尺を足す」', f'「右上に置く」(本人 {DAY})', '2031-03-' + '14 本人が「北を上に」と言った'):
            self.assertTrue(oq.hits(line), line)

    def test_neutral_lines_pass(self):
        for line in (f'{DEC} で凡例を右上に置くと決まった', '本人に見える欄は 1 行にする', '「凡例」の欄を足す', '本人確認の画面'):
            self.assertEqual(oq.hits(line), [], line)

    def test_allowed_phrases_are_values(self):
        with FakeLayers(personal={'values.d/q.json': {'owner_quote_allow': ['本人の言葉 \\(「初めて']}}):
            self.assertEqual(oq.hits('本人の言葉 (「初めて」の欄)'), [])


class MarkIn(unittest.TestCase):
    def ns(self, where, quote):
        return argparse.Namespace(where=where, quote=quote, when=None, wait=None, owner_said=None, reason=None, revisit=None)

    def test_mark_in_stops_a_line_with_an_owner_quote(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['git', 'init', '-q', d], check=True)
            os.makedirs(os.path.join(d, 'docs'))
            with open(os.path.join(d, 'docs', 'design.md'), 'w', encoding='utf-8') as f:
                f.write(f'# 凡例\n凡例は右上に置く ({DEC})\n凡例は右上に置く ({DAY} {OQ}右上でいい」)\n')
            mark, errors = cd.mark_from_args(self.ns('docs/design.md:2', '凡例は右上に置く'), cwd=d)
            self.assertEqual((mark['kind'], errors), ('in', []))
            mark, errors = cd.mark_from_args(self.ns('docs/design.md:3', '凡例は右上に置く'), cwd=d)
            self.assertTrue(errors and '本人の言葉の原文' in errors[0], errors)
            self.assertIn('決定の番号', errors[0])


class Headings(unittest.TestCase):
    def test_owner_words_sections_say_not_to_copy_them(self):
        with FakeLayers():
            texts = (cc.owner_words_text('右上でいい', '凡例を直す'),
                     cc.relay_text('凡例', {'choices': ['右上'], 'note': '右上でいい'}, ''),
                     cc.auto_relay_comment_text({'id': 'x', 'title': '凡例'}, {'question_id': 'x', 'choices': [], 'note': '右上でいい'}, decisions=[]))
            for t in texts:
                self.assertEqual(t.splitlines()[1], cc.OWNER_WORDS_NO_COPY, t)


if __name__ == '__main__':
    unittest.main()
