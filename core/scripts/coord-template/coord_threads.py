"""窓口の中の軽いスレッド。一覧のチケット・議事録のトピック・タスクを、話ごとに 1 本にまとめる (窓口とのやり取りは分けず時刻順)。
セッションより軽い単位で、話ごとの流れを追う。1 本に今の質問は 1 つ、重要と急ぐの区分で並べる。

持つのは、どの行がどのスレッドかの対応 (threads.json) だけ。内容 (質問・答え・発言) は今あるファイルから毎回読む。
対応に無い新しい行は、つながり (聞き直しの元・closes/keeps・閉じた理由に書いた id・タスク・同じ担当で同じ id の幹・チケットの thread 欄) で
既存のスレッドに入れ、どれにも当たらなければ新しいスレッドにする。窓口は `coord.py threads move` で付け替える"""
import json, os, re, shutil, time

from coord_common import DASH, STATE, ANSWERS, LIVE, read_json, read_jsonl, write_json_atomic, file_lock, quadrant, important_rank  # noqa: F401
import coord_chat
import coord_closed
import coord_topics
import layers

THREADS = os.path.join(DASH, 'threads.json')
# 質問もトピックも開いていないスレッドに本人が書いた文 (画面の書く欄)。窓口に THREAD-SAY で届く
SAID = os.path.join(DASH, 'thread-said.jsonl')
STATES = ('あなた待ち', '新しい話題', '担当が作業中', '眠る', '済んだ')
QUADRANTS = ('重要で急ぐ', '重要で急がない', '急ぐが重要でない', 'どちらでもない')
RECENT_DAYS = 3        # 閉じたチケットとチャットの組を移し替えに入れる日数 (それより古い閉じたチケットは、今のスレッドにつながるものだけ)
TOPIC_DAYS = 7         # 議事録のトピックを入れる日数
WORKING_HOURS = 24     # 担当が動いていて、最後の動きがこの時間の中なら「担当が作業中」
FLOW_LIMIT = 60        # 開いたスレッドの流れに出す数 (新しい順に)
TEXT_LIMIT = 600
MIDNIGHT = '00:00'  # 時刻の書いていない行の時刻 (その日の頭)
_MD = slice(5, 10)  # 'YYYY-MM-DD' の月日
# 同じ担当で、id の最初の語が同じなら同じ話とみなす (例 search-index と search-filter)。短い語・ありふれた語は使わない。
# 製品の中でありふれた語 (環境・ブランチの名前など) は値 thread_generic_stems で足す
STEM_MIN = 6
GENERIC_STEMS = {'review', 'report', 'check', 'status', 'preview', 'screen', 'design', 'answer', 'notice', 'confirm'}


_STEMS_CACHE = {}


def generic_stems():
    """つなぎに使わない語 (コアの GENERIC_STEMS と値 thread_generic_stems)。使う時に読む。チケットごとに呼ばれるので、
    値のファイルが替わっていなければ前に読んだものを使う (テストや組み立てで値を書き換えれば読み直す)"""
    key = layers.signature()
    if key not in _STEMS_CACHE:
        _STEMS_CACHE.clear()
        _STEMS_CACHE[key] = GENERIC_STEMS | set(layers.value('thread_generic_stems') or ())
    return _STEMS_CACHE[key]
ID_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.#-]*[A-Za-z0-9]')
# 閉じた理由のうち、同じ話の続きと分かる言い方の直前の id だけをつなぎにする (並べて書いた別の話の id はつながない)
CONTINUED_AS = re.compile(r'([A-Za-z0-9][A-Za-z0-9_.-]*[A-Za-z0-9])\s*(?:\([^)]{0,40}\)\s*)?(?:で置き換|で聞き直|にまとめ|へまとめ|に統合|で出し直|に移|へ移|で作り直|に引き継|に替え|の続き)')
TERM = re.compile(r'[ァ-ヴー]{3,}|[一-龥々]{2,}|[A-Za-z][A-Za-z0-9]{2,}')  # 候補を出すときの語
VERSION_SUFFIX = re.compile(r'(-(v?\d+|redo|again|next|retry|fix|followup|after|re))+$')
CHAT_KEY_LEN = 16


