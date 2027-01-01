"""試しのチェック: スキルに足すチェック・フック・監視を期限付きの試しにし、期限の日に「残す・直して延長・外す」のチケットを出す。

足すときは、レイヤーの値 check_trials に {名前: 欄} を書く (欄は FIELDS)。期限 (until) は足した日 (added) から既定 14 日
(値 trial_max_days)、棚卸しで後から載せたもの (inventory: true) は 42 日まで。試しの間は、チェックが出した文・フックの止め・
LLM のトークン・かかった時間を PC 全体の記録 (pc_state の trials/) に残す。期限を過ぎたら監視が記録を集め、
チケットの下書き (coord-checkpoint の形) を作って窓口へ TRIAL-DUE で通知する。本人の答えが無い間は、止めるチェックを注意に落とすだけにする。
本人が「残す」を選んだものは check_adopted に移し、記録は続ける。弊害の許容幅 (harms) を割ったら見直しのチケットを出す。
check_baseline は、この仕組みより前からあって、まだ試しに載せていない名前 (棚卸しの外)。
どの名前も check_trials・check_adopted・check_baseline のどれかに無いと coverage_errors が返す (持ち主のレイヤーのテストが流す)。
"""
import contextvars
import datetime
import json
import os
import sys
import time

import layers

FIELDS = ('kind', 'added', 'until', 'asked_by', 'effect', 'harms', 'decide', 'remove')
KINDS = ('check', 'hook', 'llm', 'watch', 'external')
HARM_KEYS = ('override_rate', 'tokens_per_day', 'ms_p95')
DEFAULT_DAYS = 14
INVENTORY_MAX_DAYS = 42
SAMPLES = 5
REVIEW_WINDOW_DAYS = 14
LOG_DIR = 'trials'

if 'unittest' in sys.modules and not os.environ.get('COORD_TRIALS_DIR'):
    # テストの中では本物の記録に書かない。テストが立ち上げるほかのプロセス (フックなど) も同じ一時のフォルダを使うよう環境変数に置く
    import tempfile
    os.environ['COORD_TRIALS_DIR'] = tempfile.mkdtemp(prefix='coord-test-trials-')

_current = contextvars.ContextVar('trial_check', default=None)
_quiet = contextvars.ContextVar('trial_quiet', default=False)
PASSES = {}  # このプロセスで通すと決めた止め {チェックの名前: 理由} (coord.py の --pass-check)


# ---- 一覧 ----

_CACHE = {}
CACHE_S = 30  # 値を読み直す間隔 (チェックのたびに全部のレイヤーの値を写さない)


