# 窓口のダッシュボード (ローカル専用)。state.json を見せ、回答を answers.json に追記する
# 回答を保存したら窓口へ "ANSWER <qid>" を送る (窓口が監視しなくても届く)。通知に失敗しても保存は成功させ、notify.log に残す
import atexit, faulthandler, json, mimetypes, os, re, signal, socket, struct, subprocess, sys, tempfile, threading, time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import parse_qs, urlparse
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from coord_common import (opens_without_login, next_morning, DASH, STATE, ANSWERS, LIVE, LOWERED, file_lock, load_config, notify_coordinator,  # noqa: E402
                          read_json, replace_owner_names, write_json_atomic, auto_relay_child, resolve_worktree)
import coord_ask_gates  # noqa: E402
import coord_ci_cost  # noqa: E402
import coord_closed  # noqa: E402
import coord_common  # noqa: E402
import agent  # noqa: E402
import layers  # noqa: E402
import machine  # noqa: E402
import runtime  # noqa: E402
import coord_flow  # noqa: E402
import coord_no_ask  # noqa: E402
import coord_busy  # noqa: E402
import coord_topics  # noqa: E402
import coord_rejections  # noqa: E402
import coord_open  # noqa: E402
import coord_hold  # noqa: E402
import coord_threads  # noqa: E402
import coord_chat  # noqa: E402
import coord_chat_flags  # noqa: E402
import coord_press  # noqa: E402
import coord_stats  # noqa: E402
import ledger_health  # noqa: E402
import coord_checks  # noqa: E402
import coord_trials  # noqa: E402
import coord_requests  # noqa: E402
import coord_owner_words  # noqa: E402
import coord_origin  # noqa: E402
import coord_origin_context  # noqa: E402
import ledger_central  # noqa: E402


# 一覧の画面 (index.html) が /api/state の state から使う欄。閉じたチケット (questions)・作業の記録の済み (ledger_done) などは毎回は送らない
# (全部送ると /api/state が数 MB になり、半分は閉じたチケットの questions。画面は 10 秒ごとにこれを取り直すので重くなる)
STATE_VIEW_KEYS = ('todo', 'children', 'ledger', 'updated_at', 'ledger_neglect')  # ledger_neglect: 放置されているタスクの数
# 済んだもの (閉じたチケット) の表に出す欄。表を開いたときだけ /api/done で返す
DONE_KEYS = ('id', 'task', 'title', 'closed_note', 'relay')


def state_view(state, answers, requests=None, quiet=None):
    """一覧の画面に送る形 (state, answers, answers_total, done_count)。answers は、今の一覧のチケットの分だけ。
    requests (requests.json の内容) を渡すと、一覧の頭のバーの数 (本人の要求の単位。coord_requests.band) を request_band に入れる"""
    view = {k: state[k] for k in STATE_VIEW_KEYS if k in state}
    view['todo'] = [{f: v for f, v in t.items() if f not in coord_common.HEAVY_ITEM_KEYS} if isinstance(t, dict) else t for t in view.get('todo') or []]
    # カードの左上に出す、チケットが結ぶ作業の記録のタスクの id (並び順と違い、チケットを作り直しても変わらない)
    names = coord_common.child_names()
    for t in view['todo']:
        if isinstance(t, dict):
            t['task_id'] = coord_common.item_task(t, names)
            t['press_seen'] = coord_press.shown(t)  # 押した物と一緒に戻ってくる、見えていた内容の指紋
    # 左上にタスクの id が出ない・id が作業の記録に無いチケット。0 枚のはずで、あれば監視が窓口へ通知する (sync_watches.watch_item_tasks)
    view['task_gaps'] = [t.get('id') for t, _ in coord_common.items_without_task(state, names)]
    # 本人のコメントで待ちへ移ったチケットも軽い形で渡す (渡さないと本人の側で一覧から消え、送信先が見えない)
    view[coord_common.TODO_WAITING] = [{f: t.get(f) for f in coord_common.WAITING_LIGHT_KEYS} for t in state.get(coord_common.TODO_WAITING) or [] if isinstance(t, dict)]
    # 保留にしたチケット (件数は少ない)。画面を別の端末へ送る側が、図と開く先を /api/state のチケットから集める
    held = coord_hold.light(state)
    if held:
        view['questions'] = held
    # 一覧の頭のバーの途中と誤りの数 (放置は ledger_neglect)。待ち・下書き・保留も見るので、絞る前の state で数える
    view['ledger_health'] = ledger_health.summary(state, time.strftime('%Y-%m-%d %H:%M'))
    if requests is not None:
        view['request_band'] = coord_requests.band(coord_requests._shape(requests), state, quiet)
    shown_ids = {t.get('id') for t in view['todo'] if isinstance(t, dict)}
    return view, [a for a in answers if a.get('question_id') in shown_ids], len(answers), coord_closed.count(state)


COPY_TEXT_MAX = 20000


IMAGE_PATH = re.compile(r'\.(png|jpe?g|webp|gif)$', re.IGNORECASE)
VIDEO_PATH = re.compile(r'\.(mp4|webm|mov)$', re.I)
PDF_PATH = re.compile(r'\.pdf$', re.I)
_GIF_CACHE = {}


def video_gif(path):
    """動画を GIF にした内容 (coord_media の変換。外側のレイヤーのアダプターが外へ送るときも同じ変換を使う)。ファイルの更新時刻と大きさが同じ間は作り直さない"""
    st = os.stat(path)
    key = (path, st.st_mtime_ns, st.st_size)
    if key not in _GIF_CACHE:
        import coord_media
        _GIF_CACHE.clear()
        _GIF_CACHE[key] = coord_media.to_gif(path)
    return _GIF_CACHE[key]


def with_copy_texts(items):
    """acts の kind=copy に、コピーするファイルの内容 (text) を添える。画面はチケットの中にそのまま出し、コピーするボタンをその下に置く。
    コピーするボタンだけだと、貼るまで内容が分からない。
    本人の名前の置き換えはしない (見えた文と貼られる文を同じにする)"""
    out = []
    for t in items or []:
        acts = t.get('acts') if isinstance(t, dict) else None
        if not acts or not any(isinstance(a, dict) and a.get('kind') == 'copy' for a in acts):
            out.append(t)
            continue
        new_acts = []
        for a in acts:
            if isinstance(a, dict) and a.get('kind') == 'copy':
                try:
                    with open(a.get('path', ''), encoding='utf-8', errors='replace') as f:
                        text = f.read(COPY_TEXT_MAX + 1)
                    a = {**a, 'text': text[:COPY_TEXT_MAX], 'text_cut': len(text) > COPY_TEXT_MAX}
                except OSError:
                    a = {**a, 'text': None, 'text_error': f'ファイルが無い: {a.get("path", "")}'}
            new_acts.append(a)
        out.append({**t, 'acts': new_acts})
    return out


def done_rows(state, answers):
    """済んだものの表の行 (古い順)。答えは同じチケットの最後の 1 件"""
    last = {a.get('question_id'): a for a in answers}
    rows = []
    for q in state.get('questions') or []:
        if not isinstance(q, dict):
            continue
        a = last.get(q.get('id'))
        rows.append({**{k: q.get(k) for k in DONE_KEYS}, 'answer': {'choices': a.get('choices') or [], 'note': a.get('note') or ''} if a else None})
    return rows


def media_allowed(path, listed):
    """一覧の「開く」に載っている動画か、載っている mp4 と同じ名前の webm (ビューアが先に試す。mp4 を再生できないブラウザがある)"""
    return path in listed or (path.lower().endswith('.webm') and path[:-5] + '.mp4' in listed)

_ITEM_FILES = {}


