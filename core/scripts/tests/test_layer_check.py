"""語の一覧の検査のスクリプト (layer_check.py) そのものの振る舞い: 渡した語と経緯のメモだけを当て、テストのフォルダ・許す行・ファイルの名前を
決まりどおりに扱う。スクリプトは語を持たず、渡された一覧だけで見る (どの語の一覧を渡すかは使う側が決める)"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

SCRIPTS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SCRIPTS)
import layer_check  # noqa: E402


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


class Run(unittest.TestCase):
    """引数で語の一覧・経緯の組・許す行・テストのフォルダを渡して、フォルダの下を見る"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        write(os.path.join(self.root, 'src', 'a.py'), 'x = 1\ncall("frob")\n')
        write(os.path.join(self.root, 'src', 'b.md'), '何も無い\n')
        write(os.path.join(self.root, 'tests', 'test_a.py'), 'NAME = "frob"\nWHO = "zed"\n')
        write(os.path.join(self.root, 'node_modules', 'x.js'), 'frob\n')
        write(os.path.join(self.root, 'skipme', 'c.py'), 'frob\n')
        side = tempfile.TemporaryDirectory()  # 語の一覧と許す行は、見るフォルダの外に置く
        self.addCleanup(side.cleanup)
        self.side = side.name
        self.lex = os.path.join(self.side, 'lex.json')
        with open(self.lex, 'w', encoding='utf-8') as f:
            json.dump({'tools': ['frob'], 'people': ['zed'], '_test_ok': ['tools']}, f)

    def run_check(self, *extra):
        found, names, _ = layer_check.run(['--root', self.root, f'--lexicon=outer={self.lex}', '--skip-dir', 'skipme', *extra])
        return sorted((n, r, i) for n, r, i, _ in found), names

    def test_words_are_found_and_test_ok_groups_pass_in_tests(self):
        found, names = self.run_check('--tests', os.path.join(self.root, 'tests'))
        self.assertEqual(names, ['outer'])
        # tools はテストのフォルダでは見ない。people は見る。node_modules と --skip-dir は見ない
        self.assertEqual(found, [('outer', 'src/a.py', 2), ('outer', 'tests/test_a.py', 2)])

    def test_without_tests_dir_every_group_is_checked(self):
        found, _ = self.run_check()
        self.assertIn(('outer', 'tests/test_a.py', 1), found)

    def test_other_extensions_only_with_ext(self):
        write(os.path.join(self.root, 'src', 'Main.kt'), 'val x = "frob"\n')
        self.assertNotIn(('outer', 'src/Main.kt', 1), self.run_check()[0])
        self.assertIn(('outer', 'src/Main.kt', 1), self.run_check('--ext', '.kt')[0])

    def test_allow_drops_the_line(self):
        allow = os.path.join(self.side, 'allow.json')
        with open(allow, 'w', encoding='utf-8') as f:
            json.dump([['src/a.py', 'call("frob")', '試しの理由']], f)
        found, _ = self.run_check('--tests', os.path.join(self.root, 'tests'), '--allow', allow)
        self.assertEqual(found, [('outer', 'tests/test_a.py', 2)])

    def test_history_only_group_without_a_lexicon(self):
        write(os.path.join(self.root, 'src', 'h.py'), '# 本人「作り物の話」と言った\n')
        found, names = layer_check.run(['--root', self.root, '--history', 'personal', os.path.join(self.root, 'src', 'h.py')])[:2]
        self.assertEqual(names, ['personal'])
        self.assertEqual([(n, r, i) for n, r, i, _ in found], [('personal', 'src/h.py', 1)])

    def test_main_exits_1_on_hits_and_0_without(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(layer_check.main(['--root', self.root, f'--lexicon=outer={self.lex}', '--lines']), 1)
        self.assertIn('src/a.py:2', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(layer_check.main(['--root', self.root, f'--lexicon=outer={self.lex}', os.path.join(self.root, 'src', 'b.md')]), 0)


class Patterns(unittest.TestCase):
    """スクリプトそのもの: 渡した語と経緯のメモだけを当てる"""

    def lex(self, data, history=False):
        return layer_check.Lexicon('x', data, history)

    def test_history_marks(self):
        lex = self.lex({}, True)
        pat = lex.all
        self.assertTrue(pat.search('(3/10 本人「作り物の話」)'))
        self.assertTrue(pat.search('3/10 に決めた'))
        self.assertTrue(pat.search('9:30 に決めた'))
        self.assertFalse(pat.search('決定 d901'))  # 記録の番号の書き方は持ち主の語の一覧の patterns で渡す
        self.assertFalse(pat.search("t[11:][:5]"))
        self.assertTrue(layer_check.FILE_DATE.search('test_x_1015.py'))
        self.assertFalse(layer_check.FILE_DATE.search('test_x.py'))

    def test_history_marks_in_tests_are_only_owner_quotes(self):
        # テストのフォルダでは試しのデータの日付と時刻を許し、本人の発言の引用だけを当てる
        pat = self.lex({}, True).tests
        self.assertFalse(pat.search('3/10 に決めた'))
        self.assertFalse(pat.search('9:30 に決めた'))
        self.assertTrue(pat.search('本人「作り物の話」'))

    def test_words_and_test_ok(self):
        lex = self.lex({'tools': ['frob'], 'people': ['zed'], 'patterns': [r'/srv/'], '_test_ok': ['tools', 'patterns']})
        self.assertTrue(lex.all.search('frob_cli を呼ぶ'))
        self.assertTrue(lex.all.search('ZED の'))
        self.assertFalse(lex.all.search('frobnicate'))
        self.assertTrue(lex.all.search('/srv/x'))
        self.assertFalse(lex.tests.search('frob /srv/x'))
        self.assertTrue(lex.tests.search('zed'))
        self.assertFalse(self.lex({'tools': ['frob'], '_test_ok': ['*']}).tests.search('frob'))

    def test_hits_on_files_and_allow(self):
        with tempfile.TemporaryDirectory() as d:
            for n, t in (('a.py', 'x = "frob"\n'), ('b.md', 'ok\n'), ('frob.txt', 'ok\n')):
                with open(os.path.join(d, n), 'w') as f:
                    f.write(t)
            got = layer_check.hits(d, [self.lex({'w': ['frob']})])
            self.assertEqual(sorted((r, i) for _, r, i, _ in got), [('a.py', 1), ('frob.txt', 0)])
            self.assertEqual(len(layer_check.hits(d, [self.lex({'w': ['frob']})], allow=[('a.py', 'frob', '試し')])), 1)


ROOT = os.path.dirname(SCRIPTS)  # 組み立てたフォルダの根
KINDS = ('runtime', 'machine', 'codehost', 'agent', 'project', 'personal')
# コアの外のもの (レイヤーの文書・フック・見た目の比べの基準の画像・開発の控え)。テスト (tests) は --tests で別に見る
OUTSIDE_CORE = ('layers', 'hooks', 'visual-baseline', 'refactor', 'tests')
ALLOW = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'layer_allow.json')  # 当たっても外側のレイヤーのものでない行と理由


def lexicon_files(kind, layer):
    """レイヤーのフォルダ layer の語の一覧 [(種類, 道)]。lexicon.local.json は、リポジトリに入れない語 (人や取引先の名前)"""
    return [(kind, p) for n in ('lexicon.json', 'lexicon.local.json') for p in [os.path.join(layer, n)] if os.path.isfile(p)]


def layer_lexicons(root):
    """組み立てたフォルダの各レイヤーの語の一覧 (layers/<種類>/lexicon.json・lexicon.local.json) を --lexicon の引数にする"""
    return [f'--lexicon={k}={p}' for kind in KINDS for k, p in lexicon_files(kind, os.path.join(root, 'layers', kind))]


def assembled_hits(root):
    """組み立てたフォルダのコア (レイヤーの文書・フック・基準の画像・開発の控えを除く) とコアのテスト・中央のテストに、
    レイヤーの語の一覧を当てる。経緯のメモ (本人の引用・月と日・時と分) は personal の組として見る。[(名前, 相対パス, 行番号, 行)]"""
    tests = os.path.join(root, 'scripts', 'tests')
    central_tests = os.path.join(root, 'central', 'test')  # 中央のテスト。外のプログラムの名前を「出てはいけない語」として並べる
    # 根の README.md は公開のリポジトリの紹介 (同梱するアダプターを名前で並べるのが役目) なので、レイヤーの文書と同じく見ない
    paths = [p for p in layer_check.files(root, layer_check.SKIP_DIRS | set(OUTSIDE_CORE)) if os.path.relpath(p, root) != 'README.md']
    paths += [os.path.join(tests, n) for n in sorted(os.listdir(tests)) if n.endswith('.py')]
    found, _, _ = layer_check.run(['--root', root, *layer_lexicons(root), '--history', 'personal', '--allow', ALLOW,
                                   '--tests', tests, '--tests', central_tests, *paths])
    return found


def every_file(root, skip=()):
    """root の下の全部のファイル (拡張子を問わない。skip の道と、依存のパッケージ・. で始まるものは除く)"""
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in layer_check.SKIP_DIRS and not x.startswith('.') and os.path.relpath(os.path.join(d, x), root) not in skip)
        yield from (os.path.join(d, n) for n in sorted(names))