def _merged(key):
    stamp = (layers.root(), int(time.time() // CACHE_S))
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    out = _read_merged(key)
    _CACHE[key] = (stamp, out)
    return out


def _read_merged(key):
    out = {}
    for kind in layers.KINDS:
        v = layers.values(kind).get(key)
        if isinstance(v, dict):
            out.update(v)
    return out


def trials():
    """試しの間の名前 {名前: 欄}"""
    return _merged('check_trials')


def adopted():
    """本人が残すと決めた名前 {名前: 欄}"""
    return _merged('check_adopted')


def baseline():
    """この仕組みより前からあって、まだ試しに載せていない名前"""
    out = set()
    for kind in layers.KINDS:
        out.update(layers.values(kind).get('check_baseline') or ())
    return out


def tracked(name):
    return bool(name) and (name in trials() or name in adopted())


def kind_of(name):
    return (trials().get(name) or adopted().get(name) or {}).get('kind')


def max_days():
    try:
        return int(layers.value('trial_max_days') or DEFAULT_DAYS)
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def _day(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def today():
    # テストをまとめて流すスクリプトが置く日付。無いと、レイヤーの試しの期限が来た日から、止めることを見るテストが落ちる
    fixed = _day(os.environ.get('COORD_TRIALS_TODAY')) if 'unittest' in sys.modules else None
    return fixed or datetime.date.fromtimestamp(time.time())


def overdue(name, on=None):
    """試しの期限を過ぎて、まだ本人が決めていないか"""
    e = trials().get(name)
    end = _day((e or {}).get('until'))
    # 欄の壊れた試しは期限のチケットが出ないので、止めも外さない (外れたことに誰も気づかない)
    return bool(end) and (on or today()) > end and not entry_errors(name, e)


def entry_errors(name, e):
    """試しの欄の誤り"""
    out = []
    missing = [f for f in FIELDS if not e.get(f)]
    if missing:
        out.append(f'{name}: 欄が無い {", ".join(missing)}')
    if e.get('kind') and e['kind'] not in KINDS:
        out.append(f'{name}: kind は {" / ".join(KINDS)} のどれか ({e["kind"]})')
    start, end = _day(e.get('added')), _day(e.get('until'))
    if e.get('added') and not start or e.get('until') and not end:
        out.append(f'{name}: added・until は YYYY-MM-DD')
    elif start and end:
        limit = INVENTORY_MAX_DAYS if e.get('inventory') else max_days() * (2 if e.get('extended') else 1)
        if not 0 < (end - start).days <= limit:
            out.append(f'{name}: 期限は足した日から 1〜{limit} 日 (今 {(end - start).days} 日)')
    harms = e.get('harms')
    if harms and (not isinstance(harms, dict) or not set(harms) & set(HARM_KEYS)):
        out.append(f'{name}: harms は {{{", ".join(HARM_KEYS)} のどれか: 許容の上限}}')
    if e.get('extended') and not e.get('extend_reason'):
        out.append(f'{name}: 延長したなら extend_reason (本人の答えの id と直す点)')
    return out


def registered_names():
    """登録の並び・フックから集めた名前 {名前: どこ}。コアのチェックとレイヤーの登録を全部"""
    import coord_item_checks
    out = {}
    lists = ('ITEM_ERRORS', 'PUBLISH_ERRORS', 'ITEM_WARNINGS', 'WRITTEN_TEXT_ERRORS', 'RELAY_TEXT_ERRORS', 'REJECTED_ITEM_ERRORS',
             'OPEN_QUESTION_ERRORS', 'CHILD_DRAFT_ERRORS', 'REMAKE_ERRORS')
    for list_name in lists:
        for n, _ in coord_item_checks.registered(list_name):
            out.setdefault(n, list_name)
    import coord_findings
    for n in coord_findings.CHECK_LEVELS:
        out.setdefault(n, 'CHECK_LEVELS')
    for kind in layers.KINDS:
        m = layers.impl(kind)
        for list_name in ('PATROL_FINDINGS', 'DUE_NOTICES', 'WATCH_STEPS', 'WORD_CLOSE_CHECKS', 'STOP_MISREAD_CHECKS', 'INTERRUPT_NOTES',
                          'WORKSPACE_SHAPE_CHECKS'):
            for fn in getattr(m, list_name, None) or ():
                out.setdefault(getattr(fn, '__name__', str(fn)), f'{kind}.{list_name}')
        for n in getattr(m, 'CHECK_LEVELS', None) or {}:
            out.setdefault(n, f'{kind}.CHECK_LEVELS')
    for n in hook_names():
        out.setdefault(n, 'hook')
    return out


def hook_names():
    """エージェントのフックの名前 (口 agent.hook_names)"""
    import agent
    return agent.hook_names()


def coverage_errors():
    """名前が試し・残す・棚卸しの外のどれにも無い・欄が欠けている・もう無い名前を指している、の文"""
    t, a, b = trials(), adopted(), baseline()
    names = registered_names()
    out = [f'{n} ({where}) が試しの一覧に無い。足すチェックは check_trials に期限・測るもの・外し方を書く' for n, where in sorted(names.items())
           if n not in t and n not in a and n not in b]
    for n, e in sorted(t.items()):
        out += entry_errors(n, e)
        if e.get('kind') not in ('external', 'llm') and n not in names:  # LLM を呼ぶ関数と外のチェックは登録の並びに無い
            out.append(f'{n}: 試しの一覧にあるが、登録にもフックにも無い (外したなら check_trials から消す)')
    out += [f'{n}: 試しと残すの両方にある' for n in sorted(set(t) & set(a))]
    return out


# ---- 記録 ----

def log_dir():
    """記録のフォルダ。環境変数 COORD_TRIALS_DIR で替えられる (テストは一時のフォルダにして、本物の記録に書かない)"""
    return os.environ.get('COORD_TRIALS_DIR') or layers.pc_state(LOG_DIR)


def log_path(on=None):
    d = on or today()
    return os.path.join(log_dir(), f'runs-{d:%Y%m}.jsonl')


class quiet:
    """この中で流したチェックは記録に残さない (担当の下書きを先に見るだけの検め。窓口が出すときに数えるので 2 度数えない)"""

    def __enter__(self):
        self._token = _quiet.set(True)
        return self

    def __exit__(self, *exc):
        _quiet.reset(self._token)
        return False


def is_quiet():
    """記録を残さない囲み (quiet) の中か"""
    return _quiet.get()


def record(row):
    """記録に 1 行足す。書けなくても呼び手は止めない。quiet の中では残さない"""
    if _quiet.get():
        return
    try:
        path = log_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), **row}, ensure_ascii=False) + '\n')
    except Exception:  # noqa: BLE001
        pass


