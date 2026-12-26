"""閉じたチケット (state の questions) を、state.json の外の追記だけのファイルに置く。

閉じたチケットは増え続け、state.json の大半を占める。1 件の答えのたびに全部を読み書きしないよう、別のファイルに分ける。

形:
  dashboard/closed-items.<n>.jsonl   1 行に 1 件。["<id>",{チケット}]。同じ id は後の行が勝つ。["<id>",null] は外した印
  state.json の questions            {"closed_in": ファイルの名前, "size": 確定した所までの大きさ, "count": 件数, "kept": [保留などのチケット], "kept_at": [その並びの中の位置]}

書く順: 追記して書き切ってから、state.json を入れ替える。入れ替えで size が進んだ所までが確定で、その後ろの行は誰も読まない。
だから、途中で落ちても、チケットは前の場所に残り、両方に出ることも、どちらからも消えることも無い。
確定していない行が後ろにあるときは、そのファイルには足さず、次の番号のファイルに確定した所だけを写して続ける (何も消さない)。

読む側: load / read_json が返す State は dict で、questions を聞かれた時にだけファイルを読む。
ファイルが無い・短い・途中の行が壊れているときは 0 件と読まず、ClosedUnreadable を投げる。
この誤りは OSError・ValueError ではない (読めなければ空とみなす所に、飲み込ませない)。

分けていない state.json (questions が配列) は、今までどおり動く。分けるのは split、1 つに戻すのは join。
標準のライブラリだけを使う (フックからも読む)。"""
import contextlib
import fcntl
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time

KEY = 'questions'
FILE = re.compile(r'closed-items\.(\d+)\.jsonl')
LOG = 'closed-items-log.jsonl'  # 確定しなかった行と、分けた・戻した記録
KEEP_OLD = 2  # 片付けで残す、前の番号のファイルの数 (state.json を先に読んだ処理が、後から読みに来る)
REWRITE_OVER = 1.5  # ファイルが、今のチケットの分のこの倍を超えたら、夜の整理で詰め直す


class ClosedUnreadable(RuntimeError):
    """閉じたチケットのファイルを読めない。0 件とは読まない"""


def is_header(v):
    return isinstance(v, dict) and isinstance(v.get('closed_in'), str)


def _dumps(row):
    return json.dumps(row, ensure_ascii=False, separators=(',', ':'))


def _line(item_id, row):
    return f'["{item_id}",{"null" if row is None else _dumps(row)}]\n'.encode()


def _plain_id(item_id):
    """行の頭に、そのまま書ける id か (引用符や制御文字のある id のチケットは、state.json の側に置く)"""
    return isinstance(item_id, str) and item_id != '' and json.dumps(item_id, ensure_ascii=False) == f'"{item_id}"'


def _file(path, header):
    name = header['closed_in']
    if not FILE.fullmatch(name):
        raise ClosedUnreadable(f'閉じたチケットのファイルの名前が違う: {name}')
    return os.path.join(os.path.dirname(os.path.abspath(path)), name)


_INDEX = {}  # ファイル → (inode, 読んだ大きさ, {id: チケットの JSON})。追記だけなので、続きから読める
_INDEX_LOCK = threading.Lock()


def _parse(blob, rows, name):
    """行を読んで rows に重ねる。1 行でも形が違えば誤り"""
    if blob and not blob.endswith(b'\n'):
        raise ClosedUnreadable(f'{name}: 確定した所の終わりが行の途中')
    for n, line in enumerate(blob.split(b'\n')[:-1], 1):
        head, sep, body = line.partition(b'",')
        if not sep or head[:2] != b'["' or line[-1:] != b']' or not (body == b'null]' or (body[:1] == b'{' and body[-2:] == b'}]')):
            raise ClosedUnreadable(f'{name}: 壊れた行がある (読み始めから {n} 行目)')
        item_id = head[2:].decode()
        if body == b'null]':
            rows.pop(item_id, None)
        else:
            rows[item_id] = body[:-1]


