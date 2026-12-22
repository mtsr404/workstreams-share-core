"""窓口のスクリプトが、定義の無い名前を読んでいないかを見る (定義が無いと、
テストが通らない分岐に入ったときだけ NameError で落ちる)。関数の中で読む名前が、そのモジュールのトップレベル・import・関数の中のどこかで決まっていることを見る"""
import ast
import builtins
import glob
import os
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')


def undefined(path):
    t = ast.parse(open(path, encoding='utf-8').read())
    known = set(dir(builtins)) | {'__file__', '__name__'}
    for x in ast.walk(t):
        if isinstance(x, ast.Name) and isinstance(x.ctx, (ast.Store, ast.Del)):
            known.add(x.id)
        elif isinstance(x, ast.arg):
            known.add(x.arg)
        elif isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            known.add(x.name)
        elif isinstance(x, ast.ExceptHandler) and x.name:
            known.add(x.name)
        elif isinstance(x, (ast.Import, ast.ImportFrom)):
            known |= {(a.asname or a.name).split('.')[0] for a in x.names}
    return sorted({x.id for x in ast.walk(t) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load)} - known)


class NoUndefinedNames(unittest.TestCase):
    def test_every_script(self):
        paths = sorted(glob.glob(os.path.join(TEMPLATE, '*.py')) + glob.glob(os.path.join(TEMPLATE, 'dashboard', '*.py')))
        self.assertGreater(len(paths), 30)
        bad = {os.path.relpath(p, TEMPLATE): u for p in paths if (u := undefined(p))}
        self.assertEqual(bad, {})


if __name__ == '__main__':
    unittest.main()