def note_gate(levels, item=None):
    """チェックの文を止める・注意に分けた 1 回 (coord_findings.split)。levels は [(文, 元の強さ, 通した理由か None)]。
    名前のあるチェックは、試しでなくても当たった回を残す (検めた回数は、試しと残すのチェックだけを ms の行で数える)。item (チケットの id) は、後で正しく止めたかを読むために残す"""
    fired = {}
    for e, lv, passed in levels:
        n = getattr(e, 'check', None)
        if n:
            f = fired.setdefault(n, {'level': lv, 'n': 0, 'sample': str(e)[:300]})
            f['n'] += 1
            if passed:
                f['passed'] = str(passed)[:300]
    if fired:
        record({'t': 'gate', 'fired': fired, **({'item': item} if item else {})})


def passed(name, passes=None):
    """止めた文を通すなら、その理由 (passes は目の前のチケットの --pass-check。試しの間のチェックだけ)。通さないなら None"""
    reason = (passes or {}).get(name)
    return reason if reason and name in trials() else None


def set_passes(pairs):
    """--pass-check の "名前=理由" の並び。試しのチェックでない名前は通さない (理由を返す)"""
    bad = []
    for p in pairs or ():
        name, _, reason = str(p).partition('=')
        if not reason.strip():
            bad.append(f'{p}: "<チェックの名前>=<通す理由>" で書く')
        elif name not in trials():
            bad.append(f'{name}: 試しの間のチェックでないので通せない')
        else:
            PASSES[name] = reason.strip()
    return bad


def measured(name, list_name, fn):
    """チェック・判定 fn を、試しか残すの名前のときだけ、1 回ごとの時間を残し、中で呼んだ LLM のトークンをその名前で数える形にしたもの。
    名前が試しかは呼ぶ時に見る (読み込みの時にはレイヤーがまだ無いことがある)。同じ名前の中から重ねて呼ばれたら数えない"""
    def run(*a, **kw):
        if _current.get() == name or not tracked(name):
            return fn(*a, **kw)
        token = _current.set(name)
        t0 = time.monotonic()
        out = None
        try:
            out = fn(*a, **kw)
            return out
        finally:
            _current.reset(token)
            row = {'t': 'ms', 'check': name, 'list': list_name, 'ms': round((time.monotonic() - t0) * 1000)}
            if list_name == 'llm':  # 止める・注意の文を返さない判定は、何かを返した回を「出した」と数え、例に残す
                row.update(fired=bool(out), sample=_sample(out))
            record(row)
    run.__name__ = getattr(fn, '__name__', name)
    run.__doc__ = getattr(fn, '__doc__', None)
    run.__wrapped__ = fn
    return run


def _sample(out):
    if not out:
        return ''
    try:
        return json.dumps(out, ensure_ascii=False, default=str)[:300] if not isinstance(out, str) else out[:300]
    except Exception:  # noqa: BLE001
        return str(out)[:300]


def judged(fn):
    """LLM を呼ぶ判定に付けるデコレーター。関数の名前で試しの記録を残す (measured)"""
    return measured(fn.__name__, 'llm', fn)


def record_tokens(usage, cost=None, ms=None):
    """LLM の 1 回の使用量 (agent.ask)。試しか残すのチェック・判定 (measured) の中から呼ばれたときだけ残す"""
    name = _current.get()
    if not name or not isinstance(usage, dict):
        return
    tokens = sum(int(usage.get(k) or 0) for k in ('input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
    record({'t': 'tokens', 'check': name, 'tokens': tokens, 'cost': cost, 'ms': ms})


def record_hook(name, decision, ms, sample=''):
    """フックの 1 回 (decision: 'deny' / 'block' / 'context' / None)"""
    if tracked(name):
        record({'t': 'hook', 'check': name, 'decision': decision, 'ms': ms, 'sample': str(sample or '')[:300]})


def record_judge(name, stopped, ms, sample=''):
    """操作のコマンドの中で流す判定の 1 回。止めたかを、見た回と一緒に残す。
    同じ名前のフックが会話の記録の場所を残すだけで何も止めないとき、フックの行だけを数えると止めた回数がいつも 0 になる"""
    if tracked(name):
        record({'t': 'judge', 'check': name, 'stopped': bool(stopped), 'ms': ms, 'sample': str(sample or '')[:300] if stopped else ''})


# ---- 集める ----

def read_rows(since, until):
    """since〜until (date) の記録の行"""
    out, d = [], since.replace(day=1)
    while d <= until:
        try:
            with open(log_path(d), encoding='utf-8') as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    day = _day(r.get('at'))
                    if day and since <= day <= until:
                        out.append(r)
        except OSError:
            pass
        d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return out


def _p95(xs):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * 0.95))] if xs else None