def now_str():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def ago(days, now=None):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime((now or time.time()) - days * 86400))


def item_at(item):
    return str(item.get('published_at') or item.get('drafted_at') or item.get('revised_at') or '')


def item_last_at(item):
    return max(str(item.get(k) or '') for k in ('published_at', 'drafted_at', 'revised_at', 'reply_at', 'closed_at'))


def item_child(item):
    return item.get('child') or item.get('task') or ''


def stems(item_id):
    base = VERSION_SUFFIX.sub('', str(item_id))
    first = base.split('-')[0]
    out = {'base:' + base}
    if len(first) >= STEM_MIN and first not in generic_stems():
        out.add('first:' + first)
    return out


def chat_key(pair):
    return f"{str(pair.get('at'))[:CHAT_KEY_LEN]}|{str(pair.get('said') or '')[:40]}"


class Union:
    def __init__(self):
        self.parent = {}

    def add(self, k):
        self.parent.setdefault(k, k)

    def find(self, k):
        self.add(k)
        while self.parent[k] != k:
            self.parent[k] = self.parent[self.parent[k]]
            k = self.parent[k]
        return k

    def join(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)

    def groups(self):
        out = {}
        for k in self.parent:
            out.setdefault(self.find(k), []).append(k)
        return out


def ledger_rows(state):
    rows = []
    for section, items in (state.get('ledger') or {}).items():
        for r in items or []:
            if isinstance(r, dict) and r.get('id') is not None:
                rows.append({**r, '_section': section})
    return rows


def topic_rows(config, days=TOPIC_DAYS, now=None):
    """直近の日の議事録のトピック (押した結果つき)。押していない古い日も、期間の中なら入れる"""
    cutoff = ago(days, now)[:10]
    view = coord_topics.view(config)
    shown = {d['date'] for d in view['days']}
    rows = []
    for d in view['days']:
        for g in d['groups']:
            for r in g['rows']:
                rows.append({**r, '_date': d['date'], '_meeting': g.get('name') or '', '_when': g.get('when') or ''})
    decided = read_json(coord_topics.DECISIONS, {}) or {}
    for d in coord_topics.read_days(coord_topics.topics_dir(config)):
        if d['date'] in shown or d['date'] < cutoff:
            continue
        for g in d['groups']:
            for r in g['rows']:
                rows.append({**r, 'decision': decided.get(r['id']), '_date': d['date'], '_meeting': g.get('name') or '', '_when': g.get('when') or ''})
    return [r for r in rows if r['_date'] >= cutoff or r.get('decision') is None]


class Universe:
    """スレッドに振り分ける行の全部 (鍵 → 行)"""

    def __init__(self, state, answers, topics, pairs, now=None):
        now = now or time.time()
        recent = ago(RECENT_DAYS, now)
        self.items = {}
        for where in ('todo', 'todo_drafts', 'todo_waiting'):
            for t in state.get(where) or []:
                if isinstance(t, dict) and t.get('id'):
                    self.items[t['id']] = {**t, '_where': where}
        self.closed = {t['id']: {**t, '_where': 'questions'} for t in state.get('questions') or [] if isinstance(t, dict) and t.get('id')}
        self.ledger = {str(r['id']): r for r in ledger_rows(state)}
        self.topics = {r['id']: r for r in topics}
        self.answers = {}
        for i, a in enumerate(answers):
            self.answers.setdefault(a.get('question_id'), []).append({**a, '_idx': i})
        # 閉じたチケットは、直近のものと、開いたチケット・作業の記録からたどれるものだけ
        keep = {k for k, t in self.closed.items() if item_last_at(t) >= recent}
        frontier = set(self.items) | keep
        while frontier:
            nxt = set()
            for k in frontier:
                t = self.items.get(k) or self.closed.get(k) or {}
                for ref in self.item_refs(t):
                    if ref in self.closed and ref not in keep:
                        keep.add(ref)
                        nxt.add(ref)
            frontier = nxt
        for k in keep:
            self.items.setdefault(k, self.closed[k])
        self.pairs = [p for p in pairs if str(p.get('at') or '') >= recent]
        self.known_ids = set(self.items) | set(self.closed)

    def item_refs(self, t):
        refs = []
        if t.get('reask_of'):
            refs.append(t['reask_of'])
        # keeps は「別の話として残した」なのでつながない。closes は置き換えた前の質問
        v = t.get('closes')
        refs += [x for x in (v if isinstance(v, list) else []) if isinstance(x, str)]
        note = str(t.get('closed_note') or '') + ' ' + str(t.get('merged_note') or '')
        refs += [w for w in CONTINUED_AS.findall(note) if w in self.closed or w in getattr(self, 'items', {})]
        return [r for r in refs if r != t.get('id')]

    def mentioned_ids(self, text):
        return [w for w in ID_TOKEN.findall(str(text or '')) if len(w) >= 6 and w in self.known_ids]


