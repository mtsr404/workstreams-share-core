"""本人の言葉を「要求」として残し、済むまで監視する。

本人のメッセージ・チケットの選択・コメントを、タスクの元になる要求として記録する。
言葉の原文は owner-words.jsonl (coord_owner_words)。ここは、どの言葉がどの要求か・要求をどのタスクが渡しているか・済んだかだけを持つ。

dashboard/requests.json: {since, rows, none, no_request}
  rows: {id, what, kind (依頼|質問), words [w-…], tasks, state (open|hold|done|stopped), opened_at, touched_at, closed {at, by},
         wait (開いたタスクが無いまま待っている理由), result (結果)}
  tasks: 'ledger:<タスクの id>' 'item:<チケット>' 'pr:#<番号>' 'pr:<別名>#<番号>' 'child:<担当>'
  none: {w-…: 応える物が無い理由}  no_request: {タスク: 本人の言葉が元でない理由}
  result: {kind (出した|答えで決まった|取り下げ|保留|空=分からない), evidence [証拠], closed_at, told_at, told_in, seen_at, text}
since が空の間は何もしない (request start で始める)。
済んだとするのは、依頼は PR が入った・配り終えた・成果物を渡したとき、質問は答えを返して開いたタスクが無いとき。
本人の決定に付ける記録 (coord-decision の in) は「形に入れた」の記録で、要求を閉じる根拠にしない。

出典 (本人の言葉) → 要求 → タスク → 結果 の 4 段階:
- 要求・結果・要求からタスクと出典への結び付きは、中央の記録 (SQLite) も持つ。requests.json は今の形のまま書き続け、書く前に中央と合わせる
  (中央は要求を消させない。前のバージョンのスクリプトに戻しても要求と結果が残る)
- 結果の種類・証拠・本人に伝わった時刻はプログラムが記録から埋める (fill_results)。モデルが書くのは結果の文 (request result) だけ
- 抜け 7 つ (分けていない出典・要求も理由も無いタスク・タスクも理由も無い要求・誰の番かが無いか古い要求・ほかを待つのに待つものが無い要求・証拠の無い結果・伝わっていない結果) を数え (gaps)、
  窓口の見回りに出す。足す・閉じるときには断らない
"""
import json
import os
import re
import subprocess
import sys
import time

import calendar

import codehost
import coord_common
import coord_cut
import coord_lang
import coord_owner_words
import layers
import ledger_central
from coord_common import ANSWERS, DASH, STATE, file_lock, load_config, read_json, write_json_atomic

REQUESTS = os.path.join(DASH, 'requests.json')
STALLED_FILE = os.path.join(DASH, 'requests-stalled.json')
QUIET_FILE = os.path.join(DASH, 'requests-quiet.json')  # 動いていない要求の id (監視が refresh のたびに書く。一覧の頭のバーが読む)
KINDS = ('依頼', '質問')
UNSORTED_S = 30 * 60   # どの要求とも付いていない言葉を窓口へ出すまで
STALL_S = 12 * 3600    # どのタスクも動かないとき窓口へ出すまで
NO_WORKER_S = 3600     # 渡す担当がいない要求を窓口へ出すまで
TASK = re.compile(r'(ledger|item|child):(\S+)|pr:([^\s#:]*#\d+)')


def _pattern(key):
    """言い回しの表 (coord_lang) のキー key に、レイヤーの値 <key>_extra (正規表現) を足したもの"""
    extra = layers.value(key + '_extra')
    return re.compile(coord_lang.phrase(key) + (f'|{extra}' if extra else ''))


def skip_sections():
    """監視しない作業の記録の区分: 本人の保留と、ほかの人の持ち分 (レイヤーの値 request_skip_sections)"""
    return ('on_hold', *(layers.value('request_skip_sections') or ()))



def _fmt(sec):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(sec))


def _sec(text):
    for form, n in (('%Y-%m-%d %H:%M:%S', 19), ('%Y-%m-%d %H:%M', 16)):
        try:
            return time.mktime(time.strptime(str(text)[:n], form))
        except ValueError:
            continue
    return 0.0


def _shape(d):
    d = d if isinstance(d, dict) else {}
    return {'since': d.get('since') or '', 'rows': d.get('rows') or [], 'none': d.get('none') or {}, 'no_request': d.get('no_request') or {}}


def tied_rows(dash=None):
    """本人の開いた要求に結ばれた、作業の記録のタスクの id"""
    rows = (coord_common.read_json(os.path.join(dash or DASH, 'requests.json'), {}) or {}).get('rows') or []
    return {str(t).split(':', 1)[1] for q in rows if q.get('state') == 'open' for t in q.get('tasks') or [] if str(t).startswith('ledger:')}


def load(path=None):
    return _shape(read_json(path or REQUESTS, {}) or {})


def _actor():
    """中央の出来事に残す書き手 (coord.py request new など)"""
    return ' '.join([os.path.basename(sys.argv[0] or 'python')] + [a for a in sys.argv[1:3] if not a.startswith('-')])[:80]


def central_merge(path, data):
    """書く前に中央と合わせた requests.json。中央が使えなければ、そのまま (要求の記録は止めない。次に書くときに合わせる)"""
    try:
        merged, warns = ledger_central.requests_sync(os.path.dirname(os.path.abspath(path)), data, _actor())
    except ledger_central.LedgerUnavailable as e:
        print(f'要求を中央に渡せなかった (requests.json だけ書いた。次に書くときに渡す): {e}', file=sys.stderr)
        return data
    for w in warns:
        print(w, file=sys.stderr)
    return _shape(merged)


class Edit:
    """requests.json をロックして読み、落ちずに抜けたら、中央と合わせて書く"""

    def __init__(self, path=None):
        self.path = path or REQUESTS

    def __enter__(self):
        self._lock = file_lock(self.path)
        self._lock.__enter__()
        self.data = load(self.path)
        return self.data

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                merged = central_merge(self.path, self.data)
                if merged is not self.data:
                    self.data.clear()
                    self.data.update(merged)
                write_json_atomic(self.path, self.data)
        finally:
            self._lock.__exit__(exc_type, exc, tb)


def push_central(path=None):
    """今の requests.json を中央に渡す (中央がどのタスクが要求に結ばれているかを知る。取り下げの決まりに使う)。
    requests.json が無いフォルダ (要求の記録を始めていない) は、ファイルを作らずに空の要求を渡す"""
    path = path or REQUESTS
    if os.path.exists(path):
        with Edit(path):
            pass
        return
    try:
        ledger_central.requests_sync(os.path.dirname(os.path.abspath(path)), _shape({}), _actor())
    except ledger_central.LedgerUnavailable as e:
        print(f'要求を中央に渡せなかった: {e}', file=sys.stderr)


def find(data, rid):
    return next((r for r in data['rows'] if r['id'] == rid), None)


def task_error(task):
    return None if TASK.fullmatch(str(task)) else f'タスク {task} の形が違う (ledger:<タスクの id> / item:<チケット> / pr:#<番号> / pr:<別名>#<番号> / child:<担当>)'


def new(data, what, kind, words=(), tasks=(), now_s=None):
    now_s = now_s or time.time()
    day = time.strftime('%m%d', time.localtime(now_s))
    n = 1 + max([int(r['id'].rsplit('-', 1)[1]) for r in data['rows'] if r['id'].startswith(f'r-{day}-')] or [0])
    row = {'id': f'r-{day}-{n}', 'what': what, 'kind': kind, 'words': [], 'tasks': [], 'state': 'open', 'opened_at': _fmt(now_s), 'touched_at': _fmt(now_s)}
    data['rows'].append(row)
    link(data, row, words, tasks, now_s)
    return row


def unlinked_refs(row):
    """外したまま (付け直していない) の言葉とタスク"""
    return {u['ref'] for u in row.get('unlinked') or [] if isinstance(u, dict) and u.get('ref') and not u.get('relinked')}


def link(data, row, words=(), tasks=(), now_s=None, relink_by=None, reopen=True):
    """要求に言葉とタスクを足す。済んだ要求に新しい言葉が付いたら開き直す。
    request unlink で外したものは、付け直す人 (relink_by。request add の手) がいるときだけ付け直し、外した記録に付け直しを足す。
    答えの振り分けなどの自動の結び付けでは付け直さない (外したのを黙って戻さない)。
    reopen=False は、誤ったつながりを別の要求へ移すとき (request unlink --to)。済んだ要求に移しても開き直さない (新しい依頼ではないので)"""
    gone = unlinked_refs(row)
    if gone:
        back = [r for r in (*words, *tasks) if r in gone] if relink_by else []
        for u in row.get('unlinked') or []:
            if isinstance(u, dict) and u.get('ref') in back and not u.get('relinked'):
                u['relinked'] = {'at': _fmt(now_s or time.time()), 'by': relink_by}
        words = [w for w in words if w not in gone or w in back]
        tasks = [t for t in tasks if t not in gone or t in back]
    fresh = [w for w in words if w not in row['words']]
    row['words'] += fresh
    for w in fresh:
        data['none'].pop(w, None)
    more = [t for t in tasks if t not in row['tasks']]
    row['tasks'] += more
    if fresh or more:
        row['touched_at'] = _fmt(now_s or time.time())
        if reopen and row['state'] in ('done', 'stopped'):
            closed = row.pop('closed', None)
            if 'result' in row:  # 前の結果は開き直しの記録に移す (閉じ直したら埋め直す)
                closed = {**(closed or {}), 'result': row.pop('result')}
            row.setdefault('reopened', []).append(closed)
            row['state'] = 'open'


# ---- 誰の番かと次の手 (要求を記録するときにモデルが要求ごとに書く) ----
TURNS = ('owner', 'worker', 'other', 'none')
TURN_TITLES = {'owner': 'あなたの番', 'worker': '担当が作業中', 'other': 'ほかを待っている', 'none': '誰も持っていない'}
TURN_NOTES = {'owner': '担当か窓口が、あなたの答えか操作を待っている', 'worker': '', 'other': 'ほかの担当・チェック・リリースなどを待っている',
              'none': '開いたままなのに、動かす担当がいない'}
NEXT_MAX = 200


def set_turn(row, turn, text, by='', now_s=None):
    """要求の誰の番か (TURNS) と次の手の文を書く。by は次の手を動かす担当 (無ければ空)"""
    if turn not in TURNS:
        raise ValueError(f'誰の番かは {" / ".join(TURNS)} のどれか')
    text = ' '.join(str(text or '').split())[:NEXT_MAX]
    if not text:
        raise ValueError('次の手の文が要る')
    row['turn'] = {'who': turn, 'next': text, 'at': _fmt(now_s or time.time()), **({'by': by} if by else {})}


def turn_stale(row):
    """開いた要求の誰の番かが無いか、書いた後に言葉かタスクが足された (古い)"""
    t = row.get('turn') or {}
    return not t.get('who') or str(row.get('touched_at') or '') > str(t.get('at') or '')


def sorted_words(data):
    return {w for r in data['rows'] for w in r['words']} | set(data['none'])