# ---- 数えた索引 ----
# 記録は月に数千万字になることがあり、開くたびに全部を読むと試しの一覧のページが遅くなる。
# 月の記録ごとに、(日, 名前) ごとの数を索引 (index-YYYYMM.json) に持ち、前に読んだ所 (offset) から後ろの行だけを読んで足す。
# 時間の p95 は ms を整数に丸めた回数の表から出す。索引を書くのは一時のファイルから置き換える形 (同時に書いても、どちらかの版の数が残る)
INDEX_VERSION = 1


def _index_path(month):
    return os.path.join(log_dir(), f'index-{month:%Y%m}.json')


def _new_agg():
    return {'hook_runs': 0, 'hook_blocks': 0, 'hook_warns': 0, 'hook_samples': [], 'hook_ms': {}, 'ms_runs': 0, 'ms_ms': {},
            'llm_outs': 0, 'llm_samples': [], 'g_block': 0, 'g_warn': 0, 'g_pass': 0, 'g_samples': [], 'tok_calls': 0, 'tokens': 0}


def _keep(lst, x):
    lst.append(x)
    del lst[:-SAMPLES]


def _count_ms(table, ms):
    if isinstance(ms, (int, float)):
        k = str(int(round(ms)))
        table[k] = table.get(k, 0) + 1


def _add_row(days, r):
    """記録の 1 行を索引 days ({日: {名前: 数}}) に足す"""
    day = str(r.get('at') or '')[:10]
    if len(day) != 10:
        return
    names = days.setdefault(day, {})
    t, name = r.get('t'), r.get('check')
    if t == 'gate':
        for n, f in (r.get('fired') or {}).items():
            a, k = names.setdefault(n, _new_agg()), f.get('n', 1)
            if f.get('level') == 'block':
                a['g_block'] += k
                if f.get('passed'):
                    a['g_pass'] += k
            elif f.get('level') == 'warn':
                a['g_warn'] += k
            _keep(a['g_samples'], f.get('sample'))
        return
    if not name:
        return
    a = names.setdefault(name, _new_agg())
    if t == 'hook':
        a['hook_runs'] += 1
        a['hook_blocks'] += r.get('decision') in ('deny', 'block')
        a['hook_warns'] += r.get('decision') == 'context'
        if r.get('decision'):
            _keep(a['hook_samples'], r.get('sample'))
        _count_ms(a['hook_ms'], r.get('ms'))
    elif t == 'ms':
        a['ms_runs'] += 1
        _count_ms(a['ms_ms'], r.get('ms'))
        if r.get('fired'):
            a['llm_outs'] += 1
            _keep(a['llm_samples'], r.get('sample'))
    elif t == 'judge':
        a['j_runs'] = a.get('j_runs', 0) + 1
        a['j_stops'] = a.get('j_stops', 0) + bool(r.get('stopped'))
        if r.get('stopped'):
            _keep(a.setdefault('j_samples', []), r.get('sample'))
        _count_ms(a.setdefault('j_ms', {}), r.get('ms'))
    elif t == 'tokens':
        a['tok_calls'] += 1
        a['tokens'] += int(r.get('tokens') or 0)


def month_index(month):
    """月 month (date) の索引 {日: {名前: 数}}。記録の後ろに足された行だけを読んで索引を更新する"""
    path, ipath = log_path(month), _index_path(month)
    try:
        size = os.path.getsize(path)
    except OSError:
        return {}
    try:
        with open(ipath, encoding='utf-8') as f:
            idx = json.load(f)
        if idx.get('v') != INDEX_VERSION or idx.get('offset', 0) > size:
            raise ValueError('作り直す')
    except (OSError, ValueError):
        idx = {'v': INDEX_VERSION, 'offset': 0, 'days': {}}
    if idx['offset'] == size:
        return idx['days']
    with open(path, 'rb') as f:
        f.seek(idx['offset'])
        chunk = f.read(size - idx['offset'])
    end = chunk.rfind(b'\n') + 1  # 書きかけの行は次に読む
    for line in chunk[:end].splitlines():
        try:
            _add_row(idx['days'], json.loads(line))
        except (ValueError, TypeError, AttributeError):
            continue
    idx['offset'] += end
    try:
        tmp = f'{ipath}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(idx, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, ipath)
    except OSError:
        pass
    return idx['days']


def indexed(since, until):
    """since〜until (date) の索引 {日: {名前: 数}}"""
    out, d = {}, since.replace(day=1)
    lo, hi = since.isoformat(), until.isoformat()
    while d <= until:
        out.update({k: v for k, v in month_index(d).items() if lo <= k <= hi})
        d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return out


def _p95_table(table):
    total = sum(table.values())
    if not total:
        return None
    at, seen = min(total - 1, int(total * 0.95)), 0
    for k in sorted(table, key=int):
        seen += table[k]
        if seen > at:
            return int(k)
    return None