def listed_item_files():
    """一覧と閉じたチケットの文に出るファイル・添付のパス (開く・絵を返してよい物)。
    閉じたチケットが多いと 1 回に時間がかかり、PDF の 1 ページごとに呼ぶと返らなくなるので、state.json が変わるまで記録を返す"""
    try:
        st = os.stat(STATE)
        key = (STATE, st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is not None and _ITEM_FILES.get('key') == key:
        return _ITEM_FILES['files']
    files = {f['path'] for t in listed_items() for f in coord_common.item_files(t)[0]} | \
            {f['path'] for t in read_json(STATE, {}).get(coord_common.TODO_WAITING) or [] if isinstance(t, dict) for f in coord_common.item_files(t)[0]}
    _ITEM_FILES.update(key=key, files=files)
    return files


_IMAGE_SIZES = {}


def exif_turn(tiff):
    """Exif の向きの番号 (書いていなければ 1 = そのまま)"""
    order = '<' if tiff[:2] == b'II' else '>'
    at = struct.unpack(order + 'I', tiff[4:8])[0]
    for i in range(struct.unpack(order + 'H', tiff[at:at + 2])[0]):
        row = tiff[at + 2 + i * 12:at + 14 + i * 12]
        if struct.unpack(order + 'H', row[:2])[0] == 0x0112:
            return struct.unpack_from(order + 'H', row, 8)[0]
    return 1


def read_image_size(path):
    """画像の (幅, 高さ)。ファイルの頭の数字だけを読む (PNG・GIF・JPEG)。分からなければ None"""
    with open(path, 'rb') as f:
        head = f.read(24)
        if head[:8] == b'\x89PNG\r\n\x1a\n' and head.find(b'IHDR') == 12:
            return struct.unpack_from('>II', head, 16)
        if head[:4] == b'GIF8':
            return struct.unpack_from('<HH', head, 6)
        if head[:2] != b'\xff\xd8':
            return None
        f.seek(2)
        size, turned = None, False
        while size is None:
            mark = f.read(4)  # 区切りの記号 2 バイトと、続く長さ 2 バイト
            if len(mark) < 4 or mark[0] != 0xff:
                return None
            n = struct.unpack('>H', mark[2:])[0] - 2
            if n < 0:
                return None
            if 0xc0 <= mark[1] <= 0xcf and mark[1] not in (0xc4, 0xc8, 0xcc):
                h, w = struct.unpack('>HH', f.read(5)[1:])
                size = (w, h)
            else:
                body = f.read(n)
                turned = turned or (mark[1] == 0xe1 and body[:4] == b'Exif' and exif_turn(body[6:]) != 1)
        return None if turned else size  # 撮った向きの情報があると、縦横が入れ替わって出ることがある


def image_size(path):
    """read_image_size を、ファイルの更新時刻と大きさが同じ間は読み直さずに返す (/api/state は 10 秒ごとに呼ばれる)"""
    try:
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
        if _IMAGE_SIZES.get(path, (None,))[0] != key:
            _IMAGE_SIZES[path] = (key, read_image_size(path))
        size = _IMAGE_SIZES[path][1]
        return size if size and all(size) else None
    except (OSError, TypeError, ValueError, struct.error):
        return None


def with_image_sizes(images):
    """チケットの図に幅 (w) と高さ (h) を添える。画面は図が届く前からその分の場所を取るので、後から届いても下の文が動かない"""
    out = []
    for im in images:
        size = image_size(im.get('path')) if isinstance(im, dict) else None
        out.append({**im, 'w': size[0], 'h': size[1]} if size else im)
    return out


def with_item_files(items):
    """チケットの文に出るファイルと添付を files の欄に添える。画面はチケットの中に開く・ファイルの一覧で見せるボタンと絵で出す (どのファイルかがチケットの中で分かるように)"""
    out = []
    for t in items or []:
        if not isinstance(t, dict):
            out.append(t)
            continue
        try:
            files, _ = coord_common.item_files(t)
        except Exception as e:  # noqa: BLE001
            log_line(f'チケット {t.get("id")} のファイルを拾えなかった: {e!r}')
            files = []
        # 開く先 (open) に置いたファイルは、カードが開く先の欄で出す。添付の欄にも出すと同じ PDF がチケットに 2 つ並ぶ
        # (本文に同じ道を書いたチケットが差し戻された)。配る許可 (listed_item_files) は item_files のまま
        files = [f for f in files if not f.get('opened')]
        t = {**t, 'files': files} if files else t
        t = {**t, 'images': with_image_sizes(t['images'])} if isinstance(t.get('images'), list) else t
        out.append(with_pdf_pages(with_view_kind(t)))
    return out


def with_view_kind(t):
    """kind browser で書かれた開く先のうち、実行環境の画面で開くもの (coord_common.opens_in_view) を kind url として画面に渡す。
    押した時の開き方 (_open_view) と同じにして、ボタンに本人のブラウザの名前を添えない"""
    opens = t.get('open') or []
    if not any(isinstance(o, dict) and machine.kind_of(o) == 'browser' and coord_common.opens_in_view(o.get('path') or o.get('url')) for o in opens):
        return t
    return {**t, 'open': [{**o, 'kind': 'url'} if isinstance(o, dict) and machine.kind_of(o) == 'browser'
                          and coord_common.opens_in_view(o.get('path') or o.get('url')) else o for o in opens]}


_PDF_PAGES = {}
PDF_PAGE_WIDTH = 1600  # 一覧のチケットの幅の 2 倍ほど。密度の高い画面でも小さい字が読める
_PDF_PNG = {}  # (道, 更新時刻, 大きさ, ページ) → PNG。一覧の描き直しのたびに作り直さない


def pdf_pages(path):
    """PDF の絵にできるページの数 (PC のアダプター machine.pdf_pages。絵にできなければ 0)。ファイルの更新時刻と大きさが同じ間は数え直さない
    (一覧は数秒ごとに描き直すので、毎回 pdfinfo を流さない)"""
    try:
        st = os.stat(path)
    except OSError:
        return 0
    key = (path, st.st_mtime_ns, st.st_size)
    if key not in _PDF_PAGES:
        _PDF_PAGES[key] = machine.pdf_pages(path)
    return _PDF_PAGES[key]


def with_pdf_pages(t):
    """開く先 (kind file) と添付の PDF にページ数 pages を添える。画面はページ数があれば、開くボタンでなくチケットの中に全ページを並べて見せる
    (PDF を表示できないブラウザ (埋め込みの画面) では、開くボタンの先でも PDF が出なかった)"""
    def add(o):
        if isinstance(o, dict) and PDF_PATH.search(str(o.get('path') or '')) and o.get('kind', 'file') == 'file':
            n = pdf_pages(o['path'])
            return {**o, 'pages': n} if n else o
        return o
    if not any(PDF_PATH.search(str((o or {}).get('path') or '')) for o in (t.get('open') or []) + (t.get('files') or []) if isinstance(o, dict)):
        return t
    return {**t, 'open': [add(o) for o in t.get('open') or []], **({'files': [add(f) for f in t['files']]} if t.get('files') else {})}


def listed_items():
    """一覧と閉じたチケット。画面が開く・見せるのは、ここに載っている先だけ"""
    st = read_json(STATE, {})
    # 保留のタスク (作業の記録の on_hold) の開く先と代表の絵も、保留の画面から開ける・見せられるようにする
    holds = [{'id': r.get('id'), 'open': [o for o in (r.get('open') or []) if isinstance(o, dict)],
              'images': [{'path': r['image']}] if r.get('image') else []}
             for r in ((st.get('ledger') or {}).get('on_hold') or []) if isinstance(r, dict)]
    return [t for k in ('todo', 'questions') for t in st.get(k, []) if isinstance(t, dict)] + holds


class QuietDisconnectServer(ThreadingHTTPServer):
    """画面の側が受け取りを途中でやめた切断 (ページを移る・10 秒ごとの取り直しの打ち切り) は記録しない。
    ほかの誤りは今までどおりスタックトレースを残す (この切断を残すと server.log がこれで埋まり、本当の誤りが埋もれる)。
    fd を渡すと、入れ替わる前の自分が開いたままにした待ち受けを引き継ぐ (swap)"""
    request_queue_size = 128  # 入れ替わる間に来た要求を、断らずに待たせておく数

    def __init__(self, address, handler, fd=None):
        super().__init__(address, handler, bind_and_activate=fd is None)
        if fd is not None:
            self.socket.close()
            self.socket = socket.socket(fileno=fd)
            self.server_address = self.socket.getsockname()
            self.server_name, self.server_port = self.server_address[:2]
            self.server_activate()

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


# 一覧のチケットの作業の段階 (coord_common.work_stages の既定の段階) の色の既定。値 stage_colors ({段階の名前: 色}) が重ねて替える・足す
DEFAULT_STAGE_COLORS = {'調査': '#8a6d3b', '設計': '#2f6fb0', '実装': '#0b7a55', 'テスト': '#b8650a', 'PR': '#6a4bb3'}


def stage_colors():
    return {**DEFAULT_STAGE_COLORS, **(layers.value('stage_colors') or {})}


def requests_flow(now_s=None):
    """要求の板の材料: 誰の番かで分けた板 (board)・全体の数 (flow。サンキーの元)・抜け (gaps)。
    1 件の木は requests_one で開くときに読む (担当が分けた作業は数が多くなるので、板には数だけを載せる)"""
    now_s = now_s or time.time()
    pr = read_json(coord_requests.PR_FILE, {}).get
    data, state, words = coord_requests.load(), read_json(STATE, {}), coord_owner_words.read_rows()
    live = set((load_config() or {}).get('children') or {})
    rep = coord_requests.gap_report(now_s, pr=pr, data=data, write=False, whole=True)
    try:
        counts = ledger_central.steps_counts(DASH)
    except ledger_central.LedgerUnavailable:
        counts = {}
    lanes = [{'key': k, 'title': coord_requests.LANE_TITLES[k], 'note': coord_requests.TURN_NOTES.get(k, '')} for k in coord_requests.LANES]
    return coord_requests.masked({'at': rep['at'], 'since': data['since'], 'flow': coord_requests.flow(data, state, words, live, rep['gaps']),
                                  'gaps': rep['gaps'], 'titles': coord_requests.GAP_TITLES, 'how': coord_requests.GAP_HOW, 'lanes': lanes,
                                  'board': coord_requests.board(data, state, live, counts, pr)})


def requests_one(rid):
    """要求 1 件: 板の行・次の手・タスクの木 (担当が分けた作業まで)・もとになった本人の言葉 (全部。古い順)"""
    pr = read_json(coord_requests.PR_FILE, {}).get
    data, state, words = coord_requests.load(), read_json(STATE, {}), coord_owner_words.read_rows()
    row = coord_requests.find(data, rid)
    if not row:
        return None
    live = set((load_config() or {}).get('children') or {})
    roots = coord_requests.ledger_subtree(row, state)
    try:
        steps = ledger_central.steps_list(DASH, roots=roots) if roots else []
        counts = ledger_central.steps_counts(DASH, roots=roots) if roots else {}
    except ledger_central.LedgerUnavailable:
        steps, counts = [], {}
    t = coord_requests.thread(row, state, words, pr)
    return coord_requests.masked({'card': coord_requests.card(row, state, live, counts, pr), 'tree': coord_requests.tree(row, state, live, steps, pr),
                                  'words': sorted(t['words'], key=lambda w: w['at']), 'result': t['result'], 'wait': t['wait'],
                                  'result_text': (t['result'] or {}).get('text') or ''})


MAX_FRAMES = 100
ITEM_ID = re.compile(r'[A-Za-z0-9_.-]{1,80}')


def clean_frames(data):
    """ページから届いた画像の並び (並び, 何番目か, 注釈の送信先のチケットの id)。ダッシュボードが出している画像 (/api/img) だけを通す。だめなら None"""
    rows = data.get('frames') if isinstance(data, dict) else None
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_FRAMES:
        return None
    out = []
    for r in rows:
        src = r.get('src') if isinstance(r, dict) else None
        if not isinstance(src, str) or not src.startswith('/api/img?'):
            return None
        out.append({'src': src, 'caption': ' '.join(str(r.get('caption') or '').split())[:300]})
    at = data.get('at')
    item = data.get('item')  # 注釈の送信先 (一覧のチケットの id)。無い・形が違えば注釈のボタンを出さない
    return out, at if isinstance(at, int) and 0 <= at < len(out) else 0, item if isinstance(item, str) and ITEM_ID.fullmatch(item) else ''


def is_binary(path):
    """文書ビューアで文字として出せないファイルか (/api/doc と同じ見分け方)"""
    try:
        with open(path, 'rb') as f:
            return b'\x00' in f.read(8192)
    except OSError:
        return False


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=HERE, **k)
    def log_message(self, *a): pass
    def end_headers(self):
        # ページ (index.html・stats.html など) は毎回確認させる。スキルを入れ替えた後もブラウザが前の版を出さないように
        if urlparse(self.path).path.endswith(('/', '.html')): self.send_header('Cache-Control', 'no-cache')
        super().end_headers()
    def _record_open(self, req, code, obj):
        """押した結果を残し、開かなければ窓口に通知する (同じ先は 1 時間に 1 回)。結果が残らないと、開けなかった原因を後から調査できない"""
        target = str(req.get('path') or req.get('url') or '').strip()
        ok = bool(obj.get('ok')) and code == 200
        now = time.time()
        # 一覧に出す前のチェックと同じ形 (名前や空は窓口の隣の worktree の道) で残し、キーを揃える
        try:
            wt = resolve_worktree(req.get('worktree'), load_config()) or str(req.get('worktree') or '')
        except (OSError, ValueError):
            wt = str(req.get('worktree') or '')
        key = coord_open.open_key(target, wt)
        same = [r for r in coord_open.read_open_log(DASH, 64 * 1024) if r.get('code') not in coord_open.REFUSED_CODES
                and coord_open.open_key(r['path'], r.get('worktree')) == key]
        before = [r for r in same if not r.get('ok') and not r.get('lost') and now - r['t'] < 3600
                  and r.get('file') == obj.get('file')]  # 作り直した動画 (指紋が違う) の失敗は、別の失敗として通知する
        row = {'t': now, 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': req.get('id'), 'path': target, 'worktree': wt,
               'ok': ok, 'how': obj.get('how'), 'code': code, 'error': None if ok else str(obj.get('error') or '')[-400:]}
        lost = not ok and bool(obj.get('lost'))
        if lost:
            row['lost'] = True  # 開いた後にタブが無くなった。本人が見て閉じただけの回と見分けられないので、開けなかった失敗と分ける
        if obj.get('file'):
            row['file'] = obj['file']  # 動画の指紋 (チェックが「作り直したか」を見る)
        started = getattr(self, '_open_started', None)
        if started:
            row['s'] = round(now - started, 1)  # 押してから返すまでの秒 (開くまでの遅さを記録で測る)
        if obj.get('timing'):
            row['timing'] = obj['timing']  # 段階ごとの秒 (実行環境が返したもの。どこが遅いかを分ける)
        try:
            coord_open.record_open(DASH, row)
        except OSError:
            pass
        if lost:
            # 1 回だけなら窓口に送らない。同じ開く先で 2 回続いたときに 1 度だけ送る (3 回目からは送らない)
            if coord_open.lost_streak(same) == 1:
                text = (f"本人が一覧の開くボタンで開いたページのタブが、同じ開く先で 2 回続けて無くなった。チケット {req.get('id')} の {target}。\n"
                        f"本人が見て閉じただけのこともある。記録は dashboard/{coord_open.OPEN_LOG} の lost の行")
                threading.Thread(target=notify_coordinator, daemon=True, args=(f"OPEN-PAGE-CLOSED {req.get('id') or ''}".strip(), text)).start()
        elif not ok and not before and code not in coord_open.REFUSED_CODES:
            # 返事を止めない (通知は実行環境を呼ぶので、遅いと本人のボタンが「開いています…」のまま待つ)
            if obj.get('how') in coord_open.VIDEO_FAILURE_KINDS:
                subject = f"VIDEO-FAILED {req.get('id') or ''}".strip()
                text = (f"{coord_open.VIDEO_FAILURE_KINDS[obj['how']]}。チケット {req.get('id')} の {target}。\n理由: {row['error']}\n"
                        f"動画を作り直し (h264・yuv420p・短く・小さく)、チケットを書き直す。作り直すまで同じ動画のチケットは一覧に出せない (dashboard/{coord_open.OPEN_LOG})")
            else:
                subject = f"OPEN-FAILED {req.get('id') or ''}".strip()
                text = (f"本人が一覧の開くボタンを押したが開かなかった。チケット {req.get('id')} の {target} (worktree {req.get('worktree')})。\n"
                        f"理由: {row['error']}\n開く先を直し、チケットを書き直す。直すまで同じ開く先のチケットは一覧に出せない (dashboard/{coord_open.OPEN_LOG})")
            threading.Thread(target=notify_coordinator, daemon=True, args=(subject, text)).start()

    def _json(self, code, obj):
        req, self._open_req = getattr(self, '_open_req', None), None
        if req is not None:
            self._record_open(req, code, obj)
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if urlparse(self.path).path == '/theme.css':
            # 画面 (index.html・stats.html・doc.html) の書体の並び。値 font_stack (どのレイヤーでも。PC の書体の名前など) が無ければページの既定 (system-ui) のまま
            clean = lambda v: str(v).replace('}', '').replace(';', '').replace('{', '').strip()  # noqa: E731
            font = clean(layers.value('font_stack') or '')
            body = (f':root {{ --font: {font}; }}\n' if font else '').encode()
            self.send_response(200); self.send_header('Content-Type', 'text/css; charset=utf-8')
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if self.path.startswith('/api/zoom/notes'):
            # 実行環境のウィンドウで画像に付けた注釈 (閉じたときに返る)。ページがチケットのコメント欄に足す
            return self._json(200, runtime.image_notes())
        if self.path.startswith('/api/state'):
            # 表示に本人の名前を出さない (窓口の書き漏れの最後の砦。パスの中のユーザー名は残す)
            state, answers = read_json_unchanged(STATE, {}), read_json_unchanged(ANSWERS, [])
            view, shown_answers, answers_total, done_count = state_view(state, answers, read_json_unchanged(coord_requests.REQUESTS, {}),
                                                                        read_json_unchanged(coord_requests.QUIET_FILE, {}))
            try:
                coord_press.keep_seen(view['todo'])
            except OSError as e:  # 残せなくても一覧は出す
                log_line(f'画面に渡した内容を残せなかった: {e!r}')
            shown = replace_owner_names({'state': view, 'answers': shown_answers, 'live': read_json(LIVE, {}), 'lowered': coord_common.marks_by_item(read_json(LOWERED, {}), state), 'priority': coord_common.marks_by_item(read_json(coord_common.PRIORITY, {}), state)})
            shown['answers_total'], shown['done_count'] = answers_total, done_count
            shown['live_age_s'] = live_age_s()
            shown['answered_at'] = {a['question_id']: a['at'] for a in answers[-300:] if a.get('question_id') and a.get('at')}  # 一覧から外れたチケットに、ほかの端末で答えたかを画面が知るため
            if isinstance((shown['live'] or {}).get('children'), dict):  # 前のバージョンが書いた欄の名前を今の名前で渡す (値 old_field_names)
                shown['live']['children'] = {k: layers.renamed_fields('live', v) for k, v in shown['live']['children'].items()}
            for k in ('todo', 'questions'):
                if k in shown['state']: shown['state'][k] = with_item_files(with_copy_texts(shown['state'][k]))
            # カードの頭に出す「どこから来たか」(coord_origin が窓口の記録から引く。読めなくても一覧は出す)
            try:
                got = coord_origin.origins(state)
                for t in shown['state'].get('todo') or []:
                    if isinstance(t, dict) and t.get('id') in got: t['origin'] = replace_owner_names(got[t['id']])
            except Exception as e:
                print('origin error', e, flush=True)
            # レイヤーが先頭に置くチケット (登録の並び ITEM_PINNED) は、一覧を書き換えた時の並べ直しを待たずに先頭へ (一覧の下に埋もれないように)
            if 'todo' in shown['state']:
                checks = pinned_checks()
                shown['state']['todo'] = sorted(shown['state']['todo'], key=lambda t: 0 if pinned(t, checks) else 1)
            cfg = load_config()
            shown['busy'] = coord_busy.read()
            shown['item_flags'] = coord_chat_flags.view()['item']  # チケットの返事の欄の差し戻しのラベル (チケットの id → 札)
            # 答え直しを求めた文の前の、まだ答えていない元のコメント (チケットの id → 古い順の並び)
            shown['owed'] = replace_owner_names(coord_chat_flags.owed_by_item(state.get('todo'), answers))
            shown['meta'] = {'image_window': runtime.image_window(self.headers.get('User-Agent', '')), 'title': cfg.get('title', '窓口'), 'coordinator': cfg.get('coordinator_label', ''), 'ledger_sections': cfg.get('ledger_sections', {}), 'worktree_path': runtime.worktree_path_pattern(), 'pc_words': {k: machine.word(k) for k in ('container', 'browser', 'file_manager')}, 'ask_ui_tool': agent.ask_ui_tool(),
                             # 画面の値のうち、持ち主の見方とプロジェクトの流れに結び付いたもの (どのレイヤーに置いてもよい値)。無ければ一般の既定
                             'stage_colors': stage_colors(), 'chat_name': layers.value('chat_name', ''), 'morning_hour': coord_common.morning_hour(), 'browser_kind_aliases': machine.kind_aliases('browser'),
                             'chat_search_example': layers.value('chat_search_example', ''), 'topic_labels': coord_topics.choices(), 'heading_mark': layers.heading_mark(),
                             # チケットのモデルのラベルで目立たせる軽いモデル (インターフェース agent.lite_models) と、チケットの畳んで出す欄 (値 folded_item_fields)
                             'lite_models': agent.lite_models(), 'folded_item_fields': layers.value('folded_item_fields', []),
                             # チケットの差し戻しの理由の並び (値 reject_presets)。無ければ差し戻しのボタンを出さない
                             'reject_presets': layers.value('reject_presets', []),
                             # 一覧が空のときの絵 (画像の URL)。無ければ線の汎用の形
                             'empty_art': layers.value('empty_art', ''),
                             'ci_cost': coord_ci_cost.view()}
            return self._json(200, {**shown, 'page_version': int(os.path.getmtime(os.path.join(HERE, 'index.html')))})
        if self.path.startswith('/api/done'):
            # 済んだもの (閉じたチケットと答え)。一覧の「済んだもの」を開いたときだけ取る
            return self._json(200, replace_owner_names({'rows': done_rows(read_json(STATE, {}), read_json(ANSWERS, []))}))
        if self.path.startswith('/api/holds'):
            # 本人が保留にしたもの (作業の記録の on_hold の区分)。保留にしたチケット・タスクを置いておく場所
            shown = replace_owner_names(coord_hold.view(read_json(STATE, {}), read_json(ANSWERS, [])))
            return self._json(200, {**shown, 'items': with_item_files(with_copy_texts(shown['items']))})
        if self.path.startswith('/api/topics'):
            # 議事録のトピック (議事録の担当のファイルを会議ごとに)。切り替えを開いている間と、件数のために取る
            return self._json(200, replace_owner_names(coord_topics.view(load_config() or {})))
        if self.path.startswith('/api/threads'):
            # スレッドの一覧。流れは開いた 1 本だけ /api/thread で取る
            threads = threads_cached()
            return self._json(200, replace_owner_names({'rows': coord_threads.summaries(threads), 'built_at': THREADS_CACHE['at_str']}))
        if self.path.startswith('/api/origin?'):
            # カードの頭の出所のラベルを押した時の、その時の話の流れ (本人の原文と前後のやりとり)。押した時だけ会話の記録を読む
            iid = parse_qs(urlparse(self.path).query).get('id', [''])[0]
            try:
                got = coord_origin_context.context(iid)
            except Exception as e:
                print('origin context error', e, flush=True)
                return self._json(500, {'error': f'話の流れを読めなかった: {e}'})
            return self._json(200 if got else 404, replace_owner_names(got) if got else {'error': f'チケット {iid} が無い'})
        if self.path.startswith('/api/thread'):
            tid = parse_qs(urlparse(self.path).query).get('id', [''])[0]
            th = threads_cached().get(tid)
            if th and th.get('current'):
                # スレッドの「今の質問」も一覧と同じに、コピーする文の内容とファイルを添える (コピーする文がどの道でも見えるように)
                th = {**th, 'current': with_item_files(with_copy_texts(th['current']))}
            return self._json(200 if th else 404, replace_owner_names(th) if th else {'error': f'スレッド {tid} が無い'})
        if self.path.startswith('/api/chat'):
            # 窓口とのやりとり (本人の発言と窓口の返事の組)。sync_live が貯めた chat.json を返す。
            # 画面の「窓口とのやりとり」のタブと、レイヤーのスクリプト (画面のコピーを外へ送るものなど) が読む
            # 画面は ?limit=<組の数> で新しい方だけを読む (無ければ全部)
            limit = parse_qs(urlparse(self.path).query).get('limit', [''])[0]
            got = coord_chat.view(limit=int(limit) if limit.isdecimal() else None)
            got['flags'] = coord_chat_flags.view()['chat']  # 組ごとの差し戻しのラベル (組の時刻 → 札)
            return self._json(200, replace_owner_names(got))
        if self.path.startswith('/api/requests-one'):
            rid = parse_qs(urlparse(self.path).query).get('id', [''])[0]
            one = requests_one(rid)
            return self._json(200 if one else 404, replace_owner_names(one) if one else {'error': f'要求 {rid} が無い'})
        if self.path.startswith('/api/requests-flow'):
            # 出典 → 要求 → タスク → 結果 の数。PR はコピー (request-prs.json) だけを読む (画面を開くたびに問い合わせない)
            return self._json(200, replace_owner_names(requests_flow()))
        if self.path.startswith('/api/stats'):
            # 統計のページ (stats.html) の数。sync_live が 10 分ごとに stats.json に積む
            stats = read_json(os.path.join(HERE, 'stats.json'), {})
            if 'tiles' not in stats:  # 前のバージョンが積んだ stats.json (積み直しの前) でも、レイヤーの欄を出す
                stats['tiles'] = coord_stats.layer_tiles(load_config() or {}, time.time())
            # 本人の差し戻し (一覧のチケットへのコメントを、経緯を知らない下位のエージェントが coord.py rejections で分けたもの)。答えのたびに変わるので、ここで作る
            stats['rejections'] = coord_rejections.summary()
            stats['chat_flags'] = coord_chat_flags.summary(time.time())  # 本人がボタンで差し戻した窓口の返事 (種類ごと・日ごと)
            stats['token_note'] = agent.word('stats_token_note')  # トークンの数え方の説明 (エージェントによって違う)
            stats['subagent_word'] = agent.word('subagent', '下位のエージェント')  # 見出し・凡例の呼び名 (エージェントの言葉)
            return self._json(200, replace_owner_names(stats))
        if self.path.startswith('/api/trials'):
            # 試しの一覧のページ (trials.html)。スキルに足して効き目を測っているチェック・フック・判定と、その数と期限
            # 決める担当が閉じたかは、窓口の登録の今の担当 (load_config の children) で見る
            return self._json(200, replace_owner_names(coord_trials.page(live_children=set((load_config() or {}).get('children') or {}))))
        if self.path.startswith('/api/no-ask'):
            # 本人に聞かずに入れてよい変更のルールと、それで入った変更
            return self._json(200, replace_owner_names(coord_no_ask.view(HERE)))
        if self.path.startswith('/api/checks'):
            # 今入っているチェックの一覧のページ (checks.html)。1 日 1 回、別のプロセスが作った物を読むだけ
            return self._json(200, replace_owner_names(coord_checks.page()))
        if self.path.startswith('/api/doc'):
            # 一覧の「開く」に載っている文書だけを返す (ローカルの任意のファイルは読ませない)
            path = parse_qs(urlparse(self.path).query).get('path', [''])[0]
            if path not in self._listed_doc_paths(): return self._json(403, {'error': '一覧に載っていない文書'})
            if not os.path.isfile(path): return self._json(404, {'error': f'ファイルが無い: {path}'})
            with open(path, 'rb') as f: raw = f.read()
            if b'\x00' in raw[:8192]:
                # 画像などを文字として返すと文字化けする。画像はビューアが <img> で出す
                return self._json(415, {'error': f'文字の文書でないので、ここでは開けない: {path}'})
            return self._json(200, {'path': path, 'name': os.path.basename(path), 'text': raw.decode('utf-8', errors='replace')})
        if self.path.startswith('/api/media'):
            return self._media()
        if self.path.startswith('/api/thumb'):
            # チケットの文に出るファイル・添付 (coord_common.item_files) の絵。PDF は 1 枚目。一覧と閉じたチケットに載っている物だけ
            path = parse_qs(urlparse(self.path).query).get('path', [''])[0]
            if path not in listed_item_files(): return self._json(403, {'error': '一覧のチケットに載っていないファイル'})
            try:
                out = coord_common.render_thumb(path, os.path.join(HERE, 'thumbs'))
            except Exception as e:  # noqa: BLE001
                out = None
                log_line(f'絵を作れなかった {path[:80]}: {e!r}')
            if not out: return self._json(500, {'error': f'絵を作れなかった: {path}'})
            with open(out, 'rb') as f: body = f.read()
            self.send_response(200); self.send_header('Content-Type', 'image/png')
            self.send_header('Cache-Control', 'max-age=60'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if self.path.startswith('/api/pdf'):
            return self._pdf_page()
        if self.path.startswith('/api/img'):
            # 一覧のチケットの images に載っている画像だけを返す
            path = parse_qs(urlparse(self.path).query).get('path', [''])[0]
            items = listed_items()
            listed = {im.get('path') for t in items for im in (t.get('images') or []) if isinstance(im, dict)}
            listed |= {o.get('image') for t in items for o in (t.get('options') or []) if isinstance(o, dict) and o.get('image')}
            # 操作の流れ (flows) のコマも、一覧に載っている図として返す
            listed |= {s.get('path') for t in items for f in (t.get('flows') or []) if isinstance(f, dict) for s in (f.get('steps') or []) if isinstance(s, dict)}
            # 開く先と選択肢の動画は GIF にして返す。動画を流せない埋め込み (画面のアダプターのインターフェース coordExtensions.videoAsImage) では画面が動画を /api/img に渡すので、ここで断ると動画が見えない
            # (断ると mp4 が /api/img で 403 になり、動画が見えない)
            videos = {o.get('path') for t in items for o in (t.get('open') or []) if isinstance(o, dict) and VIDEO_PATH.search(str(o.get('path') or ''))}
            videos |= {o.get('video') for t in items for o in (t.get('options') or []) if isinstance(o, dict) and VIDEO_PATH.search(str(o.get('video') or ''))}
            # 開く先とチケットの添付の画像も、別の画面で開かずカードの拡大表示で見せるので返す (開き方を 1 つにそろえる)
            listed |= {o.get('path') for t in items for o in (t.get('open') or []) if isinstance(o, dict) and IMAGE_PATH.search(str(o.get('path') or ''))}
            if path not in listed and path not in videos and IMAGE_PATH.search(path) and path in listed_item_files():
                listed.add(path)
            if path not in listed and path not in videos: return self._json(403, {'error': '一覧に載っていない画像'})
            if not os.path.isfile(path): return self._json(404, {'error': f'画像が無い: {path}'})
            # images・flows に入った動画も GIF にする。生の mp4 を image として返すと一覧で壊れて見える
            if path in videos or VIDEO_PATH.search(path):
                try:
                    body = video_gif(path)
                except Exception as e:  # noqa: BLE001
                    return self._json(500, {'error': f'動画を GIF にできない: {e}'[:200]})
                self.send_response(200); self.send_header('Content-Type', 'image/gif')
                self.send_header('Cache-Control', 'max-age=60'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
                return
            # 絵の下の白い余白を切って返す。作れなければ元の絵
            if path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp')):
                try:
                    path = coord_common.render_thumb(path, os.path.join(HERE, 'thumbs')) or path
                except Exception as e:  # noqa: BLE001
                    log_line(f'絵の余白を切れなかった {path[:80]}: {e!r}')
            with open(path, 'rb') as f: body = f.read()
            self.send_response(200); self.send_header('Content-Type', mimetypes.guess_type(path)[0] or 'application/octet-stream')
            # 一覧は数秒ごとに描き直すので、画像を毎回取り直してちらつかないよう短くキャッシュさせる
            self.send_header('Cache-Control', 'max-age=60'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        return super().do_GET()
    def _pdf_page(self):
        # 一覧の開く先 (kind file) と添付に載っている PDF の 1 ページを PNG で返す (チケットの中で全ページを読めるように)
        q = parse_qs(urlparse(self.path).query)
        path = q.get('path', [''])[0]
        try:
            page = int(q.get('page', ['1'])[0])
        except ValueError:
            return self._json(400, {'error': 'page は数で渡す'})
        # 答えた後の待ちのチケット (todo_waiting) も、スレッドの画面でチケットの中の PDF を読む (本人が答えた後に読み返す)
        waiting = [t for t in read_json(STATE, {}).get(coord_common.TODO_WAITING) or [] if isinstance(t, dict)]
        opens = {o.get('path') for t in listed_items() + waiting for o in (t.get('open') or []) if isinstance(o, dict) and o.get('kind', 'file') == 'file'}
        # 開く先に載っていれば添付を探さない (添付の一覧は重い)
        if not PDF_PATH.search(path) or (path not in opens and path not in listed_item_files()): return self._json(403, {'error': '一覧に載っていない PDF'})
        n = pdf_pages(path)
        if not n: return self._json(404, {'error': f'PDF を読めない: {path}'})
        if not 1 <= page <= n: return self._json(404, {'error': f'ページが無い ({page} / {n})'})
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size, page)
        body = _PDF_PNG.get(key)
        if body is None:
            fd, out = tempfile.mkstemp(suffix='.png')
            os.close(fd)
            try:
                if not machine.pdf_to_png(path, out, PDF_PAGE_WIDTH, page) or not os.path.getsize(out):
                    return self._json(500, {'error': f'PDF の {page} ページ目を絵にできない'})
                with open(out, 'rb') as f: body = f.read()
            finally:
                os.unlink(out)
            if len(_PDF_PNG) > 400: _PDF_PNG.clear()
            _PDF_PNG[key] = body
        self.send_response(200); self.send_header('Content-Type', 'image/png')
        self.send_header('Cache-Control', 'max-age=600'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def _media(self):
        # 一覧の「開く」に載っている動画と画像 (ビューアの <img>) だけを返す。シークできるよう Range に答える
        path = parse_qs(urlparse(self.path).query).get('path', [''])[0]
        if not media_allowed(path, self._listed_doc_paths() | self._listed_videos()): return self._json(403, {'error': '一覧に載っていない動画'})
        if not os.path.isfile(path): return self._json(404, {'error': f'動画が無い: {path}'})
        size = os.path.getsize(path); start, end = 0, size - 1
        m = re.match(r'bytes=(\d*)-(\d*)$', self.headers.get('Range', ''))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1)); end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(size - int(m.group(2)), 0)
            if start > end:
                self.send_response(416); self.send_header('Content-Range', f'bytes */{size}'); self.end_headers(); return
            self.send_response(206); self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        else:
            self.send_response(200)
        self.send_header('Content-Type', mimetypes.guess_type(path)[0] or 'application/octet-stream')
        self.send_header('Accept-Ranges', 'bytes'); self.send_header('Content-Length', str(end - start + 1)); self.end_headers()
        with open(path, 'rb') as f:
            f.seek(start); self.wfile.write(f.read(end - start + 1))
    def _media_error(self, data):
        """一覧の動画を本人の画面 (スマホのアプリなど) で流せなかった・中継に置けなかった通知を、開けなかった記録に残して窓口に通知する。
        一覧に載っている動画だけを受ける。記録が無いと、本人が言うまで誰も流せなかったことに気づけない"""
        path = str(data.get('path') or '').strip()
        if not media_allowed(path, self._listed_doc_paths() | self._listed_videos()):
            return self._json(403, {'error': '一覧に載っていない動画'})
        where = 'relay' if data.get('where') == 'relay' else 'phone'
        self._record_open({'id': data.get('id'), 'path': path, 'worktree': ''}, 502,
                          {'ok': False, 'how': f'{where}-video', 'error': str(data.get('error') or '')[:300], 'file': coord_open.file_print(path)})
        return self._json(200, {'ok': True})

    def _listed_videos(self):
        # 開く先の動画 (kind を問わない。一覧は kind が無くても動画として出す) と選択肢の動画
        items = listed_items()
        return ({o.get('path') for t in items for o in (t.get('open') or []) if isinstance(o, dict) and VIDEO_PATH.search(str(o.get('path') or ''))}
                | {o.get('video') for t in items for o in (t.get('options') or []) if isinstance(o, dict) and o.get('video')})

    def _listed_open_targets(self):
        return {coord_open.target_of(o) for t in listed_items() for o in (t.get('open') or []) if isinstance(o, dict)}

    def _listed_browser_targets(self):
        # kind browser の開く先。押した画面が送る kind でなく、チケットに書いた kind で決める (古い画面から押しても本人のブラウザで開く)
        return {coord_open.target_of(o) for t in listed_items() for o in (t.get('open') or []) if isinstance(o, dict) and machine.kind_of(o) == 'browser'}

    def _open_browser(self, url):
        # 本人がログインしているブラウザのプロフィールで URL を開く (config.json の browser_profile > 値 browser_profile)。
        # ブラウザが閉じていても立ち上げて開く (ボタン 1 つで開けるように)。開き方は PC のインターフェース (machine.open_url)
        profile = (load_config() or {}).get('browser_profile') or layers.value('browser_profile')
        ok, err = machine.open_url(url, str(profile) if profile else None)
        return self._json(200 if ok else 500, {'ok': ok, 'how': 'browser', 'error': err})

    def _listed_doc_paths(self):
        # 開く先の文書と、選択肢ごとの動画 (チケットの中で案の横に流す)
        items = listed_items()
        return ({o.get('path') for t in items for o in (t.get('open') or []) if o.get('kind') == 'file' or str(o.get('path') or '').startswith('/')}
                | {o.get('video') for t in items for o in (t.get('options') or []) if isinstance(o, dict) and o.get('video')})
    def _reveal(self, data):
        # 添付するファイルをすぐ掴めるよう、ファイルの一覧の画面でそのファイルを選んだ状態で開く (PC のインターフェース machine.reveal)
        path = data.get('path', '')
        if not path.startswith('/') or not os.path.isfile(path):
            return self._json(400, {'error': f'ファイルが無い: {path}'})
        ok, err = machine.reveal(path)
        return self._json(200 if ok else 500, {'ok': ok, 'error': err})

    def _open_view(self, data):
        # 実行環境の指定の worktree の、URL に path を含む開く先を前に出し、本人の画面をその worktree へ移す (インターフェース runtime の open_url_view・open_file_view)。
        # worktree は名前や空でも、窓口の worktree の隣から引く (今あるチケットにも名前のものが残っている)
        wt, path = resolve_worktree(data.get('worktree'), load_config()) or '', str(data.get('path') or data.get('url') or '').strip()
        # 本人が押した物は、ファイルもリンクも、必ず窓口の worktree で開く。チケットの worktree には担当の物が書いてあることが多く、
        # そこで開くと本人の画面が担当の worktree へ移り、チケットの画面へ戻る操作が要った。チケットの worktree は、ログインの設定を読むのにだけ使う
        own, home = wt, resolve_worktree('', load_config()) or ''
        if home.startswith('/') and os.path.isdir(home):
            wt = home
        if data.get('kind') == 'item-file':
            # チケットの文に出るファイル・添付。HTML はブラウザ、ほかは PC の既定のアプリで開く
            if path not in listed_item_files(): return self._json(403, {'error': '一覧のチケットに載っていないファイル'})
            if path.lower().endswith(('.html', '.htm')) and wt.startswith('/') and os.path.isdir(wt):
                return self._open_browser_view(wt, path)
            ok, err = machine.open_file(path)
            return self._json(200 if ok else 500, {'ok': ok, 'how': 'app', 'error': err})
        if path not in self._listed_open_targets():
            # 一覧のチケットに載っている先だけを開く (ほかのページからの POST で任意のサイト・ファイル・システム設定を開かせない)
            return self._json(403, {'error': '一覧に載っていない開く先'})
        if path in self._listed_browser_targets() and not coord_common.opens_in_view(path):
            # ログインの引き渡しが要る開く先 (PR 環境など) と、実行環境の画面で開くと決めた外のサイト (値 view_urls。PR のページなど) は、
            # kind browser で載っているチケットでも下の実行環境の開き方で開く (担当が kind browser と書いても、PR のページを本人のブラウザに開かない)
            if not path.startswith(('http://', 'https://')):
                return self._json(400, {'error': f"{machine.word('browser')} で開くのは http・https の URL だけ"})
            return self._open_browser(path)
        if machine.os_schemes() and path.startswith(machine.os_schemes()):
            # OS の設定の画面などは PC の既定の開き方で開く (/api/open で断らない)
            ok, err = machine.open_file(path)
            return self._json(200 if ok else 500, {'ok': ok, 'how': 'app', 'error': err})
        if not wt.startswith('/') or not os.path.isdir(wt) or not path.startswith(('/', 'http://', 'https://')):
            return self._json(400, {'error': 'worktree か path が不正'})
        # 古いページ (kind を送らない) から押されても、path が実在のファイルなら文書として開く
        if data.get('kind') == 'file' or os.path.isfile(path):
            # 文書 (Markdown 等) を、窓口の worktree で本人の画面に開く
            if not os.path.isfile(path):
                return self._json(400, {'error': f'ファイルが無い: {path}'})
            inside = os.path.commonpath([os.path.realpath(path), os.path.realpath(wt)]) == os.path.realpath(wt)
            if PDF_PATH.search(path) and not runtime.view_opens_local(path):
                # PDF は実行環境のファイルの表示・文書ビューアでは出ないのに、開けたと返ってしまう。
                # チケットのファイル (item-file) の HTML 以外と同じく PC の既定のアプリで開く。画面は絵にできる PDF をチケットの中に並べ、このボタンを出さない
                ok, err = machine.open_file(path)
                return self._json(200 if ok else 500, {'ok': ok, 'how': 'app', 'error': err})
            if runtime.view_opens_local(path):
                # HTML (図・モック) はそのまま描くべきなので、file:// でブラウザに開く
                return self._open_browser_view(wt, path)
            is_video = path.lower().endswith(('.mp4', '.webm'))
            if not is_video and not inside and is_binary(path):
                # 画像・表計算などは文書ビューアで出せないので、チケットの添付と同じく PC の既定のアプリで開く
                ok, err = machine.open_file(path)
                return self._json(200 if ok else 500, {'ok': ok, 'how': 'app', 'error': err})
            if is_video or not inside:
                # 動画は実行環境のファイルの表示では再生できないので、ダッシュボードのビューアで再生する。
                # 窓口の worktree の外の文書 (担当の worktree の文書・リポジトリの外に置いた資料など) は実行環境のファイルとして開けないので、
                # ダッシュボードの文書ビューアを、窓口の worktree のブラウザで開く
                from urllib.parse import quote
                path = f"http://localhost:{load_config()['port']}/doc.html?path={quote(path)}"
                return self._open_browser_view(wt, path)
            ok, err = runtime.open_file_view(load_config(), wt, path)
            return self._json(200 if ok else 500, {'ok': ok, 'how': 'file', 'error': err})
        if own.startswith('/') and os.path.isdir(own) and os.path.realpath(own) != os.path.realpath(wt):
            return self._open_browser_view(wt, path, login_from=own)
        return self._open_browser_view(wt, path)

    def _topic_decide(self, data):
        """議事録のトピックの 1 行をボタンのどれかにする (choice が null なら取り消す)。comment があれば行に残して通知に添える。
        作業にする・既存の作業に足す・詳細調査・後でまとめるは窓口に送る。ほかのボタンでもコメントがあれば TOPIC-COMMENT で送る (コメントを落とさない)"""
        cfg, tid, choice = load_config() or {}, str(data.get('id') or ''), data.get('choice')
        comment = str(data.get('comment') or '').strip()
        try:
            before, found = coord_topics.decide(cfg, tid, choice, extra={'note': data.get('note')})
            if comment:
                coord_topics.add_comment(cfg, tid, comment)
        except (ValueError, KeyError) as e:
            return self._json(400, {'error': str(e)})
        coord_py = os.path.join(os.path.dirname(HERE), 'coord.py')
        was = (before or {}).get('choice')
        if choice in coord_topics.NOTIFY and was != choice:
            msg = coord_topics.notice(choice, tid, found, coord_py, comment)
        elif was in coord_topics.NOTIFY and choice != was:
            msg = (f"TOPIC-UNDO {coord_topics.label(tid)}", f"本人が議事録の{coord_topics.label(tid)} ({coord_topics.cli_id(tid)}) の「{coord_topics.choices()[was]}」を取り消した。話: {found[2]['text']}\n"
                   + (f"あなたのコメント (原文): {comment}\n" if comment else '') + "まだ作業にしていなければ、しない。もうしていれば、止めるかを本人の言葉で確認する")
        elif comment:
            msg = coord_topics.notice('comment', tid, found, coord_py, comment)
        else:
            msg = None
        if msg:
            threading.Thread(target=notify_coordinator, daemon=True, args=msg).start()
        return self._json(200, {'ok': True})

    def _topic_comment(self, data):
        """ボタンを押さずに、行にコメントだけを書く。窓口に TOPIC-COMMENT を送る"""
        tid = str(data.get('id') or '')
        try:
            found = coord_topics.add_comment(load_config() or {}, tid, data.get('comment'))
        except (ValueError, KeyError) as e:
            return self._json(400, {'error': str(e)})
        threading.Thread(target=notify_coordinator, daemon=True,
                         args=coord_topics.notice('comment', tid, found, os.path.join(os.path.dirname(HERE), 'coord.py'), str(data.get('comment')).strip())).start()
        return self._json(200, {'ok': True})

    def _lower(self, data):
        # 本人が優先度を下げる・戻す。回答ではないので answers に入れず、窓口にも通知しない (audit と resume で見える)
        if data.get('back'):
            # 保留の画面の「一覧に戻す」。別の端末への中継が通すエントリーポイントなので、エントリーポイントを増やさずここで受ける
            with file_lock(STATE):
                st = read_json(STATE, {})
                t = coord_hold.back(st, data.get('id'), time.strftime('%Y-%m-%d %H:%M:%S'))
                if t: write_json_atomic(STATE, st)
            if not t: return self._json(403, {'error': '保留に載っていないチケット'})
            threading.Thread(target=notify_coordinator, daemon=True, args=(f"HOLD-BACK {t['id']}", f"本人が保留の画面で「一覧に戻す」を押し、チケット {t['id']} が一覧の先頭に戻った。内容が今も合うかを見て、タスク ({' '.join(coord_hold.rows_of(t)) or '無し'}) と要求の保留も戻す")).start()
            return self._json(200, {'ok': True})
        st = read_json(STATE, {})
        if not any(x.get('id') == data.get('id') for x in st.get('todo', [])): return self._json(403, {'error': '一覧に載っていないチケット'})
        row = None
        if data.get('lowered'):
            row = {'at': time.strftime('%Y-%m-%d %H:%M:%S')}
            # 「朝まで下げる」は次の朝 (coord_common.next_morning) に画面で上へ戻る。既定 (until なし) は本人が戻すまで下
            if data.get('until') == 'morning': row['until'] = next_morning(time.localtime())
        coord_common.set_mark(LOWERED, st, data['id'], row)  # 下げた状態はタスクに付く (同じタスクの今と後のチケット全部に効く)
        return self._json(200, {'ok': True})

    def _priority(self, data):
        # 本人がチケットごとに付ける優先の段階 (高・中・低)。下げる (表示の並び) とは別で、窓口が担当へ依頼を積むかの決まりに使う。中は書かない
        level = data.get('level')
        if level not in coord_common.PRIORITY_LEVELS: return self._json(400, {'error': '段階は high・mid・low のどれか'})
        st = read_json(STATE, {})
        if not any(x.get('id') == data.get('id') for x in st.get('todo', [])): return self._json(403, {'error': '一覧に載っていないチケット'})
        kept = coord_common.marks_by_item(read_json(coord_common.PRIORITY, {}), st).get(data['id']) or {}
        if data.get('press') and str(kept.get('at') or '') > str(data.get('pressed_at') or ''):
            return self._json(200, {'ok': True, 'dup': True})  # 後から押した段階がもう入っている (遅れて届いた物で戻さない)
        # 高中低はタスクに付く (同じタスクの今と後のチケット全部に効く)。タスクの無いチケットだけチケットの id
        coord_common.set_mark(coord_common.PRIORITY, st, data['id'], None if level == 'mid' else {'level': level, 'at': time.strftime('%Y-%m-%d %H:%M:%S')})
        try:  # 押してすぐ上 (高) か下 (低) に動くよう、フラグを書いた後に一覧を並べ直す。並べ直せなくてもフラグは残す
            from coord import sort_todo
            with file_lock(STATE):
                st = read_json(STATE, {})
                st['todo'] = sort_todo(st.get('todo') or [])
                write_json_atomic(STATE, st)
        except Exception as e:  # noqa: BLE001
            log_line(f'優先度の後の並べ直しに失敗した: {e!r}')
        return self._json(200, {'ok': True})

    def _act(self, data):
        # 一覧のチケットの acts に載っている操作だけを行う。copy = ファイルの内容をクリップボードへ、tell = 担当に決まった文を送る
        st = read_json(STATE, {})
        t = next((x for x in st.get('todo', []) + coord_hold.held_items(st) if x.get('id') == data.get('id')), None)
        acts = (t or {}).get('acts') or []
        i = data.get('i')
        if not isinstance(i, int) or not 0 <= i < len(acts): return self._json(403, {'error': '一覧に載っていない操作'})
        a = acts[i]
        if a.get('kind') == 'copy':
            path = a.get('path', '')
            if not os.path.isfile(path): return self._json(404, {'error': f'ファイルが無い: {path}'})
            with open(path, 'rb') as f: ok, err = machine.copy_to_clipboard(f.read())
            return self._json(200 if ok else 500, {'ok': ok, 'done': 'クリップボードに入れた', 'error': None if ok else err})
        if a.get('kind') == 'tell':
            coord = os.path.join(os.path.dirname(HERE), 'coord.py')
            # coord.py send の中のチャット送信は 120 秒まで待つ。それより短く切ると、届いたのに失敗と出て二重に送られる
            r = subprocess.run([sys.executable, coord, 'send', a.get('child', ''), '--text', a.get('text', '')], capture_output=True, text=True, timeout=150)
            ok = r.returncode == 0  # 届いたかは終わりの値で見る (coord.py send は届けば 0 で終わる。出力の形は実行環境ごとに違う)
            return self._json(200 if ok else 500, {'ok': ok, 'done': '伝えた', 'error': None if ok else (r.stderr or r.stdout)[-300:]})
        return self._json(400, {'error': '知らない操作'})

    @staticmethod
    def _fresh_url(path):
        """ローカルのファイルは更新時刻を ?v= に付けた file:// にする。http(s) は「|as=…」などの引き渡しの指定を外した URL (開き直しで取り直す)"""
        if path.startswith('http'):
            return path.split('|', 1)[0]
        try:
            return f'file://{path}?v={int(os.path.getmtime(path))}'
        except OSError:
            return 'file://' + path

    def _open_browser_view(self, wt, path, login_from=None):
        # 開く先の探し方・作り方・本人の画面の移し方は実行環境のレイヤー (runtime.open_url_view)。
        # 前から開いていたページは前の版のまま残るので、更新時刻を付けた URL で開き直してから前に出す
        # (押すと前の版が出て、本人が古い版を見てコメントし、担当が要らない作り直しを始めかける)
        res = runtime.open_url_view(load_config(), wt, path, opens_without_login(path), url=self._fresh_url(path),
                                    **({'login_from': login_from} if login_from else {}))
        if 'moved' not in res:
            return self._json(500, {'ok': False, 'error': res.get('error'), 'timing': res.get('timing')})
        log_line(f"開く: {path[:80]} の worktree へ {res['moved']}")
        if res['moved'] != 'activate':
            # 移ったかはインターフェースが返す moved だけで見る (実行環境によっては本人の画面の今の場所を読めない)。activate が失敗したら窓口へ (本人の画面を動かして確認しない)
            threading.Thread(target=notify_coordinator, daemon=True, args=('OPEN-NOT-MOVED', f"本人が開くボタンを押したが、{runtime.cmd('worktree_activate', sel=res['sel'])} が失敗した。"
                             f"{runtime.word('handed_place')} {path[:120]} は開いたが、本人の画面がその worktree へ移っていないかもしれない。server.log の「開く:」の行を見る")).start()
        if res.get('reload_error'):
            log_line(f"開き直せなかった {path[:80]} ({res.get('how')}): {str(res.get('reload_error'))[:120]}")
        return self._json(200 if res['ok'] else 500, {'ok': res['ok'], 'how': res['how'], 'url': res['url'], 'error': res['error'], 'lost': bool(res.get('lost')), 'timing': res.get('timing')})

    def _thread_say(self, data):
        """質問もトピックも開いていないスレッドに本人が書く。残して窓口に THREAD-SAY で送る"""
        tid, text = str(data.get('thread') or ''), str(data.get('text') or '').strip()
        th = threads_cached(force=True).get(tid)
        if not th or not text:
            return self._json(400, {'error': 'スレッドか文が無い'})
        coord_threads.say(tid, text)
        THREADS_CACHE['at'] = 0
        body = (f"本人がスレッド「{th['title']}」({tid}、{th['status']}・担当 {th['child'] or '—'}) に書いた (原文): {text}\n"
                f"内容は coord.py threads show {tid}。担当へ渡すなら send に本人の言葉として載せる。返事は窓口のチャットで、返事に {tid} を書くと同じスレッドの流れに入る")
        threading.Thread(target=notify_coordinator, daemon=True, args=(f'THREAD-SAY {tid}', body)).start()
        return self._json(200, {'ok': True})

    def _chat_flag(self, data):
        """本人が返事の差し戻しのボタンを押した (coord_chat_flags)。本人の文と返事は、画面から来た値でなくサーバーの記録から引く
        (画面が古いままでも、押した時点の返事の全文を窓口へ渡す)。押した後の一言も同じ道で来る (スマホの中継は押した行の id を返さないため)"""
        where, kind, note = str(data.get('where') or 'chat'), str(data.get('kind') or ''), str(data.get('note') or '')
        origin = 'phone' if data.get('from') == 'phone' else 'pc'
        if where == 'item':
            st = read_json(STATE, {})
            iid = str(data.get('item_id') or '')
            t = next((x for k in ('todo', coord_common.TODO_WAITING, 'questions') for x in st.get(k) or [] if isinstance(x, dict) and x.get('id') == iid), None)
            late = coord_press.flag_late(data, st)
            was = coord_press.seen_item(data.get('press_seen')) if late else {}  # 押した時に見ていた返事を渡す
            t = t or was
            reply = was.get('reply') or (t or {}).get('reply')
            if not reply:
                coord_press.note_failed(self.path, 404, '返事の付いたチケットが無い', data)
                return self._json(404, {'error': '返事の付いたチケットが無い'})
            answers = read_json(ANSWERS, [])
            said = next((a.get('note') for a in reversed(answers) if a.get('question_id') == iid and str(a.get('note') or '').strip()), '')
            args = dict(item_id=iid, title=t.get('title') or '', said=said, reply=reply, asked=coord_chat_flags.owed_comments(iid, answers, coord_chat_flags.merged(coord_chat_flags.read_rows()).values()))
        else:
            pair_at = str(data.get('pair_at') or '')
            p = next((x for x in coord_chat.view()['pairs'] if x.get('at') == pair_at), None)
            if not p:
                return self._json(404, {'error': f'{pair_at} の組が無い'})
            late = None
            args = dict(pair_at=pair_at, said=p.get('said') or '', reply=p.get('reply'), reply_at=p.get('reply_at'))
        try:
            flag, how = coord_chat_flags.add(kind, where, note=note, origin=origin, press=data.get('press'), **args)
        except ValueError as e:
            return self._json(400, {'error': str(e)})
        lowered = False
        if where == 'item' and how != 'dup':
            try:  # 答え直すまで本人の一覧から下げる。下げられなくても、差し戻しは窓口へ届ける
                with file_lock(STATE):
                    st = read_json(STATE, {})
                    lowered = coord_chat_flags.lower_item(st, flag, read_json(ANSWERS, []))
                    if lowered:
                        write_json_atomic(STATE, st)
                        log_line(f"一覧から下げた (差し戻し {flag['id']}): {flag['item_id']}")
            except Exception as e:  # noqa: BLE001
                lowered = False
                log_line(f"差し戻したチケットを一覧から下げられなかった ({flag['id']}): {e!r}")
        if how == 'new':
            msg = coord_chat_flags.notice({**flag, 'lowered': lowered})
            if late:
                msg = (msg[0], f'{msg[1]}\n{coord_press.LATE[late]}。上の返事は、本人が見ていた物。今の返事がもう答えになっているかを見て、合わせる')
        elif how == 'note':
            msg = coord_chat_flags.note_notice(flag, note.strip())
        else:
            msg = None
        if msg:
            threading.Thread(target=notify_coordinator, daemon=True, args=msg).start()
            log_line(f"差し戻し {flag['id']} ({how}・{origin}) を窓口へ通知した")
        return self._json(200, {'ok': True, 'id': flag['id'], 'how': how, 'lowered': lowered})

    def _zoom(self, data):
        """画像を実行環境のウィンドウいっぱいに出す (インターフェース runtime.show_images)。出せなければ、ページが自分の中で広げる"""
        found = clean_frames(data) if runtime.image_window(self.headers.get('User-Agent', '')) else None
        if not found:
            return self._json(400, {'ok': False})
        frames, at, item = found
        ok = runtime.show_images(f'http://127.0.0.1:{self.server.server_address[1]}', frames, at, item, os.path.join(DASH, 'zoom-notes'))
        return self._json(200 if ok else 503, {'ok': ok})

    POST_ACTIONS = {'/api/media-error': '_media_error', '/api/zoom': '_zoom', '/api/open': '_open_view', '/api/reveal': '_reveal', '/api/lower': '_lower', '/api/priority': '_priority', '/api/act': '_act', '/api/topics/decide': '_topic_decide', '/api/topics/comment': '_topic_comment', '/api/threads/say': '_thread_say', '/api/chat/flag': '_chat_flag'}

    def do_POST(self):
        THREADS_CACHE['at'] = 0  # 答え・ボタン・書いた文は、次のスレッドの取り直しで出す
        action = self.POST_ACTIONS.get(self.path)
        if action:
            try:
                data = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
                if action == '_open_view':
                    self._open_req = data if isinstance(data, dict) else None
                    self._open_started = time.time()
                return getattr(self, action)(data)
            except Exception as e: return self._json(400, {'error': str(e)})
        if self.path != '/api/answer': return self._json(404, {'error': 'not found'})
        n = int(self.headers.get('Content-Length', 0))
        try: data = json.loads(self.rfile.read(n))
        except Exception:
            coord_press.note_failed(self.path, 400, 'bad json', None)
            return self._json(400, {'error': 'bad json'})
        if not data.get('question_id') or not (data.get('choices') or data.get('note', '').strip()):
            coord_press.note_failed(self.path, 400, '選択か記述が無い', data)
            return self._json(400, {'error': '選択か記述のどちらかが要ります'})
        entry = {'question_id': data['question_id'], 'choices': data.get('choices', []), 'note': data.get('note', ''),
                 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'processed_at': None}
        if data.get('press'):
            entry['press'], entry['pressed_at'] = str(data['press'])[:64], str(data.get('pressed_at') or '')[:19]
        if entry['note'].strip():
            # コメントの時の本文の指紋。窓口が本文を作り直さずに返事の欄だけで一覧へ戻すのを、窓口のスクリプトが止めるのに使う
            try:
                st = read_json(STATE, {})
                item = next((t for k in ('todo', 'questions', 'todo_waiting', 'todo_drafts') for t in st.get(k, []) if isinstance(t, dict) and t.get('id') == entry['question_id']), None)
                if item:
                    entry['body_hash'] = coord_common.item_body_hash(item)
            except Exception as e:  # noqa: BLE001  指紋が取れなくても答えは落とさない
                log_line(f'コメントの時の本文の指紋が取れなかった: {e!r}')
        with file_lock(ANSWERS):  # coord.py answers done と重ならないように
            answers = read_json(ANSWERS, [])
            if coord_press.taken(answers, entry.get('press')):  # 書いた後に返事だけが切れて、画面が送り直した
                return self._json(200, {'ok': True, 'dup': True})
            st = read_json(STATE, {})
            # 画面の読み直しは間が空くので、差し替えの前の内容を見て押した答えが届く。断らずに受け取り、選択だけを分けて残す
            replaced = not data.get('press_seen') and replaced_at(data['question_id']) not in (None, data.get('seen') or '')
            why = 'changed' if replaced else coord_press.late_reason(data, st, answers)
            if why:
                entry.update(coord_press.late_entry(why, data, st))
                was = coord_press.seen_item(data.get('press_seen'))
                if was and entry.get('body_hash'):  # 本文の指紋も、本人が見ていた内容で付ける
                    entry['body_hash'] = coord_common.item_body_hash(was)
                log_line(f"替わる前の内容への答えとして受け取った ({why}): {entry['question_id']}")
            else:
                entry.update(coord_press.no_commit(data, st))
            answers.append(entry)
            write_json_atomic(ANSWERS, answers)
            idx = len(answers) - 1
        moved = None
        try:  # 球を AI の側へ返したコメントなら、チケットを「あなたがやること」から外す (窓口が返事を書くと戻る)。保留の宣言なら保留の画面へ
            with file_lock(STATE):
                st = read_json(STATE, {})
                twins = [] if entry.get('late') else coord_common.close_answered_twins(st, entry['question_id'], entry['at'])  # 同じ質問の複製も一緒に一覧から外す
                if twins:
                    write_json_atomic(STATE, st)
                    log_line(f"複製を閉じた ({entry['question_id']} に答えがあった): {' '.join(twins)}")
                moved = coord_hold.take_answer(st, entry)
                if moved:
                    write_json_atomic(STATE, st)
                    log_line(f"保留 ({moved}): {entry['question_id']}")
                if moved not in ('held', 'deferred') and coord_common.hide_while_ai_works(st, entry, entry['at']):
                    write_json_atomic(STATE, st)
                    log_line(f"一覧から外した (本人のコメントで AI の側の作業に戻った): {entry['question_id']}")
        except Exception as e:  # noqa: BLE001  外せなくても答えは落とさない
            log_line(f'一覧から外せなかった: {e!r}')
        try:  # 本人が下げて畳んだチケットに答え・コメントしたら畳みを外す (本人が触った = 見たい。本人の注意力に頼らない)
            if coord_common.unfold_lowered(entry['question_id'], f"本人が {entry['at']} に答え・コメントした", path=LOWERED):
                log_line(f"畳みを外した (下げたチケットに本人がコメントした): {entry['question_id']}")
        except Exception as e:  # noqa: BLE001  外せなくても答えは落とさない
            log_line(f'畳みを外せなかった: {e!r}')
        threading.Thread(target=notify_answer, args=(idx, entry, moved in ('held', 'deferred')), daemon=True).start()
        return self._json(200, {'ok': True})

_READ_CACHE = {}
_READ_LOCKS = {}  # ファイルの道 → 読み直しのロック
_READ_LOCKS_GUARD = threading.Lock()


def read_json_unchanged(path, default):
    """/api/state だけが使う読み方: ファイルの更新時刻と大きさが前と同じなら、前に読んだ物をそのまま返す。
    記録のファイルは数 MB あり、画面・スマホ・監視の要求ごとに読み直すと負荷の高い時にサーバーが詰まる。
    返した物は書き換えない所 (/api/state の組み立ては state と answers を書き換えない。test_server_read_cache) だけで使う。
    書き手は一時ファイルを入れ替えて書くので、書けば更新時刻が変わる。
    書き直しの直後に要求が重なっても、読み直しは 1 回だけにする (それぞれが読むと、画面の数だけ遅くなる)。待った側もファイルの更新時刻を見直すので、
    答えが書かれた後に来た要求に、書かれる前の物は返さない"""
    def key_now():
        st = os.stat(path)
        return st.st_ino, st.st_mtime_ns, st.st_size
    try:
        hit, key = _READ_CACHE.get(path), key_now()
        if hit and hit[0] == key:
            return hit[1]
        with _READ_LOCKS_GUARD:
            lock = _READ_LOCKS.setdefault(path, threading.Lock())
        with lock:
            hit, key = _READ_CACHE.get(path), key_now()
            if hit and hit[0] == key:
                return hit[1]
            value = coord_closed.load(path, shared=True)  # 書き換えない読み手だけなので、閉じたチケットは前に読んだ物を使い回す
            _READ_CACHE[path] = (key, value)
            return value
    except OSError:
        return default


def pinned_checks():
    """どのレイヤーのアダプターにもある登録の並び ITEM_PINNED (チケット → 一覧の先頭に置くか) をつないだ一覧。無ければ空"""
    out = []
    for kind in layers.KINDS:
        m = layers.impl(kind)
        out += list(getattr(m, 'ITEM_PINNED', None) or ()) if m else []
    return out


def pinned(item, checks=None):
    """チケットを一覧の先頭に置くか。1 つのレイヤーの判定が落ちても、ほかの判定と一覧は続ける"""
    for f in pinned_checks() if checks is None else checks:
        try:
            if f(item):
                return True
        except Exception as e:  # noqa: BLE001
            log_line(f'先頭に置く判定 {getattr(f, "__name__", f)} が失敗した: {e!r}'[:300])
    return False


THREADS_CACHE = {'at': 0, 'at_str': '', 'value': {}}
THREADS_TTL_S = 8  # 一覧を開いている間は 10 秒ごとに取り直す。そのたびに全部のフォルダを読み直さない
THREADS_LOCK = threading.Lock()


def threads_cached(force=False):
    with THREADS_LOCK:
        if force or time.time() - THREADS_CACHE['at'] > THREADS_TTL_S:
            THREADS_CACHE['value'] = coord_threads.build(load_config() or {})
            THREADS_CACHE['at'], THREADS_CACHE['at_str'] = time.time(), time.strftime('%Y-%m-%d %H:%M:%S')
        return THREADS_CACHE['value']


def replaced_at(item_id):
    """一覧のチケットを、担当の下書きの内容に差し替えた時刻。差し替えていなければ空、一覧に無ければ None"""
    item = next((t for t in read_json(STATE, {}).get('todo') or [] if isinstance(t, dict) and t.get('id') == item_id), None)
    return str(item.get('replaced_at') or '') if item else None


def tell_stale_siblings(entry):
    """本人が「済んだ」を押した件の、同じ担当・同じ件のほかの開いたチケットを、古いかもしれないと担当へ通知する (止めない・一覧から消さない)"""
    if '済んだ' not in (entry.get('choices') or []):
        return None
    state = read_json(STATE, {})
    try:
        cfg = load_config()
        thread_of = lambda i: coord_threads.thread_of_item(cfg, i, state=state)  # noqa: E731
        siblings = coord_common.stale_siblings(state, entry['question_id'], thread_of)
    except Exception as e:  # noqa: BLE001  スレッドが引けなければ id の頭の語だけで見る
        log_line(f'スレッドを引けなかった: {e!r}')
        siblings = coord_common.stale_siblings(state, entry['question_id'])
    if not siblings:
        return None
    item = coord_common.item_places(state).get(entry['question_id'], (None, {}))[1] or next((t for t in state.get('questions') or [] if t.get('id') == entry['question_id']), {})
    child = item.get('child') or item.get('task')
    r = subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), 'coord.py'), 'send', child, '--queue', '--text',
                        coord_common.stale_notice_text(entry['question_id'], siblings)], capture_output=True, text=True, timeout=150)
    log_line(f"済んだ {entry['question_id']} の同じ件 {len(siblings)} 件を {child} へ通知した: {(r.stdout or r.stderr).strip()[-160:]}")
    return siblings


