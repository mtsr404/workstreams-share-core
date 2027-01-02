"""一覧のチケットが「どこから来たか」を短い 1 句にする (カードの頭に本文と同じ濃さの字で出す)。

窓口の記録を読むだけで、何も書かない。引く順:
1. 本文 (why) の頭の「M/D …から。今出す理由」
2. 作業の記録の行 (ledger の from) の強い手がかり: スマホからの中継・窓口のタブ・会議・本人の発言の id・決定の id・聞き取りの id
3. 要求の記録 (requests.json) が結ぶ本人の発言のうち、いちばん古いもの
4. 作業の記録の行の弱い手がかり: 「本人 M/D」・AI が見つけた行
5. 担当の元の行 (F-/W-/H-<担当>、なければ担当の名前が出る F-/H- の行)
6. 本文の頭に書いた、本人でない人・場所 (1 の形で書いてあり、本人の発言の記録に当たらない物)
場所は「窓口のチャット」「ワーカー (担当の AI) のチャット」「チケットへのコメント・答え」「議事録」の種類で言い、時刻は出さない。
"""
import json
import os
import re
import threading

import layers
from coord_common import DASH, STATE, read_json

WORDS = os.path.join(DASH, 'owner-words.jsonl')
DECISIONS = os.path.join(DASH, 'decisions.json')
REQUESTS = os.path.join(DASH, 'requests.json')
NONE = 'どこから来たかの記録が無い'
FOUND = 'AI が別の作業中に見つけた'
MEET_WORDS = ('定例', 'mtg', 'MTG', '分科会', 'の会', 'briefing', '議事録', '文字起こし', '打ち合わせ', '相談', 'intake-')


def meet_re():
    """出所が会議から来たと見る語。一般の語に、レイヤーの値 minutes_words (その窓口の会議の呼び名) を足す。
    会議の固有の呼び名はコアに書かず、レイヤーの値に置く"""
    words = MEET_WORDS + tuple(layers.value('minutes_words') or ())
    return re.compile('(' + '|'.join(re.escape(w) for w in words) + ')')


ITEM_KINDS = ('todo', 'todo_waiting')
FROM_ITEM = '一覧のチケット '  # チケットを出すときに自動で作ったタスク (coord_todo_cmd.resolve_item_task) の from の頭


def md(at):
    """'YYYY-MM-DD …' を 'M/D' にする (頭の 0 は落とす)"""
    m = re.match(r'\d{4}-(\d\d)-(\d\d)', at or '')
    return f'{int(m[1])}/{int(m[2])}' if m else ''


