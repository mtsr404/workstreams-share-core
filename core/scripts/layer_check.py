#!/usr/bin/env python3
"""フォルダのファイルに、渡した語の一覧の語が入っていないかを見る (公開する前の確認の補助)。

語の一覧は引数で渡す。このスクリプトは語を自分で持たず、どこからも探しに行かない。

  python3 layer_check.py --root <フォルダ> --lexicon <名前>=<語の一覧.json> [--lexicon ...] [--history <名前>]
                         [--allow <許す行.json>] [--skip-dir <名前>]... [--tests <テストのフォルダ>] [--ext <拡張子>]... [--lines] [<ファイル>...]

語の一覧 (JSON):
  {"<組>": ["語", ...], "patterns": ["正規表現", ...], "_test_ok": ["<組>", ...], "_説明": "…"}
  - 組の語は、英数字の境目で当てる (大文字小文字を問わない。_ と - も境目)。patterns は正規表現のまま当てる
  - _test_ok に書いた組 (patterns も組の名前として書ける。"*" は全部) は、テストのフォルダ (--tests) のファイルでは見ない (試しのデータに出てよい)
  - _ で始まるキーは説明
--history <名前>: 経緯を示す書き方 (本人の発言の鉤括弧の引用・月と日・時と分) を <名前> の組として見る。
  テストのフォルダ (--tests) では本人の発言の引用だけを見る (試しのデータの日付と時刻は直に書いてよい)。
  記録の番号の書き方 (持ち主ごとに違う) は、その組の語の一覧の patterns に書く
--allow: [["<相対パス>", "<行に含む文字列>", "<理由>"], ...]。当たっても外す行
<ファイル> を渡せばそれだけを見る。無ければ --root の下の、拡張子が EXTS か --ext のもの (と拡張子の無い実行ファイル) を全部 (--skip-dir と . で始まるものを除く)。
1 つでも当たれば 1 で終わる。
"""
import argparse
import json
import os
import re
import sys

NEVER = r'(?!x)x'
HISTORY_QUOTE = r'本人\s*(?:\d{1,2}[:/]\d{2}\s*)?[「『]'  # 本人の発言の引用
# 月と日・時と分。テストのフォルダでは見ない (試しのデータは日付と時刻を直に書いてよい)
HISTORY_DATES = (r'(?<![\d./\w])(?:1[0-2]|[1-9])/(?:[12]\d|3[01]|[1-9])(?![\d/])'  # 日付 (月/日)
                 r'|(?<![\d:])(?<!\d{4}-\d\d-\d\d )(?<!\d{4}-\d\d-\d\dT)(?:[01]?\d|2[0-3]):[0-5]\d(?![\d:])')  # 時刻 (年つきの日時の時刻は試しの値として除く)
HISTORY = HISTORY_QUOTE + '|' + HISTORY_DATES
FILE_DATE = re.compile(r'_1[0-2]\d\d\.\w+$|_(?:1[0-2]|[1-9])(?:[0-2]\d|3[01])\.\w+$')  # ファイルの名前の日付 (例 test_x_1015.py)
SKIP_DIRS = {'node_modules', '.git', '__pycache__'}
EXTS = ('.py', '.sh', '.js', '.mjs', '.cjs', '.ts', '.html', '.css', '.md', '.json', '.toml', '.yml', '.yaml', '.txt')  # 既定。ほかの拡張子は --ext で足す


def words_pattern(ws):
    """語の一覧を 1 つの正規表現にする。境目は英数字だけで見る (日本語の語の後ろに「の」などが続いても当てる)。
    _ と - は境目にする (識別子の中の語にも当てる)。文字列の中の \\n の直後も境目にする。英字は大文字小文字を問わない"""
    ws = sorted(set(ws), key=len, reverse=True)
    if not ws:
        return NEVER
    return r'(?i:(?:(?<![A-Za-z0-9])|(?<=\\[ntr]))(?:' + '|'.join(re.escape(w) for w in ws) + r')(?![A-Za-z0-9]))'