def notify_answer(idx, entry, held=False):
    """窓口へ ANSWER を 1 件ずつすぐ送る (まとめない。まとめると本人の答えが届くのが遅れる)。
    選択肢だけの答えで担当と how がある question は、通知した後に窓口のスクリプトが担当へ渡す"""
    child, item = None, {}
    try:
        state = read_json(STATE, {})
        # 待ち (todo_waiting) も探す。コメントを受けた直後に hide_while_ai_works がチケットを待ちへ移すので、todo と questions だけでは
        # 見つからず、窓口のスクリプトが渡せるコメントを窓口へ回してしまう
        item = next((t for k in ('todo', 'questions', coord_common.TODO_WAITING) for t in state.get(k, []) if t.get('id') == entry['question_id']), {})
        # 保留は担当へ選択として渡さない。窓口が担当とタスクを止める
        child = None if held else auto_relay_child(item, entry, load_config().get('children'), coord_ask_gates.coordinator_moments(item) if item else [])
    except Exception as e:  # noqa: BLE001  判定に失敗したら窓口が今どおり処理する
        log_line(f'窓口のスクリプトが渡すかの判定に失敗: {e!r}')
    try:
        tell_stale_siblings(entry)
    except Exception as e:  # noqa: BLE001  通知できなくても答えは落とさない
        log_line(f'済んだの同じ件を通知できなかった: {e!r}')
    try:
        coord_flow.record_answer(idx, entry, item, child, load_config().get('children'))
    except Exception as e:  # noqa: BLE001  記録に失敗しても inbox へは通知する (回答を落とさない)
        log_line(f'回答 answers[{idx}] を受付の記録に書けなかった: {e!r}')
    body = f"answers[{idx}] {entry['at']}\n選択: {' / '.join(entry['choices']) or '-'}\n記述: {entry['note'] or '-'}\n処理したら coord.py answers done {idx}"
    more = coord_press.late_note(idx, entry, read_json(STATE, {})) or coord_press.no_commit_note(entry)
    if more:
        body += '\n' + more
    if held:
        body += f"\n窓口のスクリプトがチケットを保留の画面へ移した (閉じなくてよい)。窓口は担当とタスク・要求を保留にする。保留の意味でなければ coord.py todo unhold {entry['question_id']}"
    if not child:
        notify_coordinator(f"ANSWER {entry['question_id']}", body)
        return
    # 窓口のスクリプトが渡す答えは窓口の作業列 (ANSWER の通知) に積まない。渡せなかったときだけ今どおり窓口へ (二重に渡さない)
    r = subprocess.run([sys.executable, os.path.join(os.path.dirname(HERE), 'coord.py'), 'relay-auto', str(idx)], capture_output=True, text=True, timeout=180)
    log_line(f"窓口のスクリプトが answers[{idx}] を {child} へ渡した結果: {(r.stdout or r.stderr).strip()[-200:]}")
    relayed = r.returncode == 0 and _last_json(r.stdout).get('relayed') is True
    if relayed:
        # 担当へ直接渡した答えも、窓口のまとめに 1 行残す (残さないと、窓口が答えを見ずに「まだ選んでいない」と返す)
        try:
            coord_common.digest_add(f"ANSWER-RELAYED {entry['question_id']}", f"answers[{idx}] {entry['at']} 選択: {' / '.join(entry['choices']) or '-'} を窓口のスクリプトが {child} へ渡した")
        except Exception as e:  # noqa: BLE001
            log_line(f'まとめに書けなかった: {e!r}')
    if not relayed:
        notify_coordinator(f"ANSWER {entry['question_id']}", f"窓口のスクリプトが {child} へ渡せなかった ({(r.stdout or r.stderr).strip()[-120:]})。窓口が渡す\n{body}")


