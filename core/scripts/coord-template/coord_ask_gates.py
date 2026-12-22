"""担当が coord-checkpoint ask でチケットを一覧に出す前に見せるもの 2 つ (窓口が出す前に読まなくなった分を、担当の側で減らす)。

1. 答え済みのことを聞き直さない: 同じ名前の系統 (末尾の版の文字だけが違うもの) のチケットに、選択肢を選んだ本人の答えが 24 時間以内にあれば、
   原文を担当の画面に出し、「この答えで決まっていない点」を 1 行書かせてから出す。同じタスクで名前が別の物は、次の段階の質問がほとんどなので
   原文を出すだけで止めない。コメントだけの答えは作り直しの依頼なので、止めない
2. 入れる順番: 窓口が決めた順番の表 (dashboard/merge-order.json) を見せる。承認は順番の前でも聞いてよく、チケットは止めない。
   本人の答えが済んだ PR の順番が来たら、監視が担当へ通知する (turns_come)
"""
import json
import os
import re
import time

import codehost
import coord_checkpoints
import layers
from coord_common import DASH, STATE, ANSWERS, file_lock, read_json, write_json_atomic

RECENT_S = 24 * 3600
SHOWN = 'ask-answers-shown.json'  # 担当に見せた答え {担当: [答えの id]}
ORDER = 'merge-order.json'  # {"rows": [{"pr": "123", "state": "wait|go|done", "note": …}], "updated_at": …}。上から順
WAITING = 'ask-waiting.json'  # 順番の前に一覧に出た承認のチケット {チケットの id: {child, pr, at}}
STATES = ('wait', 'go', 'done')
FAMILY_TAIL = re.compile(r'(?<=\d)[a-z]$|-\d$')  # 効果の集計 (effect.py) と同じ数え方
COMMENT = 'コメント'  # 選択肢を選ばずに返したときに choices に入る言葉
ORDER_CHECKS = 'order-checks.jsonl'  # 一覧に出た承認のチケット 1 枚に 1 行 {item, published_at, in_turn}


def _path(name):
    return os.path.join(DASH, name)


# ---- 1. 24 時間以内の本人の答え ----

def family(name):
    """チケットの名前の系統: 末尾の版の文字・番号を外したもの"""
    return FAMILY_TAIL.sub('', str(name or ''))