def by_task(data, task):
    return next((r for r in reversed(data['rows']) if task in r['tasks']), None)


def for_item(data, item):
    """チケットの要求: そのチケットか、チケットのタスクが付いた要求。担当が同じだけでは付けない (別の件の PR が入ったときに、作っていない依頼まで済みになる)"""
    item = item or {}
    return by_task(data, f"item:{item.get('id')}") or (by_task(data, f"ledger:{item['ledger_row']}") if item.get('ledger_row') else None)


def link_shown_items(data, state, now_s=None):
    """一覧に出たチケットを、同じタスクの要求に付ける (本人に聞いている間は黙れるように、答えの前に付ける)"""
    for t in state.get('todo') or []:
        row = for_item(data, t)
        if row and row['state'] in ('open', 'hold'):
            link(data, row, (), [x for x in item_tasks(t) if x.startswith(('item:', 'pr:'))] + item_row(t, state), now_s)


def items_by_id(state):
    return {t['id']: t for k in ('questions', 'todo_drafts', 'todo_waiting', 'todo') for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')}


def item_tasks(item):
    out = [f"item:{item['id']}"]
    if item.get('ledger_row'):
        out.append(f"ledger:{item['ledger_row']}")
    if item.get('child'):
        out.append(f"child:{item['child']}")
    return out + [f'pr:{p}' for p in coord_common.pr_field_refs(item.get('pr'))]


def item_row(item, state):
    """チケットが結ぶ開いたタスク (task)。答えた後もこのタスクが残るので、要求が開いたタスクの無いまま残らない"""
    task = str(item.get('task') or '')
    return [f'ledger:{task}'] if task in _rows(state) else []


def is_go(choices):
    text = ' / '.join(choices or [])
    return bool(_pattern('request_go').search(text)) and not _pattern('request_not_go').search(text)


def sort_answers(data, words, answers, state, now_s=None):
    """チケットへの答えを、チケットの要求に自動で付ける。付いた言葉の id を返す (AI の判定は使わない)"""
    items = items_by_id(state)
    answer_of = {coord_owner_words.word_id(f'answer:{i}'): a for i, a in enumerate(answers)}
    known, out = sorted_words(data), []
    for w in words:
        a = answer_of.get(w['id'])
        if w['id'] in known or w['at'] < data['since'] or not a:
            continue
        item = items.get(a.get('question_id')) or {'id': a.get('question_id')}
        note, choices = str(a.get('note') or '').strip(), a.get('choices') or []
        row = for_item(data, item)
        if not note and choices and all(_pattern('request_said_done').match(c) for c in choices):
            data['none'][w['id']] = '本人が済ませた・見たという選択'
        elif row:
            link(data, row, [w['id']], [t for t in item_tasks(item) if t.startswith(('item:', 'pr:'))] + item_row(item, state), now_s)
        elif note or is_go(choices):  # 作ると決めた選択か、チケットへのコメント。決めただけの選択は窓口が分ける
            new(data, str(item.get('title') or a.get('question_id'))[:80], '依頼', [w['id']], item_tasks(item) + item_row(item, state), _sec(a.get('at')) or now_s)
        else:
            continue
        out.append(w['id'])
    return out


def unsorted(data, words, trace, now_s):
    """30 分たっても、要求にも「応える物が無い」にもなっていない言葉 (古い順)"""
    known, line = sorted_words(data), _fmt(now_s - UNSORTED_S)
    return [w for w in words if data['since'] and data['since'] <= w['at'] <= line and w['id'] not in known
            and (trace.get(w['id']) or {}).get('state') != 'no_action']


def _rows(state):
    return {str(r.get('id')): r for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows if isinstance(r, dict)}


def pr_refs(row, state):
    """要求の PR: 書いた PR と、要求のタスク・チケットが持つ PR"""
    refs = [t[3:] for t in row['tasks'] if t.startswith('pr:')]
    led = {**{str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}, **_rows(state)}
    items = items_by_id(state)
    for t in row['tasks']:
        kind, _, name = t.partition(':')
        src = led.get(name) if kind == 'ledger' else items.get(name) if kind == 'item' else None
        refs += coord_common.pr_field_refs((src or {}).get('pr'))
    return list(dict.fromkeys(refs))


def open_tasks(row, state, pr):
    """まだ開いているタスク (タスク・一覧のチケット・PR)。担当は数えない"""
    led, out = _rows(state), []
    shown = {t.get('id') for k in ('todo', 'todo_waiting', 'todo_drafts') for t in state.get(k) or []}
    for t in row['tasks']:
        kind, _, name = t.partition(':')
        if (kind == 'ledger' and name in led) or (kind == 'item' and name in shown):
            out.append(t)
    return out + [f'pr:{p}' for p in pr_refs(row, state) if (pr(p) or {}).get('state') not in ('merged', 'closed')]


def effect_only(r, now_s):
    """タスク r の残りが、もう入れた物の効果を後の日に見ることだけか。見る日が来ていれば、今の仕事なので数えない"""
    needs = str(r.get('needs') or '')
    return _sec(r.get('revisit_at')) > now_s and bool(_pattern('effect_look').search(needs)) and not _pattern('effect_work').search(needs) \
        and bool(_pattern('effect_task').search(f"{r.get('what') or ''} {needs}"))


def blocking_tasks(row, state, pr, now_s=None):
    """済みにするのを止める開いたタスク。効果を後で見るだけのタスクは止めない (タスクは開いたまま残る)"""
    led, now_s = _rows(state), now_s or time.time()
    return [t for t in open_tasks(row, state, pr) if not (t.startswith('ledger:') and effect_only(led[t[7:]], now_s))]


def child_moved(child, config=None):
    """担当の最後の報告か commit の時刻 (秒)"""
    reports = coord_common.read_reports(child)
    last = max([_sec(r.get('at')) for r in reports if isinstance(r, dict)] or [0.0])
    wt = coord_common.resolve_worktree(child, config if config is not None else load_config())
    try:
        r = subprocess.run(['git', '-C', wt, 'log', '-1', '--format=%ct'], capture_output=True, text=True, timeout=15) if wt and os.path.isdir(wt) else None
        return max(last, float(r.stdout.strip() or 0)) if r and r.returncode == 0 else last
    except (OSError, ValueError, subprocess.SubprocessError):
        return last


def open_rows_of(row, state):
    """要求の、まだ開いているタスク {id: タスク} (監視しない区分を除く)"""
    led = {str(r.get('id')): r for sec, rows in (state.get('ledger') or {}).items() if sec not in skip_sections() and isinstance(rows, list) for r in rows if isinstance(r, dict)}
    return {t[7:]: led[t[7:]] for t in row['tasks'] if t.startswith('ledger:') and t[7:] in led}


def workers(row, state):
    """要求を渡す担当: 書いた担当と、要求のタスクを持つ担当"""
    movers = [r.get('mover') or {} for r in open_rows_of(row, state).values()]
    return {t[6:] for t in row['tasks'] if t.startswith('child:')} | {m.get('name') for m in movers if m.get('kind') == 'child'}


def unanswered(item, answers):
    shown = max(str(item.get(k) or '') for k in ('published_at', 'revised_at', 'reply_at'))
    return not any(a.get('question_id') == item.get('id') and str(a.get('at') or '') > shown for a in answers)


class Watch:
    """要求の監視の材料 (1 回の監視の間だけ使う)"""

    def __init__(self, data, state, answers, words_at, pr, live, child_at=None, reports=None):
        self.data, self.state, self.answers, self.words_at, self.pr, self.live = data, state, answers, words_at, pr, live
        self.items = items_by_id(state)
        self.cards = {c.get('key'): ' '.join(str(c.get(k) or '') for k in ('stage', 'now', 'next')) for c in state.get('children') or []}
        self._child_at, self._reports, self._memo, self._said = child_at or child_moved, reports or coord_common.read_reports, {}, {}
        self.load = {}  # 担当 → その担当が渡す開いた要求の数
        for r in data['rows']:
            for c in workers(r, state) if r['state'] == 'open' else ():
                self.load[c] = self.load.get(c, 0) + 1

    def child_at(self, child):
        if child not in self._memo:
            self._memo[child] = self._child_at(child)
        return self._memo[child]

    def said(self, child, keys):
        """担当の報告のうち、keys (タスク・チケット・PR・要求の id) のどれかに触れたものの時刻"""
        if child not in self._said:
            self._said[child] = [(_sec(x.get('at')), str(x.get('text') or '')) for x in self._reports(child) if isinstance(x, dict)]
        hit = [re.compile(re.escape(k) + r'(?![\w-])') for k in keys]
        return [at for at, text in self._said[child] if any(h.search(text) for h in hit)]

    def moved(self, row, keys, kids):
        """keys に結び付く動きの最後の時刻。担当の報告は keys に触れたものだけ。担当がこの要求だけを渡すか、カードに keys があれば、その担当の報告と commit も数える"""
        times = [0.0]
        for c in kids:
            times += self.said(c, keys)
            if c in self.live and (self.load.get(c, 0) <= 1 or any(k in self.cards.get(c, '') for k in keys)):
                times.append(self.child_at(c))
        for k in keys:
            item = self.items.get(k)
            times += [_sec(item.get(f)) for f in ('drafted_at', 'published_at', 'revised_at', 'reply_at')] if item else []
            if '#' in k:
                times.append(float((self.pr(k) or {}).get('updated_s') or 0))
        return max(times)

    def asking(self, ids):
        return any(t.get('id') in ids and unanswered(t, self.answers) for t in self.state.get('todo') or [])


def stalled(w, now_s):
    """止まっている所 [(要求, タスクの id か '', わけ)]。w は Watch。
    開いたタスクが 2 つ以上ある要求は行ごとに見る。
    渡す担当がいなければ 1 時間、いれば 12 時間で出す (外の出来事を待つタスク・窓口が持つタスク・担当が閉じたタスクは、渡す担当がいない)。
    黙るのは本人の保留・そのタスクか要求を本人に聞くチケットが一覧にある間・社内の人が動かすタスクだけ"""
    out = []
    for r in w.data['rows']:
        if r['state'] != 'open':
            continue
        rows = open_rows_of(r, w.state)
        direct = {t[6:] for t in r['tasks'] if t.startswith('child:')}
        item_ids = {t[5:] for t in r['tasks'] if t.startswith('item:')}
        if not r['tasks']:
            if now_s - _sec(r['opened_at']) >= UNSORTED_S:
                out.append((r, '', 'タスクが 1 つも無い'))
            continue
        said_at = max([_sec(r['opened_at'])] + [_sec(w.words_at.get(x)) for x in r['words']])
        if len(rows) <= 1:
            kids, only = workers(r, w.state), next(iter(rows.values()), {})
            if w.asking(item_ids) or (only.get('mover') or {}).get('kind') == 'person':
                continue
            keys = [r['id']] + [t.partition(':')[2] for t in r['tasks'] if not t.startswith('child:')] + pr_refs(r, w.state)
            base = max(said_at, _sec((only.get('mover') or {}).get('at')) if kids & w.live else 0)
            units = [(next(iter(rows), ''), kids, keys, base)]
        else:
            units = []
            for rid, led in rows.items():
                m = led.get('mover') or {}
                mine = {t['id'] for t in w.items.values() if t.get('ledger_row') == rid} | ({m.get('name')} if m.get('kind') == 'owner' else set())
                if m.get('kind') == 'person' or w.asking(mine):
                    continue
                kids = {m['name']} if m.get('kind') == 'child' else {c for c in direct if rid in w.cards.get(c, '')}
                base = max(_sec(r['opened_at']), _sec(led.get('added_at')), _sec(m.get('at')) if m.get('kind') == 'child' else 0)
                units.append((rid, kids, [rid, *sorted(mine), *coord_common.pr_field_refs(led.get('pr'))], base))
        for rid, kids, keys, base in units:
            if not kids & w.live:
                if now_s - base >= NO_WORKER_S:
                    out.append((r, rid, '渡す担当がいない'))
                continue
            quiet = now_s - max(base, w.moved(r, [k for k in keys if k], kids))
            if quiet >= STALL_S:
                out.append((r, rid, f'{int(quiet // 3600)} 時間動いていない'))
    return out


def waits_on_closed(state):
    """閉じたチケットを待ったままのタスク [(タスクの id, チケットの id)]。動かす人 (本人・出来事) か待ちの欄が、もう一覧にも作り直しにも無いチケットを指すもの。"""
    gone = {t.get('id') for t in state.get('questions') or [] if not t.get('held')} - {t.get('id') for k in ('todo', 'todo_waiting', 'todo_drafts') for t in state.get(k) or []}
    out = []
    for sec, rows in (state.get('ledger') or {}).items():
        for r in rows if isinstance(rows, list) and sec not in skip_sections() else ():
            m = r.get('mover') or {}
            named = [m.get('name')] if m.get('kind') in ('owner', 'event') else []
            words = [x for t in named + [b.get('on') for b in r.get('blocked_by') or []] for x in re.findall(r'[A-Za-z][\w-]+', str(t or ''))]
            out += [(str(r.get('id')), x) for x in dict.fromkeys(words) if x in gone]
    # 待ちを文にだけ書いたタスク
    for _, rid, text in coord_common.owner_wait_rows_without_item(state):
        hit = next((x for x in re.findall(r'[A-Za-z][\w-]+', text) if x in gone), None)
        if hit and (str(rid), hit) not in out:
            out.append((str(rid), hit))
    return out


def close_merged(data, state, pr, words_at, now_s):
    """依頼の PR が全部入り、開いたタスクが無ければ済みにする。配るバージョンに入るだけの PR (ships_later) は配り終えるまで済みにしない。閉じた要求を返す"""
    done = []
    for r in data['rows']:
        if r['state'] != 'open' or r['kind'] != '依頼':
            continue
        refs = pr_refs(r, state)
        facts = [pr(p) or {} for p in refs]
        if not any(f.get('state') == 'merged' for f in facts) or any(f.get('state') not in ('merged', 'closed') or f.get('ships_later') for f in facts):
            continue
        # 言葉より前に入った PR では済まない (前の PR への続きの依頼)
        if max(float(f.get('merged_s') or 0) for f in facts) < max([_sec(words_at.get(w)) for w in r['words']] or [0]) or open_tasks(r, state, pr):
            continue
        r['state'], r['closed'] = 'done', {'at': _fmt(now_s), 'by': ' '.join(refs) + ' が入った'}
        done.append(r)
    return done


GO_WORDS = re.compile(r'進める|入れる|作る|やる|採用|この計画|おすすめ|実装|直す|出す|載せる')
STOP_CHOICE = re.compile(r'(やらない|作らない|入れない|いらない|要らない|取り下げる?)')  # 選んだ選択肢がこの語だけのとき (「入れない: 新しい棚を待つ」のように続きがあれば判定できない)
FINISH_FILE = os.path.join(DASH, 'requests-finish.json')  # 開いたままでタスクが全部閉じた依頼の 3 分け (証拠あり・残りあり・判定できない)
FINISH_WAIT_S = 30 * 60
FINISH_FROM_FILE = os.path.join(DASH, 'requests-finish-from.json')  # 自動で閉じ始めた時刻 (requests.json は未知のキーを落とすので別のファイル)
HISTORY_FILE = os.path.join(DASH, 'quiet-history.jsonl')  # 放置の件数の記録 (1 時間に 1 行)


def _answer_of(qid, answers):
    mine = [a for a in answers if isinstance(a, dict) and a.get('question_id') == qid]
    return max(mine, key=lambda a: str(a.get('at') or ''), default=None)


def replaced_by(item_id, state):
    """閉じたチケットの置き換え先の id (無ければ空)。置き換え先のチケットの reissue_of か、閉じた理由 (closed_note) の「<id> で置き換えた」に残っている"""
    qs = [q for q in state.get('questions') or [] if isinstance(q, dict)]
    for q in qs:
        if item_id in (q.get('reissue_of') or []) and q.get('id') != item_id:
            return str(q.get('id'))
    for q in qs:
        if q.get('id') == item_id:
            m = re.search(r'([\w-]{4,}) で置き換えた', str(q.get('closed_note') or ''))
            return m.group(1) if m else ''
    return ''


def finish_status(row, state, answers, pr):
    """タスクが全部閉じた依頼を 3 つに分ける: (種類, 根拠の文のリスト, 証拠の最後の時刻 s)。
    evidence = 最後のタスクに済んだ証拠がある (PR が入った・作業の記録に verified がある・本人が「やらない・いらない」と答えた の 3 つだけ。選択肢を選んだだけでは証拠にしない)。
    remaining = 閉じたチケットの最後の答えが「進める・入れる・作る」なのに、その後の PR も verified のタスクも無い (作る前に済みにしない)。
    unknown = 証拠が見つからない (置き換え・取り下げで閉じたチケット、verified の無いタスク)。置き換え先は自動でたどれないので判定できないに入れる"""
    done = {str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}
    basis, unknown, go_items, built, last = [], [], [], False, 0.0
    for t in row['tasks']:
        kind, _, name = t.partition(':')
        if kind == 'pr':
            f = pr(name) or {}
            if f.get('state') == 'merged':
                built, last = True, max(last, float(f.get('merged_s') or 0))
                basis.append(f'{name} が入った')
            else:
                unknown.append(f'{name} は入らずに閉じた')
        elif kind == 'ledger':
            r = done.get(name)
            if r and r.get('verified'):
                built, last = True, max(last, _sec(r.get('closed_at')))
                basis.append(f'タスク {name} は verified で閉じた')
            else:
                unknown.append(f'タスク {name} は verified が無い')
        elif kind == 'item':
            cur, a, via = name, _answer_of(name, answers), []
            while not a and len(via) < 5 and replaced_by(cur, state):  # 置き換え・取り下げで閉じたチケットは、置き換え先をたどる
                cur = replaced_by(cur, state)
                via.append(cur)
                a = _answer_of(cur, answers)
            text = ' '.join([str(a.get('note') or '')] + [str(c) for c in a.get('choices') or []]) if a else ''
            at_note = f"チケット {name}" + (f" (置き換え先 {' → '.join(via)})" if via else '')
            if not a:
                unknown.append(f'{at_note} は本人の答え無しで閉じた (置き換え先も答え無し)')
            elif any(STOP_CHOICE.fullmatch(re.sub(r'\s*[(（][^)）]*[)）]\s*$', '', str(c)).strip()) for c in a.get('choices') or []):
                last = max(last, _sec(a.get('at')))
                basis.append(f'{at_note}: 本人が「やらない」と答えた')
            elif GO_WORDS.search(text):
                go_items.append(name)
                last = max(last, _sec(a.get('at')))
            else:
                unknown.append(f'{at_note}: 選択肢を選んだだけで、やる・やらないの答えが読めない')
    if unknown:
        return 'unknown', unknown + basis, last
    if go_items and not built:
        return 'remaining', [f'チケット {x}: 最後の答えが「進める」系で、その後の PR もタスクも無い' for x in go_items], last
    return 'evidence', basis, last


def finish_report(data, state, answers, pr):
    """開いた依頼のうちタスクが全部閉じた物の 3 分け [{id, what, class, basis, last_s}] (担当が 1 件ずつ見て閉じる一覧)"""
    out = []
    for r in data['rows']:
        if r['state'] != 'open' or r['kind'] not in ('依頼', '頼み') or not any(not t.startswith('child:') for t in r['tasks']) or open_tasks(r, state, pr):
            continue
        kind, basis, last = finish_status(r, state, answers, pr)
        out.append({'id': r['id'], 'what': str(r['what'])[:80], 'class': kind, 'basis': basis, 'last_s': last})
    return out


def finish_from(now_s=None):
    """自動で閉じる・タスクを作るのを始めた時刻 (最初に呼んだ時刻を FINISH_FROM_FILE に残す。これより前に証拠が出た依頼には当てない)"""
    got = (read_json(FINISH_FROM_FILE, {}) or {}).get('at')
    if not got:
        got = _fmt(now_s or time.time())
        write_json_atomic(FINISH_FROM_FILE, {'at': got})
    return got


def close_finished(data, state, answers, pr, now_s, words=()):
    """依頼のタスクが全部閉じ、最後のタスクに済んだ証拠があるときだけ、最後のタスクと一緒に済みにする。閉じた要求を返す。
    証拠が無い (unknown)・作る前 (remaining) は閉じない。今ある分には当てない: finish_from (FINISH_FROM_FILE) より後に証拠が出た依頼だけ。
    旧い呼び名 (頼み) の依頼も拾う。質問は答えで閉じるので対象外"""
    start, done = _sec(finish_from(now_s)), []
    by = {x['id']: x for x in finish_report(data, state, answers, pr)}
    for r in data['rows']:
        x = by.get(r['id'])
        if not x or x['class'] != 'evidence' or x['last_s'] < start or now_s - _sec(r.get('touched_at') or r['opened_at']) < FINISH_WAIT_S:
            continue
        late = late_word(r, words)
        if late and x['last_s'] < _sec(late['at']):
            continue  # 証拠の後に本人の言葉が付いた
        r['state'], r['closed'] = 'done', {'at': _fmt(now_s), 'by': '最後のタスクに済んだ証拠: ' + ' / '.join(x['basis'])[:200]}
        done.append(r)
    return done


def remaining_args(row, task_id):
    """残りがある依頼のタスクを足す coord.py ledger add の引数。付け先は config の ledger_steward、無ければ窓口 (担当が付いた依頼には作らないので、仕事を持っている担当の上限に当たらない)"""
    steward = str((load_config() or {}).get('ledger_steward') or '')
    to = f'child:{steward}' if steward else 'coord'
    return ['ledger', 'add', '--section', 'unassigned', '--status', '未着手', '--id', task_id, '--request', row['id'], '--to', to,
            '--what', f"{str(row['what'])[:50]}: 本人が「進める」と答えた後の実装が残っている",
            '--from', f"依頼 {row['id']} のチケットが閉じたが、その後の PR もタスクも無い",
            '--needs', '実装のタスクか PR を足す。やらないと決まっていれば本人の答えの記録を足して依頼を閉じる']


def _run_coord(args):
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        return subprocess.run([sys.executable, os.path.join(here, 'coord.py'), *args], capture_output=True, text=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def add_remaining_tasks(data, report, now_s, run=None):
    """「残りがある」依頼にタスクを 1 つ自動で作る (依頼に 1 回だけ。coord.py ledger add --request が結んだタスク remain-<依頼 id> が要求の tasks に残る)。今ある分 (finish_from より前) と、担当が付いた依頼には作らない"""
    start, made = _sec(finish_from(now_s)), []
    for x in report:
        r = find(data, x['id'])
        if x['class'] != 'remaining' or not r or f"ledger:remain-{r['id']}" in r['tasks'] or x['last_s'] < start:
            continue
        live = set((load_config() or {}).get('children') or {})
        if any(t.startswith('child:') and t[6:] in live for t in r['tasks']):  # 閉じた担当は、仕事を持っていないので数えない
            continue  # 担当が付いている (まだ生きている) 依頼は、その担当が実装を持っている。タスクを足すと担当の上限に当たるので、一覧 (requests-finish.json) に出すだけにする
        task_id = f"remain-{r['id']}"
        if (run or _run_coord)(remaining_args(r, task_id)):
            r['tasks'].append(f'ledger:{task_id}')  # coord.py ledger add --request が結ぶ物と同じ (記録は requests.json の tasks に残る)
            made.append(task_id)
    return made


FOLLOW_FROM_FILE = os.path.join(DASH, 'requests-follow-from.json')  # follow_merged を始めた時刻 (今ある分には当てない)


def follow_merged(data, state, pr, now_s, run=None):
    """PR が入って監視が閉じたタスクが、依頼の最後の開いたタスクだったとき、「済みにするか、次のタスクを作る」タスクを 1 つ作る。作ったタスクの id を返す。
    監視が閉じるときは決める人がいないので、閉じた後に作る。自動で済みになる依頼が先に閉じるように、FINISH_WAIT_S 待つ"""
    start, last = (read_json(FOLLOW_FROM_FILE, {}) or {}).get('at'), {}
    if not start:
        start = _fmt(now_s)
        write_json_atomic(FOLLOW_FROM_FILE, {'at': start})
    done = {str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}
    for r in data['rows']:
        if r['state'] != 'open' or any(isinstance(w, dict) and w.get('state') == 'waiting' for w in r.get('waits') or []) or open_tasks(r, state, pr):
            continue
        rows = [done[t[7:]] for t in r['tasks'] if t.startswith('ledger:') and t[7:] in done]
        d = max(rows, key=lambda x: _sec(x.get('closed_at')), default=None)
        if d and d.get('closed_how') == 'pr_merged' and _sec(start) <= _sec(d.get('closed_at')) <= now_s - FINISH_WAIT_S:
            last.setdefault(str(d['id']), []).append(r)
    steward, made = str((load_config() or {}).get('ledger_steward') or ''), []
    for closed, rows in last.items():
        new = f'close-{closed}'
        if new in done or f'ledger:{new}' in {t for r in rows for t in r['tasks']}:
            continue
        ids = ' '.join(r['id'] for r in rows)
        if (run or _run_coord)(['ledger', 'add', '--section', 'unassigned', '--status', '未着手', '--id', new, '--request', rows[0]['id'],
                                '--to', f'child:{steward}' if steward else 'coord', '--what', f"PR が入って閉じた {closed} の依頼 ({ids}) を、済みにするか、次のタスクを作る",
                                '--from', f"タスク {closed} が閉じて、依頼 {ids} に開いたタスクが無くなった", '--needs', '依頼の原文を読み、このタスクを ledger done で閉じる (依頼ごとの済み・次のタスクを聞かれる)']):
            made.append(new)
            for r in rows[1:]:
                (run or _run_coord)(['request', 'add', r['id'], '--task', f'ledger:{new}'])
    return made


def stall_task_args(row, why):
    """同じ依頼の「動いていない」の通知が 2 回目になったときに足すタスクの coord.py ledger add の引数。ledger_steward (config) があればその担当、無ければ窓口。
    閉じるまで消えない (手を打った内容が残るまで)"""
    steward = str((load_config() or {}).get('ledger_steward') or '')
    return ['ledger', 'add', '--section', 'unassigned', '--status', '未着手', '--id', f"stall-{row['id']}", '--request', row['id'],
            '--to', f'child:{steward}' if steward else 'coord',
            '--what', f"{str(row['what'])[:50]}: 「動いていない」の通知が 2 回になった",
            '--from', f"依頼 {row['id']} の通知 ({why})", '--needs', '閉じ忘れなら証拠を見て閉じ、止まっているなら担当に次の手を付ける。手を打った内容を状態の欄に残す']


NEGLECT_COUNT_FILE = os.path.join(DASH, 'neglect-count.json')  # LEDGER-NEGLECT の全部の件数 (放置の検出が書く)


def record_quiet_history(quiet_ids, open_n, now_s, queue=None):
    """放置の件数を 1 時間に 1 行残す: 動いていない依頼の件数 (quiet)・開いた依頼の数 (open)・LEDGER-NEGLECT の全部の件数 (neglect)・PR を入れる順番か先の PR を待つ数 (queue_n) といちばん長い待ち (queue_oldest_h)。
    放置を増やさない目的が満たせているかを、日ごとの推移で見るため"""
    try:
        lines = open(HISTORY_FILE).read().splitlines() if os.path.exists(HISTORY_FILE) else []
        if lines and now_s - _sec(json.loads(lines[-1]).get('at')) < 3600:
            return
        neglect = (read_json(NEGLECT_COUNT_FILE, {}) or {}).get('n')
        with open(HISTORY_FILE, 'a') as f:
            f.write(json.dumps({'at': _fmt(now_s), 'quiet': len(quiet_ids), 'open': open_n, 'neglect': neglect, 'queue_n': (queue or {}).get('n'), 'queue_oldest_h': (queue or {}).get('oldest_h')}, ensure_ascii=False) + '\n')
    except (OSError, ValueError):
        pass


PR_FILE = os.path.join(DASH, 'request-prs.json')
PR_FRESH_S = 30 * 60


def _utc(v):
    return calendar.timegm(time.strptime(v[:19], '%Y-%m-%dT%H:%M:%S')) if v else 0


def pr_fact(ref, now_s=None, path=None, view=None):
    """PR の {state, merged_s, updated_s, ships_later}。入った PR は読み直さない。読めなければ前のコピーか None"""
    now_s = now_s or time.time()
    path = path or PR_FILE
    cache = read_json(path, {})
    hit = cache.get(ref)
    if hit and (hit.get('state') == 'merged' or now_s - hit.get('read_s', 0) < PR_FRESH_S):
        return hit
    repo, n = coord_common.pr_repo_num(ref.lstrip('#'))
    p = (view or codehost.pr_view)(n, repo=repo, fields='state,merged_at,updated_at,files') if repo else None
    if not p:
        return hit
    later = tuple(layers.value('later_release_paths') or ())  # ここを変える PR は、入っただけでは使う人に届かない (配るバージョンを出して済む)
    fact = {'state': p.get('state'), 'merged_s': _utc(p.get('merged_at')), 'updated_s': _utc(p.get('updated_at')),
            'ships_later': bool(later) and any(str(f).startswith(later) for f in p.get('files') or []), 'read_s': now_s}
    write_json_atomic(path, {**read_json(path, {}), ref: fact})
    return fact


def add_meeting_word(quote, meeting, at):
    """会議での本人の言葉を発言の記録に 1 つ足し、id を返す (同じ会議の同じ言葉は 1 回)"""
    wid = coord_owner_words.word_id(f'meeting:{meeting}:{quote}')
    with file_lock(coord_owner_words.WORDS):
        if not any(w['id'] == wid for w in coord_owner_words.read_rows()):
            with open(coord_owner_words.WORDS, 'a', encoding='utf-8') as f:
                f.write(json.dumps({'id': wid, 'at': at, 'place': '会議', 'meeting': meeting, 'text': f'[会議 {meeting}] {quote}'[:3000]}, ensure_ascii=False) + '\n')
    return wid


def owner_said(text, words=None):
    """本人が本当にそう言ったか (発言の記録にその文がある)。空白・句読点・括弧の違いは見ない (「止めて, 保留」を「止めて、保留」と引いても当たる)。
    記録に無ければ、窓口のタブに書いたばかりでまだ集めていない発言かもしれないので、1 回集め直してから見る"""
    squeeze = lambda t: re.sub(r'[\s、。，,.．!！?？「」『』()（）]+', '', str(t or ''))  # noqa: E731
    text = squeeze(text)
    if len(text) < 4:
        return False
    found = lambda rows: any(text in squeeze(w.get('text')) for w in rows)  # noqa: E731
    if words is not None:
        return found(words)
    if found(coord_owner_words.read_rows()):
        return True
    try:
        coord_owner_words.collect()
    except Exception:  # noqa: BLE001  集め直せなくても、今ある記録で決める
        return False
    return found(coord_owner_words.read_rows())


def late_word(row, words):
    """要求が開いた後に付いた、本人の最後の言葉 (選択肢を選んだだけの答えは除く)。無ければ None"""
    late = [w for w in words if w['id'] in row['words'] and not w.get('choice_only') and str(w.get('at') or '') > str(row['opened_at'])]
    return max(late, key=lambda w: str(w['at'])) if late else None


EVIDENCE_AT = re.compile(r'(?<![\d/-])(?:(\d{4})[-/])?(\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?!\d)')


def evidence_s(evidence, pr, now_s=None):
    """証拠の文が指す一番遅い時刻 (書いてある日時と、入った PR の時刻)。まだ来ていない日時は数えない。無ければ 0"""
    now_s, out = now_s or time.time(), [0.0]
    for y, mo, d, h, mi in EVIDENCE_AT.findall(evidence):
        try:
            t = time.mktime(time.strptime(f'{y or time.localtime(now_s).tm_year}-{mo}-{d} {h}:{mi}', '%Y-%m-%d %H:%M'))
        except ValueError:
            continue
        out.append(t if t <= now_s else 0.0)
    for ref in re.findall(r'(?:PR)?([A-Za-z0-9_./-]*#\d+)', evidence):
        f = pr(ref) or {}
        out.append(float(f.get('merged_s') or 0) if f.get('state') == 'merged' else 0.0)
    return max(out)


def finish_error(row, evidence, state, pr, words=()):
    """済みにできない理由。ローカルのコードや決定の記録だけでは済みにしない。本人の言葉が後から付いた要求は、それより前の証拠でも済みにしない"""
    left = blocking_tasks(row, state, pr)
    if left:
        return f"開いたタスクが残っている: {' '.join(left)} (別の話のタスクなら request unlink で結びを外す)"
    ev = str(evidence or '').strip()
    if len(ev) < 4:
        return '--evidence に、入った PR・配ったバージョン・渡した物 (URL・チケット)・答えた時刻を書く'
    if row['kind'] == '依頼' and re.fullmatch(r'[0-9a-f]{7,40}', ev):
        return 'commit だけでは済みにしない。入った PR か、配った・渡した証拠を書く'
    m = re.fullmatch(r'(?:PR\s*)?([^\s#]*#\d+)', ev)
    if m and (pr(m.group(1)) or {}).get('state') != 'merged':
        return f'{m.group(1)} はまだ入っていない'
    late = late_word(row, words)
    if late and evidence_s(ev, pr) < _sec(late['at']) // 60 * 60:  # 証拠の時刻は分までしか書かない
        return (f"本人が {late['at'][:16]} に「{coord_cut.cut(late.get('text'), 80, coord_cut.word_how(late['id']))}」と書いている。それより前の証拠では済みにできない。"
                'この言葉に何をしたかを、その日時 (M/D HH:MM) か入った PR の番号を付けて書く')
    return None


def asked_again(words, since_s, until_s):
    """本人が進みや抜けを聞き直した回数 (言い回しはレイヤーの値 asked_again)"""
    again = re.compile(str(layers.value('asked_again') or coord_lang.phrase('asked_again')))
    return sum(1 for w in words if since_s <= _sec(w.get('at')) < until_s and not w.get('choice_only') and again.search(str(w.get('text') or '')))


def daily_counts(since_s, until_s, data=None, words=None):
    data = load() if data is None else data
    inside = lambda t: since_s <= _sec(t) < until_s  # noqa: E731
    return {'open': sum(r['state'] == 'open' for r in data['rows']), 'opened': sum(inside(r['opened_at']) for r in data['rows']),
            'done': sum(r['state'] == 'done' and inside((r.get('closed') or {}).get('at')) for r in data['rows']),
            'asked_again': asked_again(coord_owner_words.read_rows() if words is None else words, since_s, until_s)}


def refresh(now_s=None, pr=None):
    """答えを要求に付け、入った PR の要求を閉じ、閉じた要求の結果を記録から埋める。(データ, 付いていない言葉, 止まっている要求) を返す。監視が 10 分ごとに呼ぶ"""
    now_s = now_s or time.time()
    pr = pr or pr_fact
    state, answers, words = read_json(STATE, {}), read_json(ANSWERS, []), coord_owner_words.read_rows()
    words_at = {w['id']: w['at'] for w in words}
    data = load()
    if not data['since']:
        return data, [], []
    # PR はキーの外で先に読む (コードホストへの問い合わせは遅い)。結果を埋める閉じた要求の PR も読む (入った PR はコピーから)
    facts = {p: pr(p) for r in data['rows'] if r['state'] == 'open' for p in pr_refs(r, state)}
    facts.update({p: pr(p) for r in data['rows'] if r['state'] in CLOSED_STATES and not result_done(r.get('result'))
                  for p in result_pr_refs(r, state)})
    try:
        pairs = chat_pairs()
    except Exception as e:  # noqa: BLE001  チャットが読めなくても、結果の残りは埋める
        print('chat error', e, flush=True)
        pairs = []
    import coord_quiet
    try:  # モデルを呼ぶので、キーの外で先に見る
        again = coord_quiet.new_complaints(data, words, now_s, DASH)
    except Exception as e:  # noqa: BLE001  見られなくても監視は止めない (見た記録を残さないので、次の回にもう一度見る)
        print('quiet request error', e, flush=True)
        again = []
    with Edit() as data:
        coord_quiet.reopen(data, again, now_s)
        sort_answers(data, words, answers, state, now_s)
        link_shown_items(data, state, now_s)
        close_merged(data, state, facts.get, words_at, now_s)
        close_finished(data, state, answers, facts.get, now_s, words)
        fill_results(data, state, answers, words, facts.get, pairs, now_s)
        data = {**data}
    quiet = stalled(Watch(data, state, answers, words_at, facts.get, set((load_config() or {}).get('children') or {})), now_s)
    facts.update({p: pr(p) for p in set(order_after().values()) - {''} - set(facts)})
    split = quiet_split(quiet, data, state, now_s, facts.get)
    write_json_atomic(QUIET_FILE, {'at': _fmt(now_s), **split})
    report = finish_report(data, state, answers, facts.get)
    write_json_atomic(FINISH_FILE, {'at': _fmt(now_s), 'rows': report})
    record_quiet_history(split['ids'], sum(r['state'] == 'open' for r in data['rows']), now_s, split.get('queue_wait'))
    made = add_remaining_tasks(load(), report, now_s)  # coord.py ledger add が要求を書くので、Edit のロックの外で流す
    follow_merged(load(), read_json(STATE, {}), facts.get, now_s)
    return data, unsorted(data, words, read_json(coord_owner_words.TRACE, {}), now_s), quiet


ORDER_FILE = os.path.join(DASH, 'merge-order.json')  # 窓口が決めた、PR を入れる順番の表 (coord_ask_gates と同じ物)
QUEUE_LIMIT_S = 24 * 3600  # 承認から 24 時間を超えて順番が来ない物は、待ちでなく放置に戻す
QUEUE_NOT_WAIT = re.compile(r'取り直|聞き直|競合|衝突|失敗|draft|作りかけ')


def queue_waits(now_s, answers=None):
    """入れる順番を待つ PR {番号: 承認の時刻 (s)}。外すのは、順番の表で state=wait で、承認の時刻が分かる行だけ。
    承認の時刻は、note の「承認済み (5193、…)」か「5193 で承認済み」の番号 (本人の答えの番号 = answers の添字) の答えの at。番号が無い・答えが見つからない行 (順番を並べただけの PR) は
    承認が確かめられないので放置の側に残す。「承認を取り直す」・競合・CI の失敗・draft の作りかけと書いた行も残す"""
    answers = read_json(ANSWERS, []) if answers is None else answers
    out = {}
    for r in (read_json(ORDER_FILE, {}) or {}).get('rows') or []:
        if not isinstance(r, dict) or r.get('state') != 'wait' or QUEUE_NOT_WAIT.search(str(r.get('note') or '')):
            continue
        m = re.search(r'(\d+)\s*$', str(r.get('pr') or ''))
        paren = re.search(r'(?:(?<![\w#-])(\d{3,5})\s*で)?承認済み\s*(?:[(（]([^)）]*))?', str(r.get('note') or ''))
        # 頭に # の付く番号は、合わせる相手などの PR の番号で、本人の答えの番号ではない
        at = [_sec(answers[int(n)].get('at')) for n in re.findall(r'(?<![\w#-])\d{3,5}(?![\w-])', ' '.join(x or '' for x in paren.groups()) if paren else '')
              if int(n) < len(answers) and isinstance(answers[int(n)], dict) and answers[int(n)].get('at')]
        if m and at:
            out[m.group(1)] = max(at)
    return out


def order_after(rows=None):
    """順番の表で、まだ済んでいない PR {PR: 先に入れる PR (after) か ''}。PR は作業の記録の pr の欄と同じ形。止めておく行 (hold) は、PR でないことを待つので入れない"""
    rows = (read_json(ORDER_FILE, {}) or {}).get('rows') or [] if rows is None else rows
    ref = lambda v: (coord_common.pr_field_refs(v) or [''])[0]  # noqa: E731
    return {ref(r.get('pr')): ref(r.get('after')) for r in rows if isinstance(r, dict) and r.get('state') not in ('done', 'hold') and ref(r.get('pr'))}


def waits_for_earlier(p, after, pr):
    """PR p が、先に入れる PR を待っているか。見るのは順番の表の after だけ (note の文や、表で下にあることだけでは待ちに数えない)。
    after の PR が表に開いた行を持ち、まだ開いているときだけ待ち。入った・取り下げた・表に無い・状態が読めない・互いに待ち合う PR は、待ちに数えない"""
    first, seen, at = after.get(p), {p}, after.get(p)
    if first not in after or (pr(first) or {}).get('state') != 'open':
        return False
    while at in after:
        if at in seen:
            return False
        seen.add(at)
        at = after[at]
    return True


def queue_summary(waits, now_s):
    """順番待ちの数と、いちばん長い待ちの時間 (時間。待ち始めが分かる物だけ)"""
    since = [t for t in waits.values() if t]
    return {'n': len(waits), 'oldest_h': round((now_s - min(since)) / 3600, 1) if since else 0}


def quiet_split(quiet, data, state, now_s=None, pr=None, answers=None):
    """止まっている要求 (stalled の返り値) を、誰を待っているかで分ける。ids は AI の側 (担当・窓口) の番なのに動いていない要求 (一覧の頭のバーの放置)。
    owner は本人の答え待ち (要求のチケットか、要求の開いたタスクに task か ledger_row の欄で結ばれたチケットが本人の一覧にある。または誰の番が owner)、event は外の出来事待ち
    (開いたタスクが全部、外の出来事か社内の人が進めるもの。または、要求か要求のタスクに監視が確認する待つ物 (coord_waits の waiting) がある)。
    開いたタスクの PR を聞くチケットが本人の一覧にあれば owner。開いた PR が全部、順番の表で先の PR か順番を待っていれば queue。
    本人の一覧にあると数えるのは、まだ答えの無い todo のチケットだけ (取り下げた物・本人に見えない待ち (todo_waiting)・下書きは数えない)。
    待っている理由の文 (request wait) や次の手 (request next) を書いただけでは外さない (書くだけで放置が見えなくなるため)。
    社内の人が進めるタスクは stalled が初めから拾わない"""
    answers = read_json(ANSWERS, []) if answers is None else answers
    asking = [t for t in state.get('todo') or [] if isinstance(t, dict) and unanswered(t, answers)]
    shown, asked = {t.get('id') for t in asking}, {p for t in asking for p in coord_common.pr_field_refs(t.get('pr'))}
    names = coord_common.child_names()
    now_s, pr = now_s or time.time(), pr or (lambda p: {})
    waits, after = queue_waits(now_s, answers), order_after()
    out = {'ids': [], 'owner': [], 'event': [], 'queue': [], 'why': {}}
    earlier = set()
    for r0, _, why in quiet:
        out['why'].setdefault(r0['id'], why)

    def held_by(p):
        """開いた PR p が待つ相手: owner (本人の答え)・queue (先の PR か順番)・空 (AI の側の番)"""
        if p in asked:
            return 'owner'
        repo, _, n = p.rpartition('#')
        if waits_for_earlier(p, after, pr):
            earlier.add(n)
            return 'queue'
        n = '' if repo else n  # 承認済みの待ちは番号だけで持つ。順番の表は主のリポジトリの PR だけ
        return 'queue' if n in waits and not (waits[n] and now_s - waits[n] > QUEUE_LIMIT_S) else ''

    for rid in sorted({r['id'] for r, _, _ in quiet}):
        r = find(data, rid) or {}
        rows = open_rows_of(r, state) if r else {}
        items = {t[5:] for t in r.get('tasks') or [] if t.startswith('item:')} | {t.get('id') for t in asking if rows.keys() & {coord_common.item_task(t, names), t.get('ledger_row')}}
        kinds = {(x.get('mover') or {}).get('kind') for x in rows.values()}
        by = [held_by(p) for p in (pr_refs(r, state) if r else []) if (pr(p) or {}).get('state') not in ('merged', 'closed')]
        if items & shown or 'owner' in by or (r.get('turn') or {}).get('who') == 'owner':
            out['owner'].append(rid)
        elif by and all(by):
            out['queue'].append(rid)  # PR を入れる順番待ち。放置の数からは外し、別の数 (queue_wait) で見せる
        elif (kinds and kinds <= {'event', 'person'}) or has_open_wait(r, state):
            out['event'].append(rid)
        else:
            out['ids'].append(rid)
    out['queue_wait'] = queue_summary({**dict.fromkeys(earlier, 0), **waits}, now_s)
    out['why'] = {k: v for k, v in out['why'].items() if k in out['ids']}
    return out


def band(data, state, quiet):
    """一覧の頭のバーの数。本人が見てすることのある数だけ (本人が見てすることの無い、要求の総数・増減・済みの数・答え待ちの数は出さない)。
    quiet: 放置 (AI の側の番なのに動いていない要求。監視が QUIET_FILE に書いた ids のうち、まだ開いている物)。本人がすること: 多ければ窓口に直させる。目標 0。
    rows: 放置の要求の題と止まっている理由 (開いた古い順。バーを押すと開く一覧)。
    persons: 社内の人を待っている要求の数を人ごとに (要求のタスクとその子孫・要求のチケットのタスクのうち、保留でない開いたタスクを社内の人が進めているもの。
    1 件の要求は 1 人に 1 回)。本人がすること: その人に声をかける"""
    live = {str(r.get('id')): r for sec, rows in (state.get('ledger') or {}).items() if sec != 'on_hold' and isinstance(rows, list)
            for r in rows if isinstance(r, dict)}
    items, per, kids = items_by_id(state), {}, ledger_kids(state)
    for r in data['rows']:
        if r['state'] != 'open':
            continue
        extra = [f"ledger:{items[t[5:]]['ledger_row']}" for t in r['tasks'] if t.startswith('item:') and (items.get(t[5:]) or {}).get('ledger_row')]
        names = {str((live[i].get('mover') or {}).get('name') or '') for i in ledger_subtree({**r, 'tasks': r['tasks'] + extra}, state, kids)
                 if i in live and (live[i].get('mover') or {}).get('kind') == 'person'}
        for n in names - {''}:
            per[n] = per.get(n, 0) + 1
    opened = {r['id']: r for r in data['rows'] if r['state'] == 'open'}
    ids = [i for i in (quiet or {}).get('ids') or [] if i in opened]
    why = (quiet or {}).get('why') or {}
    # 数の根拠の式 (バーを押すと開く中に出す)。止まりと見なす時間は stalled の値から埋める (値を変えても文がずれない)
    basis = [f'放置 = 開いた依頼のうち、担当か窓口の番なのに {STALL_S // 3600} 時間動いていない (渡す担当がいなければ {NO_WORKER_S // 3600} 時間・'
             f'タスクが無ければ {UNSORTED_S // 60} 分) 物。本人の答え待ち・社内の人待ち・外の出来事待ち・PR を入れる順番待ちは数えない。目標 0',
             '社内の人を待っている依頼 = 開いた依頼のうち、保留でない開いたタスク (子・孫も) を社内の人が進めている物を、人ごとに 1 件ずつ数える']
    return {'persons': sorted(per.items(), key=lambda x: (-x[1], x[0])), 'quiet': len(ids), 'queue_wait': (quiet or {}).get('queue_wait') or {}, 'quiet_at': (quiet or {}).get('at') or '', 'basis': basis,
            'rows': [{'what': str(opened[i].get('what') or '')[:80], 'why': str(why.get(i) or '')} for i in sorted(ids, key=lambda i: opened[i]['opened_at'])]}


def still_open(lines, data):
    """前の通知の行から、その後に済み・保留・止めになった要求を除く"""
    closed = {r['id'] for r in data['rows'] if r['state'] != 'open'}
    return [x for x in lines if x.split(' ', 1)[0] not in closed]


# ---- 結果 (要求が最後どうなったか。要求ごとに 1 件) ----
# 種類・証拠・本人に伝わった時刻は、プログラムが記録 (PR・本人の答え・閉じたタスク・チャットの返事・一覧のチケット) から埋める。
# モデルが書くのは結果の文 (request result) だけで、証拠は書かせない。埋まらなくても閉じるのは止めず、抜けとして数える (gaps)。

CLOSED_STATES = ('done', 'stopped', 'hold')
STATE_RESULT = {'stopped': '取り下げ', 'hold': '保留'}


def _squeeze(text):
    return re.sub(r'\s+', '', str(text or ''))


def _key_hit(keys, text):
    """文 text が keys (要求・タスク・チケット・PR の番号) のどれかに触れているか (番号の続きの文字には当てない)"""
    return any(re.search(re.escape(k) + r'(?![\w-])', str(text or '')) for k in keys if k)


def _linked_items(row, state):
    """要求に結ばれた本人の一覧のチケット (チケットそのものか、要求のタスクを持つチケット)"""
    rows = {t[7:] for t in row['tasks'] if t.startswith('ledger:')}
    ids = {t[5:] for t in row['tasks'] if t.startswith('item:')}
    return {i: t for i, t in items_by_id(state).items() if i in ids or (t.get('ledger_row') and str(t['ledger_row']) in rows)} | \
        {i: {'id': i} for i in ids if i not in items_by_id(state)}


def _owner_quote_words(row, words):
    """閉じた理由に引いた本人の原文 (「…」) を含む本人の言葉"""
    quotes = [q for q in re.findall(r'「([^」]{4,})」', str((row.get('closed') or {}).get('by') or ''))]
    return [w for w in words if any(_squeeze(q) in _squeeze(w.get('text')) for q in quotes)]


def result_pr_refs(row, state):
    """結果の証拠に見る PR: 要求の PR (pr_refs) と、済みにしたときの証拠の文に書いた PR"""
    by = str((row.get('closed') or {}).get('by') or '')
    return list(dict.fromkeys(pr_refs(row, state) + re.findall(r'(?<![\w#])([\w.-]*#\d+)', by)))


def result_of(row, state, answers, words, pr, pairs, now_s=None):
    """要求 row の結果 (row['result'] の形)。閉じていない要求は None。前の結果の文 (text) は残す"""
    if row.get('state') not in CLOSED_STATES:
        return None
    prev = row.get('result') or {}
    import coord_quiet
    closed_at, by = (str((row.get('closed') or {}).get(k) or '') for k in ('at', 'by'))
    kind, evidence, ev_s, told = STATE_RESULT.get(row['state'], ''), [], 0.0, None
    items = _linked_items(row, state)
    keys = [row['id']] + [t.partition(':')[2] for t in row['tasks'] if not t.startswith('child:')] + result_pr_refs(row, state)
    if row['state'] in STATE_RESULT:
        said = _owner_quote_words(row, words)
        evidence = [w['id'] for w in said]
        if said:
            told = (said[0]['at'], '本人の言葉', said[0]['at'])
    else:
        merged = [(p, pr(p) or {}) for p in result_pr_refs(row, state)]
        merged = [(p, f) for p, f in merged if f.get('state') == 'merged']
        if merged:
            kind = '出した'
            evidence = [f"{p} ({time.strftime('%Y-%m-%d', time.localtime(f.get('merged_s') or 0))} に入った)" for p, f in merged]
            ev_s = max(float(f.get('merged_s') or 0) for _, f in merged)
        if not evidence:
            # 担当の作業が済んだ: 要求のタスクを、確認して閉じたか PR が入って閉じた
            done = {str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}
            closed_rows = [done[t[7:]] for t in row['tasks'] if t.startswith('ledger:') and t[7:] in done
                           and done[t[7:]].get('closed_how') in ('verified', 'pr_merged')]
            if closed_rows:
                kind = '出した'
                evidence = [f"ledger:{r.get('id')} ({r.get('closed_how')}: {' '.join(str(r.get('evidence') or '').split())[:80]})" for r in closed_rows]
                ev_s = max(_sec(r.get('closed_at')) for r in closed_rows)
        if not evidence and coord_quiet.NOTE in by:
            # 不満の後に直した物が入り、その後に同じ事への不満が無い: 直した物が入った記録 (本人の答えで決まったのではない)
            evidence = list(dict.fromkeys(coord_quiet.EVENT_REF.findall(by)))
            kind = '出した' if evidence else ''
        if not evidence:
            # 本人がチケットに答えて決まった: 要求の言葉のうちチケットへの答えか、要求のチケットへの答え (閉じるより前の最後)
            item_words = [w for w in words if w.get('item') and (w['id'] in row['words'] or w.get('item') in items)
                          and (not closed_at or str(w.get('at') or '') <= closed_at)]
            if item_words:
                last = max(item_words, key=lambda w: str(w.get('at') or ''))
                kind = '答えで決まった'
                evidence = [last['id'], f"item:{last.get('item')}"]
                told = (last['at'], '本人の答え', last['at'])
        if not evidence and row.get('kind') == '質問':
            # 質問に窓口がチャットで答えた: 要求の言葉の原文への返事
            said = {_squeeze(w.get('text'))[:200] for w in words if w['id'] in row['words']}
            hit = [p for p in pairs if p.get('reply') and _squeeze(p.get('said'))[:200] in said]
            if hit:
                first = min(hit, key=lambda p: str(p.get('reply_at') or ''))
                kind = '出した'
                evidence = [f"chat:{str(first.get('reply_at') or '')[:16]}"]
                told = (first['reply_at'], 'チャット', None)
    # 伝わったか: 本人の言葉・答えで閉じた物は、その時に本人が知っている。ほかは、証拠の後に本人の画面 (チャットの返事・一覧のチケット) に出したか
    since = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ev_s)) if ev_s else closed_at
    if told is None and since:
        shown = [(str(p.get('reply_at') or ''), 'チャット') for p in pairs if p.get('reply') and str(p.get('reply_at') or '') >= since and _key_hit(keys, p['reply'])]
        for i, t in items.items():
            shown += [(str(t.get(k) or ''), f'一覧のチケット {i}') for k in ('published_at', 'revised_at', 'reply_at') if str(t.get(k) or '') >= since]
        if shown:
            at, place = min(shown)
            told = (at, place, None)
    if told and told[2] is None:
        # 本人が見た証拠: 伝えた後の本人の発言 (チャット) か、そのチケットへの答え
        after = [str(p.get('at') or '') for p in pairs if str(p.get('at') or '') > told[0]] + \
            [str(a.get('at') or '') for a in answers if a.get('question_id') in items and str(a.get('at') or '') >= told[0]]
        told = (told[0], told[1], min(after) if after else None)
    return {'kind': kind, 'evidence': evidence, 'closed_at': closed_at,
            'told_at': told[0][:19] if told else None, 'told_in': told[1] if told else None, 'seen_at': (told[2] or '')[:19] or None if told else None,
            'text': prev.get('text') or '', 'filled_at': _fmt(now_s or time.time())}