def _last_json(out):
    """コマンドの出力の最後の行を JSON として読む (coord.py relay-auto は最後の行に結果の JSON を出す)。読めなければ空"""
    lines = (out or '').strip().splitlines()
    try:
        got = json.loads(lines[-1]) if lines else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def log_line(text):
    # nohup で標準出力は server.log に向いている。止まった理由を次に調査できるよう残す (トレースバック無しで止まると理由が分からない)
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} server.py (pid {os.getpid()}): {text}", flush=True)


# 止める・入れ替わる: どちらも新しい要求を受け取るのをやめ、受け取った分 (答えの書き込みの途中など) を終えてから動く。
# 入れ替わる (swap) は、同じプロセスのまま新しいコードで始め直す。待ち受けは開いたままなので、間に来た要求は断られずに待つ。
# 新しい方と古い方が並んで動く時が無いので、state.json を同時に書くこともない
SWAP_FD = 'COORD_SERVER_FD'
SWAP_ENV = os.path.join(HERE, 'server-swap.json')  # restart.sh が書く、始め直すときの環境変数と python の場所
SWAP_READY = os.path.join(HERE, 'server.swap')     # 入れ替われるサーバーの pid と、用意ができた時刻
DRAIN_S = 4        # 受け取った要求を終えるのを待つ上限 (restart.sh の stop_pid は 5 秒で強制終了する)
NOTIFY_WAIT_S = 15  # 入れ替わる前に、窓口・担当への通知を終えるのを待つ上限 (この間も画面には答える)
LEAVING = {'how': None}