class Lexicon:
    """名前 1 つぶんの語の一覧。all: どこでも見る正規表現 / tests: テストのフォルダで見る正規表現"""

    def __init__(self, name, data, history=False):
        self.name = name
        groups = {k: v for k, v in (data or {}).items() if not k.startswith('_') and isinstance(v, list)}
        test_ok = set((data or {}).get('_test_ok') or ())
        def build(names, history_pattern):
            parts = [words_pattern([w for k in names if k != 'patterns' for w in groups[k]])]
            if 'patterns' in names:
                parts += groups['patterns']
            if history:
                parts.append(history_pattern)
            return re.compile('|'.join(p for p in parts if p != NEVER) or NEVER)
        self.all = build(list(groups), HISTORY)
        self.tests = build([] if '*' in test_ok else [k for k in groups if k not in test_ok], HISTORY_QUOTE)


def load_lexicon(spec, history_names):
    name, _, path = spec.partition('=')
    if not path:
        raise SystemExit(f'--lexicon は <名前>=<語の一覧.json> で渡す: {spec}')
    with open(path, encoding='utf-8') as f:
        return Lexicon(name, json.load(f), name in history_names)


def files(root, skip_dirs, exts=EXTS):
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in skip_dirs and not x.startswith('.'))
        for n in sorted(names):
            p = os.path.join(d, n)
            if n.endswith(tuple(exts)) or (os.access(p, os.X_OK) and '.' not in n):
                yield p


def hits(root, lexicons, paths=None, tests_dirs=(), allow=(), skip_dirs=SKIP_DIRS, exts=EXTS):
    """[(名前, 相対パス, 行番号, 行)]。行番号 0 はファイルの名前に当たったもの"""
    root = os.path.abspath(root)
    tests_dirs = tuple(os.path.abspath(t) + os.sep for t in tests_dirs)
    out = []
    for p in paths or files(root, set(skip_dirs), exts):
        full = os.path.abspath(p)
        rel = os.path.relpath(full, root)
        try:
            with open(full, encoding='utf-8') as f:
                text = f.read()
        except (UnicodeDecodeError, OSError):
            continue
        in_tests = full.startswith(tests_dirs) if tests_dirs else False
        base = os.path.basename(rel)
        for lex in lexicons:
            if lex.all.search(base):
                out.append((lex.name, rel, 0, '(ファイルの名前)'))
        if FILE_DATE.search(base):
            out.append(('ファイルの名前の日付', rel, 0, '(ファイルの名前に日付)'))
        for i, line in enumerate(text.splitlines(), 1):
            for lex in lexicons:
                pat = lex.tests if in_tests else lex.all
                if pat.search(line) and not any(rel == a and s in line for a, s, *_ in allow):
                    out.append((lex.name, rel, i, line))
    return out


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument('--root', default='.')
    ap.add_argument('--lexicon', action='append', default=[])
    ap.add_argument('--history', action='append', default=[])
    ap.add_argument('--allow')
    ap.add_argument('--skip-dir', action='append', default=[])
    ap.add_argument('--tests', action='append', default=[])
    ap.add_argument('--ext', action='append', default=[], help='見る拡張子を足す (例 .kt)。既定は EXTS')
    ap.add_argument('--lines', action='store_true')
    ap.add_argument('paths', nargs='*')
    return ap.parse_args(argv)


def run(argv):
    """(当たったもの, 名前の一覧)"""
    a = parse(argv)
    names = [s.partition('=')[0] for s in a.lexicon]
    lexicons = [load_lexicon(s, set(a.history)) for s in a.lexicon]
    lexicons += [Lexicon(h, {}, True) for h in a.history if h not in names]  # 語の一覧の無い、経緯を示す書き方だけの組
    allow = []
    if a.allow:
        with open(a.allow, encoding='utf-8') as f:
            allow = [tuple(x) for x in json.load(f)]
    found = hits(a.root, lexicons, a.paths or None, a.tests, allow, SKIP_DIRS | set(a.skip_dir), EXTS + tuple(a.ext))
    return found, [lex.name for lex in lexicons], a.lines


def main(argv):
    found, names, show_lines = run(argv)
    if show_lines:
        for name, rel, i, line in found:
            print(f'{name}\t{rel}:{i}\t{line.strip()[:160]}')
    per = dict.fromkeys(names, 0)
    for name, *_ in found:
        per[name] = per.get(name, 0) + 1
    print('組\t行')
    for name, n in per.items():
        print(f'{name}\t{n}')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
