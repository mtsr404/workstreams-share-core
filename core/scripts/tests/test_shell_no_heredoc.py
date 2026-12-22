"""スキルのシェルのスクリプトがヒアドキュメント (<<) とヒアストリング (<<<) を使わないことの検査。

OS が /bin/bash に入れる古い版の bash は、どちらも一時ファイルを TMPDIR でなく /tmp の下に作る。書ける所を限った囲い
(比べの shadow.py の sandbox-exec) の中では「cannot create temp file for here document」で落ち、比べができない。
python に渡すコードは別の .py ファイルにし、文字列を読むのは < <(printf '%s\\n' ...) にする。
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
SKILL = os.path.dirname(SCRIPTS)
HEREDOC = re.compile(r'<<-?\s*[\'"]?[A-Za-z_]|<<<')


def shell_files(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in ('node_modules', '.git', '__pycache__', 'tests')]
        for f in files:
            p = os.path.join(d, f)
            if f.endswith('.sh'):
                yield p
            elif '.' not in f:
                try:
                    with open(p, 'rb') as fh:
                        first = fh.readline()
                except OSError:
                    continue
                if first.startswith(b'#!') and b'sh' in first.split(b'/')[-1]:
                    yield p


def heredoc_lines(path):
    out = []
    with open(path, encoding='utf-8', errors='replace') as f:
        for n, line in enumerate(f, 1):
            code = re.sub(r'(^|\s)#.*', '', line)  # 行の頭か空白の後の # からはコメント
            if HEREDOC.search(code):
                out.append(f'{os.path.relpath(path, SKILL)}:{n}: {line.strip()}')
    return out


class NoHeredoc(unittest.TestCase):
    def test_skill_shell_scripts_have_no_heredoc(self):
        found = [x for p in shell_files(SKILL) for x in heredoc_lines(p)]
        self.assertEqual(found, [], 'ヒアドキュメントを別の .py か < <(printf ...) に替える')

    def test_checker_catches_both_forms(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.sh')
            with open(p, 'w') as f:
                f.write("#!/bin/bash\n# <<'PY' はコメント\npython3 - <<'PY'\nPY\nread a <<<\"$b\"\nread a < <(printf '%s\\n' \"$b\")\n")
            self.assertEqual([x.split(':')[1] for x in heredoc_lines(p)], ['3', '5'])

    @unittest.skipUnless(shutil.which('sandbox-exec') and os.path.exists('/bin/bash'), '書ける所を限る囲い (sandbox-exec) が無い')
    def test_update_coord_runs_inside_write_limited_sandbox(self):
        """比べ (shadow.py) と同じ形の囲い: 書けるのは窓口のフォルダと /dev と TMPDIR だけ"""
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            coord, tmp = os.path.join(d, 'coord'), os.path.join(d, 'tmp')
            os.makedirs(os.path.join(coord, 'dashboard'))
            os.makedirs(tmp)
            with open(os.path.join(coord, 'config.json'), 'w') as f:
                f.write('{"ledger_sections": {}}')
            prof = (f'(version 1)(allow default)(deny file-write*)'
                    f'(allow file-write* (subpath "{d}") (subpath "/dev"))')
            env = {**os.environ, 'TMPDIR': tmp, 'COORD_VISUAL_SKIP': '1'}
            r = subprocess.run(['sandbox-exec', '-p', prof, '/bin/bash', os.path.join(SCRIPTS, 'update-coord.sh'), coord, '--apply'],
                               capture_output=True, text=True, timeout=600, env=env)
            self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])
            self.assertNotIn('here document', r.stderr)
            import json
            c = json.load(open(os.path.join(coord, 'config.json'), encoding='utf-8'))
            self.assertTrue(c['child_reports'])
            self.assertEqual(c['skill_dir'], SKILL)


if __name__ == '__main__':
    unittest.main()
