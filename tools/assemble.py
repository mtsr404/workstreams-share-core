#!/usr/bin/env python3
"""コアと、選んだアダプターとレイヤーを、動くスキルのフォルダ 1 つに組み立てる。

  python3 tools/assemble.py --out <フォルダ> \\
      [--runtime <名前かパス>] [--machine <名前かパス>] [--codehost <名前かパス>] [--agent <名前かパス>] \\
      [--project <パス>] [--personal <パス>] [--clean]

- 名前 (例 orca) は、この公開のリポジトリの中のアダプター (runtime/orca・runtime/macos・runtime/github・agent/claude-code) を指す。
  パスを渡せば、そこにあるレイヤーを使う (プロジェクトと個人のレイヤーは、公開のリポジトリの外のパスで渡す)
- どれも省ける。省いた種類のレイヤーは置かれず、コアはその種類の無い一般の形で動く
- project・personal の layer.json に "adapters": {"runtime": "orca", ...} があれば、コマンドで指していない種類はそれを使う

組み立てたフォルダ:
  <フォルダ>/SKILL.md・references/・scripts/・central/      コア
  <フォルダ>/README.md                                        公開のリポジトリの README (アダプターとレイヤーの書き方・登録できる名前の一覧。コアのテストも読む)
  <フォルダ>/scripts/coord-template/layers/<種類>/           レイヤーの動くファイル (layer.json・values.d/ などの *.d/・*.py・*.sh・*.mjs)
  <フォルダ>/SOURCE・layers/<種類>/SOURCE                     組み立てた元の場所とバージョン (commit の番号・commit していない変更の有無)
  <フォルダ>/layers/<種類>/                                   レイヤーの文書 (README・rules/・lexicon.json・history/・tests/・hooks/ など)
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.dirname(HERE)
CORE = os.path.join(PUBLIC, 'core')
BUILTIN = {'runtime': 'runtime', 'machine': 'runtime', 'codehost': 'runtime', 'agent': 'agent'}
KINDS = ('runtime', 'machine', 'codehost', 'agent', 'project', 'personal')
RUN_EXT = ('.py', '.sh', '.mjs', '.js')
SKIP = shutil.ignore_patterns('__pycache__', '*.pyc', 'node_modules', '.DS_Store', '.git')
SKIP_TOP = ('__pycache__', '.DS_Store', '.git', '.gitignore')  # レイヤーのフォルダの根がリポジトリの根でもよいように、git のものは写さない


def resolve(kind, ref):
    if not ref:
        return None
    if os.path.isdir(ref):
        return os.path.abspath(ref)
    if kind in BUILTIN:
        p = os.path.join(PUBLIC, BUILTIN[kind], ref)
        if os.path.isdir(p):
            return p
    sys.exit(f'{kind} のレイヤーが見つからない: {ref}')


def is_run_file(name, full):
    if os.path.isdir(full):
        return name.endswith('.d')  # values.d と、動くファイルの付属のフォルダ (<名前>.d)
    return name == 'layer.json' or name.endswith(RUN_EXT)


def write_source(dest, src):
    """どのバージョンから組み立てたかを dest/SOURCE に残す: 元の場所・commit の番号・commit していない変更の有無"""
    def git(*args):
        try:
            r = subprocess.run(['git', '-C', src, *args], capture_output=True, text=True)
        except OSError:
            return None
        return r.stdout.strip() if r.returncode == 0 else None
    commit = git('rev-parse', 'HEAD')
    changed = git('status', '--porcelain', '--', '.') if commit else None
    state = 'git のコミットが無い' if not commit else f"commit {commit} (commit していない変更: {'分からない' if changed is None else 'あり' if changed else 'なし'})"
    with open(os.path.join(dest, 'SOURCE'), 'w', encoding='utf-8') as f:
        f.write(f'{src}\n{state}\n')


def place_layer(kind, src, out):
    run_dir = os.path.join(out, 'scripts', 'coord-template', 'layers', kind)
    doc_dir = os.path.join(out, 'layers', kind)
    os.makedirs(run_dir, exist_ok=True)
    os.makedirs(doc_dir, exist_ok=True)
    for name in sorted(os.listdir(src)):
        full = os.path.join(src, name)
        if name in SKIP_TOP:
            continue
        dest = run_dir if is_run_file(name, full) else doc_dir
        if os.path.isdir(full):
            shutil.copytree(full, os.path.join(dest, name), ignore=SKIP, dirs_exist_ok=True)
        else:
            shutil.copy2(full, os.path.join(dest, name))
    write_source(doc_dir, src)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', required=True)
    for k in KINDS:
        ap.add_argument('--' + k)
    ap.add_argument('--clean', action='store_true', help='フォルダを空にしてから組み立てる')
    a = ap.parse_args(argv)
    out = os.path.abspath(a.out)
    if a.clean and os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out, exist_ok=True)
    for name in sorted(os.listdir(CORE)):
        full = os.path.join(CORE, name)
        if os.path.isdir(full):
            shutil.copytree(full, os.path.join(out, name), ignore=SKIP, dirs_exist_ok=True)
        else:
            shutil.copy2(full, os.path.join(out, name))
    os.makedirs(os.path.join(out, 'layers'), exist_ok=True)
    shutil.copy2(os.path.join(PUBLIC, 'README.md'), os.path.join(out, 'README.md'))
    write_source(out, PUBLIC)
    chosen = {k: resolve(k, getattr(a, k)) for k in KINDS}
    for owner in ('project', 'personal'):  # レイヤーが選んだアダプター (コマンドで指していない種類だけ)
        if chosen[owner]:
            for k, ref in (json.load(open(os.path.join(chosen[owner], 'layer.json'), encoding='utf-8')).get('adapters') or {}).items():
                if k in BUILTIN and not chosen.get(k):
                    chosen[k] = resolve(k, ref)
    for k in KINDS:
        if chosen[k]:
            place_layer(k, chosen[k], out)
    print('組み立てた:', out)
    for k in KINDS:
        print(f'  {k}: {chosen[k] or "(無し)"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