def busy_threads(name):
    """名前に name を含む、動いているスレッド (要求の処理は process_request_thread、通知は notify_…)"""
    return [t for t in threading.enumerate() if t is not threading.current_thread() and name in t.name]


def wait_threads(name, limit):
    end = time.time() + limit
    while busy_threads(name) and time.time() < end:
        time.sleep(0.02)
    return not busy_threads(name)


def leave_on_signal(sig, frame):
    """SIGTERM・SIGINT は止まる、SIGUSR2 は入れ替わる (SIGHUP は nohup の起動で無視させている)。受け取りをやめるのは別のスレッドで頼む (serve_forever は主のスレッドで動いている)"""
    how = 'swap' if sig == signal.SIGUSR2 else 'stop'
    log_line(f"シグナル {signal.Signals(sig).name} を受けて{'入れ替わる' if how == 'swap' else '止まる'} (親 pid {os.getppid()})")
    if LEAVING['how'] == 'stop':
        return
    LEAVING['how'] = how

    def close():
        if how == 'swap':
            wait_threads('notify_', NOTIFY_WAIT_S)
        server.shutdown()
    threading.Thread(target=close, daemon=True).start()


def swap(listening):
    """同じ pid のまま、新しいコードで始め直す。待ち受けのソケットを開いたまま渡す"""
    want = read_json(SWAP_ENV, {})
    os.set_inheritable(listening.fileno(), True)
    env = {**os.environ, **{k: str(v) for k, v in (want.get('env') or {}).items()}, SWAP_FD: str(listening.fileno())}
    py = want.get('py') or sys.executable
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(py, [py, 'server.py', *sys.argv[1:]], env)


