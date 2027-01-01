"""タスクを閉じるとき、本人の依頼が開いたまま残らないようにする。
依頼の最後の開いたタスクを閉じる操作 (ledger done・drop) は、依頼ごとに「済み (証拠)」か「次のタスク」を書くまで通さない。
断る文には、依頼の原文の頭と、そのまま流せるコマンドの形を出す (1 回で通せるように)。
止めた回と決めた内容は CLOSE_LOG に残す (書いた証拠が正しかったかを後で見るため)"""
import json
import os
import re
import shlex
import sys
import time

import coord_cut
import coord_requests as cr
from coord_common import load_config, read_json

CLOSE_LOG = os.path.join(cr.DASH, 'request-close.jsonl')
BLANK = re.compile(r'<[^<>]*>')  # コマンドの形の、書き替える所
SAID_CHARS = 90
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分


def pairs(values, name):
    """--request-done・--request-next の値 "r-…=<文>" ("r-1,r-2=<文>" も) を [([依頼の id], 文)] に。形が違えば ValueError"""
    out = []
    for v in values or ():
        ids, eq, text = str(v).partition('=')
        ids, text = [x for x in re.split(r'[,\s]+', ids.strip()) if x], ' '.join(text.split())
        if not eq or not ids or not text:
            raise ValueError(f'{name} は "r-…=<文>" の形で書く: {v}')
        if BLANK.search(text):
            raise ValueError(f'{name} の < > の所を、実際の内容に書き替える: {text[:80]}')
        out.append((ids, text))
    return out


def left_open(data, state, row_ids, pr):
    """タスク row_ids を閉じると、開いたタスク (チケット・PR も) が 1 つも無くなる、開いた依頼。
    依頼そのものが待つもの (waits) を持つなら、来たときに起こされるので入れない"""
    gone = {f'ledger:{i}' for i in row_ids}
    return [r for r in data['rows'] if r['state'] == 'open' and gone & set(r['tasks'])
            and not any(isinstance(w, dict) and w.get('state') == 'waiting' for w in r.get('waits') or [])
            and all(t in gone for t in cr.open_tasks(r, state, pr))]


def without(state, row_ids):
    """タスク row_ids を閉じた後の state (依頼を済みにできるかを、閉じる前に見るため)"""
    ids = set(row_ids)
    led = {k: [r for r in v if not (isinstance(r, dict) and str(r.get('id')) in ids)] if isinstance(v, list) else v for k, v in (state.get('ledger') or {}).items()}
    return {**state, 'ledger': led}


def said(row, words):
    """依頼の原文の頭と、開いた後の本人の最後の言葉"""
    mine = [w for w in words if w['id'] in row['words']]
    cut = lambda w: coord_cut.cut(w['text'], SAID_CHARS, coord_cut.word_how(w['id']))
    head = cut(min(mine, key=lambda w: str(w['at']))) if mine else '(原文の記録が無い)'
    late = cr.late_word(row, words)
    return f"「{head}」" + (f"\n    その後の本人の言葉 ({late['at'][:16]}): 「{cut(late)}」" if late else '')


def refusal(row_id, rows, words, argv, evidence):
    """断る文。依頼の原文の頭と、済み・次のタスクのそれぞれのコマンド"""
    base = shlex.join(['python3', os.path.join(os.path.dirname(cr.DASH), 'coord.py'), *argv])
    lines = [f'{row_id} を閉じなかった。閉じると、開いたタスクが 1 つも無くなる本人の依頼が {len(rows)} 件ある。依頼ごとに、済みか、次のタスクかを決めて流し直す:']
    for r in rows:
        late = cr.late_word(r, words)
        ev = f'<{late["at"][_MD_HM]} の言葉に何をしたか。その日時 (M/D HH:MM) か入った PR の番号も>' if late else evidence or '<入った PR・渡した物・答えた時刻>'
        lines += [f"  {r['id']} {r['what'][:60]}", f'    原文: {said(r, words)}',
                  f'    済み: {base} --request-done {shlex.quote(r["id"] + "=" + ev)}',
                  f'    次のタスク: {base} --request-next {shlex.quote(r["id"] + "=<次にやること 1 行か、開いたタスクの id>")}']
    lines.append('済みは、依頼の全部が本人に届いたときだけ (タスクが済んだだけなら、次のタスク)。'
                 + ('2 件以上は 1 つのコマンドに --request-done・--request-next を並べる。同じ内容なら "r-1,r-2=<文>" とまとめて書ける。' if len(rows) > 1 else '')
                 + '本人が保留・やめると言った依頼は、先に request hold・stop で閉じる')
    return '\n'.join(lines)


def closing_ids(a, state):
    """この操作が本当に閉じるタスクの id。閉じずに終わる操作 (確認の無い done・本人に聞く drop) なら空"""
    import coord_common
    rid = str(a.row_id)
    if a.fn_name == 'done':
        return [rid] if (getattr(a, 'verified', None) or '').strip() or getattr(a, 'owner_ok', None) else []
    source = (getattr(a, 'source', None) or '').strip()
    import coord_ledger_cmd
    if not source or coord_ledger_cmd.drop_source_errors(source, state):
        return []  # 出典が無いか誤っている取り下げは、依頼に結ばれたタスクでは閉じない (先に出典の側で断る)
    return [rid, *(coord_common.ledger_descendants(state, rid) if getattr(a, 'with_children', False) else [])]