class Records:
    """引くのに使う窓口の記録 (state・本人の発言・決定・要求) をまとめて持つ"""

    def __init__(self, state, words, decisions, requests, window=''):
        self.state = state or {}
        self.words = {w['id']: w for w in words if isinstance(w, dict) and w.get('id')}
        self.rows = {r['id']: dict(r, section=k) for k, v in (self.state.get('ledger') or {}).items() if isinstance(v, list) for r in v if isinstance(r, dict) and r.get('id')}
        for r in self.state.get('ledger_done') or []:
            if isinstance(r, dict) and r.get('id'):
                self.rows.setdefault(r['id'], dict(r, section='done'))
        self.drec = {str(d['id']).split('-')[0]: d for d in decisions or [] if isinstance(d, dict) and d.get('id')}
        self.req_rows = (requests or {}).get('rows') or []
        self.kids = {c.get('key') for c in (self.state.get('children') or []) + (self.state.get('children_archived') or []) if isinstance(c, dict)}
        self.window = window
        self.src = None  # 最後に引いた 1 句の元の記録 (origin_ref が返す)。ラベルを押した時の話の流れ (coord_origin_context) が使う

    # --- 言い方 ---
    def say(self, f):
        """本人の発言 1 件 (owner-words の行) を「M/D <場所>から」にする"""
        self.src = {'word': f.get('id')}
        d = md(f.get('at'))
        if f.get('place') == '会議':
            mt = f.get('meeting') or ''
            return f"{d} {mt}{' ' if mt and mt[-1].isascii() else ''}の議事録から"
        if f.get('item'):
            what = 'コメント' if re.search(r'選択:[^/]*/\s*\S', f.get('text') or '') else '答え'
            return f'{d} チケットへのあなたの{what}から'
        place = f.get('place') or ''
        if not place and self.window and self.window in (f.get('path') or ''):
            place = self.window
        if place and place == self.window:
            return f'{d} 窓口のチャットから'
        if place in self.kids:
            return f'{d} ワーカー (担当の AI) のチャットから'
        return f'{d} のあなたの発言から'

    @staticmethod
    def meeting(f):
        """作業の記録の from に書かれた会議を「M/D <会議の名前>の議事録から」にする"""
        m = re.search(r'(\d{1,2}/\d{1,2})', f)
        d = re.sub(r'\b0(\d)', r'\1', m[1]) if m else ''
        name = re.sub(r'\d{1,2}/\d{1,2}|\d{1,2}:\d\d(:\d\d)?|\(.*|の文字起こし.*|議事録.*|https?://\S+|。.*', '', f).strip(' ・')
        sep = ' ' if name and name[-1].isascii() else ''
        if name and 'ぁ' <= name[-1] <= 'ゟ':  # ひらがなで終わる名前は「の議事録」とつながって読めないので括る
            name, sep = f'「{name}」', ''
        return f'{d} {name}{sep}の議事録から'.strip()

    # --- 手がかり ---
    def from_body(self, t):
        w = t.get('why') or ''
        m = re.search(r'(\d{1,2})/(\d{1,2})([^。]{0,200}?)(?:から|の続き)。\s*今出す理由', w)
        if not m:
            return None
        mon, day, mid = int(m[1]), int(m[2]), m[3]
        d = f'{mon}/{day}'
        q = re.search(r'「([^」…]{4,})', mid)
        if '承認したチケット' in mid or 'あなたの答え' in mid:
            self.src = {'quote': q[1] if q else '', 'on': d, 'word': (self.find_word(mon, day, q[1], mid[:q.start()]) or {}).get('id') if q else None}
            return f'{d} チケットへのあなたの答えから'
        if re.search(r'の(窓口|担当)', mid) and 'あなた' not in mid and '本人' not in mid:
            self.src = {'found': True}
            return FOUND
        if re.search(r'会議|議事録|mtg|定例', mid) or not re.search(r'あなた|本人|「', mid):
            return None
        if re.search(r'担当のタブ|作業場所|worktree', mid):
            self.src = {'quote': q[1] if q else '', 'on': d, 'word': (self.find_word(mon, day, q[1], mid[:q.start()]) or {}).get('id') if q else None}
            return f'{d} ワーカー (担当の AI) のチャットから'
        x = self.find_word(mon, day, q[1], mid[:q.start()]) if q else None
        return self.say(x) if x else None

    def find_word(self, mon, day, quote, near=''):
        """M/D の本人の発言のうち、引用 quote の頭 10 字 (空白を除く) を含むいちばん古いもの。無ければ None。
        near (引用の手前の文) に「HH:MM」があれば、その分の発言だけを見る (「この計画で進める」のような決まった答えは 1 日に何度も出る)"""
        key = re.sub(r'\s', '', quote or '')[:10]
        if not key:
            return None
        hm = re.search(r'(?<![\d:])(\d{1,2}):(\d\d)(?![\d:])', near or '')
        at_min = f' {int(hm[1]):02d}:{hm[2]}' if hm else ''
        same = [x for x in sorted(self.words.values(), key=lambda x: x.get('at') or '')
                if (mm := re.match(r'\d{4}-(\d\d)-(\d\d)', x.get('at') or '')) and int(mm[1]) == mon and int(mm[2]) == day
                and key in re.sub(r'\s', '', x.get('text') or '')]
        # 時刻の分で合うものが無ければ時刻なしで選ぶ (本文の時刻が「14:0x」のように丸めてある・別の事の時刻のことがある)
        return next((x for x in same if at_min and at_min in (x.get('at') or '')), None) or (same[0] if same else None)

    def from_row(self, lr, t, depth):
        fr = lr.get('from') or ''
        m = re.search(r'本人 (\d+/\d+)[^「]*スマホ', fr)
        if m:
            self.src = self.row_src(lr, m[1])
            return f'{m[1]} スマホから窓口へ送った言葉から'
        m = re.search(r'本人 (\d+/\d+)', fr)
        if m and ('窓口のタブ' in fr or '窓口のチャット' in fr):  # 会議より先に見る (本人の言葉に相談などの語が入ると会議と取り違える)
            self.src = self.row_src(lr, m[1])
            return f'{m[1]} 窓口のチャットから'
        if meet_re().search(fr):
            self.src = {'meeting': fr, 'row': lr.get('id')}
            return self.meeting(fr)
        m = re.search(r'(w-[0-9a-f]{10})', fr)
        if m and m[1] in self.words:
            return self.say(self.words[m[1]])
        m = re.search(r'\b(d\d{3,})\b', fr)
        if m and m[1] in self.drec and '本人' in fr:
            d = self.drec[m[1]]
            self.src = {'decision': d.get('id')}
            return f"{md(d.get('answered_at'))} チケットへのあなたの{'コメント' if (d.get('note') or '').strip() else '答え'}から"
        m = re.match(r'ask-(\d\d)(\d\d)-', lr.get('id') or '')
        if m and fr.startswith('audit '):
            d = f'{int(m[1])}/{int(m[2])}'
            self.src = {'row': lr.get('id')}
            return f'{d} 窓口のチャットから' if fr.split()[1:2] == ['coord-chat'] else f'{d} ワーカー (担当の AI) のチャットから'
        m = re.search(r'一覧の(?:項目|チケット) (\S+) の PR', fr)
        if m and depth < 3:
            return self.origin({'id': m[1], 'child': t.get('child')}, depth + 1)
        return None

    def weak_row(self, lr):
        fr = lr.get('from') or ''
        if fr.startswith(FROM_ITEM):
            return None  # チケットを出すときに自動で作ったタスク。出所の手がかりにならない
        m = re.search(r'本人 (\d+/\d+)', fr)
        if m:
            self.src = self.row_src(lr, m[1])
            return f'{m[1]} のあなたの答えから'
        if lr.get('section') == 'found' or re.search('見つけ|の報告|振り返り|さらい', fr):
            self.src = {'row': lr.get('id')}
            return FOUND
        return None

    def row_src(self, lr, on):
        """作業の記録の行 lr が日付付きで引く本人の発言。from の引用をその日の本人の発言の記録で探し、無ければ引用だけを持つ"""
        fr = lr.get('from') or ''
        q = re.search(r'「([^」…]{4,})', fr)
        mon, day = (int(x) for x in on.split('/'))
        x = self.find_word(mon, day, q[1], fr[:q.start()]) if q else None
        return {'word': x['id']} if x else {'quote': q[1] if q else '', 'on': on, 'row': lr.get('id')}

    def first_word(self, item_id, task):
        keys = {f'item:{item_id}'}
        if task:
            keys.add(task if task.startswith('ledger:') else f'ledger:{task}')
        ws = [self.words[w] for r in self.req_rows if keys & set(r.get('tasks') or []) for w in r.get('words') or []
              if w in self.words and self.words[w].get('item') != item_id]
        return min(ws, key=lambda w: w.get('at') or '') if ws else None

    def child_row(self, child, item_id=''):
        for k in self.rows:
            if re.match(r'^[FWH]-' + re.escape(child) + r'(-\d{4})?$', k):
                return self.rows[k]
        for k, r in self.rows.items():
            if k.startswith(('P-', item_id or '\0')) or k[:2] not in ('F-', 'H-'):
                continue
            if child in json.dumps(r, ensure_ascii=False):
                return r
        return None

    def written(self, t):
        """本文の頭の「M/D <誰・どこ>「…」から。今出す理由」を、記録に当たらなくてもそのまま 1 句にする (お客さま・社員の言葉など)"""
        m = re.search(r'(\d{1,2})/(\d{1,2})(?:\s*\d{1,2}:\d\d)?([^。「]{2,60}?)(?:「[^」]*」[^。]{0,40}?)?から。\s*今出す理由', t.get('why') or '')
        who = m[3].strip(' のにが、') if m else ''
        if not who:
            return None
        self.src = {'quote': '', 'on': f'{int(m[1])}/{int(m[2])}', 'word': None}
        return f'{int(m[1])}/{int(m[2])} {who[:30]}から'

    def origin(self, t, depth=0):
        """チケット 1 件の出所の 1 句。引けなければ None"""
        if depth == 0:
            self.src = None
        o = self.from_body(t) if depth == 0 else None
        if o:
            return o
        task = (t.get('task') or '').replace('ledger:', '')
        lr = next((self.rows[k] for k in (t.get('ledger_row'), task, 'F-' + str(t.get('id'))) if k and k in self.rows), None)
        o = self.from_row(lr, t, depth) if lr else None
        if o:
            return o
        f = self.first_word(t.get('id'), task)
        if f:
            return self.say(f)
        o = self.weak_row(lr) if lr else None
        if o:
            return o
        child = t.get('child') or (task if task in self.kids else None)
        cr = self.child_row(child, t.get('id')) if child else None
        o = (self.from_row(cr, t, depth + 1) or self.weak_row(cr)) if cr and depth < 3 else None
        return o or (self.written(t) if depth == 0 else None)


    def origin_ref(self, t):
        """チケット 1 件の (出所の 1 句か None, 元の記録)。元の記録は次のどれか (無ければ None):
        {'word': 本人の発言の id}・{'decision': 決定の id}・{'meeting': 作業の記録の from, 'row': 行の id}・
        {'quote': 本文か from の引用, 'on': 'M/D', 'word': 見つかった発言の id か None}・{'row': 作業の記録の行の id}・
        {'found': True} (本文が「<担当>が見つけた」と書く)"""
        o = self.origin(t)
        return o, (self.src if o else None)


