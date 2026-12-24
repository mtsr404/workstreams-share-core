"""入っている全部のチェックのページ (dashboard/checks.html) の材料を、登録・コード・記録から作る。手で書いた一覧は持たない。

- 行: スキルの登録に並ぶチェックと、レイヤーの登録 CHECK_SOURCES が返すもの (エージェントのフック・CI など)
- 1 日 1 回、監視 (sync_live) が別のプロセスで作り直す (refresh_due)。画面は作ってある checks.json を読むだけ
- 前の回の続き (入った日・数え始めた日・読み終えた記録の場所) は、PC の記録 checks/state.json に持つ

行の欄: place (どこ)・sub (細かい種類)・name・what (何が起きたら)・act (block 止める / warn 注意だけ / notice 通知・記録だけ / judge AI の判定)・
state (trial 効果検証中 / adopted 残すと決めた / old)・until・added (入った日。「<日付」はその日より前)・by (だれの答えで入ったか)・block・warn (期間の回数)・last (最後に当たった日)・
runs (見た回数。分からなければ None)・counted (当たりが記録に残るか)・since (数え始めた日)・where (ファイル)
"""
import ast
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import time

import layers

DAYS = 30        # 回数を数える期間
YOUNG_DAYS = 14  # 数え始めてからこれより短いうちは、0 回でも「当たっていない」と言わない
OUT, STATE_FILE, TRIED = 'checks/checks.json', 'checks/state.json', 'checks/tried'
RETRY_S = 3600   # 作れなかったときに、もう一度流すまで
NOTICE_LISTS = ('DUE_NOTICES', 'PATROL_FINDINGS', 'WATCH_STEPS', 'INTERRUPT_NOTES')
DIE_LISTS = ('WRITTEN_TEXT_ERRORS', 'RELAY_TEXT_ERRORS')  # 登録の強さに関わらず、呼ぶ側が止める


def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


# ---- 文から読む ----

_MD = r'(?:1[0-2]|[1-9])/\d{1,2}(?: \d{1,2}:\d\d)?'
WHO = re.compile(rf'(?:本人の)?決定 d?\d{{4}}|本人の(?:決定|答え) [a-z][\w-]*\d{{3,4}}|本人(?: |が |の )?{_MD}|{_MD}(?: |の| の )?本人(?:の(?:指摘|答え|決定|依頼|承認))?')
# 何が起きたら、だけを残す (止めるか注意かは act の欄が言う。説明の文の「止める」は、強さを替えた後も残りやすい)
_ENDS = ((r'なければ(?:注意を(?:出す|返す)|止める(?:理由)?)$', 'ない'), (r'無ければ(?:注意を(?:出す|返す)|止める(?:理由)?)$', '無い'),
         (r'([てで])いたら(?:注意を(?:出す|返す)|止める(?:理由)?)$', r'\1いる'), (r'あれば(?:注意を(?:出す|返す)|止める(?:理由)?)$', 'ある'),
         (r'(?:いれば|いるなら)(?:注意を(?:出す|返す)|止める(?:理由)?)$', 'いる'), (r'(?:なら|とき|ときの)(?:注意(?:を(?:出す|返す))?|止める(?:理由)?)$', ''))


def who(text):
    """文の中の、だれの答え・決定で入ったかの書き込み。無ければ空"""
    m = WHO.search(text or '')
    return re.sub(r'\s+', ' ', m.group(0)).strip(' :：#') if m else ''


def sentence(doc):
    """説明の最初の 1 文を「何が起きたら」の形にする。行をまたいでつなぎ、文の入った括弧は外してから切る"""
    s = re.sub(r'(?<=[ぁ-んァ-ヶ一-龥、・。]) *\n *(?=[ぁ-んァ-ヶ一-龥「])', '', (doc or '').strip().split('\n\n')[0])
    s = re.sub(r'\s*\([^()]*。[^()]*\)', '', re.sub(r'\s*\n\s*', ' ', s))
    s = re.sub(r'\s*\(止めない\)', '', re.split(r'(?<=。)', s)[0]).strip(' 。')
    for a, b in _ENDS:
        s = re.sub(a, b, s)
    return s.strip(' 。')


# ---- スキルのチェック ----

def _functions():
    """登録の並びにある関数 {名前: 関数}"""
    import coord_item_checks
    out = {}
    for name in ('ITEM_ERRORS', 'PUBLISH_ERRORS', 'ITEM_WARNINGS', 'WRITTEN_TEXT_ERRORS', 'RELAY_TEXT_ERRORS', 'REJECTED_ITEM_ERRORS',
                 'OPEN_QUESTION_ERRORS', 'CHILD_DRAFT_ERRORS', 'REMAKE_ERRORS'):
        for n, fn in coord_item_checks.registered(name):
            out.setdefault(n, fn)
    return out