def summary_indexed(name, since, until, days, kind=None):
    """summary を索引 days から出す (記録の行を読まない)"""
    kind = kind or kind_of(name)
    n_days = max(1, (until - since).days + 1)
    aggs = [v[name] for _, v in sorted(days.items()) if name in v]
    tot = lambda k: sum(a.get(k, 0) for a in aggs)  # noqa: E731
    judged_runs = tot('j_runs')  # 判定の行があれば、同じ名前のフックの行 (止めない) は数えない
    ms = {}
    for a in aggs:
        for k, c in a.get('j_ms' if judged_runs else 'hook_ms' if kind == 'hook' else 'ms_ms', {}).items():
            ms[k] = ms.get(k, 0) + c
    if judged_runs:
        s = {'runs': judged_runs, 'blocks': tot('j_stops'), 'warns': 0, 'passes': 0}
        samples = [x for a in aggs for x in a.get('j_samples', [])]
    elif kind == 'hook':
        s = {'runs': tot('hook_runs'), 'blocks': tot('hook_blocks'), 'warns': tot('hook_warns'), 'passes': 0}
        samples = [x for a in aggs for x in a['hook_samples']]
    else:
        s = {'runs': tot('ms_runs'), 'blocks': tot('g_block'), 'warns': tot('g_warn'), 'passes': tot('g_pass')}
        samples = [x for a in aggs for x in a['g_samples']]
        if kind == 'llm':
            s['warns'] += tot('llm_outs')
            samples += [x for a in aggs for x in a['llm_samples']]
    tokens = tot('tokens')
    s.update(days=n_days, llm_calls=tot('tok_calls'), ms_p95=_p95_table(ms), tokens=tokens,
             tokens_per_day=round(tokens / n_days), override_rate=round(s['passes'] / s['blocks'], 2) if s['blocks'] else None,
             samples=samples[-SAMPLES:])
    return s


def summary(name, since, until, rows=None, kind=None, days=None):
    """名前 name の since〜until の数: 検めた回数・止めた・注意した・通した・時間・トークン・例。
    検めた回数と時間は、判定の行 (record_judge) があればその行、無ければフックはフックの行、ほかはチェックごとの ms の行 (measured) で数える。
    rows (記録の行) を渡さなければ索引から数える (days に索引を渡せば読み直さない)"""
    if rows is None:
        return summary_indexed(name, since, until, indexed(since, until) if days is None else
                               {k: v for k, v in days.items() if since.isoformat() <= k <= until.isoformat()}, kind)
    kind = kind or kind_of(name)
    days = max(1, (until - since).days + 1)
    mine = [r for r in rows if r.get('check') == name]
    fired = [r['fired'][name] for r in rows if r.get('t') == 'gate' and name in (r.get('fired') or {})]
    judges = [r for r in mine if r.get('t') == 'judge']
    if judges:
        runs, stops = judges, [r for r in judges if r.get('stopped')]
        s = {'runs': len(runs), 'blocks': len(stops), 'warns': 0, 'passes': 0}
        samples = [r.get('sample') for r in stops]
    elif kind == 'hook':
        runs = [r for r in mine if r.get('t') == 'hook']
        stops = [r for r in runs if r.get('decision') in ('deny', 'block')]
        s = {'runs': len(runs), 'blocks': len(stops), 'warns': sum(1 for r in runs if r.get('decision') == 'context'), 'passes': 0}
        samples = [r.get('sample') for r in runs if r.get('decision')]
    else:
        runs = [r for r in mine if r.get('t') == 'ms']
        s = {'runs': len(runs), 'blocks': sum(f.get('n', 1) for f in fired if f.get('level') == 'block'),
             'warns': sum(f.get('n', 1) for f in fired if f.get('level') == 'warn'),
             'passes': sum(f.get('n', 1) for f in fired if f.get('level') == 'block' and f.get('passed'))}
        samples = [f.get('sample') for f in fired]
        if kind == 'llm':  # 文を返さない判定は、何かを返した回を注意に数える (止めたかは呼ぶ側のフックの試しで数える)
            outs = [r for r in runs if r.get('fired')]
            s['warns'] += len(outs)
            samples += [r.get('sample') for r in outs]
    ms = [r['ms'] for r in runs if isinstance(r.get('ms'), (int, float))]
    tokens = sum(int(r.get('tokens') or 0) for r in mine if r.get('t') == 'tokens')
    s.update(days=days, llm_calls=sum(1 for r in mine if r.get('t') == 'tokens'), ms_p95=_p95(ms), tokens=tokens,
             tokens_per_day=round(tokens / days), override_rate=round(s['passes'] / s['blocks'], 2) if s['blocks'] else None,
             samples=samples[-SAMPLES:])
    return s


