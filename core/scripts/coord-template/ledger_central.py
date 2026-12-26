"""作業の記録は、中央の記録 (スキルのフォルダの central/。core/central) が持つ。state.json の ledger・ledger_done は、中央の作業の記録から作ったもの。

作業の記録の 1 行は中央のタスク 1 件 (種類 row)。読む側 (ダッシュボード・監視・フック) は今までどおり state.json の ledger と ledger_done を読む。
書く側も今までどおり state のタスクを書き換え、state.json に書く直前に write_state を通す。write_state は書き換えた後の作業の記録を中央に渡し、
中央が前後の差を取ってタスクに移し (足した・変えた・渡した・閉じた・取り下げた を誰が何時に)、中央から作り直した ledger と ledger_done を
state に入れてから state.json に書く。

中央が守ること (タスクが抜ける・閉じられずに放置される・それに気づけない、を起こさない):
- タスクは消さない。開いたタスクが state から消えたら、中央から戻す (閉じるのは ledger_done へ移すときだけ)
- 閉じたタスクには閉じ方と証拠が要る。窓口が確認した (verified: 何で確認したか) / PR が入った (pr_merged: PR の番号と入った時刻) /
  取り下げ (dropped: 本人の要求に結ばれたタスクは、本人の発言の記録の id (w-…)・本人の答えの位置 (answers[n])・URL・本人のチケットの id。
  結ばれていないタスクは窓口の理由)。満たさなければ閉じずに開いたまま残す
- 本人の要求 (requests.json) も受け取り、要求と結果・要求からタスクと出典への結び付きを表に持つ (requests_sync)。要求は消さない
- 放置 (進める人が動いている証拠が何も無い・見直しの時刻を延ばすだけ・14 日動いていない開いたタスク) を数える: neglect

中央の場所: フォルダ (COORD_LEDGER_HOME > config の ledger_central_home > レイヤーの値 ledger_central_home > ~/.workstreams-central)
の daemon.json と、窓口が中央を呼ぶトークン ledger.token。中央が動いていなければ、スキルのフォルダの中央 (central/) を起動する。
どの作業の記録か (book): config の ledger_book > state.json のフォルダ (dashboard) の場所。
"""
import functools
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import hashlib
import signal
import time

import coord_closed
import layers
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_HOME = os.path.join(os.path.expanduser('~'), '.workstreams-central')
# 中央のコードの、スキルのフォルダ (<スキル>/scripts/coord-template) から見た場所 (<スキル>/central)
CENTRAL_BESIDE = os.path.normpath(os.path.join(HERE, '..', '..', 'central'))
TIMEOUT_S = 120
START_WAIT_S = 30


def node():
    """中央を動かす node の場所 (環境変数 COORD_CENTRAL_NODE > layers.tool('node'))。使う時に読む"""
    return os.environ.get('COORD_CENTRAL_NODE') or layers.tool('node')


class LedgerUnavailable(RuntimeError):
    """中央に作業の記録を渡せなかった。state.json は書かない (書くと中央とずれる)"""


def now_str():
    return time.strftime('%Y-%m-%d %H:%M')


def _config():
    try:
        from coord_common import CONFIG, read_json  # 呼ぶたびに読む (テストが差し替える)
        return read_json(CONFIG, {}) or {}
    except (ImportError, OSError, ValueError):
        return {}


def central_home(config=None):
    """中央のフォルダ。環境変数 COORD_LEDGER_HOME > config の ledger_central_home > レイヤーの値 ledger_central_home > ~/.workstreams-central"""
    env = os.environ.get('COORD_LEDGER_HOME')
    if env:
        return env
    conf = (config if isinstance(config, dict) else _config()).get('ledger_central_home') or layers.value('ledger_central_home')
    return os.path.expanduser(conf) if conf else DEFAULT_HOME


def book_of(dash, config=None):
    """どの作業の記録か。config の ledger_book > dashboard の場所"""
    conf = (config if isinstance(config, dict) else _config()).get('ledger_book')
    return str(conf) if conf else os.path.abspath(dash)


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip()
    except OSError:
        return None