SYNC_STALE_S = 5 * 60
SYNC_RESTARTS_PER_HOUR = 3
# PC が混んでいる時は、監視 (sync_live.py) の書き込みも restart.sh も遅れる。負荷が高いと restart.sh sync が 120 秒で終わらず
# TimeoutExpired を出す。混んでいる時は、書かない時間をもう少し待ってから起動し直し、restart.sh の待ちも延ばす
SYNC_BUSY_STALE_S = 15 * 60
SYNC_RESTART_TIMEOUT_S = 120
SYNC_BUSY_RESTART_TIMEOUT_S = 300


def live_age_s(now_s=None):
    """監視 (sync_live.py) が live.json を書いてからの秒。無ければ None"""
    try:
        return int((now_s or time.time()) - os.path.getmtime(LIVE))
    except OSError:
        return None


def note_sync_stack(wait_s=1.0):
    """書かなくなった監視が、どの処理で待っているか (全部のスレッドのスタック) を sync_live.log に残す。止める前に呼ぶ。残せなくても起動し直しは続ける"""
    try:
        with open(os.path.join(coord_common.DASH, 'sync_live.pid'), encoding='utf-8') as f:
            pid = int(f.read().strip())
        cmd = subprocess.run(['ps', '-o', 'command=', '-p', str(pid)], capture_output=True, text=True, timeout=10).stdout
        if 'sync_live.py' not in cmd:
            return False
        with open(os.path.join(coord_common.DASH, 'sync_live.log'), 'a', encoding='utf-8') as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 監視 (pid {pid}) が {live_age_s()} 秒書いていない。起動し直す前のスタック:\n")
        os.kill(pid, signal.SIGUSR1)
        time.sleep(wait_s)  # 書き終わるのを待ってから止める
        return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def restart_sync(timeout=SYNC_RESTART_TIMEOUT_S):
    """restart.sh sync を流す。時間切れは例外で落とさず、終わらなかったと返す"""
    note_sync_stack()
    try:
        r = subprocess.run([os.path.join(os.path.dirname(HERE), 'restart.sh'), 'sync'], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f'restart.sh sync が {timeout} 秒で終わらなかった'
    return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]