def read_words(path=WORDS):
    try:
        with open(path, encoding='utf-8') as f:
            rows = []
            for x in f:
                try:
                    rows.append(layers.renamed_fields('owner_words', json.loads(x)))
                except ValueError:
                    continue
            return rows
    except OSError:
        return []


def window_key(config=None):
    """窓口の worktree の名前 (本人の発言の記録の place に入る名前)"""
    try:
        from coord_common import load_config
        config = config or load_config() or {}
        reg = read_json(layers.registry_path(config.get('run_id')), {})
        return os.path.basename(str(reg.get('coordinator_worktree') or '').rstrip('/'))
    except Exception:
        return ''


_CACHE = {}
# 組み立て直しは 1 本だけ。窓口が state.json を続けて書くと記録が毎回外れ、画面・スマホ・監視の /api/state がそれぞれ組み立て直して
# サーバーが詰まり、生きているのに監視がハングとみなした
_BUILDING = threading.Lock()


def _stamp(paths):
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((p, 0, 0))
    return tuple(out)


def origins(state=None):
    """一覧と待ちのチケットの {id: 出所の 1 句}。記録のファイルが変わらない間は前の結果を使う"""
    state = state if state is not None else read_json(STATE, {})
    items = [t for k in ITEM_KINDS for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')]
    key = (_stamp((STATE, WORDS, DECISIONS, REQUESTS)), tuple((t['id'], t.get('why'), t.get('task'), t.get('ledger_row'), t.get('child')) for t in items))
    if _CACHE.get('key') == key:
        return _CACHE['val']
    if not _BUILDING.acquire(blocking='val' not in _CACHE):
        return _CACHE['val']  # ほかの要求が組み立て直している間は、前の結果を返す (出所は数秒古くてよい。待たせない)
    try:
        if _CACHE.get('key') == key:  # 待っている間に、ほかの要求が同じキーで組み立て終えた
            return _CACHE['val']
        return _build(state, items, key)
    finally:
        _BUILDING.release()


def _build(state, items, key):
    rec = Records(state, read_words(), read_json(DECISIONS, []), read_json(REQUESTS, {}), window_key())
    val = {}
    for t in items:
        try:
            val[t['id']] = rec.origin(t) or NONE
        except Exception:
            val[t['id']] = NONE
    _CACHE.update(key=key, val=val)
    return val
