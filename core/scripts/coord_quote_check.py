#!/usr/bin/env python3
"""調査の報告にある英語の引用が、保存した原文 (論文・記事・動画の書き起こしの本文) にそのままあるかを照合する。

  coord-quote-check <報告.md> <原文のファイルかディレクトリ> [...]

引用は、英語の文を "…" か “…” で囲んだもの、または「> 」で始まる英語の行 (4 語以上)。途中の … や ... は省略とみなし、
前後をそれぞれ探す。大文字小文字・空白・引用符とダッシュの種類の違いは無視する。原文は .txt・.md・.html (タグは外す)。
最後に、報告と原文の文字数と、報告が原文の何割かを出す (調査の担当が原文をコピーしただけになっていないかの目安)。
見つからない引用が 1 つでもあれば 1 で終わる。引用の照合と文字数比は機械でできるので、人の目に頼らない。
"""
import html
import os
import re
import sys

QUOTED = re.compile(r'"([^"\n]{12,})"|“([^”\n]{12,})”')
BLOCKQUOTE = re.compile(r'^\s*>\s?(.+)$', re.M)
ELLIPSIS = re.compile(r'\s*(?:\.\.\.|…|\[\.\.\.\])\s*')
SOURCE_SUFFIXES = ('.txt', '.md', '.html', '.htm')
MIN_WORDS = 4


def normalize(text):
    text = text.replace('’', "'").replace('‘', "'").replace('“', '"').replace('”', '"')
    text = re.sub(r'[‐-―−]', '-', text)
    return re.sub(r'\s+', ' ', text).strip().lower()


def is_english(text):
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) >= 0.9 and len(text.split()) >= MIN_WORDS


def quotes_in(report):
    found = [a or b for a, b in QUOTED.findall(report)] + BLOCKQUOTE.findall(report)
    seen, out = set(), []
    for q in found:
        q = q.strip()
        if is_english(q) and q not in seen:
            seen.add(q)
            out.append(q)
    return out


def read_source(path):
    with open(path, encoding='utf-8', errors='replace') as f:
        text = f.read()
    if path.endswith(('.html', '.htm')):
        text = html.unescape(re.sub(r'<[^>]+>', ' ', re.sub(r'(?is)<(script|style)\b.*?</\1>', ' ', text)))
    return text


def source_files(paths):
    for p in paths:
        if os.path.isdir(p):
            for root, _, names in os.walk(p):
                yield from (os.path.join(root, n) for n in sorted(names) if n.endswith(SOURCE_SUFFIXES))
        else:
            yield p


def locate(quote, sources):
    """引用のすべての断片を含む原文のパス。無ければ None"""
    parts = [normalize(x).strip(' .,;:"\'') for x in ELLIPSIS.split(quote)]
    parts = [x for x in parts if len(x.split()) >= 2] or [normalize(quote)]
    return next((path for path, text in sources if all(x in text for x in parts)), None)


def check(report, sources):
    """(引用ごとの (引用, 見つかった原文のパスか None), 報告の文字数, 原文の文字数)"""
    normalized = [(path, normalize(text)) for path, text in sources]
    rows = [(q, locate(q, normalized)) for q in quotes_in(report)]
    return rows, len(report), sum(len(text) for _, text in sources)


def main(argv):
    if len(argv) < 2 or argv[0] in ('-h', '--help'):
        print(__doc__.strip())
        return 0 if argv[:1] in (['-h'], ['--help']) else 2
    with open(argv[0], encoding='utf-8') as f:
        report = f.read()
    # 報告そのものが原文のフォルダにあると、引用が自分に当たって全部 ok になる
    report_path = os.path.realpath(argv[0])
    sources = [(p, read_source(p)) for p in source_files(argv[1:]) if os.path.realpath(p) != report_path]
    if not sources:
        print('原文のファイルが無い (.txt・.md・.html)', file=sys.stderr)
        return 2
    rows, report_chars, source_chars = check(report, sources)
    missing = [q for q, path in rows if not path]
    for q, path in rows:
        print(f"{'ok' if path else 'NG'}\t{q[:100]}" + (f"\t{os.path.basename(path)}" if path else '\t(原文に無い)'))
    ratio = report_chars / source_chars if source_chars else 0
    print(f'引用 {len(rows)} 件、原文に無いもの {len(missing)} 件。報告 {report_chars} 字 / 原文 {source_chars} 字 ({ratio:.0%})')
    return 1 if missing else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
