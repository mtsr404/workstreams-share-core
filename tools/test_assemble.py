"""assemble.py: レイヤーがそれぞれ別の git のリポジトリの根でも組み立てられ、どの版から組み立てたかが残る"""
import glob
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def git(d, *args):
    return subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@example.com', *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class LayerRepository(unittest.TestCase):
    def test_git_is_not_copied_and_version_is_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            layer, out = os.path.join(d, 'layer'), os.path.join(d, 'out')
            os.makedirs(layer)
            for name, text in (('layer.json', json.dumps({})), ('.gitignore', '*.pyc\n')):
                with open(os.path.join(layer, name), 'w', encoding='utf-8') as f:
                    f.write(text)
            git(layer, 'init', '-q')
            git(layer, 'add', '-A')
            git(layer, 'commit', '-q', '-m', 'x')
            head = git(layer, 'rev-parse', 'HEAD')

            def build():
                subprocess.run([sys.executable, os.path.join(HERE, 'assemble.py'), '--out', out, '--project', layer, '--clean'], check=True, capture_output=True)
                with open(os.path.join(out, 'layers', 'project', 'SOURCE'), encoding='utf-8') as f:
                    return f.read()
            self.assertEqual(build(), f'{layer}\ncommit {head} (commit していない変更: なし)\n')
            self.assertEqual(glob.glob(out + '/**/.git', recursive=True, include_hidden=True), [])
            self.assertFalse(os.path.exists(os.path.join(out, 'layers', 'project', '.gitignore')))
            self.assertTrue(os.path.isfile(os.path.join(out, 'SOURCE')))
            with open(os.path.join(layer, 'new.md'), 'w', encoding='utf-8') as f:
                f.write('x')
            self.assertIn('変更: あり', build())


if __name__ == '__main__':
    unittest.main()