def harms_over(e, s):
    """弊害の許容幅を超えた [(キー, 実測, 上限)]"""
    out = []
    for k, limit in (e.get('harms') or {}).items():
        v = s.get(k)
        if isinstance(limit, (int, float)) and isinstance(v, (int, float)) and v > limit:
            out.append((k, v, limit))
    return out


HARM_WORDS = {'override_rate': '止めた後に通した割合', 'tokens_per_day': '1 日のトークン', 'ms_p95': '時間 (95% の回が収まる ms)'}


def report_text(name, e, s, review=False):
    """期限のチケットの根拠の文書 (Markdown): 判定の決まりと実測の表・止めた例"""
    over = harms_over(e, s)
    lines = [f'# 試しのチェック「{name}」の{"見直し" if review else "期限"} ({e.get("added")} 〜 {e.get("until")})', '',
             f'- 頼んだ言葉: {e.get("asked_by")}', f'- 効き目の指標: {e.get("effect")}', f'- 判定の決まり: {e.get("decide")}',
             f'- 外し方: {e.get("remove")}', '', '| 測るもの | 実測 | 許容の上限 |', '|---|---|---|',
             f'| 検めた回数 | {s["runs"]} | |', f'| 止めた回数 | {s["blocks"]} | |', f'| 注意した回数 | {s["warns"]} | |',
             f'| 止めた後に理由を書いて通した回数 | {s["passes"]} | |']
    for k in HARM_KEYS:
        lines.append(f'| {HARM_WORDS[k]} | {s.get(k) if s.get(k) is not None else "-"} | {(e.get("harms") or {}).get(k, "")} |')
    lines += ['', '許容を超えたもの: ' + ('、'.join(f'{HARM_WORDS.get(k, k)} {v} > {lim}' for k, v, lim in over) if over else '無し'), '',
              f'## 止めた・注意した例 (新しい {SAMPLES} 件)', '']
    lines += [f'{i}. {t}' for i, t in enumerate(s['samples'], 1)] or ['(期間中の記録が 1 回も無い。止めた所と記録する所が違うと、止めていても 0 になる。止める所の記録を見てから決める)']
    return '\n'.join(lines) + '\n'


def draft_item(name, e, s, report, review=False):
    """期限 (review なら見直し) のチケットの下書き (coord-checkpoint の形 {'item': {...}})"""
    over = harms_over(e, s)
    label = e.get('label') or name
    head = (f'{e.get("added")} に効果検証を始めた「{label}」の期限 ({e.get("until")}) が来た。' if not review else
            f'本採用にした「{label}」が、直近 {REVIEW_WINDOW_DAYS} 日で弊害の許容幅を超えた。')
    nums = (f'実測: 止めた {s["blocks"]} 回・注意 {s["warns"]} 回 (検めた {s["runs"]} 回)・理由を書いて通した {s["passes"]} 回・'
            f'トークン {s["tokens_per_day"]}/日。')
    over_text = ('許容を超えた: ' + '、'.join(f'{HARM_WORDS.get(k, k)} {v}' for k, v, _ in over) + '。') if over else '許容を超えたものは無い。'
    item = {
        'kind': 'question', 'task': e.get('task') or 'skill-trials',
        'title': f'効果検証中の「{label}」を本採用にするか外すか',
        'decide': f'「{label}」を本採用にするか、直して期限を延長するか、外すか',
        'why_owner': str(e.get('asked_by') or ''),
        'why': head + nums + over_text,
        'checked': f'{e.get("added")}〜{e.get("until")} の記録を集めた。判定の決まり: {str(e.get("decide"))[:80]}',
        'options': [
            {'label': '本採用', 'description': '正式の一覧に移す。記録は続け、弊害の許容幅を超えたら見直しのチケットが出る'},
            {'label': '直して延長', 'description': f'直す点をコメントに書く。延長は 1 回まで ({max_days()} 日)'},
            {'label': '外す', 'description': f'担当が外す: {str(e.get("remove"))[:80]}'},
        ],
        'evidence': [report],
    }
    if e.get('extended') and not review:
        item['options'].pop(1)
    return {'item': item}


def due(on=None):
    """期限を過ぎた試しの名前"""
    on = on or today()
    # 外で測る試し (kind external) は、その担当がチケットを出す (窓口が手で置いた点検と二重に出さない)
    return sorted(n for n, e in trials().items()
                  if e.get('kind') != 'external' and not entry_errors(n, e) and _day(e.get('until')) and on > _day(e['until']))


