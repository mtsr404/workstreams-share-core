"""止まっている作業を、窓口のスクリプトが決まった時刻に洗い出す。窓口が本人に言われてから手で探すのをやめる。

窓口が担当のカードと期限のタスクだけを見ると、止まっているタスクを見落とす。作業の記録の全タスクを「今だれが動かしているか」で A〜E に分けると見つかる。
タスクごとに「待っていた条件が起きたか」だけを見ると、起きていないタスクは「変化なし」と書き写されるだけで、誰が動かしているかは確認できない。

ここでは、その分け方を決まった時刻 (sweep_slots()) に自動で LLM に流させ、E (止まっている) のタスクを残す。
窓口が手を打つ (担当へタスクの id を入れて送る・保留にする・閉じる・状態を書き直す) まで、監視が 3 時間ごとに通知し直す。
語で拾う形は取りこぼしが多いので使わない。

LLM が止まっていると言っても、決まりどおり待っている物 (PR を入れる順番の前が残っている・担当が「待っている」と返した物がまだ変わっていない) は出さない。
外した物は結果と記録の waiting に理由と一緒に残し、外し過ぎていないかを後で見られるようにする。
「次に見る時刻」だけを理由に外した物は、その時刻を先へ書き直していたら、次の回では外さない (延ばし続けるだけで、ずっと出なくなるのを防ぐ)。
"""
import json
import os
import re
import time

import agent
import coord_ask_gates
import coord_common
import layers
import coord_trials

from coord_common import ANSWERS, DASH, NO_CHANGE, STATE, load_config, read_json, write_json_atomic

SWEEP = os.path.join(DASH, 'stall-sweep.json')
SWEEP_LOG = os.path.join(DASH, 'stall-sweep-log.jsonl')  # 洗い出し 1 回ごとの記録 (拾えた件・使った枠)
SWEEP_CHECKS = os.path.join(DASH, 'stall-sweep-checks.jsonl')  # 本人が指摘した見落としと、拾った件の当たり外れ


def sweep_slots():
    """洗い出しを流す時刻 (HH:MM) の tuple。値 stall_sweep_slots を使うときに読む。無ければ空で、自動では流さない (手で流すことはできる)"""
    return tuple(layers.value('stall_sweep_slots') or ())


SWEEP_WINDOW_S = 2 * 3600  # 時刻を過ぎて 2 時間のうちに監視が見つけたら流す (止まっていた監視が夜中にまとめて流さない)
SWEEP_MODEL = 'strong'
SWEEP_TIMEOUT_S = 900
RENOTIFY_S = 3 * 3600
ANSWER_DAYS = 5

# LLM に渡す文 (prompt() が値を <OUTSIDE_LINE>・<OUTSIDE_COUNT> に、担当の呼び名 (layers.child_word) を <CHILD> に差し込む)。取り組みの名前は値 project_name。
# 窓口の担当が動かさない、組織のほかの人の作業: 値 outside_people (人の名前) があれば、そのタスクは E に入れず数だけ数える。
# その人たちの呼び方は outside_people_role、数を返させるキーは outside_people_key
PROMPT_BODY = """、AI の窓口が複数の担当 (<CHILD>のセッション) を管理している。下の JSON は窓口の今の状態。
止まっている作業 (誰も手を動かしておらず、本人が「やらない」「保留」と言ってもいないもの) を漏れなく洗い出す。

材料:
- ledger_rows: 作業の記録の開いているタスク (what・needs・status・revisit_at・blocked_by・mover。blocked_by の on が待つ相手。mover は今の持ち主で、name は担当かチケットの名前、at は渡した時刻)
- cards: 今の担当のカード (stage・now・next・note)。archived は閉じた担当の名前
- todo: 本人の一覧に出ているチケット (task はそのチケットで聞いているタスクの id)。waiting: 本人に見えない待ちのチケット (本人の答えは来ない)
- answers: 直近の本人の答え (choices・note)
- merge_order: 窓口が決めた PR を入れる順番 (済んだ物は無い)。state は ask=本人の答え待ち・wait=前の PR 待ち・hold=note の理由で止めている・go=今入れてよい。after は前に入れる PR
- now: 今の時刻

開いている全部のタスクを、次のどれかに分ける。
  A 作業中: 担当のカードの now・next がその件で、今日動いている
  B 本人の答え待ちで、本人の一覧 (todo) に質問が出ている
  C 本人が保留・やらないと言った (原文がタスクか答えにある)。セクションが on_hold のタスクは C
  D 外の出来事待ち (会議・他の人・リリース) で、待つ相手と見直しの日がはっきりしていて、その日が過ぎていない。
    merge_order で前に並ぶ PR がまだ済んでいない作業もここ (go なのにだれも動かしていない物・待つ理由がもう無くなった hold は E)
  E 止まっている: 上のどれでもない。例: 待つ担当がいない・閉じた・別の作業をしている / 渡した跡が無い /
    本人の一覧に質問が無いのに「本人待ち」/ 待っていた答えや出来事はもう済んでいる / 見直しの日・期限・「来週」が過ぎた /
    窓口が決めると書いたまま決めていない / 「変化なし」の転記が続いている
<OUTSIDE_LINE>
E だけを返す。1 件ごとに、タスクの id・何の作業か (20 字前後)・止まっていると言える理由 (30〜80 字)・理由の根拠として材料から
そのままコピーした文字列 (quote、10〜60 字、材料に無い文字を足さない)・元の担当 (いなければ空) を書く。推測なら why の頭に「推測:」と書く。

JSON だけを返す: {"stalled": [{"id": "", "what": "", "why": "", "quote": "", "child": ""}], "counts": {"A": 0, "B": 0, "C": 0, "D": 0<OUTSIDE_COUNT>}}

材料:
"""


