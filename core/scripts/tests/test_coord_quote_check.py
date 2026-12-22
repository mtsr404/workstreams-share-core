"""coord_quote_check.py: 報告の英文の引用が原文 (フォルダのファイル) に本当にあるかを確認する。
そのままの引用・… で略した引用は見つかり、作った引用・script の中の文は見つからない。和文と短い文字列は引用に数えない"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import coord_quote_check as qc  # noqa: E402

SOURCE = ('<html><body><p>Maps read best when the legend sits near the data and the palette '
          'stays small enough to remember.</p><script>var s = "Legends are a fake quote in this script";</script></body></html>')


class QuoteCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        with open(os.path.join(self.dir, 'article.html'), 'w') as f:
            f.write(SOURCE)

    def run_check(self, report):
        return qc.check(report, [(p, qc.read_source(p)) for p in qc.source_files([self.dir])])

    def test_exact_and_ellipsis_quotes_are_found(self):
        rows, _, _ = self.run_check('要点: “Maps read best when the legend sits near the data” とある。\n'
                                    '> the legend sits near the data … stays small enough to remember')
        self.assertEqual([bool(path) for _, path in rows], [True, True])

    def test_made_up_quote_and_script_text_are_not_found(self):
        rows, _, _ = self.run_check('"Red lines always beat blue lines on every chart" / "Legends are a fake quote in this script"')
        self.assertEqual([bool(path) for _, path in rows], [False, False])

    def test_japanese_and_short_strings_are_not_quotes(self):
        self.assertEqual(qc.quotes_in('「凡例の色は四つ」"CSV row" > 和文の引用の一行'), [])

    def test_case_spacing_and_quote_marks_are_ignored(self):
        rows, _, _ = self.run_check('"MAPS   read best when\nthe legend"'.replace('\n', ' '))
        self.assertTrue(rows[0][1])

    def test_main_reports_ratio_and_fails_on_missing(self):
        # 報告のファイルが原文と同じフォルダにあっても、報告そのものは原文に数えない
        report = os.path.join(self.dir, 'summary.md')
        with open(report, 'w') as f:
            f.write('"Red lines always beat blue lines on every chart"')
        self.assertEqual(qc.main([report, self.dir]), 1)


if __name__ == '__main__':
    unittest.main()
