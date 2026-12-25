"""コアのモジュールが、レイヤーとインターフェースの読み方の決まりを守っているかを、ソースの構文木 (AST) で確認する。

見るのはコアのモジュール (coord-template/ の .py と dashboard/ の .py、scripts/ 直下の .py と python のスクリプト)。
tests/ と、組み立てでアダプターが入る coord-template/layers/ は見ない。

1. 読み込みの時に値を定数に取らない: モジュールの直下 (と class の本体) の文と、関数の既定の引数で、
   `layers.` `runtime.` `machine.` `agent.` `codehost.` の関数を呼ばない。テストや組み立てでレイヤーを替えても効くように、
   値は使う時に読む
2. 種類を決め打ちしない: `layers.personal()`・`layers.project()`・`layers.values('<種類>')` を呼ばない
   (layers.py の中は除く)。値は `layers.value(鍵, 既定)` で全部の種類を重ねて読む
3. アダプターの名前を勝手に読まない: アダプターのモジュール (`layers.impl(...)`・`layers.module(...)` の返り) から
   `getattr(..., '<名前>')` で読む名前は、README の「登録できる名前」と impl_value の値の一覧にあるものだけ。
   インターフェース (runtime.py・machine.py・codehost.py・agent.py) はアダプターを読む所なので、読む名前がインターフェースの docstring か
   インターフェースの同じ名前の関数にあることを確認する
4. 全部の .py が、テストを流している python で読める (構文の誤りが無い)。古い python は f 文字列の中で外側と同じ引用符を
   使う書き方などを読めず、1 つのファイルの誤りで、それを読み込むテストが全部落ちる。見る所: スキルのフォルダ (core か組み立てた
   フォルダ。組み立てたレイヤーの .py はフォルダの中に入るので、それも含む) の全部
5. PR 番号の前の記号を人に見せる文に直に書かない: コアのモジュールで「'#' + 番号」「f'#{番号}'」の形 (と画面とシェルの同じ形) を作らない。
   人に見せる文・担当に書かせる文の PR 番号の前の記号は `codehost.pr_mark()`。作業の記録の中の形 `#<番号>` (コアの内部の形) を作る関数と、
   PR でない「#」(議事録のトピックの id など) だけを、PR_MARK_OK に関数の名前と理由で許す
6. 担当・窓口の意味の「子」「親」を、コアの docstring・コメント・コアの文書 (SKILL.md・references・README・シェルの頭のコメント) に
   書かない。別の意味の語 (子プロセス・拡張子・タスクの親子・worktree の親など) と、「」の中の引用は KO_OK・KO_FUNCS で許す
7. コア (tests を含む) の名前 (関数・引数・キーワード・モジュールの直下の名前・欄や鍵の文字列、画面とシェルの識別子) に
   実行環境の言葉 (tab・terminal) が無い。前の版が記録に書いた古い欄の名前は個人のレイヤーの値 old_field_names に置き、
   前の版の引数の名前はレイヤーの COORD_COMMANDS が足す (コアに前の版の名前を置かない)
9. 担当・窓口・本人に出す文 (コアのモジュールの文字列の定数。docstring を除く) に、担当・窓口の意味の「子」「親」を直に書かない。
   呼び名は layers.child_word()・layers.parent_word() (値 role_words。既定「担当」「窓口」) で構築、文を見分ける正規表現も同じ語から使う時に作る。
   別の意味の語 (タスクの親子・worktree の親・子プロセスなど) は KO_OK・KO_STR_OK・KO_STR_FUNCS で許す
8. コアが読む config.json の鍵 (`cfg.get('<鍵>')`・`config['<鍵>']`・`load_config().get('<鍵>')`) と `layers.value('<鍵>')` の鍵は、
   README の「コアの設定のキー」(窓口の設定の鍵と前の版との互換を含む) に全部ある
"""
import ast
import os
import re
import sys
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(TESTS)
TEMPLATE = os.path.join(SCRIPTS, 'coord-template')
# 公開のリポジトリの README。開発のフォルダでは public/README.md、組み立てたフォルダではスキルのフォルダの根にコピーしたもの (tools/assemble.py)
README = next((p for p in (os.path.join(SCRIPTS, '..', 'README.md'), os.path.join(SCRIPTS, '..', '..', 'README.md'))
               if os.path.isfile(p)), os.path.join(SCRIPTS, '..', '..', 'README.md'))

PORTS = ('runtime', 'machine', 'agent', 'codehost')
KINDS = ('runtime', 'machine', 'codehost', 'agent', 'project', 'personal')  # layers.KINDS と同じ (下のテストで確認する)
OUTSIDE = ('layers',) + PORTS

# 1 の例外: 読み込みの時に呼んでよいもの {(モジュールの名前か '*', 呼ぶ関数): 理由}。今は無い
# (layers.root・layers.path も環境変数 COORD_LAYERS_DIR で替わるので、読み込みの時に取らない)
LOAD_TIME_OK = {}

# 3 で読んでよい名前のうち、README の表の外にある Python の決まりの名前
PY_NAMES = {'__file__', '__name__', '__doc__'}

# 3 の例外: (モジュールの名前, 読む名前) → 理由
NOT_LAYER_READS = {
    ('coord_turn_rules', 'improvement_candidate_count'):
        '窓口のフォルダの coord.py を読み込んで呼ぶ (レイヤーのアダプターではない)',
}