def result_done(result):
    """結果がもう埋め直さなくてよいか (証拠も、伝わった記録もある)"""
    return bool(result and result.get('evidence') and result.get('told_at'))


def fill_results(data, state, answers, words, pr, pairs, now_s=None):
    """閉じた要求の結果を記録から埋める (埋まり切った結果は埋め直さない。文は残す)。埋めた要求の id"""
    out = []
    for r in data['rows']:
        if r.get('state') not in CLOSED_STATES or result_done(r.get('result')):
            continue
        got = result_of(r, state, answers, words, pr, pairs, now_s)
        if got and {k: v for k, v in got.items() if k != 'filled_at'} != {k: v for k, v in (r.get('result') or {}).items() if k != 'filled_at'}:
            r['result'] = got
            out.append(r['id'])
    return out


# ---- 抜け (どこかの段階で切れている物) ----
# 数えるのはこの 5 つだけ。足す・閉じるときに断らず、窓口の定期チェックに出す。窓口が自分で直して片付け、本人には出さない

GAP_KINDS = ('words', 'tasks', 'requests', 'turn', 'wait', 'evidence', 'told')
GAP_TITLES = {'words': '分けていない出典', 'tasks': '要求も理由も無いタスク', 'requests': 'タスクも理由も無い要求',
              'turn': '誰の番かが無いか古い要求', 'wait': 'ほかを待つのに待つものが無い要求', 'evidence': '証拠の無い結果', 'told': '伝わっていない結果'}