def prompt():
    """洗い出しの文 (値は使う時に読む)"""
    name = layers.value('project_name') or ''
    outside = layers.value('outside_people') or ''
    role = layers.value('outside_people_role') or '窓口の担当が動かさない組織のほかの人'
    key = layers.value('outside_people_key') or 'outside'
    head = f'{name} の開発で' if name else '開発で'
    return head + (PROMPT_BODY.replace('<CHILD>', layers.child_word()).replace('<OUTSIDE_LINE>', f'{role} ({outside}など) の作業のタスクは E に入れず、件数だけ数える。\n' if outside else '')
                   .replace('<OUTSIDE_COUNT>', f', "{key}": 0' if outside else ''))


def _cut(text, n):
    return ' '.join(str(text or '').split())[:n]


AFTER_CLAUSE = re.compile(r'[^。、]*?(?:(?<!こ)の|った)後')


def order_earlier(rows):
    """順番の表で、前に入れる PR がまだ残っている PR {PR: [前の PR]}。前の PR は after の欄と、note の「… の後」に出る番号のうち、表に済んでいない行がある物。
    今入れてよい行 (go) は、待つ物が無いので入れない。互いに待ち合う PR も、待っていても順番が来ないので入れない"""
    refs = coord_common.pr_field_refs
    left = {(refs(r.get('pr')) or [''])[0]: r for r in rows if isinstance(r, dict) and r.get('state') != 'done'}
    out = {}
    for ref, r in left.items():
        named = refs(r.get('after')) + [x for clause in AFTER_CLAUSE.findall(str(r.get('note') or '')) for n in coord_common.text_pr_refs(clause) for x in refs(n)]
        before = [x for x in dict.fromkeys(named) if x in left and x != ref]
        if ref and before and r.get('state') != 'go':
            out[ref] = before
    return {ref: before for ref, before in out.items() if not _waits_on_itself(ref, out)}


def _waits_on_itself(ref, earlier):
    """前の PR をたどると自分に戻るか"""
    seen, rest = set(), list(earlier[ref])
    while rest:
        x = rest.pop()
        if x == ref:
            return True
        if x not in seen:
            seen.add(x)
            rest += earlier.get(x) or []
    return False