def core_files():
    out = []
    for d in (TEMPLATE, os.path.join(TEMPLATE, 'dashboard')):
        for f in sorted(os.listdir(d)):
            if f.endswith('.py'):
                out.append(os.path.join(d, f))
    for f in sorted(os.listdir(SCRIPTS)):
        p = os.path.join(SCRIPTS, f)
        if not os.path.isfile(p):
            continue
        if f.endswith('.py'):
            out.append(p)
        else:
            with open(p, encoding='utf-8', errors='replace') as fh:
                if 'python' in fh.readline():
                    out.append(p)
    return out


def rel(path):
    return os.path.relpath(path, SCRIPTS)


class _Unalias(ast.NodeTransformer):
    """`import layers as coord_layers` の別名を元の名前に戻す (検査が名前で見るので)"""

    def __init__(self, aliases):
        self.aliases = aliases

    def visit_Name(self, node):
        if node.id in self.aliases:
            node.id = self.aliases[node.id]
        return node


def parse(path):
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read(), filename=path)
    aliases = {a.asname: a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
               for a in n.names if a.asname and a.name in OUTSIDE}
    return _Unalias(aliases).visit(tree) if aliases else tree


def dotted(node):
    """`a.b.c` の形の式を 'a.b.c' にする。ほかの形は None"""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return '.'.join(reversed(parts))
    return None


def outside_calls(node):
    """node の中で、インターフェースとレイヤーの関数を呼ぶ所 [(行, 'layers.value')]。中の lambda・関数の本体は使う時に流れるので見ない"""
    out = []
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(n, ast.Call):
            name = dotted(n.func)
            if name and name.split('.')[0] in OUTSIDE and '.' in name:
                out.append((n.lineno, name))
        stack.extend(ast.iter_child_nodes(n))
    return out


