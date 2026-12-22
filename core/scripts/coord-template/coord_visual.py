#!/usr/bin/env python3
"""ダッシュボードの見た目の比較。決まったサンプルの一覧を本人がダッシュボードを見る画面の幅 (widths()) で撮り、基準の画像と画素で比べる。
差が出たら前後を並べた 1 枚を作って窓口に通知する。止めない (仕事を止めるチェックは足さない)。

一覧の見た目が崩れても (チケットのカードがつながる等)、画面の見た目を比べる所が無ければ誰も気づかない。

  coord_visual.py snap <index.html> <出力のフォルダ>        サンプルを撮る (<幅>.png を幅ごとに)
  coord_visual.py check <index.html> [--notify]            基準 (baseline_dirs) と比べ、差があれば前後の 1 枚を作る
  coord_visual.py accept <index.html>                      今の見た目を基準にする (本人が良いと言った版で)

基準の画像 (<幅>.png) は、レイヤーの visual-baseline/ (値 visual_widths を置いたレイヤーの画面の幅の基準) を後ろの種類 (layers.KINDS の後ろ) から順に、
コアの scripts/visual-baseline/ を最後に探す。accept はある中で最も後ろの種類のレイヤーへ、どれも無ければコアのフォルダへ書く。
"""
import argparse
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import time

import layers
import machine

HERE = os.path.dirname(os.path.abspath(__file__))


def baseline_dir():
    """コアの基準のフォルダ (一般の幅。使う時に読む)"""
    return layers.skill_path('scripts', 'visual-baseline')


def layer_baseline_dirs():
    """レイヤーの基準のフォルダ (visual-baseline/)。ある種類のレイヤーの分を、後ろの種類 (後のレイヤーが勝つ) から順に"""
    return [os.path.join(layers.doc_dir(kind), 'visual-baseline') for kind in reversed(layers.KINDS) if layers.present(kind)]


def baseline_dirs(baseline=None):
    """基準を探すフォルダの順。baseline を渡せばそこだけ。accept は先頭へ書く"""
    if baseline:
        return [baseline]
    found = layer_baseline_dirs()
    # 探すのは基準のあるレイヤーだけ。書く先 (先頭) は、基準がまだどこにも無ければある中で最も後ろの種類のレイヤー
    with_files = [d for d in found if os.path.isdir(d)]
    return (with_files or found[:1]) + [baseline_dir()]
# 画面は PC のアダプターが撮る (machine.screenshot)。撮れない PC では snap が止まる
# 本人がダッシュボードを見る画面の幅は持ち主ごとに違うので値 visual_widths (widths())。無ければ一般の机の画面とスマホの幅
DEFAULT_WIDTHS = (1280, 390)


def widths():
    return tuple(layers.value('visual_widths') or DEFAULT_WIDTHS)


HEIGHT = 1500
DIFF_RATIO = 0.002  # 画素の 0.2% を超えて変わったら通知する (文字のにじみの揺れは拾わない)


def fixture():
    """サンプルの一覧。図・コメントと返事・選択肢・開くボタン・下げたチケットを 1 つずつ持つ。内容はこのファイルで作った例"""
    todo = [
        {'id': 'v-image', 'kind': 'action', 'task': 'サンプルの作業', 'title': 'サンプル 1: 図とコメントのある作業',
         'decide': 'やること: サンプルの図を見て、済んだを押す', 'why': '見た目の比較のサンプル。図・コメントへの返事・開くボタンを持つ',
         'reply': 'サンプルの返事。コメントに答えて直した', 'images': [{'path': '/visual/fig.png', 'title': 'サンプルの図'}],
         'open': [{'kind': 'url', 'url': 'https://example.com/', 'label': 'サンプルのページを開く'}]},
        {'id': 'v-options', 'kind': 'question', 'task': 'サンプルの判断', 'title': 'サンプル 2: 選択肢のある質問',
         'decide': 'どちらにするか', 'why': '選択肢が 2 つあるサンプル',
         'options': [{'label': '案 A (推奨)', 'description': '良くなること・悪くなること'}, {'label': '案 B', 'description': '良くなること・悪くなること'}]},
        {'id': 'v-lowered', 'kind': 'action', 'task': 'サンプルの作業', 'title': 'サンプル 3: 優先度を下げた作業', 'decide': 'やること: なし', 'why': '下げたチケットの見た目'},
    ]
    answers = []  # 答えを入れると答え済みとして一覧から外れる
    return {'state': {'todo': todo, 'children': [], 'ledger': [], 'summary': '', 'updated_at': '2015-03-10 10:20:30', 'todo_waiting': []},
            'answers': answers, 'live': {}, 'lowered': {'v-lowered': {'at': '2015-03-10 10:20:30'}}, 'answers_total': 0, 'done_count': 0,
            'live_age_s': 0, 'busy': [], 'meta': {'title': 'サンプルの一覧', 'coordinator': 'サンプル', 'route': 'live'}, 'page_version': 1}


