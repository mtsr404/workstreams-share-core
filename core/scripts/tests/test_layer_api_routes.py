"""レイヤーのスクリプトと画面が読む /api/<名前> が、画面のサーバー (dashboard/server.py) か中央の記録のインターフェースにあること。
画面のサーバーから入口を消すと、レイヤーの読み手 (画面のコピーを外へ送るものなど) が知らないうちに 404 で止まる。
名前は「'/api/<名前>」の書き方と、API_GETS = (...) の並び (/api/ を付けずに並べる書き方) から拾う"""
import glob
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.normpath(os.path.join(HERE, '..', 'coord-template'))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
API = re.compile(r'''['"`]/api/([a-z][a-z-]*)''')
GETS = re.compile(r'API_GETS\s*=\s*\(([^)]*)\)')


def read(f):
    with open(f, encoding='utf-8', errors='replace') as fh:
        return fh.read()


def server_routes():
    s = read(os.path.join(TEMPLATE, 'dashboard', 'server.py'))
    return set(re.findall(r'''/api/([a-z][a-z-]*)''', s))


def central_routes():
    names = set()
    for f in glob.glob(os.path.join(ROOT, 'central', 'src', '**', '*.ts'), recursive=True) + [os.path.join(TEMPLATE, 'ledger_central.py')]:
        if os.path.exists(f):
            names |= set(re.findall(r'/api/([a-z][a-z-]*)', read(f)))
    return names


def readers():
    """{名前: [読むファイル]}。レイヤーのフォルダ (窓口に写る layers/ と、スキルの layers/) と画面の html"""
    files = glob.glob(os.path.join(TEMPLATE, 'layers', '**', '*.py'), recursive=True)
    files += glob.glob(os.path.join(TEMPLATE, 'layers', '**', '*.mjs'), recursive=True)
    files += glob.glob(os.path.join(ROOT, 'layers', '**', '*.py'), recursive=True)
    files += glob.glob(os.path.join(TEMPLATE, 'dashboard', '*.html'))
    out = {}
    for f in files:
        rel = os.path.relpath(f, ROOT)
        if '/tests/' in '/' + rel or '/history/' in '/' + rel:
            continue
        s = read(f)
        names = set(API.findall(s))
        for m in GETS.finditer(s):
            names |= set(re.findall(r'''['"]([a-z][a-z-]*)['"]''', m.group(1)))
        for n in names:
            out.setdefault(n, []).append(os.path.relpath(f, ROOT))
    return out


# 画面のサーバーの入口でも中央の入口でもないが、読み手が自分で作る名前 (外へ送るコピーの中だけの名前など)
SELF_MADE = {'docs', 'thread'}


class LayerApiRoutes(unittest.TestCase):
    def test_every_read_route_exists(self):
        have = server_routes() | central_routes() | SELF_MADE
        missing = {n: fs for n, fs in readers().items() if n not in have}
        self.assertEqual(missing, {}, '画面のサーバーにも中央の記録にも無い /api/ の入口を読んでいる')

    def test_chat_is_served(self):
        self.assertIn('chat', server_routes())


if __name__ == '__main__':
    unittest.main()