def load_time_nodes(tree):
    """読み込みの時に流れる式: モジュールと class の本体の文 (関数の定義の本体は除く)、関数の既定の引数と飾り"""
    out = []

    def body(stmts):
        for s in stmts:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.extend(s.args.defaults + [d for d in s.args.kw_defaults if d is not None] + s.decorator_list)
            elif isinstance(s, ast.ClassDef):
                out.extend(s.bases + s.decorator_list)
                body(s.body)
            elif isinstance(s, ast.If) and dotted(s.test) is None and isinstance(s.test, ast.Compare) \
                    and dotted(s.test.left) == '__name__':
                continue  # if __name__ == '__main__': はスクリプトとして流す時だけ
            elif isinstance(s, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
                for field in ('test', 'iter', 'items'):
                    v = getattr(s, field, None)
                    if v is not None:
                        out.extend(v if isinstance(v, list) else [v])
                for field in ('body', 'orelse', 'finalbody'):
                    body(getattr(s, field, []) or [])
                for h in getattr(s, 'handlers', []) or []:
                    body(h.body)
            else:
                out.append(s)
    body(tree.body)
    return out


def load_time_hits(path):
    mod = os.path.splitext(os.path.basename(path))[0]
    hits = []
    for n in load_time_nodes(parse(path)):
        for line, name in outside_calls(n):
            if ('*', name) in LOAD_TIME_OK or (mod, name) in LOAD_TIME_OK:
                continue
            hits.append(f'{rel(path)}:{line} {name}()')
    return hits


def literal_loop_names(tree):
    """種類の名前の並び (('personal', 'project') など) を回す for・内包の名前"""
    out = set()
    for n in ast.walk(tree):
        gens = [n] if isinstance(n, ast.For) else list(getattr(n, 'generators', []) or [])
        for g in gens:
            it = g.iter
            if isinstance(g.target, ast.Name) and isinstance(it, (ast.Tuple, ast.List, ast.Set)) and it.elts \
                    and all(isinstance(e, ast.Constant) and e.value in KINDS for e in it.elts):
                out.add(g.target.id)
    return out


def fixed_kind_hits(path):
    """種類を文字で決め打ちして読む所。layers.personal()・layers.project() と、layers の関数に種類の名前
    ('personal' などの文字か、文字の並びを回す名前) を渡す所 (layers.values('project')・layers.impl('project') など)。
    layers.py と、自分の種類のアダプターを読むインターフェース (runtime.py など) は除く"""
    mod = os.path.splitext(os.path.basename(path))[0]
    if mod == 'layers':
        return []
    tree = parse(path)
    hits = set()
    # 回す名前は関数ごとに見る (別の関数の同じ名前を取り違えない)
    for scope in [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        looped = literal_loop_names(scope) if scope is not tree else set()
        for n in ast.walk(scope):
            if not isinstance(n, ast.Call):
                continue
            name = dotted(n.func)
            if name in ('layers.personal', 'layers.project'):
                hits.add(f'{rel(path)}:{n.lineno} {name}()')
                continue
            if not (name and name.startswith('layers.') and n.args) or mod in PORTS:
                continue
            a = n.args[0]
            if (isinstance(a, ast.Constant) and a.value in KINDS) or (isinstance(a, ast.Name) and a.id in looped):
                hits.add(f'{rel(path)}:{n.lineno} {name}({ast.unparse(a)})')
    return sorted(hits)


# 種類を受け取って、そのレイヤーのものを返す layers の関数
KIND_READERS = {'layers.impl', 'layers.values', 'layers.module', 'layers.path', 'layers.present', 'layers.doc_dir'}


def kind_loop_names(scope):
    """全部の種類 (layers.KINDS) を回す for・内包の名前と、その関数の引数の kind"""
    out = {a.arg for a in scope.args.args if a.arg == 'kind'} if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else set()
    for n in ast.walk(scope):
        for g in [n] if isinstance(n, ast.For) else list(getattr(n, 'generators', []) or []):
            it = g.iter
            if isinstance(it, ast.Call) and dotted(it.func) == 'reversed' and it.args:
                it = it.args[0]
            if isinstance(g.target, ast.Name) and dotted(it) in ('layers.KINDS', 'KINDS'):
                out.add(g.target.id)
    return out


def layer_reach_hits(path):
    """1 つのレイヤーを名指しで読む道。全部の種類を同じに扱う読み方 (layers.KINDS を回す) と、インターフェースが自分の種類を読む所だけを通す:
    - layers から名前を取り出す (from layers import …・getattr(layers, …))
    - layers.path を呼ぶ (アダプターのファイルを自分で読み込める)
    - 種類を受け取る関数に、layers.KINDS を回す名前でないもの (文字・組み立てた文字・変数) を渡す
    - 外側の種類の名前 ('personal'・'project') を変数に入れる、関数に渡す"""
    mod = os.path.splitext(os.path.basename(path))[0]
    if mod == 'layers':
        return []
    tree = parse(path)
    hits = set()

    def hit(n, what):
        hits.add(f'{rel(path)}:{n.lineno} {what}')
    outer = {'personal', 'project'}

    def is_outer(v):
        return (isinstance(v, ast.Constant) and v.value in outer) or (isinstance(v, (ast.Tuple, ast.List, ast.Set)) and any(is_outer(e) for e in v.elts))
    for scope in [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        inner = {id(x) for f in ast.walk(scope) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f is not scope for x in ast.walk(f)}
        looped = kind_loop_names(scope)
        for n in ast.walk(scope):
            if id(n) in inner:
                continue
            if isinstance(n, ast.ImportFrom) and n.module == 'layers':
                hit(n, 'from layers import ' + ', '.join(a.name for a in n.names))
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and n.value is not None and is_outer(n.value):
                hit(n, ast.unparse(n))
            if not isinstance(n, ast.Call):
                continue
            name = dotted(n.func)
            if name == 'getattr' and n.args and dotted(n.args[0]) == 'layers':
                hit(n, 'getattr(layers, …)')
            if name == 'layers.path':
                hit(n, 'layers.path()')
            elif name in KIND_READERS and n.args and mod not in PORTS and not (isinstance(n.args[0], ast.Name) and n.args[0].id in looped):
                hit(n, f'{name}({ast.unparse(n.args[0])})')
            elif not (isinstance(n.func, ast.Attribute) and n.func.attr in ('get', 'pop', 'setdefault', 'add_argument')) \
                    and any(is_outer(a) for a in list(n.args) + [k.value for k in n.keywords]):
                hit(n, ast.unparse(n)[:80])
    return sorted(hits)


def registered_names():
    """README の「登録できる名前」の表と、impl_value の値・アダプターの関数の一覧に書いた名前"""
    with open(README, encoding='utf-8') as f:
        text = f.read()
    start = text.index('### 登録できる名前')
    end = min(i for i in (text.find(w, start) for w in ('口のモジュール', 'インターフェースのモジュール')) if i >= 0)  # README の言い方の前と後
    return set(re.findall(r'`([A-Za-z_][A-Za-z0-9_]*)(?:\(|`)', text[start:end]))


class _ImplNames:
    """アダプターのモジュールから名前で読む所 [(行, 名前)] を拾う。

    アダプターのモジュールとみなすもの: layers.impl・layers.module・importlib.util.module_from_spec の返り、
    それを返すこのモジュールの関数 (_impl など) の返り、それを入れた名前と、それを並べたものを回した名前。
    読む所: getattr(<アダプター>, '<名前>')。getattr の名前が関数の引数なら (_port(kind, name) の形)、
    その関数を '<名前>' で呼ぶ所を読む所とする"""

    SOURCES = {'layers.impl', 'layers.module', 'importlib.util.module_from_spec'}

    def __init__(self, tree):
        self.defs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.returners = set()
        changed = True
        while changed:
            changed = False
            for d in self.defs:
                if d.name in self.returners:
                    continue
                names = self.local_names(d)
                if any(isinstance(r, ast.Return) and r.value is not None and self.is_impl(r.value, names)
                       for r in ast.walk(d)):
                    self.returners.add(d.name)
                    changed = True
        self.readers = {}  # 関数の名前 → getattr の名前に渡す引数の位置
        for d in self.defs:
            names = self.local_names(d)
            params = [a.arg for a in d.args.args]
            for n in ast.walk(d):
                if self.is_getattr(n) and isinstance(n.args[1], ast.Name) and n.args[1].id in params \
                        and self.is_impl(n.args[0], names):
                    self.readers[d.name] = params.index(n.args[1].id)
        self.hits = []
        for scope in [tree] + self.defs:
            self.scan(scope)

    @staticmethod
    def is_getattr(n):
        return isinstance(n, ast.Call) and dotted(n.func) == 'getattr' and len(n.args) >= 2

    def is_impl(self, node, names):
        if isinstance(node, ast.Call):
            f = dotted(node.func)
            return f in self.SOURCES or f in self.returners
        if isinstance(node, ast.Name):
            return node.id in names
        if isinstance(node, ast.IfExp):
            return self.is_impl(node.body, names) or self.is_impl(node.orelse, names)
        if isinstance(node, ast.BoolOp):
            return any(self.is_impl(v, names) for v in node.values)
        return False

    def is_impl_list(self, node, names, lists):
        if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
            inner = set(names)
            for g in node.generators:
                if isinstance(g.target, ast.Name) and self.is_impl_list(g.iter, inner, lists):
                    inner.add(g.target.id)
            return self.is_impl(node.elt, inner)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return any(self.is_impl(e, names) for e in node.elts)
        if isinstance(node, ast.Name):
            return node.id in lists
        return False

    def local_names(self, scope):
        names, lists = set(), set()
        for _ in range(3):  # 代入の順に頼らず、名前の広がりが止まるまで
            for n in ast.walk(scope):
                if isinstance(n, ast.Assign):
                    for t in n.targets:
                        if isinstance(t, ast.Name):
                            if self.is_impl(n.value, names):
                                names.add(t.id)
                            elif self.is_impl_list(n.value, names, lists):
                                lists.add(t.id)
                elif isinstance(n, ast.For) and isinstance(n.target, ast.Name):
                    if self.is_impl_list(n.iter, names, lists):
                        names.add(n.target.id)
                elif isinstance(n, (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)):
                    for g in n.generators:
                        if isinstance(g.target, ast.Name) and self.is_impl_list(g.iter, names, lists):
                            names.add(g.target.id)
        return names

    def scan(self, scope):
        names = self.local_names(scope)
        for n in ast.walk(scope):
            if not isinstance(n, ast.Call):
                continue
            if self.is_getattr(n) and isinstance(n.args[1], ast.Constant) and isinstance(n.args[1].value, str) \
                    and self.is_impl(n.args[0], names):
                self.hits.append((n.lineno, n.args[1].value))
            f = dotted(n.func)
            if f in self.readers and len(n.args) > self.readers[f]:
                a = n.args[self.readers[f]]
                if isinstance(a, ast.Constant) and isinstance(a.value, str):
                    self.hits.append((n.lineno, a.value))


def impl_name_reads(path):
    return sorted(set(_ImplNames(parse(path)).hits))


def port_reads(path):
    """インターフェースのモジュールがアダプターから読む名前: getattr(x, '<名前>') と、インターフェースの中の読みの関数 (_fn・_const・_call) の最初の引数"""
    out = set()
    for n in ast.walk(parse(path)):
        if not isinstance(n, ast.Call):
            continue
        f = dotted(n.func)
        if f == 'getattr' and len(n.args) >= 2 and isinstance(n.args[1], ast.Constant) \
                and isinstance(n.args[1].value, str):
            out.add((n.lineno, n.args[1].value))
        elif f in ('_fn', '_const', '_call') and n.args and isinstance(n.args[0], ast.Constant) \
                and isinstance(n.args[0].value, str):
            out.add((n.lineno, n.args[0].value))
    return sorted(out)


def python_roots():
    """構文を確認するフォルダ。スキルのフォルダ (scripts の親)"""
    return [os.path.dirname(SCRIPTS)]


def syntax_errors(roots):
    out = []
    for root in roots:
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in ('node_modules', '__pycache__', '.git'))
            for f in sorted(files):
                if not f.endswith('.py'):
                    continue
                p = os.path.join(d, f)
                with open(p, 'rb') as fh:
                    src = fh.read()
                try:
                    compile(src, p, 'exec', dont_inherit=True)
                except SyntaxError as e:
                    out.append(f'{p}:{e.lineno} {e.msg}')
    return out


class Syntax(unittest.TestCase):
    def test_every_py_compiles_with_this_python(self):
        roots = python_roots()
        self.assertEqual(syntax_errors(roots), [], f'この python ({sys.version.split()[0]}) で読めない .py がある')

    def test_check_reports_file_and_line(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'bad.py'), 'w', encoding='utf-8') as f:
                f.write('x = 1\ndef f(:\n')
            with open(os.path.join(d, 'ok.py'), 'w', encoding='utf-8') as f:
                f.write('x = 1\n')
            errs = syntax_errors([d])
        self.assertEqual(len(errs), 1)
        self.assertIn('bad.py:2 ', errs[0])


class LoadTime(unittest.TestCase):
    def test_no_layer_or_port_call_at_import(self):
        hits = [h for p in core_files() for h in load_time_hits(p)]
        self.assertEqual(hits, [], '読み込みの時にレイヤーかインターフェースの値を取っている。使う時に読む関数にする')

    def test_check_finds_module_level_and_default_args(self):
        tree = ast.parse('import layers\nX = layers.value("a")\ndef f(y=runtime.word("b")):\n    return layers.value("c")\n'
                         'class C:\n    Z = machine.word("d")\n')
        found = sorted(name for n in load_time_nodes(tree) for _, name in outside_calls(n))
        self.assertEqual(found, ['layers.value', 'machine.word', 'runtime.word'])


class FixedKind(unittest.TestCase):
    def test_no_fixed_kind_reads_outside_layers(self):
        hits = [h for p in core_files() for h in fixed_kind_hits(p)]
        self.assertEqual(hits, [], '種類を決め打ちして読んでいる。layers.value(鍵, 既定) で読む')

    def test_no_layer_is_read_by_name_in_any_other_way(self):
        hits = [h for p in core_files() for h in layer_reach_hits(p)]
        self.assertEqual(hits, [], '1 つのレイヤーを名指しで読んでいる。layers.value(鍵, 既定) か、登録の並びで読む')

    def test_reach_check_finds_the_ways(self):
        import tempfile
        ways = ('from layers import personal as p', 'import layers\nK = "personal"', 'import layers\nX = getattr(layers, "per" + "sonal")()',
                'import layers\ndef f():\n    return layers.path("per" + "sonal", "x.py")', 'import layers\ndef f():\n    return layers.module("project", "x")',
                'import layers as ly\ndef f(k):\n    return ly.values(k)', 'import layers\ndef f():\n    return g("personal")')
        ok = ('import layers\nX = [layers.impl(k) for k in layers.KINDS]', 'import layers\ndef f():\n    for kind in reversed(layers.KINDS):\n        layers.values(kind)',
              'r = row.get("project")\ns = row["project"]')
        with tempfile.TemporaryDirectory() as d:
            for i, src in enumerate(ways + ok):
                p = os.path.join(d, f'm{i}.py')
                with open(p, 'w') as f:
                    f.write(src + '\n')
                self.assertEqual(bool(layer_reach_hits(p)), src in ways, src)

    def test_check_finds_literal_kinds(self):
        tree = ast.parse("for k in ('personal', 'project'):\n    layers.values(k)\nfor j in KINDS:\n    layers.values(j)\n"
                         "layers.values('agent')\nlayers.personal()\n")
        self.assertEqual(literal_loop_names(tree), {'k'})

    def test_kinds_match_layers(self):
        import sys
        sys.path.insert(0, TEMPLATE)
        import layers
        self.assertEqual(KINDS, tuple(layers.KINDS))


class ImplNames(unittest.TestCase):
    def test_core_reads_only_registered_names(self):
        allowed = registered_names() | PY_NAMES
        self.assertIn('DUE_NOTICES', allowed)
        self.assertIn('minutes_documents', allowed)
        hits = []
        for p in core_files():
            if os.path.splitext(os.path.basename(p))[0] in PORTS + ('layers',):
                continue
            mod = os.path.splitext(os.path.basename(p))[0]
            hits += [f'{rel(p)}:{line} {name}' for line, name in impl_name_reads(p)
                     if name not in allowed and (mod, name) not in NOT_LAYER_READS]
        self.assertEqual(hits, [], 'アダプターの名前を README の「登録できる名前」の外で読んでいる。インターフェースの関数を通すか、README に書く')

    def test_ports_read_only_documented_names(self):
        hits = []
        for port in PORTS:
            p = os.path.join(TEMPLATE, port + '.py')
            tree = parse(p)
            doc = ast.get_docstring(tree) or ''
            defs = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            hits += [f'{rel(p)}:{line} {name}' for line, name in port_reads(p)
                     if name not in defs and name not in PY_NAMES and not re.search(rf'\b{re.escape(name)}\b', doc)]
        self.assertEqual(hits, [], 'インターフェースがアダプターから読む名前が、インターフェースの docstring にも関数にも無い')

    def test_check_follows_impl_through_helpers_and_loops(self):
        tree = ast.parse('import layers\ndef _m():\n    return layers.impl("x")\n'
                         'def f():\n    a = getattr(_m(), "A", None)\n'
                         '    for m in (layers.impl(k) for k in KINDS):\n        getattr(m, "B", None)\n'
                         '    getattr(self, "C", None)\n    _read("D")\n'
                         'def _read(name):\n    return getattr(_m(), name, None)\n')
        self.assertEqual(sorted({name for _, name in _ImplNames(tree).hits}), ['A', 'B', 'D'])


# ---- 5. PR 番号の前の記号の直書き ----

# 「#」で始まる形を作ってよい関数 {(モジュール, 関数): 理由}
PR_MARK_OK = {
    ('coord_ask_gates', 'merged'): '作業の記録の中の形「#<番号>」で PR の事実を引く',
    ('coord_common', 'add_pr_rows'): '作業の記録の中の形 #<番号> (コアの内部の形) で、タスクを持っている PR を集める',
    ('coord_common', 'pr_ref'): '作業の記録の中の形 #<番号>・<別名>#<番号> を作る (コアの内部の形)',
    ('coord_common', 'text_pr_refs'): '文の PR を作業の記録の中の形で返す',
    ('coord_common', 'pr_field_refs'): 'チケットの pr の欄を作業の記録の中の形で返す',
    ('coord_common', 'item_pr_refs'): 'チケットの PR を作業の記録の中の形で返す',
    ('coord_common', 'recent_prs_all'): '最近の PR の ref を作業の記録の中の形で返す',
    ('coord_common', 'open_prs'): '開いた PR の ref を作業の記録の中の形で返す',
    ('coord_common', 'pr_wait_nums'): '別のリポジトリの PR を作業の記録の中の形 <別名>#<番号> にする',
    ('coord_common', 'close_rows_on_merged_pr'): 'タスクの状態と証拠 (作業の記録の中の形)',
    ('coord_topics', 'canonical_id'): '議事録のトピックの id (<日付>#<番号>。PR ではない)',
    ('coord_topics', 'parse'): '議事録のトピックの id (<日付>#<番号>。PR ではない)',
}


def _enclosing(tree):
    """各行を囲む一番内側の関数の名前 {行: 名前}"""
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for ln in range(n.lineno, (n.end_lineno or n.lineno) + 1):
                if ln not in out or out[ln][0] < n.lineno:
                    out[ln] = (n.lineno, n.name)
    return {ln: name for ln, (_, name) in out.items()}


def _ends_with_hash(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith('#')


def pr_mark_nodes(tree):
    """「#」で終わる文字の後に値をつなぐ所 [(行, 式)]: '#' + n・p + '#' + n・f'#{n}'・'#{}'.format(n)"""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            left = n.left.right if isinstance(n.left, ast.BinOp) and isinstance(n.left.op, ast.Add) else n.left
            if _ends_with_hash(left) or (isinstance(left, ast.IfExp) and (_ends_with_hash(left.body) or _ends_with_hash(left.orelse))):
                out.append((n.lineno, ast.unparse(n)[:80]))
        elif isinstance(n, ast.JoinedStr):
            parts = n.values
            if any(_ends_with_hash(a) and isinstance(b, ast.FormattedValue) for a, b in zip(parts, parts[1:])):
                out.append((n.lineno, ast.unparse(n)[:80]))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'format' \
                and isinstance(n.func.value, ast.Constant) and isinstance(n.func.value.value, str) and '#{' in n.func.value.value:
            out.append((n.lineno, ast.unparse(n)[:80]))
    return out


def pr_mark_hits(path):
    tree = parse(path)
    where = _enclosing(tree)
    mod = os.path.splitext(os.path.basename(path))[0]
    return [f'{rel(path)}:{ln} ({where.get(ln, "-")}) {src}' for ln, src in pr_mark_nodes(tree)
            if (mod, where.get(ln)) not in PR_MARK_OK]


# 画面 (JS・HTML) とシェルの同じ形: '#' +・"#" +・`#${・"#$
PR_MARK_TEXT = re.compile(r"""['"]#['"]\s*\+|`#\$\{|"#\$""")


def text_sources():
    """コアの画面とシェルのファイル (.html・.js・.sh)"""
    out = []
    for d in (SCRIPTS, TEMPLATE, os.path.join(TEMPLATE, 'dashboard')):
        out += [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(('.html', '.js', '.sh'))]
    return out


class PrMark(unittest.TestCase):
    def test_no_direct_pr_mark_in_core(self):
        hits = [h for p in core_files() for h in pr_mark_hits(p)]
        for p in text_sources():
            with open(p, encoding='utf-8') as f:
                hits += [f'{rel(p)}:{i} {ln.strip()[:80]}' for i, ln in enumerate(f, 1) if PR_MARK_TEXT.search(ln)]
        self.assertEqual(hits, [], 'PR 番号の前の記号「#」を直に書いている。人に見せる文は codehost.pr_mark() で構築する (作業の記録の中の形を作る関数なら PR_MARK_OK に理由と足す)')

    def test_check_finds_the_forms(self):
        tree = ast.parse("a = '#' + n\nb = p + '#' + n\nc = f'PR #{n}'\nd = '#{}'.format(n)\ne = (p + '#' if p else '#') + n\n"
                         "ok = codehost.pr_mark() + n\nok2 = f'{codehost.pr_mark()}{n}'\nok3 = '#' in s\n")
        self.assertEqual(sorted(ln for ln, _ in pr_mark_nodes(tree)), [1, 2, 3, 4, 5])
        self.assertTrue(PR_MARK_TEXT.search("x = '#' + n;") and PR_MARK_TEXT.search('`#${n}`') and not PR_MARK_TEXT.search("querySelector('#id')"))


# ---- 6. 担当・窓口の意味の「子」「親」 ----

# 別の意味の語 (消してから「子」「親」を探す)
KO_OK = ('子プロセス', '拡張子', '識別子', '様子', '迷子', '親子', '子孫', '調子', '電子', '因子', '分子', '原子', '帽子', '椅子', '冊子',
         'worktree の親', '親の worktree ', '親のパス', '行の親', '親の行', '子の行', 'タスクの親', '親のタスク', '子のタスク', '開いた子', '子・孫', '子の扱', '子の id', '<ホームの親>', '親を付け直す')
# タスクの親子 (parent の欄) を扱う関数。docstring とコメントの「子」「親」はタスクのこと {(モジュール, 関数): 理由}
KO_FUNCS = {
    ('coord_common', 'ledger_parent'): 'タスクの親子',
    ('coord_common', 'ledger_children'): 'タスクの親子',
    ('coord_common', 'ledger_descendants'): 'タスクの親子',
    ('coord_common', 'ledger_parent_error'): 'タスクの親子',
    ('coord_common', 'open_children_error'): 'タスクの親子',
    ('coord_common', 'close_rows_on_merged_pr'): 'タスクの親子 (開いた子のタスクがあるタスクは閉じない)',
    ('coord_common', 'ensure_parent'): '実行環境の worktree の親 (worktree をまとめる上の worktree)',
    ('runtime', 'set_worktree_parent'): '実行環境の worktree の親',
}
QUOTED_TEXT = re.compile(r'「[^」]*」|『[^』]*』|`[^`]*`')


def ko_words(text):
    """「子」「親」の当たり [(前後の文字)]。許す語と、「」・`` の中の引用は外す"""
    t = QUOTED_TEXT.sub('', text)
    for w in KO_OK:
        t = t.replace(w, '')
    return [t[max(0, m.start() - 8):m.end() + 8].replace('\n', ' ') for m in re.finditer('[子親]', t)]


def py_notes(path):
    """docstring とコメント [(行, 文, 囲む関数)]"""
    import io
    import tokenize
    with open(path, encoding='utf-8') as f:
        src = f.read()
    tree = ast.parse(src)
    where = _enclosing(tree)
    out = []
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            doc = ast.get_docstring(n, clean=False)
            if doc:
                ln = n.body[0].lineno
                out.append((ln, doc, n.name if not isinstance(n, ast.Module) else None))
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            out.append((tok.start[0], tok.string, where.get(tok.start[0])))
    return out


def ko_hits_py(path):
    mod = os.path.splitext(os.path.basename(path))[0]
    return [f'{rel(path)}:{ln} {w}' for ln, text, fn in py_notes(path) if (mod, fn) not in KO_FUNCS for w in ko_words(text)]


def core_docs():
    """コアの文書: SKILL.md・references/*.md・README.md と、シェルの頭のコメント [(名前, 文)]"""
    core = os.path.dirname(SCRIPTS)
    out = []
    for p in [os.path.join(core, 'SKILL.md'), README] + sorted(os.path.join(core, 'references', f) for f in os.listdir(os.path.join(core, 'references')) if f.endswith('.md')):
        if not os.path.isfile(p):
            continue
        with open(p, encoding='utf-8') as f:
            out.append((os.path.relpath(p, core), f.read()))
    for d in (SCRIPTS, TEMPLATE):
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if not os.path.isfile(p) or f.endswith('.py'):
                continue
            with open(p, encoding='utf-8', errors='replace') as fh:
                lines = fh.read().splitlines()
            if not lines or not lines[0].startswith('#!') or 'python' in lines[0]:
                continue
            head = []
            for ln in lines[1:]:
                if not ln.startswith('#'):
                    break
                head.append(ln)
            out.append((rel(p), '\n'.join(head)))
    return out


class ParentChildWords(unittest.TestCase):
    def test_no_child_or_parent_for_workers_in_core_notes(self):
        hits = [h for p in core_files() for h in ko_hits_py(p)]
        self.assertEqual(hits, [], 'コアの docstring・コメントに担当・窓口の意味の「子」「親」がある。「担当」「窓口」と書く (別の意味の語なら KO_OK・KO_FUNCS に理由と足す)')

    def test_no_child_or_parent_for_workers_in_core_docs(self):
        hits = [f'{name}: {w}' for name, text in core_docs() for w in ko_words(text)]
        self.assertEqual(hits, [], 'コアの文書に担当・窓口の意味の「子」「親」がある。「担当」「窓口」と書く')

    def test_check_skips_other_meanings_and_quotes(self):
        self.assertEqual(ko_words('子の最後の発言'), ['子の最後の発言'])
        self.assertEqual(ko_words('子プロセスの拡張子と「子を閉じる」と `--child <子>` と worktree の親'), [])


# ---- 9. 担当・窓口に出す文の「子」「親」 ----

# 9 で許す、文の中の別の意味の語 (6 の KO_OK に足す)
KO_STR_OK = ('親を外す', '親は開いた子', 'worktree は窓口の子', '親 pid')
# 9 の例外: タスクの親子と、実行環境の worktree の親を扱う関数 {(モジュール, 関数): 理由}
KO_STR_FUNCS = {
    ('coord_common', 'ledger_parent_error'): 'タスクの親子',
    ('coord_common', 'open_children_error'): 'タスクの親子',
    ('coord_common', 'ensure_parent'): '実行環境の worktree の親',
    ('coord_ledger_cmd', 'ledger_set'): 'タスクの親子 (--parent)',
    ('coord_ledger_cmd', 'ledger_add'): 'タスクの親子 (--parent)',
    ('coord_ledger_cmd', 'ledger_drop'): 'タスクの親子 (--with-children)',
}


def ko_string_hits(path):
    """文字列の定数 (docstring を除く) の、担当・窓口の意味の「子」「親」 [行 前後の文字]"""
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    mod = os.path.splitext(os.path.basename(path))[0]
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    skip = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and (mod, n.name) in KO_STR_FUNCS:
            skip |= {id(m) for m in ast.walk(n)}
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs and id(n) not in skip:
            t = n.value
            for w in KO_STR_OK + KO_OK:  # 長い句を先に外す
                t = t.replace(w, '')
            out += [f'{rel(path)}:{n.lineno} {t[max(0, m.start() - 8):m.end() + 8]!r}' for m in re.finditer('[子親]', t)]
    return out


class ParentChildInTexts(unittest.TestCase):
    def test_no_child_or_parent_words_in_core_texts(self):
        hits = [h for p in core_files() for h in ko_string_hits(p)]
        self.assertEqual(hits, [], 'コアの文に担当・窓口の意味の「子」「親」がある。layers.child_word()・layers.parent_word() で構築する '
                                   '(別の意味の語なら KO_STR_OK・KO_STR_FUNCS に理由と足す)')

    def test_check_finds_words_in_texts_but_not_in_docstrings(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'm.py')
            with open(p, 'w', encoding='utf-8') as f:
                f.write('def f(x):\n    """子の docstring"""\n    return f"{x} の子へ送る" + "子プロセスと worktree の親"\n')
            self.assertEqual([h.split(' ', 1)[0] for h in ko_string_hits(p)], [f'{rel(p)}:3'])

    def test_role_words_default_to_general_words(self):
        sys.path.insert(0, TEMPLATE)
        import layers
        self.assertEqual(layers.ROLE_WORD_DEFAULTS, {'child': '担当', 'parent': '窓口'})


# ---- 7. 実行環境の言葉の入った名前 ----

RUNTIME_WORDS = {'tab', 'tabs', 'terminal', 'terminals'}
# 7 の例外: 検査そのものの試しの名前を書くファイル
RUNTIME_WORD_FILES_OK = {'tests/test_core_rules.py': '検査が当てる試しの名前 (open_tab など) を書く'}


def has_runtime_word(name):
    """名前を _・-・大文字の境で語に分け、tab・terminal の語があるか (table・database などの別の語は当たらない)"""
    parts = re.split(r'[_\-$]+|(?<=[a-z0-9])(?=[A-Z])', name)
    return any(p.lower() in RUNTIME_WORDS for p in parts if p)


def runtime_word_names(path):
    """名前に tab・terminal の入るもの {名前}: 関数・クラス・引数・キーワード・モジュールの直下の名前・名前の形の文字列 (欄・鍵・オプション)"""
    tree = parse(path)
    names = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, ast.keyword) and n.arg:
            names.add(n.arg)
        elif isinstance(n, ast.Name):
            names.add(n.id)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r'-{0,2}[A-Za-z_][\w-]{0,40}', n.value):
            names.add(n.value)
    return {x for x in names if has_runtime_word(x)}