def link(u, uni):
    """つながりでキーをまとめる"""
    by_stem = {}
    for k, t in u.items.items():
        key = 'item:' + k
        uni.add(key)
        for r in u.item_refs(t):
            if r in u.items:
                uni.join(key, 'item:' + r)
        if t.get('ledger_row') and str(t['ledger_row']) in u.ledger:
            uni.join(key, 'ledger:' + str(t['ledger_row']))
        child = item_child(t)
        for s in stems(k):
            by_stem.setdefault((child, s), []).append(key)
    for keys in by_stem.values():
        for k in keys[1:]:
            uni.join(keys[0], k)
    for k, r in u.ledger.items():
        key = 'ledger:' + k
        uni.add(key)
        for m in u.mentioned_ids(' '.join(str(r.get(f) or '') for f in ('what', 'needs', 'status', 'from'))):
            if m in u.items:
                uni.join(key, 'item:' + m)
    for k, r in u.topics.items():
        key = 'topic:' + k
        uni.add(key)
        text = json.dumps([r.get('decision'), r.get('replies'), r.get('research')], ensure_ascii=False)
        for m in u.mentioned_ids(text):
            if m in u.items:
                uni.join(key, 'item:' + m)


def topic_labels(u):
    out = {}
    for k in u.topics:
        out[coord_topics.label(k)] = 'topic:' + k
    return out


def thread_id_for(keys):
    seed = sorted(keys, key=lambda k: (not k.startswith('topic:'), not k.startswith('ledger:'), k))[0]
    return 'th-' + re.sub(r'[^A-Za-z0-9_#.-]+', '-', seed.split(':', 1)[1])[:60]


def assign(u, doc):
    """鍵 → スレッド。対応 (doc['members']) にあるキーはそのまま。無いキーは、つながったキーのスレッドか新しいスレッド"""
    uni = Union()
    link(u, uni)
    members = dict(doc.get('members') or {})
    # 窓口が付け替えた行は「この行だけ外へ」なので、まとまりのほかの行の送信先の決め手にしない
    moved = {m.get('key') for m in doc.get('moves') or [] if isinstance(m, dict)}
    out = {}
    for root, keys in uni.groups().items():
        stay = [k for k in keys if k not in moved] or keys
        persisted = sorted({members[k] for k in stay if k in members})
        # 新しいキーは、まとまりの中の既にあるスレッドのうち一番古い名前へ。無ければ新しいスレッド
        fallback = persisted[0] if persisted else thread_id_for(stay)
        for k in keys:
            out[k] = members.get(k, fallback)
    # チケットの thread 欄 (todo add --thread) は、つながりより優先する
    for k, t in u.items.items():
        if t.get('thread') and 'item:' + k not in members:
            out['item:' + k] = t['thread']
    # 窓口とのやり取りは話ごとのスレッドに分けない (本人が送った文とそれへの返答を時刻順に並べる)。chat のキーはスレッドに入れない
    return out


def load_doc(path=None):
    doc = read_json(path or THREADS, {}) or {}
    doc['chat'] = dict(doc.get('chat') or {})
    return doc


def gather(config, state=None, answers=None, pairs=None, now=None):
    state = state if state is not None else read_json(STATE, {})
    answers = answers if answers is not None else read_json(ANSWERS, [])
    pairs = pairs if pairs is not None else coord_chat.view()['pairs']
    return Universe(state, answers, topic_rows(config, now=now), pairs, now=now)