def review_due(on=None):
    """残すと決めたもののうち、直近の記録で弊害の許容幅を超えたもの [(名前, 数)]。
    決めた日 (adopted) までの記録は、本人がもう見て決めた分なので数えない。決めた後の記録が期間の分たまってから見る"""
    on = on or today()
    since = on - datetime.timedelta(days=REVIEW_WINDOW_DAYS)
    days = indexed(since, on)
    out = []
    for n, e in sorted(adopted().items()):
        decided = _day(e.get('adopted'))
        if entry_errors(n, e) or decided and decided >= since:
            continue
        s = summary(n, since, on, kind=e.get('kind'), days=days)
        if harms_over(e, s):
            out.append((n, s))
    return out


def stem_of(name, e, review=False, on=None):
    """下書きのファイルの名前の元。期限のチケットは名前と期限で 1 つ、見直しは名前と月で 1 つ (毎日作り直さない)。
    見直しの名前には残すと決めた日も入れる (決める前に作った同じ月の下書きを、古い数のまま出さない)"""
    decided = _day(e.get('adopted'))
    return f'{name}-review-{f"{decided:%Y%m%d}-" if decided else ""}{(on or today()):%Y%m}' if review else f'{name}-due-{e.get("until")}'


def item_id(path):
    """窓口が一覧に足すときのチケットの id (下書きのファイルの名前から)"""
    return 'trial-' + os.path.splitext(os.path.basename(path))[0].replace('_', '-')


def drafts_dir():
    """期限の下書きのフォルダ。PC 全体で 1 つ (窓口が何人いても、同じチケットを 1 回だけ作る)"""
    return os.path.join(log_dir(), 'drafts')


def _write_once(draft, owner, make):
    """下書き draft を、最初に作った窓口だけが書く。make() は (根拠の文書の文, 根拠の道 → 下書き)。この窓口の下書きなら True"""
    if not os.path.exists(draft):
        text, item_of = make()  # 数えるのに失敗したら、空の下書きを残さない
        try:
            fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            fd = None
        if fd is not None:
            report = draft[:-len('.json')] + '.md'
            with open(report, 'w', encoding='utf-8') as f:
                f.write(text)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump({**item_of(report), 'owner': owner}, f, ensure_ascii=False, indent=1)
    try:
        with open(draft, encoding='utf-8') as f:
            return json.load(f).get('owner', '') == owner
    except ValueError:  # ほかの窓口が書いている途中
        return False


def _first_plan(e, s):
    """期限の一覧に書く、数だけから出した案。正しく止めたかは数では分からないので、出す前に記録を読んで直す"""
    return '記録が入っているかを確認してから決める (1 回も記録が無い)' if not s['blocks'] + s['warns'] else '直すか外す (許容を超えた)' if harms_over(e, s) else '残す'


def _group_path(out_dir, until):
    return os.path.join(out_dir, f'together-due-{until}.json')


def _group_draft(names, t, out_dir, owner):
    """同じ日に期限の来た試し names を 1 枚にまとめた下書き (名前の並び, 下書きの道)。1 件 1 枚で聞くと、同じ決め方を何度も読ませる"""
    until = t[names[0]]['until']
    draft = _group_path(out_dir, until)

    def make():
        rows = [(n, t[n], summary(n, _day(t[n]['added']), _day(until), kind=t[n].get('kind'))) for n in names]
        table = ['| 何をするチェックか | 止めた | 注意 | 見た | 数だけから出した案 |', '|---|---|---|---|---|']
        table += [f"| {e.get('label') or n} | {s['blocks']} | {s['warns']} | {s['runs']} | {_first_plan(e, s)} |" for n, e, s in rows]
        text = '\n'.join([f'# 期限 ({until}) が来た試しのチェック {len(rows)} 件', '', *table, '']) + '\n' + '\n'.join(report_text(n, e, s) for n, e, s in rows)
        item = {'kind': 'question', 'task': COORD_TASK, 'title': f'効果検証の期限が来たチェック {len(rows)} 件を、一覧のとおり残すか外すか',
                'decide': '一覧の案でよいか', 'why_owner': '残すか外すかは、期限の日に本人が決めるため',
                'why': f'期限 ({until}) が来た。1 件ずつの案と実績は、根拠の文書の先頭の一覧にある。',
                'checked': '止めた・注意した回数を記録から数えた。正しく止めたかは、まだ読んでいない',
                'options': [{'label': '一覧のとおりにする', 'description': '残す物は正式の一覧に移し、外す物は消す'},
                            {'label': '全部残す', 'description': '止まる回数は今のまま'}, {'label': '全部外す', 'description': 'どれも止めなくなる'}]}
        return text, lambda report: {'item': {**item, 'evidence': [report]}, 'names': names}
    try:
        return ('・'.join(names), draft) if _write_once(draft, owner, make) else None
    except Exception as err:  # noqa: BLE001
        print('trial draft error', names, err, file=sys.stderr)
        return None


