"""取り決めと決まりの文書が書く `coord.py <口>` が、coord.py に全部あるか。
口を消したり名前を変えたりすると、文書を読んだ窓口と担当が無い口を打って止まる (届かないコードを消して、別の所が呼ぶ口を消したことがある)"""
import contextlib
import glob
import io
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402

ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))  # リポジトリでは public/core、組み立てた版ではスキルの根
PUBLIC = os.path.dirname(ROOT)
DOCS = sorted(set(glob.glob(os.path.join(ROOT, 'references', '*.md'))  # コアの取り決め
                  + glob.glob(os.path.join(ROOT, 'layers', '*', 'rules', '*.md'))  # 組み立てた版のレイヤーの決まり
                  + glob.glob(os.path.join(PUBLIC, '*', '*', 'rules', '*.md'))))  # リポジトリの公開のレイヤーの決まり
MENTION = re.compile(r'coord\.py ([a-z][a-z-]*)\b(?![_(])')  # 関数の名前 (coord.py の中の close_answered_items など) は口に数えない


def commands():
    out = io.StringIO()
    with mock.patch.object(sys, 'argv', ['coord.py', '--help']), contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        coord.main()
    m = re.search(r'\{([a-z,_-]+)\}', out.getvalue())
    return set(m.group(1).split(',')) if m else set()


class DocumentedCommands(unittest.TestCase):
    def test_every_mentioned_command_exists(self):
        have = commands()
        self.assertGreater(len(have), 20, '口の一覧を読めなかった')
        mentioned = set()
        for p in DOCS:
            with open(p, encoding='utf-8') as f:
                mentioned |= {(os.path.relpath(p, PUBLIC), w) for w in MENTION.findall(f.read())}
        self.assertGreater(len(mentioned), 20, '文書から口を拾えなかった')
        missing = sorted((p, w) for p, w in mentioned if w not in have)
        self.assertEqual(missing, [], '文書が書く口が coord.py に無い (消したなら文書も直す)')


if __name__ == '__main__':
    unittest.main()