def runtime_word_identifiers(path):
    """画面・シェル・JavaScript の識別子 (と引用符の中の名前) のうち、tab・terminal の入るもの"""
    with open(path, encoding='utf-8', errors='replace') as f:
        text = f.read()
    return {x for x in re.findall(r'[A-Za-z_$][\w$-]*', text) if has_runtime_word(x)}


def core_code_files():
    """7 で見るファイル: コアのモジュール・コアのテストの .py と、画面・シェル・JavaScript"""
    py = core_files() + [os.path.join(TESTS, f) for f in sorted(os.listdir(TESTS)) if f.endswith('.py')]
    other = []
    for d in (SCRIPTS, TEMPLATE, os.path.join(TEMPLATE, 'dashboard')):
        for f in sorted(os.listdir(d)):
            p = os.path.join(d, f)
            if os.path.isfile(p) and (f.endswith(('.html', '.js', '.mjs', '.sh')) or p not in py and not f.endswith(('.py', '.json', '.md', '.pyc'))):
                other.append(p)
    return py, [p for p in other if p not in py]


class RuntimeWordNames(unittest.TestCase):
    def test_core_names_have_no_runtime_words(self):
        py, other = core_code_files()
        hits = sorted({f'{rel(p)} {x}' for p in py if rel(p) not in RUNTIME_WORD_FILES_OK for x in runtime_word_names(p)}
                      | {f'{rel(p)} {x}' for p in other for x in runtime_word_identifiers(p)})
        self.assertEqual(hits, [], 'コアの名前に実行環境の言葉 (tab・terminal) がある。一般の名前にする。前の版の記録の欄の名前は個人のレイヤーの値 '
                                   'old_field_names で読み替え、前の版の引数の名前はレイヤーの COORD_COMMANDS で足す')

    def test_check_finds_names(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'm.py')
            with open(p, 'w', encoding='utf-8') as f:
                f.write("def open_tab(terminal, table=1):\n    return x.get('reply_tab', stable)\nold_tabs = open_tab\nledgerTab = database\n")
            self.assertEqual(runtime_word_names(p), {'open_tab', 'terminal', 'reply_tab', 'old_tabs', 'ledgerTab'})
            h = os.path.join(d, 'm.html')
            with open(h, 'w', encoding='utf-8') as f:
                f.write('<div class="tabs" id="ledger-sections"></div><script>let ledgerTab; const tableRows = 1;</script>')
            self.assertEqual(runtime_word_identifiers(h), {'tabs', 'ledgerTab'})