def _at_s(row):
    try:
        return time.mktime(time.strptime(str(row.get('at'))[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return 0


def recent_answers(name, item, child, state=None, answers=None, now_s=None):
    """同じタスクか同じ名前の系統のチケットへの、24 時間以内の本人の答え [{id, item, title, at, choices, note, stops}] (古い順)。stops は出す前に止める答えか"""
    now_s = now_s or time.time()
    state = read_json(STATE, {}) if state is None else state
    answers = read_json(ANSWERS, []) if answers is None else answers
    items = {t.get('id'): t for k in ('questions', 'todo_waiting', 'todo_drafts', 'todo') for t in state.get(k) or [] if isinstance(t, dict)}
    task = str(item.get('task') or '').strip()
    task = '' if task == child else task  # タスクの欄に担当の名前だけがあるチケットは、担当の全部のチケットに当たってしまう
    out = []
    for i, a in enumerate(answers):
        if not isinstance(a, dict) or not 0 <= now_s - _at_s(a) <= RECENT_S:
            continue
        qid = str(a.get('question_id') or '')
        t = items.get(qid) or {}
        same = family(qid) == family(name)
        picked = [c for c in a.get('choices') or [] if c != COMMENT]
        if (same and picked) or (not same and task and t.get('task') == task):
            out.append({'id': i, 'item': qid, 'title': t.get('title') or '', 'at': str(a.get('at') or ''),
                        'choices': [str(c) for c in a.get('choices') or []], 'note': str(a.get('note') or ''), 'stops': same})
    return out


def answers_text(rows):
    lines = []
    for r in rows:
        lines.append(f"- {r['at'][:16]} {r['item']}「{r['title']}」")
        if r['choices']:
            lines.append('  選択: ' + ' / '.join(r['choices']))
        lines += [f'  > {line}' for line in r['note'].splitlines() if line.strip()]
    return '\n'.join(lines)


def answered_gate(child, name, rows, undecided):
    """(止めるか, 担当へ見せる文)。止めるのは stops の答えがあるときだけ。見せていない答えが 1 つでもあれば、1 行が付いていても先に見せる"""
    path = _path(SHOWN)
    with file_lock(path):
        shown = read_json(path, {})
        seen = set(shown.get(child) or [])
        fresh = [r for r in rows if r['id'] not in seen]
        if fresh:
            shown[child] = sorted(seen | {r['id'] for r in rows})[-200:]
            write_json_atomic(path, shown)
    stops = [r for r in rows if r.get('stops')]
    others = [r for r in fresh if not r.get('stops')]
    text = f'同じタスクのほかのチケットへの、24 時間以内の本人の答え (止めない。食い違わないかを見る。リポジトリに写さない):\n{answers_text(others)}' if others else ''
    if not stops or (not [r for r in fresh if r.get('stops')] and str(undecided or '').strip()):
        return False, text
    return True, (f'同じ名前の系統のチケットに、24 時間以内の本人の答えが {len(stops)} 件ある (原文。リポジトリに写さない):\n{answers_text(stops)}\n'
                  'この答えで決まっているなら、チケットを出さずに進める。決まっていない点があるときだけ、1 行で書いて流し直す:\n'
                  f'  coord-checkpoint ask {name} --undecided "<この答えで決まっていない点>"' + (f'\n\n{text}' if text else ''))


# ---- 2. 順番の表 ----

def pr_number(value):
    m = re.search(r'(\d+)\s*$', str(value or '').rstrip('/'))
    return m.group(1) if m else ''


def pr_word(value):
    """人に見せる PR の番号"""
    return codehost.pr_mark() + pr_number(value)


def order_rows():
    d = read_json(_path(ORDER), {})
    return [r for r in (d.get('rows') if isinstance(d, dict) else None) or [] if isinstance(r, dict) and pr_number(r.get('pr'))]


def merged(pr):
    """PR がもう入ったか。読めなければ入っていないと数える"""
    try:
        import coord_requests
        return (coord_requests.pr_fact(f'#{pr}') or {}).get('state') == 'merged'
    except Exception:  # noqa: BLE001
        return False


def ordered_item(item):
    """順番の表に従って入れる PR の承認のチケットか: 承認の時点がレイヤーの値 ordered_approvals の種類か、題・決めること・選択肢が ordered_item_words に当たる"""
    kinds = set(layers.value('ordered_approvals') or ())
    if kinds & set(coord_checkpoints.approvals_of(item)):
        return True
    words = layers.value('ordered_item_words') or ()
    text = ' '.join([str(item.get('title') or ''), str(item.get('decide') or '')] + [str(o.get('label') or '') for o in item.get('options') or [] if isinstance(o, dict)])
    return any(re.search(w, text) for w in words)


def ahead(pr, rows, is_merged=merged):
    """順番の表で PR pr より前にあり、まだ済んでいない行。pr が表に無い・go・done なら空"""
    at = next((i for i, r in enumerate(rows) if pr_number(r.get('pr')) == pr), None)
    if at is None or rows[at].get('state') in ('go', 'done'):
        return []
    return [r for r in rows[:at] if r.get('state') != 'done' and not is_merged(pr_number(r.get('pr')))]


def order_text(rows, pr=''):
    words = {'wait': '待ち', 'go': '出してよい', 'done': '済み'}
    return '\n'.join(f"{i}. {pr_word(r.get('pr'))} {words.get(r.get('state') or 'wait', '待ち')}{' ' + str(r['note']) if r.get('note') else ''}"
                     f"{' ← このチケット' if pr and pr_number(r.get('pr')) == pr else ''}" for i, r in enumerate(rows, 1)) or '順番の表は空'


def order_note(item):
    """順番の表に載っている PR の承認のチケットなら、担当に見せる表。載っていなければ空 (見せるだけで、チケットは止めない)"""
    pr = pr_number(item.get('pr'))
    rows = order_rows() if pr and ordered_item(item) else []
    if not any(pr_number(r.get('pr')) == pr for r in rows):
        return ''
    return f'窓口が決めた、入れる順番 (承認のチケットは順番を待たずに出る。入れるのは順番が来てから):\n{order_text(rows, pr)}'


def note_order(item, published_at, is_merged=merged):
    """一覧に出た承認のチケットが順番どおりだったかを 1 行残す (効果の集計が読む)。順番の表に無い PR は、順番どおりかが分からないので in_turn を null にする。
    順番の前か、まだ表に無い PR は、順番が来たら担当へ通知するために覚える"""
    if not ordered_item(item):
        return None
    pr, rows = pr_number(item.get('pr')), order_rows()
    listed = bool(pr) and any(pr_number(r.get('pr')) == pr for r in rows)
    row = {'item': item.get('id'), 'published_at': published_at, 'in_turn': not ahead(pr, rows, is_merged) if listed else None}
    with open(_path(ORDER_CHECKS), 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    if pr and row['in_turn'] is not True and item.get('child'):
        remember_waiting(item.get('id'), item['child'], pr)
    return row


def remember_waiting(item_id, child, pr):
    path = _path(WAITING)
    with file_lock(path):
        d = read_json(path, {})
        d[item_id] = {'child': child, 'pr': pr_number(pr), 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
        write_json_atomic(path, d)


def forget_waiting(item_ids):
    path = _path(WAITING)
    with file_lock(path):
        d = read_json(path, {})
        write_json_atomic(path, {k: v for k, v in d.items() if k not in item_ids})


def turns_come(send, is_merged=merged, state=None, answers=None):
    """本人の答えが済み、順番の来た PR の担当へ通知する。通知したチケットの id。送れなければ次の回にもう一度送る。
    答えの前と、順番の表に載る前は待つ。入った PR と、答えの無いまま一覧から消えたチケットは忘れる"""
    waiting = read_json(_path(WAITING), {})
    if not waiting:
        return []
    state = read_json(STATE, {}) if state is None else state
    answers = read_json(ANSWERS, []) if answers is None else answers
    on_list = {t.get('id') for k in ('todo', 'todo_waiting', 'todo_drafts') for t in state.get(k) or [] if isinstance(t, dict) and t.get('status', 'open') == 'open'}
    picked = {a.get('question_id'): c for a in answers if isinstance(a, dict) for c in [[str(x) for x in a.get('choices') or [] if x != COMMENT]] if c}
    rows, told, gone = order_rows(), [], []
    for iid, w in waiting.items():
        pr = w.get('pr')
        if is_merged(pr) or (iid not in picked and iid not in on_list):
            gone.append(iid)
        elif iid in picked and any(pr_number(r.get('pr')) == pr for r in rows) and not ahead(pr, rows, is_merged):
            if send(w.get('child'), f'順番が来た: {pr_word(pr)}',
                    f"チケット {iid} への本人の選択は「{' / '.join(picked[iid])}」。承認の答えなら、{pr_word(pr)} を入れてよい (入れる先が締められている間は、外れるまで待つ)。承認でなければ何もしない"):
                told.append(iid)
    if told or gone:
        forget_waiting(set(told + gone))
    return told


def set_order(prs=(), pr=None, state=None, note=None):
    """順番の表を書く (窓口の coord.py merge-order)。prs があれば並びを置き換え (前からある PR の状態は残す)、pr があればその行の状態と一言を直す。書いた後の行"""
    path = _path(ORDER)
    with file_lock(path):
        rows = order_rows()
        if prs:
            old = {pr_number(r['pr']): r for r in rows}
            want = [pr_number(p) for p in prs]
            if not all(want) or len(set(want)) != len(want):
                raise ValueError('PR は番号で、重ならないように並べる')
            rows = [old.get(p) or {'pr': p, 'state': 'wait'} for p in want]
        if pr:
            row = next((r for r in rows if pr_number(r['pr']) == pr_number(pr)), None)
            if not row:
                raise ValueError(f'{pr_word(pr)} は順番の表に無い')
            row.update({k: v for k, v in (('state', state), ('note', note)) if v is not None})
        write_json_atomic(path, {'rows': rows, 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')})
    return rows


def order_command(a):
    """coord.py merge-order [<PR>...] / --pr <PR> --state wait|go|done [--note …]。引数が無ければ表を出す"""
    if a.prs or a.pr:
        try:
            rows = set_order(a.prs, a.pr, a.state, a.note)
        except ValueError as e:
            raise SystemExit(str(e))
    else:
        rows = order_rows()
    print(json.dumps(rows, ensure_ascii=False) if a.json else order_text(rows))