def log(**row):
    with open(CLOSE_LOG, 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), **row}, ensure_ascii=False) + '\n')


def plan(a, verb, pr=None, argv=None):
    """タスクを閉じる前に、残る依頼の決め方がそろっているかを見る。(決め方, 断る文) のどちらかが None。
    決め方 = {'ids': 閉じるタスク, 'done': [(依頼の id, 証拠)], 'next': [([依頼の id], 次のタスク)]}"""
    a.fn_name = verb
    pr = pr or cr.pr_fact
    try:
        done, nexts = pairs(getattr(a, 'request_done', None), '--request-done'), pairs(getattr(a, 'request_next', None), '--request-next')
    except ValueError as e:
        return None, str(e)
    data, state = cr.load(), read_json(cr.STATE, {}) or {}
    ids = closing_ids(a, state)
    out = {'ids': ids, 'done': [(r, text) for rs, text in done for r in rs], 'next': nexts}
    named = [r for r, _ in out['done']] + [r for rs, _ in nexts for r in rs]
    rows = left_open(data, state, ids, pr) if ids else []
    if not named and not rows:
        return out, None
    import coord_owner_words
    words, after = coord_owner_words.read_rows(), without(state, ids)
    errors = [f'{r} を 2 回書いた' for r in dict.fromkeys(named) if named.count(r) > 1]
    for rid in dict.fromkeys(named):
        row = cr.find(data, rid)
        if not row or row['state'] != 'open':
            errors.append(f'{rid} は{"閉じた依頼" if row else "依頼の記録に無い"}')
    if not errors:
        errors = [f'{rid} を済みにしなかった: {e}' for rid, ev in out['done'] for e in [cr.finish_error(cr.find(data, rid), ev, after, pr, words)] if e]
    if not errors:
        import coord_no_drop
        answers = read_json(cr.ANSWERS, []) or []
        errors = [f'{rid} を済みにしなかった: 証拠が「作らない」と読める。本人がやめると決めた答え (answers[<番号>]) を書くか、チケットで本人に聞く'
                  for rid, ev in out['done'] if coord_no_drop.NOT_BUILT.search(ev) and not coord_no_drop.decided_refs(ev, answers)]
    left = [r for r in rows if r['id'] not in named]
    if not errors and not left:
        return out, None
    if left:
        log(kind='stopped', task=str(a.row_id), requests=[r['id'] for r in left])
        errors.append(refusal(str(a.row_id), left, words, argv if argv is not None else sys.argv[1:], (getattr(a, 'verified', None) or '').strip()))
    return None, '\n'.join(errors)


def add_next_rows(state, closed, section, picked, now, revisit):
    """次のタスクを作業の記録に足す (state を書き換える)。開いたタスクの id が書いてあればそれを使う。[(依頼の id のリスト, タスクの id)] を返す。
    進める人は閉じたタスクの担当。いなければ作業の記録の担当、それも無ければ窓口"""
    conf, led, out = load_config() or {}, state.setdefault('ledger', {}), []
    opened = {str(r.get('id')) for rows in led.values() if isinstance(rows, list) for r in rows if isinstance(r, dict)}
    taken = opened | {str(r.get('id')) for r in state.get('ledger_done') or [] if isinstance(r, dict)}
    live, steward = conf.get('children') or {}, conf.get('ledger_steward')
    mover = closed.get('mover') or {}
    who = mover['name'] if mover.get('kind') == 'child' and mover.get('name') in live else steward if steward in live else None
    for rids, text in picked:
        if text in opened:
            out.append((rids, text))
            continue
        new = next(x for x in [f'next-{rids[0]}', *(f'next-{rids[0]}-{n}' for n in range(2, 999))] if x not in taken)
        taken.add(new)
        led.setdefault(section if section != 'on_hold' else 'unassigned', []).append({
            'id': new, 'what': text, 'from': f"依頼 {'・'.join(rids)} (前のタスク {closed.get('id')})", 'needs': f'{text[:80]} が済んだ証拠', 'status': '未着手',
            'added_at': now, 'revisit_at': revisit, 'mover': {'kind': 'child', 'name': who, 'at': now} if who else {'kind': 'coord', 'at': now}})
        out.append((rids, new))
    return out


def apply(picked, linked, task):
    """タスクを閉じた後に、依頼の側を書く (済み・次のタスクの結び付け)"""
    if not picked['done'] and not linked:
        return
    import coord_request_cmd
    with cr.Edit() as data:
        for rids, new in linked:
            for rid in rids:
                row = cr.find(data, rid)
                cr.link(data, row, (), [f'ledger:{new}'], relink_by='窓口')
                cr.set_turn(row, 'worker', f'タスク {new} を進める')
        for rid, evidence in picked['done']:
            row = cr.find(data, rid)
            row['state'], row['closed'] = 'done', {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'by': evidence}
            coord_request_cmd.fill_closed(row)
    for rids, new in linked:
        log(kind='next', task=task, requests=rids, next=new)
        print(f"依頼 {' '.join(rids)} の次のタスク: {new}")
    for rid, evidence in picked['done']:
        log(kind='done', task=task, requests=[rid], evidence=evidence)
        print(f'依頼 {rid} を済みにした: {evidence}')