# ---- 8. config.json とレイヤーの値の鍵 ----

CONFIG_NAMES = ('cfg', 'config')


def read_keys(path):
    """(レイヤーの値の鍵, config の鍵) を読む所 [(種類, 鍵, 行)]"""
    out = []
    for n in ast.walk(parse(path)):
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
            f = dotted(n.func) or ''
            if f == 'layers.value':
                out.append(('値', n.args[0].value, n.lineno))
            elif isinstance(n.func, ast.Attribute) and n.func.attr == 'get':
                base = ast.unparse(n.func.value)
                if base in CONFIG_NAMES or base == 'load_config()':
                    out.append(('config', n.args[0].value, n.lineno))
        elif isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str) \
                and isinstance(n.ctx, ast.Load):
            base = ast.unparse(n.value)
            if base in CONFIG_NAMES or base == 'load_config()':
                out.append(('config', n.slice.value, n.lineno))
    return out


def setting_names():
    """README の「コアの設定のキー」(窓口の設定の鍵・前の版との互換を含む) に `鍵` で書いた名前"""
    with open(README, encoding='utf-8') as f:
        text = f.read()
    start = text.index('### コアの設定のキー')
    end = text.index('### 登録できる名前', start)
    return set(re.findall(r'`([^`]+)`', text[start:end]))