def private_word_hits(root, lexicons, skip=()):
    """公開するフォルダ root の全部のファイル (アダプター・README・記録も) に、公開しないレイヤーの語の一覧 [(名前, 道)] を当てる"""
    tests = [a for d, dirs, _ in os.walk(root) for x in dirs if x in ('tests', 'test') for a in ('--tests', os.path.join(d, x))]
    paths = [p for p in every_file(root, skip) if os.path.basename(p) not in ('layer_allow.json', 'test_layer_check.py', 'SOURCE')]  # 検査そのものの試しの値・組み立ての元の場所の控え
    return layer_check.run(['--root', root, *[f'--lexicon={n}={p}' for n, p in lexicons], *tests, *paths])[0] if lexicons else []


PRIVATE = ('project', 'personal')  # 公開しないレイヤー


class AssembledLayers(unittest.TestCase):
    """組み立てたフォルダのコアに、一緒に組み立てたレイヤー (アダプター・プロジェクト・個人) の語が出ていない。
    語の一覧はレイヤーが持つ (layers/<種類>/lexicon.json)。レイヤーを 1 つも組み立てていないフォルダでは見るものが無い"""

    def test_core_has_no_words_of_the_assembled_layers(self):
        if not layer_lexicons(ROOT):
            self.skipTest('語の一覧を持つレイヤーを組み立てていない (コアだけのフォルダ)')
        found = assembled_hits(ROOT)
        self.assertEqual([], [f'{name}\t{rel}:{i}\t{line.strip()[:160]}' for name, rel, i, line in found],
                         'コアに外側のレイヤーのものがある。そのレイヤーに移すか、一般の行なら layer_allow.json に理由つきで足す')

    def test_nothing_public_has_words_of_the_private_layers(self):
        """コアだけでなく、公開のアダプター・README・記録のファイルも"""
        lex = [x for k in PRIVATE for x in lexicon_files(k, os.path.join(ROOT, 'layers', k))]
        found = private_word_hits(ROOT, lex, skip=[os.path.join(b, k) for k in PRIVATE for b in ('layers', os.path.join('scripts', 'coord-template', 'layers'))])
        self.assertEqual([], [f'{name}\t{rel}:{i}\t{line.strip()[:160]}' for name, rel, i, line in found])

    def test_every_kind_of_file_is_checked(self):
        with tempfile.TemporaryDirectory() as d:
            lex = os.path.join(d, 'lex.json')
            write(lex, '{"people": ["zed"]}')
            for n in ('out/a.log', 'out/README.md', 'out/deep/tool', 'out/private/x.py'):
                write(os.path.join(d, n), 'zed\n')
            found = private_word_hits(os.path.join(d, 'out'), [('x', lex)], skip=['private'])
            self.assertEqual(sorted(r for _, r, _, _ in found), ['README.md', 'a.log', os.path.join('deep', 'tool')])


if __name__ == '__main__':
    unittest.main()