def _rows(path, header):
    """確定した所までのチケット {id: JSON のバイト列}。返した物は書き換えない"""
    f, size = _file(path, header), int(header['size'])
    name = os.path.basename(f)
    with _INDEX_LOCK:
        try:
            with open(f, 'rb') as fh:
                st = os.fstat(fh.fileno())
                if st.st_size < size:
                    raise ClosedUnreadable(f'{name}: {size} バイトあるはずが {st.st_size} バイトしか無い')
                hit = _INDEX.get(f)
                if hit and hit[0] == st.st_ino and hit[1] == size:
                    return hit[2]
                start, rows = (hit[1], dict(hit[2])) if hit and hit[0] == st.st_ino and hit[1] < size else (0, {})
                fh.seek(start)
                blob = fh.read(size - start)
        except OSError as e:
            raise ClosedUnreadable(f'{name}: 閉じたチケットのファイルを開けない ({e.strerror})') from e
        try:
            _parse(blob, rows, name)
        except UnicodeDecodeError as e:
            raise ClosedUnreadable(f'{name}: 文字として読めない行がある') from e
        if len(rows) != int(header['count']):
            raise ClosedUnreadable(f"{name}: {header['count']} 件のはずが {len(rows)} 件")
        _INDEX[f] = (st.st_ino, size, rows)
        return rows


def _items(path, header):
    rows = _rows(path, header)
    try:
        return json.loads(b'[' + b','.join(rows.values()) + b']')
    except ValueError as e:
        raise ClosedUnreadable(f"{header['closed_in']}: 壊れた行がある ({e})") from e


class _Unread:
    """まだ読んでいない questions の代わりに、中の表に入れておく物。JSON に書けない。
    dict の中を直に読む書き出し (一部の Python の json.dumps) が、閉じたチケットの無い物を黙って作らず、エラーになる"""

    def __repr__(self):
        return '<閉じたチケットは未読。state["questions"] で読む>'


_SHARED = {}  # ファイル → (大きさ, チケットの list)。書き換えない読み手 (shared) だけに渡す


class State(dict):
    """state.json の中身。questions を聞かれた時に、閉じたチケットを読む。
    全部を見る・写す使い方 (items・{**state}・dict(state)・json.dump・copy) でも読むので、写した先で落ちない"""

    def __init__(self, raw, path, shared=False):
        super().__init__(raw)
        self._path, self._header, self._ready, self._shared = os.path.abspath(path), raw[KEY], False, shared
        super().__setitem__(KEY, _Unread())

    def _load(self):
        if self._ready:
            return
        if self._shared:
            f, hit = _file(self._path, self._header), None
            hit = _SHARED.get(f)
            if not hit or hit[0] != self._header['size']:
                hit = _SHARED[f] = (self._header['size'], _items(self._path, self._header))
            rows = list(hit[1])
        else:
            rows = _items(self._path, self._header)
        kept = self._header.get('kept') or []
        for at, t in zip(self._header.get('kept_at') or [len(rows) + n for n in range(len(kept))], kept):
            rows.insert(at, t)
        super().__setitem__(KEY, rows)
        self._ready = True

    def _want(self, key):
        if key == KEY:
            self._load()

    def __getitem__(self, key):
        self._want(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        self._want(key)
        return super().get(key, default)

    def setdefault(self, key, default=None):
        self._want(key)
        return super().setdefault(key, default)

    def pop(self, key, *default):
        self._want(key)
        return super().pop(key, *default)

    def popitem(self):
        self._load()
        return super().popitem()

    def __setitem__(self, key, value):
        if key == KEY:
            self._ready = True
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self._want(key)
        super().__delitem__(key)

    def clear(self):
        self._ready = True
        super().clear()

    def update(self, *a, **kw):
        for k, v in dict(*a, **kw).items():
            self[k] = v

    def __iter__(self):  # 上書きしておくと、{**state} と dict(state) が中の表を直に写さず、__getitem__ を通る
        return iter(list(super().keys()))

    def items(self):
        self._load()
        return super().items()

    def values(self):
        self._load()
        return super().values()

    def full(self):
        """普通の dict (閉じたチケットも全部入った形)"""
        self._load()
        return {k: super(State, self).__getitem__(k) for k in super().keys()}

    def copy(self):
        return self.full()

    def __reduce_ex__(self, protocol):
        return dict, (self.full(),)

    def __eq__(self, other):
        return self.full() == (other.full() if isinstance(other, State) else other)

    def __ne__(self, other):
        return not self == other

    __hash__ = None

    def __or__(self, other):
        return self.full() | (other.full() if isinstance(other, State) else other)

    def __ror__(self, other):
        return other | self.full()

    def __ior__(self, other):
        self.update(other)
        return self

    def __repr__(self):
        return f'State({self._path}, {"読んだ" if self._ready else "閉じたチケットは未読"})'


# ---- 読む ----

def wrap(value, path, shared=False):
    """json.load した物が分けた state なら State にする。ほかの物はそのまま返す"""
    if isinstance(value, dict) and is_header(value.get(KEY)):
        return State(value, path, shared)
    return value


def load(path, shared=False):
    """state.json を読む。無い・壊れているときの誤りは json.load と同じ。shared は、返した物を書き換えない所だけが付ける"""
    with open(path, encoding='utf-8') as f:
        return wrap(json.load(f), path, shared)


def _lazy(state):
    return isinstance(state, State) and not state._ready


def count(state):
    """閉じたチケット (保留も) の数。ファイルは読まない"""
    if _lazy(state):
        return int(state._header['count']) + len(state._header.get('kept') or [])
    return len(((state or {}).get(KEY)) or [])


def ids(state):
    """閉じたチケット (保留も) の id の集合。チケットの中身は読まない"""
    if _lazy(state):
        return set(_rows(state._path, state._header)) | {t.get('id') for t in state._header.get('kept') or [] if isinstance(t, dict)}
    return {t.get('id') for t in ((state or {}).get(KEY)) or [] if isinstance(t, dict)}


def held(state):
    """保留のチケット。いつも state.json の側にあるので、ファイルは読まない"""
    rows = state._header.get('kept') or [] if _lazy(state) else ((state or {}).get(KEY)) or []
    return [t for t in rows if isinstance(t, dict) and isinstance(t.get('held'), dict)]


def mapped(state, fn):
    """state の全部に fn を掛けた物。閉じたチケットを読んでいなければ、読まずに state.json の側だけに掛ける (閉じた物には、閉じる時に掛かっている)"""
    if not _lazy(state):
        return fn(state)
    raw = {k: dict.__getitem__(state, k) for k in dict.keys(state) if k != KEY}
    header = {**state._header, 'kept': fn(state._header.get('kept') or [])}
    return State({**fn(raw), KEY: header}, state._path)


# ---- 書く ----

def _raw_header(path):
    """今の state.json の questions が分けた形なら、その値。無い・分けていないなら None"""
    try:
        with open(path, encoding='utf-8') as f:
            v = json.load(f)
    except FileNotFoundError:
        return None
    v = v.get(KEY) if isinstance(v, dict) else None
    return v if is_header(v) else None


def _log(path, row):
    with open(os.path.join(os.path.dirname(os.path.abspath(path)), LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), **row}, ensure_ascii=False) + '\n')