GAP_HOW = {'words': 'request new / add / none で分ける',
           'tasks': 'request add r-… --task <タスク> で要求に結ぶか、request reason --task <タスク> --why "<理由>"',
           'requests': 'タスクを立てて request add r-… --task で結ぶか、request wait r-… --why "<待っている理由>"',
           'turn': 'request next r-… --turn owner|worker|other|none --text "<次の手>" で、誰の番かと次の手を書き直す (書いた後に言葉かタスクが足されたら古い)',
           'wait': 'coord.py wait add --on r-…|<タスク> --what "<何を待つか>" --check pr:#…|ci:#…|item:…|look:<担当> --wake <担当> で、何をどこで確認するかを書く (監視が確認して担当を再開させる)',
           'evidence': '証拠が記録に無い (PR・本人の答え・閉じたタスク・チャットの返事のどれも結ばれていない)。結ぶか、request add r-… --task で証拠のタスクを足す',
           'told': '本人に伝えていない。一覧かチャットで伝える (伝えた記録はプログラムが拾う)'}
OPEN_ITEM_KEYS = ('todo', 'todo_waiting')


def has_open_wait(row, state):
    """要求か、要求に結んだタスクが、開いた待つもの (coord_waits) を持つか。
    タスクが自分で入れる PR (pr の欄) が入るのを待つ物は数えない (担当が進める番なので、数えると放置が見えなくなる)"""
    def waiting(x):
        own = {f'pr:{p}' for p in coord_common.pr_field_refs(x.get('pr'))}
        return any(isinstance(w, dict) and w.get('state') == 'waiting' and w.get('check') not in own for w in x.get('waits') or [])
    return waiting(row) or any(waiting(r) for r in open_rows_of(row, state).values())