def backup(files, stamp=None):
    stamp = stamp or time.strftime('%Y%m%d-%H%M%S')
    out = []
    for f in files:
        if os.path.exists(f):
            dst = f'{f}.bak-threads-{stamp}'
            (coord_closed.backup if f == STATE else shutil.copy2)(f, dst)
            out.append(dst)
    return out


def migrate(config, path=None, dry_run=False, now=None):
    """今あるファイルから、どの行がどのスレッドかの対応を作る (元のファイルは記録を取ってから。書くのは threads.json だけ)"""
    path = path or THREADS
    u = gather(config, now=now)
    doc = load_doc(path)
    mapping = assign(u, {'members': doc.get('members') or {}, 'chat': doc.get('chat') or {}})
    members = {k: v for k, v in mapping.items() if not k.startswith('chat:')}
    chat = {k[5:]: v for k, v in mapping.items() if k.startswith('chat:')}
    threads = dict(doc.get('threads') or {})
    for tid in set(mapping.values()):
        threads.setdefault(tid, {'created_at': now_str()})
    new_doc = {'version': 1, 'migrated_at': now_str(), 'threads': threads, 'members': members, 'chat': chat, 'moves': doc.get('moves') or []}
    backups = []
    if not dry_run:
        backups = backup([STATE, ANSWERS, coord_chat.CHAT_FILE, coord_topics.DECISIONS, path])
        with file_lock(path):
            write_json_atomic(path, new_doc)
    return new_doc, backups, u


def move(key, tid, path=None, by='窓口'):
    """1 行を別のスレッドへ付け替える (新しい名前ならスレッドが生まれる)。窓口とのやり取り (chat:) は付け替えない"""
    if str(key).startswith('chat:'):
        raise ValueError('窓口とのやり取りは話ごとのスレッドに分けない (時刻順に並べる)')
    path = path or THREADS
    with file_lock(path):
        doc = load_doc(path)
        doc.setdefault('threads', {}).setdefault(tid, {'created_at': now_str()})
        doc.setdefault('members', {})[key] = tid
        doc.setdefault('moves', []).append({'at': now_str(), 'key': key, 'to': tid, 'by': by})
        write_json_atomic(path, doc)


def merge(src, dst, config, path=None, by='窓口'):
    """src のスレッドの行を全部 dst へ移す (src は空になって一覧から消える)。返す: 移したキーの数"""
    path = path or THREADS
    u = gather(config)
    keys = [k for k, v in assign(u, load_doc(path)).items() if v == src]
    with file_lock(path):
        doc = load_doc(path)
        doc.setdefault('threads', {}).setdefault(dst, {'created_at': now_str()})
        for k in keys:
            doc.setdefault('members', {})[k] = dst
        doc.setdefault('moves', []).append({'at': now_str(), 'merged': src, 'to': dst, 'keys': len(keys), 'by': by})
        write_json_atomic(path, doc)
    return len(keys)


def set_thread_field(tid, field, value, path=None):
    path = path or THREADS
    with file_lock(path):
        doc = load_doc(path)
        t = doc.setdefault('threads', {}).setdefault(tid, {'created_at': now_str()})
        if value in (None, ''):
            t.pop(field, None)
        else:
            t[field] = value
        write_json_atomic(path, doc)


FULL_LIMIT = 20000  # 人が書いた文 (本人の発言・答え・窓口の返事) の上限。流れは開いた 1 本ずつしか送らないので全文で送る


def full(text):
    """本人の発言・答え・窓口の返事は切らずに出す (切ると、最後まで読む手段が無い)"""
    return clip(text, FULL_LIMIT)


def clip(text, n=TEXT_LIMIT):
    text = str(text or '').strip()
    return text if len(text) <= n else text[:n] + '…'


def answer_text(a):
    choices = [c for c in a.get('choices') or [] if c != 'コメント']
    note = str(a.get('note') or '').strip()
    return ' / '.join(x for x in ('・'.join(choices), note) if x)