def _numbers(path):
    d = os.path.dirname(os.path.abspath(path))
    return sorted(int(m.group(1)) for m in map(FILE.fullmatch, os.listdir(d)) if m)


def _new_file(path, chunks):
    """次の番号のファイルに書き切る。(名前, 大きさ)"""
    name = f'closed-items.{(_numbers(path) or [0])[-1] + 1}.jsonl'
    size = 0
    with open(os.path.join(os.path.dirname(os.path.abspath(path)), name), 'xb') as f:
        for c in chunks:
            size += f.write(c)
        f.flush()
        os.fsync(f.fileno())
    return name, size


def _tail(path, header, state):
    """確定した所の後ろにある行 (state.json を入れ替える前に落ちた分) を見て記録する。そのチケットが state.json の側に残っているかも見る"""
    with open(_file(path, header), 'rb') as f:
        f.seek(int(header['size']))
        blob = f.read()
    got, broken = [], 0
    for line in blob.split(b'\n'):
        if not line:
            continue
        try:
            got.append(str(json.loads(line)[0]))
        except (ValueError, IndexError, TypeError, KeyError):
            broken += 1
            m = re.match(rb'\["([^"]+)"', line)
            got.append(m.group(1).decode('utf-8', 'replace') if m else '(id を読めない)')
    here = {str(t.get('id')) for k in dict.keys(state) if k != KEY and isinstance(dict.__getitem__(state, k), list)
            for t in dict.__getitem__(state, k) if isinstance(t, dict)}
    here |= {str(t.get('id')) for t in header.get('kept') or [] if isinstance(t, dict)} | set(_rows(path, header))
    row = {'what': '確定しなかった行', 'file': header['closed_in'], 'lines': len(got), 'broken': broken, 'ids': got, 'missing': [i for i in got if i not in here]}
    _log(path, row)
    return row