def waiting_reason(row, state, earlier, now_s, pr=None, put_off=()):
    """タスクが決まりどおり待っているなら、その理由。待っていなければ空。put_off は、前の回に外す理由にした「次に見る時刻」。
    本人のチケットが持ち主のタスクは、そのチケットが一覧に開いている間だけ待ちに数える。
    待ちに数えるのは、順番の表で前の PR が残っている物と、担当が「待っている」と返し、待つ物 (一覧のチケット・ほかの PR・書いた時刻) がまだ変わっていない物。
    持つ担当がもういないタスクは、だれも待っていないので数えない"""
    import coord_movers
    import sync_notices
    # 待ちの列へ移ったチケットは、本人がもう答えたか AI が直している物で、答えは来ない
    shown = {t['id'] for t in state.get('todo') or [] if isinstance(t, dict) and t.get('id')}
    mover = row.get('mover') if isinstance(row.get('mover'), dict) else {}
    if mover.get('kind') == 'owner' and mover.get('name') in shown:
        return f"一覧のチケット {mover['name']} の答え"
    child = mover.get('name') if mover.get('kind') == 'child' else ''
    if child and child not in {c.get('key') for c in state.get('children') or [] if isinstance(c, dict)}:
        return ''
    own = coord_common.pr_field_refs(row.get('pr'))
    before = next((earlier[p] for p in own if p in earlier), None)
    if before:
        return f"順番の表で {'・'.join(before)} の後"
    text = str(row.get('status') or '')
    if not child or f'{child}:' not in text or not SAID_WAITING.search(text):
        return ''
    # 自分の PR が開いているだけでは待ちに数えない (入れてよいのに、だれも入れていない物を見落とす)
    others = {ref: st for ref, st in (sync_notices.row_pr_states(state, row, pr) or {}).items() if ref not in {str(p).lstrip('#') for p in own}}
    item = sync_notices.child_row_waits_on_open_item(state, row, shown, prs=others or None)
    if item:
        return f'一覧のチケット {item} の答え'
    still = [ref for ref, (is_open, _) in others.items() if is_open]
    if still:
        return f"PR {'・'.join(still)} が入るのを待つ"
    look = coord_movers.next_look(text, now_s)
    return LOOK_SAID.format(look) if look and not set(put_off) - {look} else ''


LOOK_SAID = '担当が {} に見ると返した'


def looks_used(log):
    """これまでの回で、外す理由にした「次に見る時刻」 {タスクの id: {時刻}}"""
    said = re.compile(re.escape(LOOK_SAID).replace(r'\{\}', '(.+)'))
    out = {}
    for w in (w for r in log for w in r.get('waiting') or []):
        m = said.fullmatch(str(w.get('why') or ''))
        if m:
            out.setdefault(w.get('id'), set()).add(m.group(1))
    return out


SAID_WAITING = re.compile(r'待[ちつっ]')


def snapshot(state, answers, config, now_str, order=()):
    """LLM に渡す材料。長い欄は切る。保留のセクション (on_hold) は、止まっていても拾わない決まりなので渡さない"""
    rows = []
    for sec, items in (state.get('ledger') or {}).items():
        for r in items if isinstance(items, list) and sec != 'on_hold' else []:
            rows.append({'id': r.get('id'), 'section': sec, 'what': _cut(r.get('what'), 300), 'needs': _cut(r.get('needs'), 200),
                         'status': _cut(r.get('status'), 400), 'revisit_at': r.get('revisit_at'), 'added_at': r.get('added_at'),
                         'mover': {k: v for k, v in (r.get('mover') or {}).items() if k in ('kind', 'name', 'at')} if isinstance(r.get('mover'), dict) else None,
                         'blocked_by': [{'on': b.get('on'), 'what': _cut(b.get('what'), 100), 'at': b.get('at')} for b in r.get('blocked_by') or []]})
    cards = [{'key': c.get('key'), 'stage': c.get('stage'), 'phase': c.get('phase'), 'now': _cut(c.get('now'), 200),
              'next': _cut(c.get('next'), 200), 'note': _cut(c.get('note'), 200)} for c in state.get('children') or []]
    kids = {c.get('key') for c in state.get('children') or []}
    cutoff = time.strftime('%Y-%m-%d', time.localtime(time.mktime(time.strptime(now_str[:10], '%Y-%m-%d')) - ANSWER_DAYS * 86400))
    recent = [{'item': a.get('question_id'), 'at': a.get('at'), 'choices': a.get('choices'), 'note': _cut(a.get('note'), 200)}
              for a in answers if str(a.get('at') or '') >= cutoff]
    return {'now': now_str, 'ledger_rows': rows, 'cards': cards,
            'archived': sorted({c.get('key') for c in state.get('children_archived') or []} - set((config or {}).get('children') or {})),
            'todo': [{'id': t.get('id'), 'child': t.get('child'), 'title': _cut(t.get('title'), 80), 'task': coord_common.item_task(t, kids)} for t in state.get('todo') or []],
            'waiting': [{'id': t.get('id'), 'child': t.get('child'), 'title': _cut(t.get('title'), 80), 'since': t.get('waiting_since'),
                         'reason': _cut(t.get('waiting_reason'), 150)} for t in state.get('todo_waiting') or []],
            'merge_order': [{'pr': r.get('pr'), 'state': r.get('state'), 'after': r.get('after'), 'note': _cut(r.get('note'), 160)}
                            for r in order if isinstance(r, dict) and r.get('state') != 'done'],
            'answers': recent}


def run_llm(prompt, model=SWEEP_MODEL):
    return agent.ask(prompt, model, SWEEP_TIMEOUT_S)