def _sources():
    """スキルの Python のファイル {道: 文}"""
    here, out = os.path.dirname(os.path.abspath(__file__)), {}
    for p in sorted(glob.glob(os.path.join(here, '**', '*.py'), recursive=True)):
        if f'{os.sep}tests{os.sep}' not in p:
            try:
                with open(p, encoding='utf-8') as f:
                    out[p] = f.read()
            except OSError:
                continue
    return out


def _defs(sources):
    """関数の定義 {名前: (道, 直前の注釈, docstring, 本文)}。同じ名前は先に出た物"""
    out = {}
    for p, text in sources.items():
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        lines = text.split('\n')
        for n in tree.body:
            if isinstance(n, ast.FunctionDef) and n.name not in out:
                top = min([n.lineno] + [d.lineno for d in n.decorator_list]) - 1
                i = top
                while i and lines[i - 1].startswith('#'):
                    i -= 1
                out[n.name] = (p, '\n'.join(lines[i:top]), ast.get_docstring(n) or '', '\n'.join(lines[n.lineno - 1:n.end_lineno]))
    return out


def _hook_file(name):
    return os.path.join(layers.skill_dir(), 'layers', 'agent', 'hooks', name + '.py')


def _named_marks(sources, marks):
    """[(その文字列か、それを持つ定数の名前, 理由)]。関数の本文には定数の名前だけがあることが多い"""
    names = {}
    for text in sources.values():
        for k, v in re.findall(r"^([A-Z][A-Z_]+) = '([^'\n]+)'", text, re.M):
            names.setdefault(v, set()).add(k)
    return [(re.compile('|'.join([re.escape(m)] + [rf'\b{k}\b' for k in sorted(names.get(m, ()))])), r) for m, r in marks if m]


def _blocks_before(dash, since, marks, code):
    """止めた記録 publish-blocks.jsonl のうち、関数の本文 code に頭の文字列 (_named_marks) がある理由の [日]"""
    reasons = {r for m, r in marks if m.search(code)}
    out = []
    if reasons:
        for r in _publish_blocks(dash):
            if r.get('reason') in reasons and 'rejections' not in r and str(r.get('at'))[:10] >= since:
                out.append(str(r['at'])[:10])
    return out


_BLOCKS = {}


def _publish_blocks(dash):
    if dash not in _BLOCKS:
        rows = []
        try:
            with open(os.path.join(dash, 'publish-blocks.jsonl'), encoding='utf-8') as f:
                for line in f:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            pass
        _BLOCKS[dash] = rows
    return _BLOCKS[dash]


def skill_rows(state, since, today, dash):
    """スキルの登録に並ぶチェックと、試し・残すに載るチェックの行"""
    import coord_findings
    import coord_item_checks
    import coord_trials as ct
    names, trials, adopted = ct.registered_names(), ct.trials(), ct.adopted()
    entries = {**trials, **adopted}
    index = ct.indexed(datetime.date.fromisoformat(since), datetime.date.fromisoformat(today))
    unseen = today if state.get('added') else f'<{today}'  # 初めて作る回は、どれも前から入っていた物
    counting, added = state.setdefault('counting', {}), state.setdefault('added', {})
    sources = _sources()
    defs, marks, rows = _defs(sources), _named_marks(sources, coord_item_checks.check_marks()), []
    first_day = min(index, default=today)
    for n in sorted(set(names) | set(entries)):
        e = entries.get(n) or {}
        kind, where_from = e.get('kind'), (names.get(n) or '').split('.')[-1]
        path, above, doc, code = defs.get(n, ('', '', '', ''))
        if where_from == 'hook':
            path = _hook_file(n)
            try:
                with open(path, encoding='utf-8') as f:
                    code = f.read()
                doc = ast.get_docstring(ast.parse(code)) or ''
            except (OSError, SyntaxError):
                pass
            doc = re.sub(r'^[A-Za-z・、 ]+(?:\([^()]*\))?\s*[:：]\s*', '', doc)
        key = f'skill/{n}'
        # 数え始めた日: 前の回に決めた日。初めて見るものは、試しなら足した日、ほかは今日 (当たった回が残るのは、記録の仕組みが入った日から)
        counting.setdefault(key, max(str(e.get('added') or today), first_day) if e else today)
        added.setdefault(key, str(e.get('added')) if e.get('added') and not e.get('inventory') else unseen)
        s = ct.summary_indexed(n, datetime.date.fromisoformat(since), datetime.date.fromisoformat(today), index, kind=kind or ('hook' if where_from == 'hook' else None))
        hit = [d for d, v in index.items() if n in v and any(v[n].get(k) for k in ('hook_blocks', 'hook_warns', 'g_block', 'g_warn', 'llm_outs'))]
        block, warn = s['blocks'], s['warns']
        early = [d for d in _blocks_before(dash, since, marks, code) if d < counting[key]] if not e else []
        if kind == 'llm':
            act = 'judge'
        elif where_from in NOTICE_LISTS or (where_from == 'hook' and not block and not warn and not _can_block(code)):
            act = 'notice'
        elif where_from in DIE_LISTS or (where_from == 'hook' and _can_block(code)):
            act = 'block'
        else:
            act = 'warn' if where_from == 'hook' or n not in names else coord_findings.level(coord_findings.Finding('', n))
        if early:
            hit += early
            block, warn = (block + len(early), warn) if act == 'block' else (block, warn + len(early))
        by = e.get('asked_by') or who(f'{above} {doc} {code[:1500]}')
        rows.append({'place': 'skill', 'sub': {'llm': 'AI の判定', 'external': '手で測る'}.get(kind) or ('フック' if where_from == 'hook' else '通知' if act == 'notice' else 'チケット・文のチェック'),
                     'name': n, 'what': e.get('label') or sentence(doc), 'act': act, 'state': 'trial' if n in trials else 'adopted' if n in adopted else 'old',
                     'until': str(e.get('until') or '') if n in trials else '', 'added': added[key],
                     'by': str(by) + (f" / 残すと決めた: {e['decision']}" if e.get('decision') else ''), 'block': block, 'warn': warn, 'last': max(hit, default=''),
                     'counted': kind != 'external' and (act != 'notice' or s['runs'] > 0), 'since': min([counting[key], *early]), 'runs': s['runs'] or None,
                     'where': os.path.relpath(path, layers.skill_dir()) if path else ''})
    return rows


