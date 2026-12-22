"""カードの段階に終わりを表す語 (finished・終わり・済・CLOSED など) を書くと、coord_report が「閉じた」で始まる段階に揃えて送る。
終わったかどうかは段階の頭の語で読むので、書き方が揃わないと終わった担当がまだ動いている扱いになる。
語の後ろに続きがある段階 (「終わり次第」など) と、段階のほかの欄 (now) は揃えない"""
import contextlib
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import coord_report as c  # noqa: E402


class StageDone(unittest.TestCase):
    def test_done_words_become_closed(self):
        for v, want in (('finished', '閉じた'), ('CLOSED: 凡例を直した', '閉じた: 凡例を直した'), ('終わり', '閉じた'),
                        ('済 (見本だけ)', '閉じた: (見本だけ)'), ('終了：表は消した', '閉じた: 表は消した')):
            self.assertEqual(c.normalize_stage(v), (want, True), v)

    def test_word_with_a_continuation_is_kept(self):
        for v in ('終わり次第に地図を出す', '済みの見本を待つ', '完了の後で列を足す', '終了前に #101 と見比べる'):
            self.assertEqual(c.normalize_stage(v), (v, False), v)

    def test_other_stages_are_kept(self):
        for v in ('閉じた', '待ち: #102', 'finishedness', '本人が消した'):
            self.assertEqual(c.normalize_stage(v)[1], False, v)

    def test_edit_card_sends_the_normalized_stage(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(c.edit_card('/x', 'kid-m', 'stage', '終わり', run=run))
        self.assertEqual(calls[0][-1], '閉じた')
        self.assertIn('揃えた', err.getvalue())
        c.edit_card('/x', 'kid-m', 'now', '終わり', run=run)  # 段階のほかの欄は揃えない
        self.assertEqual(calls[1][-1], '終わり')


if __name__ == '__main__':
    unittest.main()