def png_encode(w, h, rows):
    """RGB の行 (bytes の list) を PNG にする。外の部品 (画像の読み書きの部品) に頼らず zlib だけで書く"""
    import struct
    import zlib
    raw = b''.join(b'\x00' + r for r in rows)
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b'')


def png_decode(path):
    """8 bit の RGB・RGBA の PNG を (幅, 高さ, RGB の行の list) にする (ブラウザの撮った画像の形)"""
    import struct
    import zlib
    data = open(path, 'rb').read()
    pos, idat, w, h, bpp = 8, b'', 0, 0, 3
    while pos < len(data):
        n, t = struct.unpack('>I4s', data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if t == b'IHDR':
            w, h, depth, ctype = struct.unpack('>IIBB', body[:10])
            if depth != 8 or ctype not in (2, 6):
                raise ValueError(f'読めない PNG の形 (depth {depth}, color {ctype})')
            bpp = 3 if ctype == 2 else 4
        elif t == b'IDAT':
            idat += body
        pos += 12 + n
    raw, stride, prev, rows, i = zlib.decompress(idat), w * bpp, bytearray(w * bpp), [], 0
    for _ in range(h):
        f, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + ((a + b) >> 1)) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        rows.append(bytes(line) if bpp == 3 else bytes(v for k, v in enumerate(line) if k % 4 != 3))
    return w, h, rows


def png_bytes(w=600, h=240):
    """サンプルの図 (緑の枠の四角)"""
    bg, fg = bytes((232, 240, 236)), bytes((0, 124, 87))
    rows = [(fg * w) if y in range(20, 24) or y in range(h - 24, h - 20) else (bg * 20 + fg * 4 + bg * (w - 48) + fg * 4 + bg * 20) if 20 <= y < h - 20 else bg * w for y in range(h)]
    return png_encode(w, h, rows)