def build(config, doc=None, state=None, answers=None, pairs=None, live=None, now=None, universe=None, said_path=None):
    """スレッドの一覧と内容。返す: {tid: スレッド}"""
    u = universe or gather(config, state=state, answers=answers, pairs=pairs, now=now)
    doc = doc if doc is not None else load_doc()
    mapping = assign(u, doc)
    live = live if live is not None else read_json(LIVE, {})
    working = {k for k, v in ((live or {}).get('children') or {}).items() if isinstance(v, dict) and v.get('working')}
    meta = doc.get('threads') or {}
    pairs_by_key = {chat_key(p): p for p in u.pairs}
    threads = {}
    for key, tid in mapping.items():
        threads.setdefault(tid, {'id': tid, 'keys': []})['keys'].append(key)
    said_rows = {}
    for r in read_jsonl(said_path or SAID) if os.path.exists(said_path or SAID) else []:
        if r.get('thread') in threads:
            said_rows.setdefault(r['thread'], []).append(r)
    now_s = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now or time.time()))
    out = {}
    for tid, th in threads.items():
        items = [u.items[k[5:]] for k in th['keys'] if k.startswith('item:') and k[5:] in u.items]
        ledger = [u.ledger[k[7:]] for k in th['keys'] if k.startswith('ledger:') and k[7:] in u.ledger]
        topics = [u.topics[k[6:]] for k in th['keys'] if k.startswith('topic:') and k[6:] in u.topics]
        chats = [pairs_by_key[k[5:]] for k in th['keys'] if k.startswith('chat:') and k[5:] in pairs_by_key]
        flow, decided = [], []
        for t in items:
            if item_at(t):
                flow.append({'at': item_at(t), 'kind': 'asked', 'who': item_child(t), 'text': clip(t.get('title')), 'ref': t['id']})
            for a in u.answers.get(t['id'], []):
                text = answer_text(a)
                if text:
                    flow.append({'at': a.get('at') or '', 'kind': 'answer', 'who': 'あなた', 'text': full(text), 'ref': t['id'], 'about': clip(t.get('title'), 80)})
                if [c for c in a.get('choices') or [] if c != 'コメント']:
                    decided.append({'at': a.get('at') or '', 'text': clip(text, 240), 'about': clip(t.get('title'), 80), 'ref': t['id']})
            if t.get('_where') == 'questions' and t.get('closed_note'):
                flow.append({'at': item_last_at(t), 'kind': 'closed', 'who': '窓口', 'text': clip(t['closed_note'], 200), 'ref': t['id']})
            if t.get('reply') and t.get('reply_at'):
                flow.append({'at': t['reply_at'], 'kind': 'reply', 'who': '窓口', 'text': full(t['reply']), 'ref': t['id']})
        for r in topics:
            # チャットの行は会議の時刻が無いので、出所に書いた時刻 (出所の末尾の「時:分」) を使う
            when = r.get('_when') or (re.findall(r'(\d{1,2}:\d{2})(?!:)', str(r.get('source') or '')) or [MIDNIGHT])[0]
            flow.append({'at': f"{r['_date']} {when.zfill(5)}", 'kind': 'topic', 'who': r.get('who') or '',
                         'text': clip(r.get('text')), 'ref': r['id'], 'about': f"{r.get('_meeting') or ''} {r.get('source') or ''}".strip()})
            d = r.get('decision')
            if d:
                label = coord_topics.choices().get(d.get('choice'), d.get('choice'))
                flow.append({'at': d.get('at') or '', 'kind': 'answer', 'who': 'あなた', 'text': clip(f"{label} {d.get('note') or ''}".strip()), 'ref': r['id']})
            for c in r.get('comments') or []:
                flow.append({'at': c.get('at') or '', 'kind': 'answer', 'who': 'あなた', 'text': full(c.get('text')), 'ref': r['id']})
            for c in (r.get('replies') or []) + (r.get('research') or []):
                flow.append({'at': c.get('at') or '', 'kind': 'reply', 'who': c.get('by') or '窓口', 'text': full(c.get('text')), 'ref': r['id']})
        for r in ledger:
            flow.append({'at': str(r.get('added_at') or r.get('status_at') or ''), 'kind': 'ledger', 'who': r.get('owner') or r.get('from_coord') or '',
                         'text': clip(f"{r.get('what') or ''} — {r.get('status') or ''}"), 'ref': f"作業の記録 {r['_section']} {r['id']}"})
        for p in chats:
            flow.append({'at': p.get('at') or '', 'kind': 'said', 'who': 'あなた', 'text': full(p.get('said')), 'ref': '窓口とのやり取り'})
            if p.get('reply'):
                flow.append({'at': p.get('reply_at') or p.get('at') or '', 'kind': 'reply', 'who': '窓口', 'text': full(p.get('reply')), 'ref': '窓口とのやり取り'})
        for r in said_rows.get(tid, []):
            flow.append({'at': r.get('at') or '', 'kind': 'said', 'who': 'あなた', 'text': full(r.get('text')), 'ref': 'このスレッドに書いた'})
        flow.sort(key=lambda e: str(e['at']))
        decided.sort(key=lambda e: str(e['at']), reverse=True)
        # 本人が答えた質問は、窓口が直す (revised_at が答えより新しくなる) まで今の質問にしない (一覧の画面と同じ決まり)
        def answered(t):
            last = max((str(a.get('at') or '') for a in u.answers.get(t['id'], [])), default='')
            return bool(last) and not (t.get('revised_at') and str(t['revised_at']) > last)
        open_items = [t for t in items if t.get('_where') == 'todo' and not answered(t)]
        handed = [t for t in items if t.get('_where') == 'todo' and answered(t)]
        next_items = [t for t in items if t.get('_where') in ('todo_drafts', 'todo_waiting')]
        open_items.sort(key=lambda t: (quadrant(t), important_rank(t.get('important')), str(t.get('due') or '9999'), item_at(t)))
        # 1 本に今の質問は 1 つ。重要でかつ急ぐ質問だけは並べる
        current = open_items[:1]
        parallel = [t for t in open_items[1:] if quadrant(t) == 0 and current and quadrant(current[0]) == 0]
        queued = [t for t in open_items[1:] if t not in parallel]
        children = [item_child(t) for t in sorted(items, key=item_last_at) if item_child(t)]
        child = children[-1] if children else ''
        last_at = flow[-1]['at'] if flow else ''
        t_meta = meta.get(tid) or {}
        undecided_topic = any(r.get('decision') is None for r in topics)
        open_ledger = [r for r in ledger if r['_section'] not in ('done',)]
        sleeping = [r for r in open_ledger if r['_section'] == 'on_hold' or str(r.get('revisit_at') or '') > now_s]
        if t_meta.get('closed'):
            status = '済んだ'
        elif current:
            status = 'あなた待ち'
        elif undecided_topic:
            status = '新しい話題'
        elif child in working and last_at >= ago(WORKING_HOURS / 24, now):
            status = '担当が作業中'
        elif open_ledger and len(sleeping) == len(open_ledger):
            status = '眠る'
        elif open_ledger or next_items or handed:
            status = '担当が作業中'
        else:
            status = '済んだ'
        head = current[0] if current else None
        important = (head or {}).get('important') or t_meta.get('important') or ''
        due = (head or {}).get('due') or t_meta.get('due') or ''
        q = quadrant({'important': important, 'due': due}) if (important or due) else 3
        title = t_meta.get('title') or thread_title(topics, ledger, items, chats)
        wake = min((str(r.get('revisit_at')) for r in sleeping if r.get('revisit_at')), default='')
        closed_reason = t_meta.get('closed', {}).get('reason') if isinstance(t_meta.get('closed'), dict) else ''
        if status == '済んだ' and not closed_reason:
            last_closed = [t for t in items if t.get('_where') == 'questions']
            closed_reason = clip(max(last_closed, key=item_last_at).get('closed_note'), 160) if last_closed else ''
        out[tid] = {
            'id': tid, 'title': title, 'status': status, 'child': child,
            'children': sorted(set(children)), 'important': important, 'due': due, 'quadrant': q, 'quadrant_label': QUADRANTS[q],
            'current': [strip_private(t) for t in current + parallel], 'queued': [brief(t) for t in queued + next_items],
            'decided': decided[:8], 'flow': flow[-FLOW_LIMIT:], 'flow_total': len(flow), 'last_at': last_at, 'wake_at': wake,
            'closed_reason': closed_reason, 'origin': origin_of(topics, ledger, items, chats),
            'open_topics': [{k: r.get(k) for k in ('id', 'text', 'who', 'source', 'label', 'context', 'context_missing')} for r in topics if r.get('decision') is None],
            'counts': {'items': len(items), 'topics': len(topics), 'ledger': len(ledger), 'chat': len(chats)},
        }
    return out