def write_drafts(out_dir=None, on=None, owner=''):
    """期限・見直しの下書きと根拠の文書を out_dir (既定は PC 全体の drafts_dir) に書く。[(名前, 下書きの道)]。
    同じ日に期限の来た試しは 1 枚にまとめる。下書きは最初に作った窓口 (owner) のもの: ほかの窓口が流しても、自分の作った下書きだけを返す。1 件が壊れていてもほかは作る"""
    out_dir = out_dir or drafts_dir()
    on = on or today()
    os.makedirs(out_dir, exist_ok=True)
    made = []
    t = trials()
    ended = {}
    for n in due(on):
        if os.path.exists(os.path.join(out_dir, stem_of(n, t[n]) + '.json')):  # もう 1 件ずつ出した下書きは、そのまま使う
            ended.setdefault(n, []).append(n)
        else:
            ended.setdefault(t[n]['until'], []).append(n)
    # 1 枚にまとめて出した後に残りが 1 件になっても、同じ下書きを使う (もう聞いた物を 1 件の下書きで聞き直さない)
    together = {k: len(names) > 1 or os.path.exists(_group_path(out_dir, k)) for k, names in ended.items()}
    jobs = [(names[0], t[names[0]], None, False) for k, names in ended.items() if not together[k]]
    made += [m for k, names in ended.items() if together[k] for m in [_group_draft(names, t, out_dir, owner)] if m]
    try:
        jobs += [(n, adopted()[n], s, True) for n, s in review_due(on)]
    except Exception as e:  # noqa: BLE001
        print('trial review error', e, file=sys.stderr)
    for n, e, s, review in jobs:
        draft = os.path.join(out_dir, stem_of(n, e, review, on) + '.json')
        try:
            def make(n=n, e=e, s=s, review=review):
                s = summary(n, _day(e['added']), _day(e['until']), kind=e.get('kind')) if s is None else s
                return report_text(n, e, s, review), lambda report: draft_item(n, e, s, report, review)
            if _write_once(draft, owner, make):
                made.append((n, draft))
        except Exception as err:  # noqa: BLE001
            print('trial draft error', n, err, file=sys.stderr)
    return made


# ---- 一覧のページ (dashboard/trials.html) ----

COORD_TASK = 'skill-trials'  # 期限の日に窓口がチケットを出す試し (担当を持たない)


def page(on=None, live_children=None):
    """試しの一覧のページの内容。試しと残すの 1 件ずつに、足した日から今日までの数・期限までの日数・許容を超えたもの・決める担当を付ける。
    live_children (今いる担当の名前の集まり) を渡せば、外で測る試し (kind external) のうち、決める担当がもう閉じたものにフラグを付ける。
    期限の近い順 (期限を過ぎて本人の答えを待つものが先)。記録は 1 回だけ読む"""
    on = on or today()
    t, a = trials(), adopted()
    starts = [d for d in (_day(e.get('added')) for e in [*t.values(), *a.values()]) if d]
    days = indexed(min(starts), on) if starts else {}  # 記録は索引で 1 回だけ読む
    out = []
    for status, group in (('trial', t), ('adopted', a)):
        for n, e in group.items():
            start, end = _day(e.get('added')), _day(e.get('until'))
            s = summary(n, start or on, on, kind=e.get('kind'), days=days)
            # 担当がチケットを出すのは、外で測る試しだけ (due)。ほかは監視が下書きを作り、窓口が出す
            task = e.get('task') or COORD_TASK if e.get('kind') == 'external' else COORD_TASK
            out.append({'name': n, 'status': status, 'label': e.get('label') or n, 'kind': e.get('kind'),
                        'decider': '窓口' if task == COORD_TASK else task,
                        'decider_closed': task != COORD_TASK and live_children is not None and task not in live_children,
                        'added': e.get('added'), 'until': e.get('until'), 'days_left': (end - on).days if end else None,
                        'asked_by': e.get('asked_by'), 'effect': e.get('effect'), 'decide': e.get('decide'), 'remove': e.get('remove'),
                        'harms': e.get('harms') or {}, 'over': [{'key': k, 'value': v, 'limit': lim} for k, v, lim in harms_over(e, s)],
                        'errors': entry_errors(n, e), 'summary': {k: v for k, v in s.items() if k != 'samples'}, 'samples': s['samples']})
    out.sort(key=lambda r: (r['status'] != 'trial', r['days_left'] if r['days_left'] is not None else 10 ** 6, r['name']))
    return {'today': on.isoformat(), 'trials': out, 'kinds': {k: KIND_WORDS.get(k, k) for k in KINDS}, 'harm_words': HARM_WORDS}


KIND_WORDS = {'check': 'チケットを出す前のチェック', 'hook': 'フック', 'llm': 'AI の判定', 'watch': '定期チェック', 'external': '担当が手で測るチェック'}
