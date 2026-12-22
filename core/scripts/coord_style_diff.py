#!/usr/bin/env python3
"""style-snapshot.js で取った 2 つの画面の計算値を比べ、違う所だけを出す。

  coord-style-diff <新しい画面.json> <既存の画面.json> [--ignore width,maxWidth]

同じ共通部品なら、外枠・見出しの値と、面を覆う背景色の組は揃うはず。違いがあれば 1 で終わる (幅のように部品の大きさの指定で
違ってよい値は --ignore で外し、外した理由を報告に書く)。背景色のような小さな違いは、録画や画面のコピーを見比べても見つけにくい。
"""
import json
import sys


def load(path):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    return json.loads(data) if isinstance(data, str) else data  # ページの中で流した関数の戻りが、JSON の文字列のまま保存されていても読む


def differences(new, reference, ignore=()):
    rows = []
    for part in ('root', 'title'):
        a, b = new.get(part) or {}, reference.get(part) or {}
        rows += [(f'{part}.{key}', a.get(key), b.get(key)) for key in sorted(set(a) | set(b)) if key not in ignore and a.get(key) != b.get(key)]
    if new.get('surfaces') != reference.get('surfaces'):
        rows.append(('面の背景色', new.get('surfaces'), reference.get('surfaces')))
    return rows


def main(argv):
    if len(argv) < 2 or argv[0] in ('-h', '--help'):
        print(__doc__.strip())
        return 0 if argv and argv[0] in ('-h', '--help') else 2
    ignore = argv[argv.index('--ignore') + 1].split(',') if '--ignore' in argv else ()
    new, reference = load(argv[0]), load(argv[1])
    for side in (new, reference):
        if side.get('error'):
            print(f"取れていない: {side['error']}")
            return 2
    rows = differences(new, reference, ignore)
    for name, a, b in rows:
        print(f'違う\t{name}\t新しい画面: {a}\t既存の画面: {b}')
    print(f'違い {len(rows)} 件' + (' (同じ共通部品なら揃うはず。共通部品を使っているか、上書きしていないかを見る)' if rows else ''))
    return 1 if rows else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