def strip_private(t):
    return {k: v for k, v in t.items() if not k.startswith('_')}


def brief(t):
    return {'id': t['id'], 'title': t.get('title'), 'where': t.get('_where'), 'child': item_child(t)}


def topic_title(text, limit=70):
    """トピックの本文から、決めることだけの短い 1 行の題。頭の「あなたに:」を外し、最初の句点まで、末尾の括弧書きを外す。
    引用・経緯は本文に残す (題に人の名前・出所・日付まで入ると長くなる)"""
    t = re.sub(r'^\s*あなたに[:：]\s*', '', str(text or '').strip())
    t = t.split('。', 1)[0]
    t = re.sub(r'\s*[（(][^（()）]*[)）]\s*$', '', t).strip()
    return clip(t, limit)


def thread_title(topics, ledger, items, chats):
    if topics:
        return topic_title(sorted(topics, key=lambda r: r['id'])[0].get('text'))
    if items:
        first = sorted(items, key=item_at)[0]
        return clip(first.get('title'), 90)
    if ledger:
        return clip(ledger[0].get('what'), 90)
    if chats:
        day = str(chats[0].get('at'))[_MD].replace('-', '/')
        return f"{day} の窓口とのやり取り (話ごとに分ける前)"
    return '(空のスレッド)'