def _can_block(code):
    return bool(re.search(r"""['"](?:deny|block)['"]|\b(?:deny|block|stop)\(""", code))


# ---- まとめ ----

PLACES = {'skill': ['スキル', 'チケット・報告・送る文・担当の動き']}


def build(dash, today=None):
    """一覧の材料を作る。1 つの出所が落ちても、ほかは出し、落ちたことを failed に残す (前の回の行をそのまま出す)"""
    today = today or datetime.date.today().isoformat()
    since = (datetime.date.fromisoformat(today) - datetime.timedelta(days=DAYS)).isoformat()
    state_path, out_path = layers.pc_state(STATE_FILE), layers.pc_state(OUT)
    state, before = read_json(state_path, {}), read_json(out_path, {})
    _BLOCKS.clear()
    places, rows, rules, failed = dict(PLACES), [], [], []
    sources = [('skill', lambda st, a, b: {'rows': skill_rows(st, a, b, dash)})]
    for kind in layers.KINDS:
        sources += [(getattr(fn, '__name__', str(fn)), fn) for fn in getattr(layers.impl(kind), 'CHECK_SOURCES', None) or ()]
    parts = {}
    for name, fn in sources:
        try:
            got = fn(state, since, today) or {}
        except Exception as e:  # noqa: BLE001
            print(f'checks source error {name}: {e!r}'[:400], file=sys.stderr, flush=True)
            failed.append(name)
            got = (before.get('parts') or {}).get(name) or {}
        parts[name] = got
        places.update(got.get('places') or {})
        rows += got.get('rows') or []
        rules += got.get('rules') or []
    out = {'today': today, 'since': since, 'built': time.strftime('%Y-%m-%d %H:%M'), 'young_days': YOUNG_DAYS, 'places': places, 'rows': rows, 'rules': rules,
           'failed': failed, 'parts': {k: v for k, v in parts.items() if k != 'skill'}}
    write_json(state_path, state)
    write_json(out_path, out)
    return out


def page(now=None):
    """画面 (/api/checks) に返す材料。まだ作っていなければ rows が空"""
    data = read_json(layers.pc_state(OUT), {'rows': [], 'rules': [], 'places': PLACES, 'built': None})
    data.pop('parts', None)
    return data


_RUN = {}


def refresh_due(now_s=None, popen=subprocess.Popen):
    """監視が毎周呼ぶ。今日の分をまだ作っていなければ、別のプロセスで作り始める (終わりは待たない)。始めたら True"""
    now_s = time.time() if now_s is None else now_s
    proc = _RUN.get('proc')
    if proc is not None and proc.poll() is None:
        return False
    today = time.strftime('%Y-%m-%d', time.localtime(now_s))
    if read_json(layers.pc_state(OUT), {}).get('today') == today or now_s - _RUN.get('at', 0) < RETRY_S:
        return False
    tried = layers.pc_state(TRIED)  # 窓口が 2 つあっても、作るのは 1 つだけ
    try:
        if now_s - os.path.getmtime(tried) < RETRY_S:
            return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(tried), exist_ok=True)
    with open(tried, 'w', encoding='utf-8'):
        pass
    os.utime(tried, (now_s, now_s))
    _RUN.update(at=now_s, proc=popen([sys.executable, os.path.abspath(__file__)], cwd=os.path.dirname(os.path.abspath(__file__))))
    return True


if __name__ == '__main__':
    os.nice(10)
    from coord_common import DASH
    t0 = time.time()
    made = build(DASH)
    print(f"{made['built']} チェックの一覧を作った: {len(made['rows'])} 件・{time.time() - t0:.0f} 秒" + (f"・読めなかった {'・'.join(made['failed'])}" if made['failed'] else ''), flush=True)