def _changes(before, rows):
    """before ({id: バイト列}) を、rows (チケットの list。順も) にするための行。足りなければ None (全部を書き直す)"""
    want = {}
    for t in rows:
        want[t['id']] = _dumps(t).encode()
    out = [_line(i, None) for i in before if i not in want]
    order = [i for i in before if i in want]
    if list(want)[:len(order)] != order:
        return None, want
    for i, body in want.items():
        if before.get(i) != body:
            out.append(b'["' + i.encode() + b'",' + body + b']\n')
    return out, want


@contextlib.contextmanager
def _writing(path):
    """追記から state.json の入れ替えまでを 1 つずつにする (state.json の鍵とは別。鍵を取らずに書く所があっても、行が混ざらない)"""
    with open(os.path.join(os.path.dirname(os.path.abspath(path)), 'closed-items.lock'), 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _separate(rows):
    """(ファイルに置くチケット, state.json の側に置く分の欄 {kept: チケット, kept_at: 並びの中の位置})。
    保留は動くので state.json の側。id の無い物・重なる物・書けない id も、失わないよう state.json の側"""
    n = {}
    for t in rows:
        if isinstance(t, dict) and isinstance(t.get('id'), str):
            n[t['id']] = n.get(t['id'], 0) + 1
    far = lambda t: isinstance(t, dict) and not t.get('held') and _plain_id(t.get('id')) and n[t['id']] == 1  # noqa: E731
    near = [(i, t) for i, t in enumerate(rows) if not far(t)]
    return [t for t in rows if far(t)], {'kept': [t for _, t in near], 'kept_at': [i for i, _ in near]}


def replace(path, obj):
    """一時ファイルに書き切ってから入れ替える。一時ファイルの名前は書くたびに別にする (決め打ちだと、同時に書いた 2 つの片方の入れ替えが落ちる)"""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write(path, obj):
    """write_json_atomic の、state.json の時の書き方。分けた state.json か State なら書いて True。ほかは何もせず False (呼ぶ側が今までどおり書く)"""
    if os.path.basename(path) != 'state.json' or not isinstance(obj, dict):
        if isinstance(obj, State):  # 分けた形のまま別の名前で書くと、ファイルとのつながりが切れる。全部入った形で書く
            replace(path, obj.full())
            return True
        return False
    here = os.path.abspath(path)
    mine = isinstance(obj, State) and obj._path == here
    raw = lambda k: dict.__getitem__(obj, k)  # noqa: E731
    if mine and not obj._ready:  # 閉じたチケットに触っていない。読んだ時に確定していた所を、そのまま書く
        replace(path, {k: obj._header if k == KEY else raw(k) for k in dict.keys(obj)})
        return True
    with _writing(path):
        header = obj._header if mine else _raw_header(path)
        if header is None:
            if isinstance(obj, State):
                replace(path, obj.full())
                return True
            return False
        body = obj.full() if isinstance(obj, State) else obj
        if is_header(body.get(KEY)):  # json.load で直に読んだ物を、そのまま書き戻した
            replace(path, body)
            return True
        if not isinstance(body.get(KEY), list):
            raise ClosedUnreadable(f"閉じたチケット {header['count']} 件の欄が無いまま state.json を書こうとした")
        far, kept = _separate(body[KEY])
        before = _rows(path, header)
        lines, want = _changes(before, far)
        f = _file(path, header)
        if lines is None:
            name, size = _new_file(path, (_line(t['id'], t) for t in far))
        elif not lines:
            name, size = header['closed_in'], header['size']
        elif os.path.getsize(f) == header['size']:
            blob = b''.join(lines)
            with open(f, 'ab') as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            name, size = header['closed_in'], header['size'] + len(blob)
        else:
            _tail(path, header, body)
            with open(f, 'rb') as fh:
                name, size = _new_file(path, [fh.read(header['size']), *lines])
        new = {'closed_in': name, 'size': size, 'count': len(want), **kept}
        replace(path, {k: new if k == KEY else v for k, v in body.items()})
        if mine:
            obj._header = new
    return True


# ---- 分ける・戻す・詰める・見る (どれも state.json の鍵を握った中で呼ぶ) ----

def split(path):
    """分けていない state.json を分ける。移す前の state.json はコピーを残す。{count, kept, size, backup}。もう分けてあれば None"""
    state = load(path)
    if isinstance(state, State):
        return None
    rows = state.get(KEY) or []
    backup = f"{path}.before-split-{time.strftime('%Y%m%d-%H%M%S')}"
    with open(path, 'rb') as src, open(backup, 'xb') as dst:
        dst.write(src.read())
        dst.flush()
        os.fsync(dst.fileno())
    with _writing(path):
        far, kept = _separate(rows)
        name, size = _new_file(path, (_line(t['id'], t) for t in far))
        new = {**state, KEY: {'closed_in': name, 'size': size, 'count': len(far), **kept}}
        if State(dict(new), path).full() != {**state, KEY: rows}:  # 入れ替える前に、読み返して全部の欄を比べる
            raise ClosedUnreadable('分けた物を読み返したら、元と違った。state.json は変えていない')
        replace(path, new)
    out = {'count': len(far), 'kept': len(kept['kept']), 'size': size, 'file': name, 'backup': backup}
    _log(path, {'what': '分けた', **out})
    return out


def join(path):
    """分けた state.json を、1 つのファイルに戻す (前のバージョンのスクリプトへ戻す前に流す)。戻した件数。分けていなければ None"""
    state = load(path)
    if not isinstance(state, State):
        return None
    full = state.full()
    with _writing(path):
        replace(path, full)
    _log(path, {'what': '1 つに戻した', 'count': len(full[KEY]), 'file': state._header['closed_in']})
    return len(full[KEY])


def compact(path):
    """書き直しで残った古い行がたまっていれば、今のチケットだけを次の番号のファイルに書き直し、古い番号は KEEP_OLD 個だけ残す。書き直したら大きさ (前, 後)"""
    state = load(path)
    if not isinstance(state, State):
        return None
    header = state._header
    rows = _rows(path, header)
    live = sum(len(v) + len(k.encode()) + 7 for k, v in rows.items())
    if header['size'] <= live * REWRITE_OVER:
        return None
    with _writing(path):
        name, size = _new_file(path, (b'["' + k.encode() + b'",' + v + b']\n' for k, v in rows.items()))
        new = {**header, 'closed_in': name, 'size': size}
        if _items(path, new) != _items(path, header):
            raise ClosedUnreadable('詰め直した物を読み返したら、元と違った。state.json は変えていない')
        replace(path, {k: new if k == KEY else dict.__getitem__(state, k) for k in dict.keys(state)})
        for n in _numbers(path)[:-1 - KEEP_OLD]:
            os.unlink(os.path.join(os.path.dirname(os.path.abspath(path)), f'closed-items.{n}.jsonl'))
    return header['size'], size


def backup(path, dest):
    """state.json の控えを dest に取る。分けてあれば、1 つに戻した形で書く (控えの 1 ファイルだけで全部戻せる)"""
    state = load(path)
    if isinstance(state, State):
        replace(dest, state.full())
    else:
        shutil.copy2(path, dest)


def shrunk(before, state):
    """前に見た id の集合 before のうち、閉じたチケットから減った物。(一覧などに戻った id, どこにも無い id)"""
    gone = set(before) - ids(state)
    open_ids = {t.get('id') for k in ('todo', 'todo_waiting', 'todo_drafts') for t in state.get(k) or [] if isinstance(t, dict)}
    return sorted(gone & open_ids), sorted(gone - open_ids)


def main(argv):
    """python3 coord_closed.py status|split|join|compact <state.json>"""
    if len(argv) != 2 or argv[0] not in ('status', 'split', 'join', 'compact') or os.path.basename(argv[1]) != 'state.json':
        print(main.__doc__, file=sys.stderr)
        return 2
    what, path = argv[0], os.path.abspath(argv[1])
    if what == 'status':
        state = load(path)
        if not isinstance(state, State):
            print(f'分けていない (閉じたチケット {count(state)} 件)')
            return 0
        rows = state[KEY]  # 全部を読めることまで見る
        print(json.dumps({**{k: v for k, v in state._header.items() if k not in ('kept', 'kept_at')}, 'kept': len(state._header.get('kept') or []), 'read': len(rows)}, ensure_ascii=False))
        return 0
    with open(path + '.lock', 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        got = {'split': split, 'join': join, 'compact': compact}[what](path)
    print('することは無い' if got is None else json.dumps({what: got}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
