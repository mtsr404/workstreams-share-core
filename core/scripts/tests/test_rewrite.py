"""担当と窓口がやり取りする文の言い換えを、送る前に替える (coord_rewrite と coord-report の 4 つの入口)"""
import contextlib
import io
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
from fakes import FakeLayers  # noqa: E402
import coord_report  # noqa: E402
import coord_rewrite  # noqa: E402

SWAP = "def swap(text):\n    return text.replace('ひかえ', '記録'), [('ひかえ', '記録')] * text.count('ひかえ')\nWRITTEN_TEXT_REWRITE = swap\n"
FOUND = ('/coord', {'children': {'kid': 's'}, 'child_reports': True}, 'kid')


class Rewrite(unittest.TestCase):
    def go(self, impl, text):
        with FakeLayers(personal={'impl': impl}), contextlib.redirect_stderr(io.StringIO()):
            return coord_rewrite.rewrite(text)

    def test_the_layer_decides_and_nothing_breaks_without_it(self):
        self.assertEqual(self.go(SWAP, 'ひかえを見た'), ('記録を見た', [('ひかえ', '記録')]))
        for impl in ('', 'def swap(text):\n    raise ValueError\nWRITTEN_TEXT_REWRITE = swap\n'):
            self.assertEqual(self.go(impl, 'ひかえを見た'), ('ひかえを見た', []))
        self.assertEqual(self.go(SWAP, '【本人の言葉】ひかえを見た')[1], [])

    def test_numbers_commits_and_words_of_approval_never_change(self):
        for a, b in (('12:30', '12:31'), ('7f3c9ab', '7f3c9ac'), ('41 件', '件'), ('承認', '確認'), ('入れてよい', '入れる'), ('許可', '依頼')):
            bad = f'def swap(text):\n    return text.replace({a!r}, {b!r}), [({a!r}, {b!r})]\nWRITTEN_TEXT_REWRITE = swap\n'
            self.assertEqual(self.go(bad, f'次は{a}と書いた'), (f'次は{a}と書いた', []), a)


class Report(unittest.TestCase):
    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with FakeLayers(personal={'impl': SWAP}), mock.patch.object(sys, 'argv', ['coord-report', *argv]), \
                mock.patch.object(coord_report, 'find_child', lambda *a: FOUND), mock.patch.object(coord_report, 'written_text_errors', lambda d, t: ['x'] if 'ひかえ' in t else []), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return coord_report.main(), out.getvalue(), err.getvalue()

    def test_a_report_a_card_and_a_line_to_another_are_sent_rewritten(self):
        sent = []
        with mock.patch.object(coord_report, 'append_report', lambda d, c, t: sent.append(t)), \
                mock.patch.object(coord_report, 'edit_card', lambda d, c, f, v: sent.append((f, v))), \
                mock.patch.object(coord_report, 'send_to_other', lambda d, cfg, c, to, t, **kw: (sent.append((to, t)), (0, 'ok'))[1]):
            for argv in (('ひかえを直す',), ('card', 'now', 'ひかえを直す', 'next', '待つ'), ('to', 'kid-b', 'ひかえを直す')):
                code, _, err = self.main(*argv)
                self.assertEqual(code, 0, err)
                self.assertIn('言い換えを置き換えた: ひかえ→記録', err)
        self.assertEqual(sent, ['記録を直す', ('now', '記録を直す'), ('next', '待つ'), ('kid-b', '記録を直す')])

    def test_check_changes_the_file_only_with_fix(self):
        import coord_send_guard
        with tempfile.TemporaryDirectory() as d, mock.patch.object(coord_send_guard, 'text_errors', lambda f, t, kind=None: ['x'] if 'ひかえ' in t else []):
            path = os.path.join(d, 'body.md')
            for argv, code, left in (((path,), 1, 'ひかえ'), (('--fix', path), 0, '記録'), ((path, '--fix'), 0, '記録')):
                with open(path, 'w', encoding='utf-8') as f:
                    f.write('1 行目\nひかえ\n')
                self.assertEqual(self.main('check', *argv)[0], code)
                with open(path, encoding='utf-8') as f:
                    self.assertEqual(f.read(), f'1 行目\n{left}\n')
            self.assertEqual(self.main('check', '--fix')[0], 2)

    def test_the_owner_facing_commands_do_not_use_it(self):
        """チケットを作る・直すコマンドは、替えずに今までどおり止める"""
        used = subprocess.run(['grep', '-rlE', 'coord_rewrite|WRITTEN_TEXT_REWRITE', os.path.dirname(HERE), '--include=*.py'], capture_output=True, text=True).stdout.split()
        names = {os.path.basename(p) for p in used if '/tests/' not in p and '/layers/' not in p}
        self.assertEqual(names, {'coord_rewrite.py', 'coord_report.py', 'coord_send_guard.py'})


if __name__ == '__main__':
    unittest.main()