def serve(index_html):
    """index.html とサンプルの /api/state を返す使い捨てのサーバー。ほかの /api は空で返す"""
    dash = os.path.dirname(os.path.abspath(index_html))
    state, fig = json.dumps(fixture(), ensure_ascii=False).encode(), png_bytes()

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype):
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path in ('/', '/index.html'):
                return self.send(open(index_html, 'rb').read(), 'text/html; charset=utf-8')
            if path == '/api/state':
                return self.send(state, 'application/json')
            if path in ('/api/img', '/api/thumb', '/api/media'):
                return self.send(fig, 'image/png')
            if path.startswith('/api/'):
                return self.send(b'{}', 'application/json')
            f = os.path.join(dash, path.lstrip('/'))
            if os.path.isfile(f) and os.path.commonpath([os.path.realpath(f), dash]) == dash:
                return self.send(open(f, 'rb').read(), 'application/javascript' if f.endswith('.js') else 'text/plain')
            self.send_response(404)
            self.end_headers()

        do_POST = do_GET

    srv = socketserver.TCPServer(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def snap(index_html, out_dir):
    """サンプルを幅ごとに撮る。返り値は {幅: png のパス}"""
    if not machine.can_screenshot():
        raise RuntimeError('この PC には画面を撮るブラウザが無い (PC のアダプターの screenshot)')
    os.makedirs(out_dir, exist_ok=True)
    srv = serve(index_html)
    shots = {}
    try:
        url = f'http://127.0.0.1:{srv.server_address[1]}/'
        with tempfile.TemporaryDirectory(prefix='coord-visual-') as profile:
            for w in widths():
                out = os.path.join(out_dir, f'{w}.png')
                machine.screenshot(url, out, w, HEIGHT, profile)
                if not os.path.isfile(out):
                    raise RuntimeError(f'撮れなかった ({w}px)')
                shots[w] = out
    finally:
        srv.shutdown()
        srv.server_close()
    return shots


def diff_ratio(a, b):
    """変わった画素の割合 (どれかの色が 24 を超えて違う画素)。大きさが違えば 1"""
    wa, ha, ra = png_decode(a)
    wb, hb, rb = png_decode(b)
    if (wa, ha) != (wb, hb):
        return 1.0
    changed = 0
    for x, y in zip(ra, rb):
        if x == y:
            continue
        changed += sum(1 for k in range(0, len(x), 3) if max(abs(x[k] - y[k]), abs(x[k + 1] - y[k + 1]), abs(x[k + 2] - y[k + 2])) > 24)
    return changed / (wa * ha)


def side_by_side(before, after, out):
    """前 (基準、左) と後 (今、右) を並べた 1 枚。間に 24px の灰色のバー"""
    wa, ha, ra = png_decode(before)
    wb, hb, rb = png_decode(after)
    gap, h = bytes((200, 205, 210)) * 24, max(ha, hb)
    white_a, white_b = b'\xff' * (wa * 3), b'\xff' * (wb * 3)
    rows = [(ra[y] if y < ha else white_a) + gap + (rb[y] if y < hb else white_b) for y in range(h)]
    with open(out, 'wb') as f:
        f.write(png_encode(wa + wb + 24, h, rows))
    return out


def check(index_html, out_root=None, baseline=None):
    """基準と比べる。返り値は {'changed': [幅...], 'ratios': {幅: 割合}, 'compare': [並べた画像], 'dir': 撮った所}。基準が無ければ changed は空"""
    out_root = out_root or os.path.join(tempfile.gettempdir(), 'coord-visual-check')
    shutil.rmtree(out_root, ignore_errors=True)  # 撮るたびに 1 つの所を作り直す (一時フォルダを溜めない)
    shots = snap(index_html, os.path.join(out_root, 'now'))
    res = {'changed': [], 'ratios': {}, 'compare': [], 'dir': out_root}
    for w, now in shots.items():
        base = next((p for d in baseline_dirs(baseline) for p in [os.path.join(d, f'{w}.png')] if os.path.isfile(p)), None)
        if not base:
            continue
        r = diff_ratio(base, now)
        res['ratios'][w] = round(r, 5)
        if r > DIFF_RATIO:
            res['changed'].append(w)
            res['compare'].append(side_by_side(base, now, os.path.join(out_root, f'compare-{w}.png')))
    return res


def notice(res, index_html):
    widths = '・'.join(f'{w}px ({res["ratios"][w] * 100:.1f}%)' for w in res['changed'])
    return ('VISUAL-CHANGED ダッシュボード',
            f"ダッシュボードの見た目が基準から変わった: {widths}。比べた画面: {index_html}\n"
            f"前後の画像: {' / '.join(res['compare'])}\n"
            "意図した変更なら、本人に前後を見せて良いと言われてから coord_visual.py accept で基準を差し替える。"
            "意図しない変更 (一覧のカードがつながった・枠が二重になった 等) なら直した人へ戻す。止めてはいない")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('snap'); s.add_argument('index_html'); s.add_argument('out_dir')
    c = sub.add_parser('check'); c.add_argument('index_html'); c.add_argument('--notify', action='store_true'); c.add_argument('--baseline', default=None)
    a = sub.add_parser('accept'); a.add_argument('index_html'); a.add_argument('--baseline', default=None)
    args = p.parse_args(argv)
    if args.cmd == 'snap':
        for w, f in snap(args.index_html, args.out_dir).items():
            print(f'{w}px: {f}')
        return 0
    if args.cmd == 'accept':
        target = args.baseline or baseline_dirs()[0]
        os.makedirs(target, exist_ok=True)
        for w, f in snap(args.index_html, target).items():
            print(f'基準にした {w}px: {f}')
        # どの版を基準にしたか。スキルのフォルダの中ならそこからの相対のパスで書く (フォルダの外のパスを基準の記録に残さない)
        page = os.path.abspath(args.index_html)
        rel = os.path.relpath(page, layers.skill_dir())
        with open(os.path.join(target, 'accepted.txt'), 'w', encoding='utf-8') as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {page if rel.startswith('..') else rel}\n")
        return 0
    res = check(args.index_html, baseline=args.baseline)
    if not res['ratios']:
        print(f"基準が無い ({' / '.join(baseline_dirs(args.baseline))})。accept で作る")
        return 0
    if not res['changed']:
        print('見た目は基準のまま: ' + ' '.join(f'{w}px {r * 100:.2f}%' for w, r in res['ratios'].items()))
        return 0
    subject, body = notice(res, args.index_html)
    print(f'{subject}\n{body}')
    if args.notify:
        sys.path.insert(0, HERE)
        import coord_common
        coord_common.notify_coordinator(subject, body)
    return 0  # 差があっても止めない


if __name__ == '__main__':
    sys.exit(main())