def watch_sync(state, now_s, age=live_age_s, restart=restart_sync, notify=notify_coordinator, busy=coord_common.machine_busy):
    """監視が 5 分書かなければ再起動し、窓口へ通知する。監視が server.py を監視、server.py が監視を監視する。
    両方が SIGTERM で落ちると、live.json が古いまま誰も気づかない (restart.sh を常駐の仕組みに載せても、
    固まって書かなくなった監視は常駐の仕組みが再起動しない)"""
    a = age(now_s)
    is_busy, load1 = busy()
    if a is None or a < (SYNC_BUSY_STALE_S if is_busy else SYNC_STALE_S):
        if state.get('down_since'):
            notify('SYNC-BACK', f"監視 (sync_live.py) が戻った。{state['down_since']} から止まっていた")
        state.pop('down_since', None)
        return None
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    state.setdefault('down_since', time.strftime('%m-%d %H:%M', time.localtime(now_s - a)))
    recent = [t for t in state.get('restarts', []) if now_s - t < 3600]
    if len(recent) >= SYNC_RESTARTS_PER_HOUR:
        if not state.get('gave_up'):
            state['gave_up'] = True
            notify('SYNC-DOWN', f"{stamp} 監視 (sync_live.py) が {a // 60} 分 live.json を書いていない。1 時間に {len(recent)} 回再起動しても戻らないので止めた。"
                                f"担当の状態・本人のコメントの渡し・通知が全部止まっている。dashboard/sync_live.log を見る")
        return 'gave_up'
    done, out = restart(timeout=SYNC_BUSY_RESTART_TIMEOUT_S if is_busy else SYNC_RESTART_TIMEOUT_S)
    recent.append(now_s)
    state['restarts'], state['gave_up'] = recent, False
    busy_note = f" ({machine.word('machine')} の 1 分平均 {load1:.0f}。混んでいるので {SYNC_BUSY_STALE_S // 60} 分待った)" if is_busy else ''
    notify('SYNC-DOWN', f"{stamp} 監視 (sync_live.py) が {a // 60} 分 live.json を書いていなかったので restart.sh sync で{'起動し直した' if done else '起動し直そうとしたが失敗した'}{busy_note}: {out}")
    return 'restarted' if done else 'failed'