def _ledger_open(state):
    return [(sec, r) for sec, rows in (state.get('ledger') or {}).items() if sec not in skip_sections() and isinstance(rows, list)
            for r in rows if isinstance(r, dict) and r.get('id') is not None]


def linked_tasks(data, state):
    """要求か、要求が元でない理由に結ばれたタスク {タスク: 'r-…' か '理由'}。
    タスクは、結ばれたタスクの子孫と、結ばれたチケットのタスクも結ばれたとみなす。チケットは、そのタスクが結ばれていれば結ばれたとみなす。
    担当は、結ばれたタスクを動かすか、結ばれたチケットの担当なら結ばれたとみなす"""
    out = {}
    for r in data['rows']:
        for t in r['tasks']:
            out.setdefault(t, r['id'])
    for t, why in (data.get('no_request') or {}).items():
        out.setdefault(t, '理由: ' + str(why))
    items = items_by_id(state)
    for i, t in items.items():
        if t.get('ledger_row') and f'item:{i}' in out:
            out.setdefault(f"ledger:{t['ledger_row']}", out[f'item:{i}'])
    rows = _ledger_open(state)
    parent = {str(r['id']): str(r.get('parent') or '') for _, r in rows}
    for _, r in rows:
        at, seen = str(r['id']), set()
        while at and at not in seen and f'ledger:{at}' not in out:
            seen.add(at)
            at = parent.get(at, '')
        if at and f'ledger:{at}' in out:
            out.setdefault(f"ledger:{r['id']}", out[f'ledger:{at}'])
    for i, t in items.items():
        if t.get('ledger_row') and f"ledger:{t['ledger_row']}" in out:
            out.setdefault(f'item:{i}', out[f"ledger:{t['ledger_row']}"])
        if t.get('child') and f'item:{i}' in out:
            out.setdefault(f"child:{t['child']}", out[f'item:{i}'])
    for _, r in rows:
        m = r.get('mover') or {}
        if m.get('kind') == 'child' and m.get('name') and f"ledger:{r['id']}" in out:
            out.setdefault(f"child:{m['name']}", out[f"ledger:{r['id']}"])
    return out