def parse(raw, snap):
    """LLM の答えから、作業の記録に実在し、根拠が材料にそのまま有るタスクだけを残す (作り話の根拠で窓口を動かさない)"""
    data = json.loads(re.sub(r'^```(?:json)?|```$', '', str(raw).strip()).strip())
    by_id = {r['id']: r for r in snap['ledger_rows']}
    material = json.dumps(snap, ensure_ascii=False)
    out, seen = [], set()
    for s in data.get('stalled') or []:
        rid = str((s or {}).get('id') or '').strip()
        quote = str(s.get('quote') or '').strip()
        if rid not in by_id or rid in seen or not quote or quote not in material:
            continue
        seen.add(rid)
        out.append({'id': rid, 'section': by_id[rid]['section'], 'what': _cut(s.get('what'), 40), 'why': _cut(s.get('why'), 120),
                    'quote': quote[:80], 'child': _cut(s.get('child'), 40), 'status_at_sweep': by_id[rid]['status']})
    return out, data.get('counts') or {}


@coord_trials.judged  # LLM を呼ぶ判定。試しの間は時間とトークンを残す
def run_sweep(run=None, now_s=None, state=None, answers=None, config=None, order=None, pr=None):
    """洗い出しを 1 回流して SWEEP に書く。書いた内容を返す"""
    now_s = time.time() if now_s is None else now_s
    now_str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    state = read_json(STATE, {}) if state is None else state
    answers = read_json(ANSWERS, []) if answers is None else answers
    config = load_config() if config is None else config
    order = coord_ask_gates.order_rows() if order is None else order
    snap = snapshot(state, answers, config, now_str, order)
    text = prompt() + json.dumps(snap, ensure_ascii=False)
    started = time.time()
    rows, counts = parse((run or run_llm)(text), snap)
    now_rows, earlier, looks = open_rows(state), order_earlier(order), looks_used(_rows(SWEEP_LOG))
    reasons = {r['id']: waiting_reason(now_rows[r['id']][1], state, earlier, now_s, pr, looks.get(r['id'], ())) for r in rows}
    waiting = [{'id': r['id'], 'why': reasons[r['id']]} for r in rows if reasons[r['id']]]
    rows = [r for r in rows if not reasons[r['id']]]
    result = {'at': now_str, 'rows': rows, 'waiting': waiting, 'counts': counts, 'open_rows': len(snap['ledger_rows'])}
    write_json_atomic(SWEEP, result)
    # 流し方が見合うかを本人に見せるため、拾えた件と使った枠 (流した回数・時間・渡した文の長さ) を毎回残す
    append_log(SWEEP_LOG, {'at': now_str, 'found': [r['id'] for r in rows], 'waiting': waiting, 'open_rows': len(snap['ledger_rows']),
                           'open_ids': [r['id'] for r in snap['ledger_rows']], 'model': SWEEP_MODEL,
                           'elapsed_s': round(time.time() - started, 1), 'prompt_chars': len(text)})
    return result