class SettingKeys(unittest.TestCase):
    def test_every_read_key_is_in_readme(self):
        listed = setting_names()
        hits = sorted({f'{rel(p)}:{ln} {kind} {key}' for p in core_files() for kind, key, ln in read_keys(p)
                       if key not in listed and not key.startswith('_')})
        self.assertEqual(hits, [], 'コアが読む鍵が README の「コアの設定のキー」に無い')

    def test_check_finds_reads(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'm.py')
            with open(p, 'w', encoding='utf-8') as f:
                f.write("a = layers.value('k1')\nb = cfg.get('k2')\nc = config['k3']\nd = load_config().get('k4')\ne = other.get('x')\n")
            self.assertEqual([(k, key) for k, key, _ in read_keys(p)], [('値', 'k1'), ('config', 'k2'), ('config', 'k3'), ('config', 'k4')])



# ---- 止めた理由の呼び名 ----

class ReasonLabels(unittest.TestCase):
    def test_every_core_check_mark_has_a_label(self):
        """コアの止める検査の理由の名前 (coord_item_checks.CHECK_MARKS) は、todo publish-blocks に出す呼び名 (coord_todo_cmd.REASON_LABEL) を全部持つ"""
        sys.path.insert(0, TEMPLATE)
        import coord_item_checks
        import coord_todo_cmd
        self.assertEqual(sorted({r for _, r in coord_item_checks.CHECK_MARKS} - set(coord_todo_cmd.REASON_LABEL)), [],
                         '止めた理由の名前に呼び名が無い (publish-blocks に英字のまま出る)')

if __name__ == '__main__':
    unittest.main()