def origin_of(topics, ledger, items, chats):
    if topics:
        r = sorted(topics, key=lambda r: r['id'])[0]
        return {'kind': '議事録のトピック', 'at': r['_date'], 'text': f"{r.get('_meeting') or ''} {r.get('source') or ''}".strip()}
    if items:
        t = sorted(items, key=item_at)[0]
        return {'kind': '一覧のチケット', 'at': item_at(t), 'text': f"{item_child(t)} が出した {t['id']}"}
    if ledger:
        r = ledger[0]
        return {'kind': 'やり残しの一覧', 'at': str(r.get('added_at') or ''), 'text': clip(r.get('from'), 120)}
    if chats:
        return {'kind': '窓口とのやり取り', 'at': chats[0].get('at') or '', 'text': ''}
    return {'kind': '', 'at': '', 'text': ''}


def sort_key(th):
    order = {s: i for i, s in enumerate(STATES)}
    if th['status'] == 'あなた待ち':
        return (order[th['status']], th['quadrant'], important_rank(th['important']), str(th['due'] or '9999'), th['last_at'])
    return (order[th['status']], 0, 0, '', ''.join(chr(0x10FFFF - ord(c)) for c in str(th['last_at'])))


def summaries(threads):
    """一覧に出す形 (流れは出さない)"""
    rows = []
    for th in sorted(threads.values(), key=sort_key):
        head = th['current'][0] if th['current'] else None
        rows.append({k: th[k] for k in ('id', 'title', 'status', 'child', 'important', 'due', 'quadrant', 'quadrant_label', 'last_at', 'wake_at', 'closed_reason', 'counts')}
                    | {'question': head.get('title') if head else '', 'question_id': head.get('id') if head else '', 'parallel': max(0, len(th['current']) - 1),
                       'queued': len(th['queued']), 'last': th['flow'][-1] if th['flow'] else None})
    return rows


def thread_of_item(config, item_id, doc=None, state=None):
    """チケットの今のスレッド (チケットの thread 欄 → 対応 → つながり)"""
    u = gather(config, state=state, pairs=[])
    mapping = assign(u, doc if doc is not None else load_doc())
    return mapping.get('item:' + item_id)


def say(tid, text, path=None):
    """本人がスレッドに書いた文を残す (窓口への通知は画面のサーバーが送る)"""
    row = {'at': now_str(), 'thread': tid, 'text': str(text).strip()[:4000]}
    with open(path or SAID, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row