def sync_watch_loop():
    state = {}
    while True:
        time.sleep(60)
        try:
            watch_sync(state, time.time())
        except Exception as e:  # noqa: BLE001  監視の監視で server を落とさない
            log_line(f'sync watch error {e!r}')
        # 要求に答えて大きなファイルを読んだ後の空きのメモリを、1 分ごとに PC へ返す (返さないと、PC がメモリの逼迫を通知するまで溜め続ける)
        machine.release_free_memory()


if __name__ == '__main__' and sys.argv[1:] == ['--check']:
    # 入れ替わる前の確認: 新しいコードを読み込み、一覧を 1 回組み立てる (待ち受けない・書かない)。落ちれば古い方を動かしたままにする
    state_view(read_json(STATE, {}), read_json(ANSWERS, []), read_json(coord_requests.REQUESTS, {}), read_json(coord_requests.QUIET_FILE, {}))
    print('SERVER_CHECK_OK')
elif __name__ == '__main__':
    os.environ['COORD_AUTO_SEND'] = '1'  # この処理から呼ぶ coord.py send は自動の送り (窓口の返事に数えない)
    threading.Thread(target=sync_watch_loop, daemon=True).start()
    threading.Thread(target=runtime.start_images, daemon=True).start()
    faulthandler.enable(file=sys.stderr)  # Python 自体が落ちたときのスタックを server.log に残す
    # SIGUSR1 で全部のスレッドのスタックを server.log に出す (落ちない)。受ける処理が無いと、固まりを調査しようとして送った
    # SIGUSR1 で終わりの値 30 で落ちる
    faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)
    atexit.register(log_line, '終わった')
    port = int(sys.argv[1]) if len(sys.argv) > 1 else load_config()['port']
    with open(os.path.join(HERE, 'server.pid'), 'w') as f: f.write(str(os.getpid()))
    fd = os.environ.pop(SWAP_FD, None)
    server = QuietDisconnectServer(('127.0.0.1', port), Handler, fd=int(fd) if fd else None)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGUSR2):
        signal.signal(sig, leave_on_signal)
    # 待ち受けたポートの番号 (0 を渡したときは OS が選んだ番号) を、ログの行と dashboard/server.port (番号だけの 1 行) に書く
    port = server.server_address[1]
    with open(os.path.join(HERE, 'server.port.tmp'), 'w') as f: f.write(f'{port}\n')
    os.replace(os.path.join(HERE, 'server.port.tmp'), os.path.join(HERE, 'server.port'))
    log_line(f"{'入れ替わった' if fd else '起動した'} (port {port})")
    write_json_atomic(SWAP_READY, {'pid': os.getpid(), 'at': time.time()})
    # restart.sh を通らない起動 (落ちたのを常駐の仕組みが再起動した) なら窓口へ通知する
    threading.Thread(target=coord_common.note_boot, args=('server',), daemon=True).start()
    server.serve_forever(poll_interval=0.1)
    if not wait_threads('process_request', DRAIN_S):
        log_line(f'{DRAIN_S} 秒で終わらない要求を残して進む')
    if LEAVING['how'] == 'swap':
        swap(server.socket)