def append_log(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')


def record_miss(task_id, note='', now_s=None):
    """本人が指摘した見落とし (洗い出しが止まっていると拾えなかったタスク) を残す"""
    now_s = time.time() if now_s is None else now_s
    append_log(SWEEP_CHECKS, {'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s)), 'kind': 'miss', 'id': task_id, 'note': str(note or '')[:200]})


def record_verdict(task_id, stalled, note='', now_s=None):
    """拾った件が本当に止まっていたか (stalled=True) 止まっていなかったか (False) を残す"""
    now_s = time.time() if now_s is None else now_s
    append_log(SWEEP_CHECKS, {'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s)), 'kind': 'verdict', 'id': task_id, 'stalled': bool(stalled), 'note': str(note or '')[:200]})


def _rows(path):
    out = []
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def effectiveness(log=None, checks=None):
    """流し方が見合うかを見る表の数字。拾えた本当に止まっている件 (TP)・拾ったが止まっていなかった件 (FP)・本人が指摘した見落とし (FN)・
    止まっていないと分けて、見落としの指摘も無い件 (TN)・使った枠。感度 = TP/(TP+FN)、特異度 = TN/(TN+FP)。判定の無い件は数えない (未判定)"""
    log = _rows(SWEEP_LOG) if log is None else log
    checks = _rows(SWEEP_CHECKS) if checks is None else checks
    found = {i for r in log for i in r.get('found') or []}
    verdict = {}
    for c in checks:
        if c.get('kind') == 'verdict':
            verdict[c.get('id')] = bool(c.get('stalled'))
    missed = {c.get('id') for c in checks if c.get('kind') == 'miss'} - found
    tp = {i for i in found if verdict.get(i) is True}
    fp = {i for i in found if verdict.get(i) is False}
    # TN は FP と同じく、行の id ごとに 1 回。回をまたいで開いていた同じ行を回の数だけ重ねない。
    # 開いた行の id (open_ids) を残す前の記録は、回ごとの (開いた行数 - 拾った数) の最大を、重ならない下限として使う
    open_ids = {i for r in log for i in r.get('open_ids') or []}
    old_floor = max([max(0, int(r.get('open_rows') or 0) - len(r.get('found') or [])) for r in log if not r.get('open_ids')] or [0])
    tn = max(len(open_ids - found - missed), old_floor - len(missed), 0)
    sens = len(tp) / (len(tp) + len(missed)) if tp or missed else None
    spec = tn / (tn + len(fp)) if tn or fp else None
    return {'runs': len(log), 'found': len(found), 'tp': len(tp), 'fp': len(fp), 'unjudged': len(found) - len(tp) - len(fp), 'fn': len(missed), 'tn': tn,
            'sensitivity': sens, 'specificity': spec, 'elapsed_s': round(sum(float(r.get('elapsed_s') or 0) for r in log), 1),
            'prompt_chars': sum(int(r.get('prompt_chars') or 0) for r in log)}


def effectiveness_lines(e):
    pct = lambda v: '算出できない (判定が無い)' if v is None else f'{v * 100:.0f}%'  # noqa: E731
    return [f"洗い出し {e['runs']} 回 (流した時間 合わせて {e['elapsed_s']} 秒・渡した文 合わせて {e['prompt_chars']} 字)",
            f"拾った件 {e['found']} 件: 本当に止まっていた {e['tp']} / 止まっていなかった {e['fp']} / 未判定 {e['unjudged']}",
            f"本人が指摘した見落とし {e['fn']} 件 / 止まっていないと分けた件 {e['tn']} 件",
            f"感度 (本当に止まっている件を拾えた率) {pct(e['sensitivity'])} / 特異度 (止まっていない件を拾わなかった率) {pct(e['specificity'])}"]


def open_rows(state):
    return {r.get('id'): (sec, r) for sec, items in (state.get('ledger') or {}).items() for r in (items if isinstance(items, list) else [])}


def unresolved(sweep, state, events):
    """洗い出したタスクのうち、窓口がまだ手を打っていないもの。手を打った証拠: タスクが閉じた・保留のセクションへ移った・
    状態を「変化なし」以外に書き直した・洗い出しの後にタスクの id を入れて担当へ送った"""
    if not sweep:
        return []
    at = str(sweep.get('at') or '')
    rows = open_rows(state)
    sent = ' '.join(str(e.get('body') or '') for e in events if e.get('kind') == 'coord_send' and str(e.get('at') or '') > at)
    left = []
    for s in sweep.get('rows') or []:
        hit = rows.get(s['id'])
        if not hit or hit[0] == 'on_hold' or s['id'] in sent:
            continue
        now_status = _cut(hit[1].get('status'), 400)
        if now_status != s.get('status_at_sweep') and not NO_CHANGE.search(now_status):
            continue
        left.append(s)
    return left


def due_slot(now_s, done):
    """流す時刻が来た枠 (例 'YYYY-MM-DD HH:MM')。流し済み・2 時間を過ぎた枠は返さない"""
    day = time.strftime('%Y-%m-%d', time.localtime(now_s))
    for slot in sweep_slots():
        key = f'{day} {slot}'
        start = time.mktime(time.strptime(key, '%Y-%m-%d %H:%M'))
        if key not in done and start <= now_s < start + SWEEP_WINDOW_S:
            return key
    return None


def lines(rows, limit=40):
    return [f"{s['id']} [{s['section']}] {s['what']}: {s['why']} (根拠「{s['quote']}」)" + (f" 元の担当 {s['child']}" if s.get('child') else '')
            for s in rows[:limit]]


HANDLE = ('止まっているタスクに 1 件ずつ手を打つ: 担当へ渡すなら coord.py send <担当> の本文にタスクの id を入れる / 本人が保留と言っていれば ledger set <id> --to-section on_hold --status "<本人の原文と日付>" / '
          '済んでいれば ledger done <id> --note … --verified "<何で確認したか>" / 本人に聞くなら一覧に出して状態を書き直す。「変化なし」と転記しても手を打ったことにならない (監視が 3 時間ごとに出し直す)')