def open_task_list(state, live):
    """開いたタスク [(タスク, 足した時刻, 一言)]: 作業の記録の開いたタスク・本人の一覧に出ているチケット・生きている担当"""
    out = [(f"ledger:{r['id']}", str(r.get('added_at') or ''), str(r.get('what') or '')) for _, r in _ledger_open(state)]
    out += [(f"item:{t['id']}", str(t.get('published_at') or t.get('created_at') or ''), str(t.get('title') or ''))
            for k in OPEN_ITEM_KEYS for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')]
    out += [(f'child:{c}', '', '') for c in sorted(live)]
    return list({t[0]: t for t in out}.values())


def request_has_open_task(row, state, pr, live):
    return bool(open_tasks(row, state, pr) or (workers(row, state) & set(live)))


def gaps(data, state, words, trace, live, pr, now_s):
    """抜け 7 つ {種類: [{key, at, what}]}。足したばかり (30 分以内) の物は数えない (窓口が結ぶ間)"""
    out = {k: [] for k in GAP_KINDS}
    line = _fmt(now_s - UNSORTED_S)
    out['words'] = [{'key': w['id'], 'at': w['at'], 'what': ' '.join(str(w.get('text') or '').split())[:80]} for w in unsorted(data, words, trace, now_s)]
    linked = linked_tasks(data, state)
    for task, added, what in open_task_list(state, live):
        if task not in linked and (not added or added[:19] <= line):
            out['tasks'].append({'key': task, 'at': added[:19], 'what': ' '.join(what.split())[:80]})
    for r in data['rows']:
        if r['state'] == 'open' and not r.get('wait') and r['opened_at'] <= line and not request_has_open_task(r, state, pr, live):
            out['requests'].append({'key': r['id'], 'at': r['opened_at'], 'what': r['what'][:80]})
        if r['state'] == 'open' and r['opened_at'] <= line and turn_stale(r):
            out['turn'].append({'key': r['id'], 'at': str((r.get('turn') or {}).get('at') or r['opened_at']), 'what': r['what'][:80]})
        res = r.get('result') or {}
        if r['state'] in CLOSED_STATES:
            if not res.get('evidence'):
                out['evidence'].append({'key': r['id'], 'at': res.get('closed_at') or '', 'what': r['what'][:80]})
            if not res.get('told_at'):
                out['told'].append({'key': r['id'], 'at': res.get('closed_at') or '', 'what': r['what'][:80]})
    out['wait'] = _gap_wait(data, state, line)
    return out


GAPS_FILE = os.path.join(DASH, 'request-gaps.json')


def chat_pairs():
    import coord_chat
    return coord_chat.view().get('pairs') or []


GAP_WAIT_CHECK = 'request_gap_wait'


def wait_gaps(data, state, line):
    """抜け「ほかを待つのに待つものが無い要求」[{key, at, what}]"""
    return [{'key': r['id'], 'at': str((r.get('turn') or {}).get('at') or r['opened_at']), 'what': r['what'][:80]} for r in data['rows']
            if r['state'] == 'open' and r['opened_at'] <= line and (r.get('turn') or {}).get('who') == 'other' and not has_open_wait(r, state)]


def _gap_wait(data, state, line):
    """試しのチェック request_gap_wait として数える (1 回ごとの時間を試しの記録に残す)。強さが off なら数えない"""
    try:
        import coord_findings
        import coord_trials
        if coord_findings.level(coord_findings.Finding('', GAP_WAIT_CHECK)) == 'off':
            return []
        return coord_trials.measured(GAP_WAIT_CHECK, 'watch', wait_gaps)(data, state, line)
    except ImportError:
        return wait_gaps(data, state, line)


def _note_gap_wait(before, now):
    """前の数えから新しく抜けに出た要求を試しの記録の gate に、抜けから外れた要求を resolved に残す (同じ要求を数え直さない)"""
    old, new = {g['key'] for g in before}, {g['key']: g for g in now}
    added, gone = [g for k, g in new.items() if k not in old], sorted(old - set(new))
    try:
        import coord_findings
        import coord_trials
        if added:
            coord_trials.note_gate([(f, coord_findings.level(f), None) for f in coord_findings.tag(GAP_WAIT_CHECK, [f"{g['key']} {g['what']}" for g in added])])
        if gone:
            coord_trials.record({'t': 'resolved', 'check': GAP_WAIT_CHECK, 'n': len(gone), 'sample': ' '.join(gone)[:300]})
    except Exception:  # noqa: BLE001  試しの記録が書けなくても数えは止めない
        pass


def told_since():
    """伝わっていない結果を数える起点の日 (config の told_since。'YYYY-MM-DD')。無いか日付でなければ None (全部数える)"""
    text = str((load_config() or {}).get('told_since') or '').strip()
    try:
        return time.strftime('%Y-%m-%d', time.strptime(text, '%Y-%m-%d'))
    except ValueError:
        return None


def split_told(rows, since):
    """伝わっていない結果を (数える物, 起点の日より前に閉じたので数えない物) に分ける。閉じた日の分からない物は数える"""
    old = [g for g in rows if since and g.get('at') and g['at'][:10] < since]
    return [g for g in rows if g not in old], old


def told_note(report):
    """数えなかった物の 1 行 (「<月/日> 以前の N 件は対象外」)。無ければ空"""
    since, n = report.get('told_since'), report.get('told_before') or 0
    if not since or not n:
        return ''
    last = time.localtime(time.mktime(time.strptime(since, '%Y-%m-%d')) - 12 * 3600)
    return f"{last.tm_mon}/{last.tm_mday} 以前の {n} 件は対象外"


def gap_report(now_s=None, pr=None, data=None, write=True, whole=False):
    """今の抜けを数えて request-gaps.json に書く。{at, counts, gaps, told_since, told_before}。
    伝わっていない結果は、起点の日 (told_since) より前に閉じた物を数えない (要求の記録は変えない)。whole なら起点を見ずに全部数える (要求の画面)"""
    now_s = now_s or time.time()
    state, words = read_json(STATE, {}), coord_owner_words.read_rows()
    data = load() if data is None else data
    live = set((load_config() or {}).get('children') or {})
    out = gaps(data, state, words, read_json(coord_owner_words.TRACE, {}), live, pr or (lambda p: pr_fact(p, now_s)), now_s)
    since = None if whole else told_since()
    out['told'], old = split_told(out['told'], since)
    report = {'at': _fmt(now_s), 'counts': {k: len(v) for k, v in out.items()}, 'gaps': out, 'told_since': since, 'told_before': len(old)}
    if write:
        _note_gap_wait(((read_json(GAPS_FILE, {}) or {}).get('gaps') or {}).get('wait') or [], out['wait'])
        write_json_atomic(GAPS_FILE, report)
    return report


def flow(data, state, words, live, gap):
    """出典 → 要求 → タスク → 結果 の全体の数 (見え方のア)。gap は gaps() の形"""
    linked = linked_tasks(data, state)
    tasks = {t for r in data['rows'] for t in r['tasks']}
    open_tasks_now = [t for t, _, _ in open_task_list(state, live)]
    return {'words': len([w for w in words if not data['since'] or w['at'] >= data['since']]),
            'requests': len(data['rows']), 'requests_open': sum(r['state'] == 'open' for r in data['rows']),
            'tasks': len(tasks), 'tasks_open': len(open_tasks_now), 'tasks_open_linked': sum(t in linked for t in open_tasks_now),
            'results': sum(r['state'] in CLOSED_STATES for r in data['rows']),
            'gaps': {k: len(v) for k, v in gap.items()}}


def thread(row, state, words, pr=None):
    """要求 1 件の糸 (見え方のイ): 出典の言葉 → 要求 → タスク (開いているか) → 結果"""
    by_id = {w['id']: w for w in words}
    led_open = {str(r['id']): r for _, r in _ledger_open(state)}
    led_done = {str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}
    shown = {t.get('id') for k in OPEN_ITEM_KEYS for t in state.get(k) or [] if isinstance(t, dict)}
    items = items_by_id(state)
    tasks = []
    for t in row['tasks']:
        kind, _, name = t.partition(':')
        if kind == 'ledger':
            r = led_open.get(name) or led_done.get(name) or {}
            tasks.append({'task': t, 'kind': 'タスク', 'open': name in led_open, 'what': str(r.get('what') or '')[:80],
                          'closed': (f"{r.get('closed_how') or ''} {r.get('closed_at') or ''}".strip() if name in led_done else '')})
        elif kind == 'item':
            tasks.append({'task': t, 'kind': '一覧のチケット', 'open': name in shown, 'what': str((items.get(name) or {}).get('title') or '')[:80], 'closed': ''})
        elif kind == 'child':
            tasks.append({'task': t, 'kind': '担当', 'open': None, 'what': name, 'closed': ''})
        else:
            f = (pr(name) if pr else None) or {}
            tasks.append({'task': t, 'kind': 'PR', 'open': f.get('state') not in ('merged', 'closed') if f else None, 'what': name, 'closed': f.get('state') or ''})
    return {'id': row['id'], 'what': row['what'], 'kind': row['kind'], 'state': row['state'], 'opened_at': row['opened_at'], 'wait': row.get('wait') or '',
            'words': [{'id': w, 'at': (by_id.get(w) or {}).get('at') or '', 'text': ' '.join(str((by_id.get(w) or {}).get('text') or '').split())[:300]} for w in row['words']],
            'tasks': tasks, 'result': row.get('result')}


# ---- 要求の板: 誰の番かで分けた板と、1 件の木 ----
LANES = TURNS + ('hold', 'done')
LANE_TITLES = {**TURN_TITLES, 'hold': '保留', 'done': '済んだ'}
NO_TURN = '誰の番かと次の手が、まだ書かれていない'


def masks():
    """本人の画面で伏せる名前の型 [(型, 置き換え)]。レイヤーの値 request_masks: [[正規表現, 置き換え], ...] (お客さまの名前など)"""
    out = []
    for pair in layers.value('request_masks') or []:
        try:
            out.append((re.compile(str(pair[0])), str(pair[1])))
        except (re.error, IndexError, TypeError):
            continue
    return out


def masked(obj, rules=None):
    """文字列を全部、伏せる型で置き換えたコピー"""
    rules = masks() if rules is None else rules
    if isinstance(obj, dict):
        return {k: masked(v, rules) for k, v in obj.items()}
    if isinstance(obj, list):
        return [masked(v, rules) for v in obj]
    if isinstance(obj, str):
        for pat, rep in rules:
            obj = pat.sub(rep, obj)
    return obj


def ledger_kids(state):
    """タスクの上下の表 {上のタスクの id: [その下のタスクの id]} (開いたタスクと閉じたタスク)"""
    rows = {**{str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}, **_rows(state)}
    kids = {}
    for i, r in rows.items():
        if r.get('parent'):
            kids.setdefault(str(r['parent']), []).append(i)
    return kids


def ledger_subtree(row, state, kids=None):
    """要求のタスクと、その子孫のタスクの id (開いたタスクと閉じたタスク)。続けて何件も引くときは、先に作った表 kids (ledger_kids) を渡す
    (渡さないと 1 件ごとに全部のタスクを読む。一覧の頭の数は開いた要求の数だけ引くので、画面が遅くなる)"""
    kids = ledger_kids(state) if kids is None else kids
    out, todo = [], [t[7:] for t in row['tasks'] if t.startswith('ledger:')]
    while todo:
        i = todo.pop(0)
        if i not in out:
            out.append(i)
            todo += kids.get(i, [])
    return out


def card(row, state, live, step_counts, pr=None):
    """板の 1 行: 題・誰の番か・動かす担当・次の手・開いた時刻・タスクの済み/全部・結果を伝えたか"""
    t = row.get('turn') or {}
    if row['state'] == 'open':
        lane = t.get('who') if t.get('who') in TURNS else 'none'
        nxt = t.get('next') or NO_TURN
    else:
        lane = 'hold' if row['state'] == 'hold' else 'done'
        nxt = ''
    ws = workers(row, state)
    alive = sorted(w for w in ws if w in live)
    who = t.get('by') or (alive[0] if alive else (sorted(ws)[-1] + ' (終わった)' if ws else '窓口'))
    tasks = thread(row, state, [], pr)['tasks']
    done_n = sum(x['open'] is False for x in tasks)
    all_n = len(tasks)
    for i in ledger_subtree(row, state):
        c = step_counts.get(i) or {}
        all_n += int(c.get('all') or 0)
        done_n += int(c.get('all') or 0) - int(c.get('open') or 0)
    res = row.get('result') or {}
    return {'id': row['id'], 'what': row['what'], 'kind': row['kind'], 'state': row['state'], 'lane': lane, 'who': who, 'next': nxt,
            'turn_at': t.get('at') or '', 'stale': row['state'] == 'open' and turn_stale(row), 'opened_at': row['opened_at'],
            'closed_at': (row.get('closed') or {}).get('at') or '', 'result': {'kind': res.get('kind') or '', 'told_at': res.get('told_at') or '',
                                                                                 'evidence': bool(res.get('evidence'))},
            'done': done_n, 'all': all_n, 'words': len(row['words'])}


def board(data, state, live, step_counts, pr=None):
    """板の行を誰の番か (LANES) ごとに。開いた列は開いた古い順、済んだ列は結果を伝えていない物を先に新しい順"""
    cards = [card(r, state, live, step_counts, pr) for r in data['rows']]
    out = {k: [c for c in cards if c['lane'] == k] for k in LANES}
    for k in TURNS + ('hold',):
        out[k].sort(key=lambda c: c['opened_at'])
    out['done'].sort(key=lambda c: c['closed_at'] or c['opened_at'], reverse=True)
    out['done'].sort(key=lambda c: bool(c['result']['told_at']))
    return out


def tree(row, state, live, steps, pr=None):
    """1 件の木: 要求のタスク → 作業の記録の子のタスク → 担当が分けた作業 (steps) → その下の作業。セクションは {kind, id, what, open, note, by, children}"""
    led_open = _rows(state)
    led_all = {**{str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}, **led_open}
    led_kids, step_kids = {}, {}
    for i, r in led_all.items():
        if r.get('parent'):
            led_kids.setdefault(str(r['parent']), []).append(i)
    for x in steps:
        step_kids.setdefault(str(x.get('parent')), []).append(x)

    def step_node(x):
        note = ('やめた: ' if x.get('state') == 'dropped' else '') + str(x.get('evidence') or '')
        return {'kind': '作業', 'id': x['id'], 'what': x.get('what') or '', 'open': x.get('state') == 'open', 'note': note[:160], 'by': x.get('by') or '',
                'children': [step_node(k) for k in step_kids.get(x['id'], [])]}

    def led_node(i, seen):
        r = led_all.get(i) or {}
        mover = r.get('mover') or {}
        kids = [led_node(c, seen | {i}) for c in led_kids.get(i, []) if c not in seen]
        note = '' if i in led_open else ' '.join(str(r.get(k) or '') for k in ('closed_how', 'evidence')).strip()[:160]
        return {'kind': 'タスク', 'id': i, 'what': str(r.get('what') or '')[:160], 'open': i in led_open, 'note': note,
                'by': mover.get('name') or mover.get('kind') or '', 'children': kids + [step_node(x) for x in step_kids.get(i, [])]}

    stages = {c.get('key'): str(c.get('stage') or '') for c in state.get('children') or [] if isinstance(c, dict)}
    nodes = []
    for x in thread(row, state, [], pr)['tasks']:
        kind, _, name = x['task'].partition(':')
        if kind == 'ledger':
            nodes.append(led_node(name, frozenset()))
        elif kind == 'child':
            alive = name in live
            nodes.append({'kind': '担当', 'id': name, 'what': name, 'open': alive, 'note': stages.get(name, '')[:120] if alive else '終わった',
                          'by': name, 'children': []})
        else:
            nodes.append({'kind': 'あなたへの質問' if kind == 'item' else 'PR', 'id': name, 'what': x['what'] or name, 'open': x['open'],
                          'note': x['closed'], 'by': '', 'children': []})
    return nodes