def _connection(home):
    info = _read(os.path.join(home, 'daemon.json'))
    token = _read(os.path.join(home, 'ledger.token'))
    try:
        url = json.loads(info).get('url') if info else None
    except ValueError:
        url = None
    return (url, token) if url and token else None


def _call(conn, method, path, body=None, timeout=TIMEOUT_S):
    url, token = conn
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url + path, data=data, method=method,
                                 headers={'authorization': f'Bearer {token}', **({'content-type': 'application/json'} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return res.status, json.loads(res.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8'))
        except ValueError:
            return e.code, {'ok': False, 'detail': str(e)}


def _alive(conn):
    try:
        status, _ = _call(conn, 'GET', '/api/whoami', timeout=5)
        return status == 200
    except (OSError, ValueError):
        return False


def central_root(config=None):
    """中央のコード。環境変数 COORD_CENTRAL_ROOT > config の ledger_central_root > スキルのフォルダの central/。
    窓口の worktree にコピーしたスクリプト (new-coord.sh・update-coord.sh) からは隣が無いので、config に書く"""
    env = os.environ.get('COORD_CENTRAL_ROOT')
    if env:
        return env
    conf = (config if isinstance(config, dict) else _config()).get('ledger_central_root')
    if conf:
        return os.path.expanduser(conf)
    if os.path.isdir(CENTRAL_BESIDE):
        return CENTRAL_BESIDE
    raise LedgerUnavailable('中央のコードの場所が分からない。config の ledger_central_root か環境変数 COORD_CENTRAL_ROOT にスキルのフォルダの central/ の場所を書く')


CODE_FILE = 'central-code.txt'  # 動いている中央を起動したときのコードの指紋 (フォルダに書く)


_FP_CACHE = {}  # root → (読んだ時刻, 指紋)。同じプロセスで頼むたびに全部を読み直さない
FP_CACHE_S = 30


def code_fingerprint(root):
    """中央のコード (src の .ts と package.json) の指紋。内容が変われば変わる"""
    hit = _FP_CACHE.get(root)
    if hit and time.time() - hit[0] < FP_CACHE_S:
        return hit[1]
    fp = _fingerprint(root)
    _FP_CACHE[root] = (time.time(), fp)
    return fp


def _fingerprint(root):
    h = hashlib.sha1()
    for d, dirs, names in os.walk(os.path.join(root, 'src')):
        dirs[:] = sorted(x for x in dirs if x != 'node_modules')
        for n in sorted(names):
            if n.endswith('.ts'):
                p = os.path.join(d, n)
                h.update(os.path.relpath(p, root).encode())
                with open(p, 'rb') as f:
                    h.update(f.read())
    pkg = os.path.join(root, 'package.json')
    if os.path.exists(pkg):
        with open(pkg, 'rb') as f:
            h.update(f.read())
    return h.hexdigest()


def _stop(home, wait_s=10):
    """フォルダの中央を止める (daemon.json の pid に SIGTERM)。止まったら True"""
    try:
        pid = int(json.loads(_read(os.path.join(home, 'daemon.json')) or '{}').get('pid') or 0)
    except (ValueError, TypeError):
        pid = 0
    if pid <= 0:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    deadline = time.time() + wait_s
    while time.time() < deadline:
        try:  # 自分が起動した中央なら、終わったものを片付ける (片付けないと os.kill(pid, 0) が通り続ける)
            if os.waitpid(pid, os.WNOHANG)[0] == pid:
                return True
        except ChildProcessError:
            pass
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def _stale(home, root):
    """動いている中央が、今のコードより古いコードで起動されたか (指紋の記録が無いのも古いとみなす)"""
    return (_read(os.path.join(home, CODE_FILE)) or '').strip() != code_fingerprint(root)


def _as_unavailable(fn):
    """プログラムが無い・フォルダに書けない (OSError) も、中央が使えないこと (LedgerUnavailable) として伝える"""
    @functools.wraps(fn)
    def inner(*a, **k):
        try:
            return fn(*a, **k)
        except OSError as e:
            raise LedgerUnavailable(f'中央を使えない: {e}') from e
    return inner


@_as_unavailable
def start_central(home, port='4795', exit_with_parent=False, log=None):
    """中央を起動し、待ち受けを始めるまで待つ。起動したプロセスを返す。
    同じフォルダで別の中央が先に動いていた (起動した方はロックで止まる) なら、その中央を使い、None を返す"""
    root = central_root()
    os.makedirs(home, exist_ok=True)
    out = open(log or os.path.join(home, 'daemon.log'), 'a')
    args = [node(), os.path.join(root, 'src', 'daemon', 'main.ts'), '--home', home, '--port', str(port)]
    stale_days = layers.value('ledger_stale_days')  # 最後の動きから何日で放置に数えるか (無ければ中央の既定 14 日)
    if stale_days:
        args += ['--stale-days', str(stale_days)]
    proc = subprocess.Popen(args + (['--exit-with-parent'] if exit_with_parent else []), cwd=root, stdout=out, stderr=out,
                            stdin=subprocess.DEVNULL, start_new_session=not exit_with_parent)
    out.close()
    deadline = time.time() + START_WAIT_S
    while time.time() < deadline:
        info = _read(os.path.join(home, 'daemon.json'))
        conn = _connection(home)
        try:
            pid = json.loads(info).get('pid') if info else None
        except ValueError:
            pid = None
        if conn and pid == proc.pid and _alive(conn):
            with open(os.path.join(home, CODE_FILE), 'w') as f:
                f.write(code_fingerprint(root))
            return proc
        if proc.poll() is not None:
            if conn and _alive(conn):
                return None
            raise LedgerUnavailable(f'中央を起動できなかった (終了コード {proc.returncode})。{home}/daemon.log を見る')
        time.sleep(0.05)
    proc.terminate()
    raise LedgerUnavailable(f'中央が {START_WAIT_S} 秒で待ち受けを始めなかった。{home}/daemon.log を見る')


@_as_unavailable
def connection(config=None):
    """中央への接続 (url, token)。動いていなければ起動する"""
    home = central_home(config)
    conn = _connection(home)
    if conn and _alive(conn):
        # 中央のコードが変わっていたら、起動し直す (古いコードのまま動き続けると、新しい決まり (親子など) が記録されない)
        try:
            stale = _stale(home, central_root(config))
        except LedgerUnavailable:
            stale = False
        if not stale or not _stop(home):
            return conn
    # 動いていなければ起動する。ポートは環境変数 COORD_LEDGER_PORT > config の ledger_central_port > 4795
    conf = config if isinstance(config, dict) else _config()
    start_central(home, port=os.environ.get('COORD_LEDGER_PORT') or str(conf.get('ledger_central_port') or '4795'))
    conn = _connection(home)
    if not conn:
        raise LedgerUnavailable(f'中央の場所かトークンが無い ({home})')
    return conn


def _request(method, path, body=None, config=None):
    conn = connection(config)
    try:
        return _call(conn, method, path, body)
    except (OSError, ValueError) as e:
        raise LedgerUnavailable(f'中央に届かなかった ({conn[0]}{path}): {e!r}') from e


def _incoming(state):
    s = state if isinstance(state, dict) else {}
    return {'hasLedger': 'ledger' in s, 'ledger': s.get('ledger'), 'hasDone': 'ledger_done' in s, 'ledgerDone': s.get('ledger_done')}


OWNER_ITEM_KEYS = ('todo', 'questions', 'todo_waiting', 'todo_drafts')


def owner_items(state):
    """本人のチケットの id (一覧・質問・待ち・下書き)。取り下げの出典に使える"""
    s = state if isinstance(state, dict) else {}
    got = {t.get('id') for k in OWNER_ITEM_KEYS if k != coord_closed.KEY for t in s.get(k) or [] if isinstance(t, dict)} | coord_closed.ids(s)
    return sorted(str(i) for i in got if i is not None)


def _apply(state, body):
    if not isinstance(state, dict):
        return
    if body.get('setLedger'):
        state['ledger'] = body.get('ledger') or {}
    if body.get('setDone'):
        state['ledger_done'] = body.get('ledgerDone') or []


def write_state(path, state, actor, write, read, need_ledger=True):
    """作業の記録を中央に渡して state.json を書く (_write_state)。中央が使えないとき、need_ledger なら LedgerUnavailable を投げて何も書かない。
    need_ledger でなければ、作業の記録は今の state.json のまま、ほかの欄 (本人の一覧のチケットなど) だけを書く
    (中央が起動できないだけで、本人の答えと一覧の更新まで止めない)"""
    try:
        return _write_state(path, state, actor, write, read)
    except LedgerUnavailable as e:
        if need_ledger or not isinstance(state, dict):
            raise
        before = read(path, None) or {}
        lost = False
        for k in ('ledger', 'ledger_done'):
            lost = lost or state.get(k) != before.get(k)
            if k in before:
                state[k] = before[k]
            else:
                state.pop(k, None)
        write(path, state)
        return [f'作業の記録の保存先の中央が使えない ({e})。一覧などは書いた' + ('。作業の記録の書き換えは書いていない (中央が戻ったらやり直す)' if lost else '')]


def _write_state(path, state, actor, write, read):
    """state.json を書く前に作業の記録を中央に渡す。path のキー (file_lock) を握った中で呼ぶ。
    中央が確認した (まだ記録していない) 作業の記録を state に入れて write(path, state) で書き、書けてから中央で確定する
    (書けなければ確定しないので、中央も変わらない)。read(path, default) はキーの中の書き換える前の state.json を読む (初めての取り込み)。
    返す: 中央が受け付けなかった書き換えの文の list"""
    dash = os.path.dirname(os.path.abspath(path))
    config = _config()
    payload = {'book': book_of(dash, config), 'actor': actor, 'at': now_str(), 'incoming': _incoming(state), 'ownerItems': owner_items(state)}
    for _ in range(3):
        status, body = _request('POST', '/api/ledger/prepare', payload, config)
        if status == 409 and body.get('needsImport'):
            payload['previous'] = _incoming(read(path, None) or {})
            status, body = _request('POST', '/api/ledger/prepare', payload, config)
        if status != 200 or not body.get('ok'):
            raise LedgerUnavailable(f"中央が作業の記録を受け取らなかった ({status}): {body.get('detail')}")
        _apply(state, body)
        write(path, state)
        status, done = _request('POST', '/api/ledger/commit', {'token': body.get('token')}, config)
        if status == 200 and done.get('ok'):
            return list(body.get('warns') or [])
        # 確認した後に中央が変わった・中央が起動し直した: 書いた state で確認し直す (書いた内容は中央から作ったもの)
        payload['incoming'] = _incoming(state)
    raise LedgerUnavailable('中央で作業の記録の書き換えを確定できなかった (3 回確認し直した)')


def copy(dash, config=None):
    """中央にある作業の記録のコピー (ledger・ledger_done)。取り込む前なら None"""
    status, body = _request('GET', '/api/ledger/copy?book=' + urllib.parse.quote(book_of(dash, config)), None, config)
    if status != 200 or not body.get('imported'):
        return None
    return {'ledger': body.get('ledger'), 'ledger_done': body.get('ledgerDone')}


# ---- 読むインターフェース ----

def rows(dash, config=None):
    """タスクと、中央のタスクの ID (task)・開いているか (status)・最後の動き (movedAt)・見直しの時刻の設定の回数 (revisitSets)・閉じ方 (closure)"""
    status, body = _request('GET', '/api/ledger/rows?book=' + urllib.parse.quote(book_of(dash, config)), None, config)
    if status != 200:
        raise LedgerUnavailable(f"タスクを読めなかった ({status}): {body.get('detail')}")
    return list(body.get('rows') or [])


def history(dash, row_id, limit=50, config=None):
    """タスクの出来事 (古い順)。[{at, kind, actor, detail}]"""
    q = urllib.parse.urlencode({'book': book_of(dash, config), 'id': row_id, 'limit': limit})
    status, body = _request('GET', '/api/ledger/history?' + q, None, config)
    if status != 200:
        raise LedgerUnavailable(f"タスクの出来事を読めなかった ({status}): {body.get('detail')}")
    return list(body.get('events') or [])


def close_errors(way, evidence, items=(), config=None, requested=True):
    """その閉じ方と証拠でタスクを閉じられるか (中央の閉じ方の決まり)。閉じられなければ、足りないことの文の list。
    requested: 本人の要求に結ばれたタスクか (取り下げに本人の出典が要るのは、結ばれたタスクだけ。ほかは窓口の理由で取り下げられる)"""
    status, body = _request('POST', '/api/ledger/check-close', {'way': way, 'evidence': evidence, 'ownerItems': sorted(set(items)), 'requested': bool(requested)}, config)
    if status != 200:
        raise LedgerUnavailable(f"閉じ方の決まりを確認できなかった ({status}): {body.get('detail')}")
    return list(body.get('errors') or [])


# ---- 本人の要求 (出典 → 要求 → タスク → 結果) ----

def requests_sync(dash, requests, actor, config=None):
    """窓口が書こうとしている requests.json を中央に渡し、中央と合わせた形を返す (要求は消さない・結び付きは外さない・閉じた要求の結果は残す)。
    返す: (合わせた requests.json, 警告の文の list)。中央は要求・結果・要求からタスクと出典への結び付きを表に持つ"""
    status, body = _request('POST', '/api/requests/sync', {'book': book_of(dash, config), 'actor': actor, 'requests': requests}, config)
    if status != 200 or not isinstance(body.get('requests'), dict):
        raise LedgerUnavailable(f"中央が要求を受け取らなかった ({status}): {body.get('detail')}")
    return body['requests'], list(body.get('warns') or [])


def requests_copy(dash, config=None):
    """中央にある requests.json のコピー。まだ受け取っていなければ None"""
    status, body = _request('GET', '/api/requests/copy?book=' + urllib.parse.quote(book_of(dash, config)), None, config)
    if status != 200:
        raise LedgerUnavailable(f"要求のコピーを読めなかった ({status}): {body.get('detail')}")
    return body.get('requests')


# ---- 担当がタスクを分けた作業 (step。深さの限りは無い。state.json には入れない) ----

class StepRefused(ValueError):
    """中央が分けた作業の足し・閉じを断った (理由の文を持つ)"""


def steps_add(dash, parent, by, what, at=None, config=None):
    """タスクか開いた作業の下に作業を足す。返す: 足した作業 {id, parent, root, state, by, what, addedAt, …}"""
    status, body = _request('POST', '/api/steps/add', {'book': book_of(dash, config), 'parent': parent, 'by': by, 'what': what,
                                                      'at': at or now_str()}, config)
    if status == 409:
        raise StepRefused(str(body.get('detail') or '断られた'))
    if status != 200 or not isinstance(body.get('step'), dict):
        raise LedgerUnavailable(f"分けた作業を足せなかった ({status}): {body.get('detail')}")
    return body['step']


def steps_close(dash, step_id, state, evidence, by, at=None, config=None):
    """作業を閉じる。state は done (evidence は何で確認したか) か dropped (evidence はやめた理由)"""
    status, body = _request('POST', '/api/steps/close', {'book': book_of(dash, config), 'id': step_id, 'state': state, 'evidence': evidence,
                                                        'by': by, 'at': at or now_str()}, config)
    if status == 409:
        raise StepRefused(str(body.get('detail') or '断られた'))
    if status != 200 or not isinstance(body.get('step'), dict):
        raise LedgerUnavailable(f"分けた作業を閉じられなかった ({status}): {body.get('detail')}")
    return body['step']


def steps_list(dash, roots=None, ids=None, by=None, open_only=False, config=None):
    """分けた作業 (足した順)。roots: 根のタスクの id で絞る / by: 分けた担当で絞る"""
    q = {'book': book_of(dash, config)}
    if roots is not None:
        q['roots'] = ','.join(roots)
    if ids is not None:
        q['ids'] = ','.join(ids)
    if by:
        q['by'] = by
    if open_only:
        q['open'] = '1'
    status, body = _request('GET', '/api/steps/list?' + urllib.parse.urlencode(q), None, config)
    if status != 200:
        raise LedgerUnavailable(f"分けた作業を読めなかった ({status}): {body.get('detail')}")
    return list(body.get('steps') or [])


def steps_counts(dash, roots=None, config=None):
    """根のタスクごとの {open, all}"""
    q = {'book': book_of(dash, config), **({'roots': ','.join(roots)} if roots is not None else {})}
    status, body = _request('GET', '/api/steps/counts?' + urllib.parse.urlencode(q), None, config)
    if status != 200:
        raise LedgerUnavailable(f"分けた作業の数を読めなかった ({status}): {body.get('detail')}")
    return dict(body.get('counts') or {})


def steps_open_if_running(dash, by, config=None):
    """中央が動いていれば、担当 by の開いた作業の id の集合。動いていない・読めなければ None (起動しない。フックが待たないように)"""
    try:
        conn = _connection(central_home(config))
        if not conn or not _alive(conn):
            return None
        q = urllib.parse.urlencode({'book': book_of(dash, config), 'by': by, 'open': '1'})
        status, body = _call(conn, 'GET', '/api/steps/list?' + q)
    except (OSError, ValueError, LedgerUnavailable):
        return None
    return {str(x.get('id')) for x in body.get('steps') or [] if isinstance(x, dict)} if status == 200 else None


# ---- 放置 ----

def neglect(dash, alive_children, shown_items, now, config=None, waiting=None, moved=None):
    """開いたタスクの放置を中央に数えさせる。alive_children: 生きている担当の名前 / shown_items: 本人の一覧に今出ているチケットの id。
    waiting: {タスクの id: 待っているほかの件} / moved: {タスクの id: タスクの文から分かる最後の動きの時刻} (coord_common.row_waits・row_moved)。
    返す: {rows: 放置されているタスク (長い順), summary: state.json の ledger_neglect に書く形, fresh: まだ窓口に通知していないタスク}。
    放置でなくなったタスクは、中央が通知した記録を消す (また放置になれば通知する)"""
    body = {'book': book_of(dash, config), 'alive': sorted(set(alive_children or ())), 'shown': sorted(set(shown_items or ())), 'now': now,
            'waiting': waiting or {}, 'moved': moved or {}}
    status, out = _request('POST', '/api/ledger/neglect', body, config)
    if status != 200:
        raise LedgerUnavailable(f"放置を数えられなかった ({status}): {out.get('detail')}")
    return out


def neglect_told(dash, row_ids, at, config=None):
    _request('POST', '/api/ledger/told', {'book': book_of(dash, config), 'ids': list(row_ids), 'at': at}, config)


# ---- テストの中の中央 ----

_TEST_CENTRAL = {}


def start_test_central():
    """unittest の中で COORD_LEDGER_HOME が無ければ、一時のフォルダと空きポートで中央を 1 つ起動し、終わったら止めて消す。
    子プロセス (テストが起動する coord.py など) も同じ中央を使うよう、環境変数 COORD_LEDGER_HOME にフォルダを書く"""
    if os.environ.get('COORD_LEDGER_HOME') or 'unittest' not in sys.modules or _TEST_CENTRAL:
        return os.environ.get('COORD_LEDGER_HOME')
    try:
        central_root()
    except LedgerUnavailable:
        return None  # 中央のコードが見えないコピー (フックのテストが一時のフォルダにコピーした窓口など) では起動しない。作業の記録を書けば、そこで止まる
    home = tempfile.mkdtemp(prefix='coord-test-central-')
    proc = start_central(home, port='0', exit_with_parent=True)
    _TEST_CENTRAL['proc'] = proc

    def stop():
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(home, True)
    atexit.register(stop)
    os.environ['COORD_LEDGER_HOME'] = home
    return home

