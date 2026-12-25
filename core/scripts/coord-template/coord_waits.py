"""待つもの: 依頼かタスクが待っている外の出来事 (承認・CI・人の返事・本人の答え) を、何を・どこで確認するか・時刻・期限・再開させる担当として持つ。

待ちを文だけで書くと、出来事が起きても誰も再開させない (外のサービスの承認待ちが、窓口の手書きの点検にしか無かった)。そこで:
  pr:#<番号> / pr:<別名>#<番号>   PR が入ったら届いた (監視がコードの保存先で確認する)
  ci:#<番号> / ci:<別名>#<番号>   PR のチェックが全部終わって落ちていなければ届いた
  item:<チケット>                     本人の一覧のチケットに、待ち始めた後の答えが付いたら届いた
  look:<担当> / look:coord        プログラムが見られないもの (画面・人の返事)。確認する時刻に、その担当 (coord なら窓口) を再開させる
どれも期限 (until。14 日以内) を持ち、過ぎても届かなければ「期限切れ」にして窓口へ出す (黙って待ち続けない・黙って先へ進めない)。
届いたら再開させる担当 (wake) へ通知し、依頼の誰の番を「担当が作業中」に書き換える。届いたことは 1 回だけ記録する。

保存先: 依頼は requests.json の行の waits、タスクは state.json のタスクの waits。中央は waits を id ごとに新しい方で合わせる。
監視は coord.py wait sweep を呼び、出た通知を今の届け方 (担当へ送れなければ窓口へ) に載せる。
"""
import json
import os
import re
import secrets
import time

import codehost
import coord_common
import coord_requests as cr
from coord_common import read_json
from coord_movers import _fmt, first_look

KINDS = ('pr', 'ci', 'item', 'look')
STATES = ('waiting', 'arrived', 'expired', 'dropped')
STATE_TITLES = {'waiting': '待っている', 'arrived': '届いた', 'expired': '期限切れ', 'dropped': 'やめた'}
MAX_UNTIL_S = 14 * 86400
CHECK = re.compile(r'^(?:(pr|ci):([\w.-]*#\d+)|(item|look):(\S+))$')
EVENT_KIND = 'event'  # タスクの進める人 event:<出来事> は、待つものを必ず 1 件持つ (無ければ監視が look:coord で足す)
# 点検の予定と二重にしないチェックの名前 (試しの期間の仕組みに載せる名前)


def _stamp(sec):
    """書き換えた時刻 (秒まで。中央は同じ待つものの新しい方をこれで選ぶ)"""
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(sec))


def _sec(text):
    for form, n in (('%Y-%m-%d %H:%M:%S', 19), ('%Y-%m-%d %H:%M', 16)):
        try:
            return time.mktime(time.strptime(str(text)[:n], form))
        except ValueError:
            continue
    return None


def parse_check(spec):
    """'pr:#12' → ('pr', '#12')。形が違えば ValueError"""
    m = CHECK.fullmatch(str(spec or '').strip())
    if not m:
        raise ValueError(f'--check は pr:#<番号> / ci:#<番号> / item:<チケット> / look:<担当> のどれか (受けた: {spec or "空"})')
    return (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))


def new_wait(what, check, wake, by, now_s, at=None, until=None, seq=0):
    """待つもの 1 件。at は確認する時刻 (look は必須)、until は期限 (既定 14 日後、14 日まで)"""
    kind, ref = parse_check(check)
    what = ' '.join(str(what or '').split())[:200]
    if not what:
        raise ValueError('--what (何を待つか) が要る')
    if not wake:
        raise ValueError('--wake (届いたら再開させる担当。窓口なら coord) が要る')
    until_s = _sec(until) if until else now_s + MAX_UNTIL_S
    if until_s is None or until_s <= now_s:
        raise ValueError('--until は "YYYY-MM-DD HH:MM" の先の時刻にする')
    if until_s - now_s > MAX_UNTIL_S + 60:
        raise ValueError('期限は 14 日以内にする (長く待つなら、期限の日に延ばした理由を書いて延ばす)')
    at_s = _sec(at) if at else None
    if kind == 'look' and at_s is None:
        raise ValueError('look:<担当> は、確認する時刻 --at "YYYY-MM-DD HH:MM" が要る')
    if at and at_s is None:
        raise ValueError('--at は "YYYY-MM-DD HH:MM"')
    if at_s is not None and at_s > until_s:
        raise ValueError('確認する時刻 (--at) が期限 (--until) より後になっている')
    stamp = time.strftime('%m%d%H%M', time.localtime(now_s))
    # 同じ時刻に足しても重ならないよう、乱数を付ける (中央は id ごとに 1 件に合わせる)
    return {'id': f'wt-{stamp}-{seq}{secrets.token_hex(2)}' if seq else f'wt-{stamp}-{secrets.token_hex(3)}', 'what': what, 'check': f'{kind}:{ref}',
            'at': _fmt(at_s) if at_s is not None else '', 'until': _fmt(until_s), 'wake': wake, 'state': 'waiting',
            'added_at': _fmt(now_s), 'added_by': by, 'updated_at': _stamp(now_s)}


def until_pr(ref, wake, now_s):
    """PR が入るのを待つタスクの欄。見直しの日時は置かない (日時を置くと、入った後もその時刻まで置かれる)"""
    return {'waits': [new_wait(f'{ref} が入る', f'pr:{ref}', wake, '監視 (PR のタスク)', now_s)]}


def redate(row, now_s):
    """日時の無いタスクの待ちが終わったら、見直しの時刻を置く (待ちの通知の後に、だれも動かないまま残さない)"""
    if not row.get('revisit_at') and not coord_common.pr_waits(row):
        row['revisit_at'] = first_look(now_s)


def open_waits(owner):
    return [w for w in owner.get('waits') or [] if isinstance(w, dict) and w.get('state') == 'waiting']


def _touch(wait, now_s, **fields):
    wait.update(fields)
    wait['updated_at'] = _stamp(now_s)


def ci_finished(ref, run=None):
    """PR のチェックが全部終わったか: 'pass' (落ちていない) / 'fail' / None (まだか、読めない)"""
    repo, n = coord_common.pr_repo_num(ref.lstrip('#'))
    if not repo:
        return None
    rows = codehost.pr_checks(n, repo=repo, fields='result', **({'run': run} if run else {}))
    if not rows or any(x.get('result') == 'pending' for x in rows):
        return None
    return 'fail' if any(x.get('result') in ('fail', 'cancel') for x in rows) else 'pass'


def judge(wait, now_s, pr=None, ci=None, answers=()):
    """待つもの 1 件の今: ('arrived', 証拠) / ('expired', None) / ('look', None) (確認する担当を再開させる時刻) / (None, None)"""
    if wait.get('state') != 'waiting':
        return None, None
    kind, ref = parse_check(wait['check'])
    if kind == 'pr' and pr:
        fact = pr(ref) or {}
        if fact.get('state') == 'merged':
            return 'arrived', f'{ref} が入った'
        if fact.get('state') == 'closed':
            return 'arrived', f'{ref} は入らずに閉じられた。続けるか、タスクを閉じるかを決める'
    elif kind == 'ci' and ci:
        result = ci(ref)
        if result:
            return 'arrived', f'{ref} のチェックが終わった ({"通った" if result == "pass" else "落ちた"})'
    elif kind == 'item':
        since = str(wait.get('added_at') or '')
        hit = [a for a in answers if isinstance(a, dict) and a.get('question_id') == ref and str(a.get('at') or '')[:16] >= since]
        if hit:
            return 'arrived', f'チケット {ref} に答えが付いた ({str(hit[-1].get("at"))[:16]})'
    until = _sec(wait.get('until'))
    if until is not None and now_s > until:
        return 'expired', None
    if kind == 'look':
        at = _sec(wait.get('at'))
        if at is not None and at <= now_s and wait.get('asked_for') != wait.get('at'):
            return 'look', None
    return None, None


def _place(owner_id, row):
    return f'依頼 {owner_id}' if owner_id.startswith('r-') else f'タスク {owner_id}'


def sweep_owner(owner_id, row, now_s, pr=None, ci=None, answers=(), coord='coord.py'):
    """依頼かタスク 1 件の待つものを確認、書き換えて (件名, 本文, 受ける担当 or None=窓口) を返す"""
    out = []
    if owner_id.startswith('r-') and row.get('state') != 'open':
        for w in open_waits(row):  # 閉じた依頼の待つものは、もう誰も再開させない
            _touch(w, now_s, state='dropped', dropped_why=f"依頼が閉じた ({row.get('state')})", dropped_by='監視')
        return out
    for w in open_waits(row):
        verdict, evidence = judge(w, now_s, pr, ci, answers)
        head = f"{_place(owner_id, row)} の待つもの {w['id']} 「{w['what']}」"
        if verdict == 'arrived':
            _touch(w, now_s, state='arrived', arrived={'at': _fmt(now_s), 'evidence': evidence, 'by': '監視'})
            if owner_id.startswith('r-') and row.get('state') == 'open' and w['wake'] != 'coord':
                cr.set_turn(row, 'worker', f"{w['what']} が届いた ({evidence})。{w['wake']} が続きを進める", w['wake'], now_s)
            out.append((f"WAIT-ARRIVED {w['id']}", f'{head} が届いた: {evidence}。続きを進める', None if w['wake'] == 'coord' else w['wake']))
        elif verdict == 'expired':
            _touch(w, now_s, state='expired', expired_at=_fmt(now_s))
            out.append((f"WAIT-EXPIRED {w['id']}", f"{head} が期限 {w['until']} を過ぎても届かない。延ばす・やめる・本人に聞くのどれかを決める: "
                        f"{coord} wait extend {w['id']} --until \"<期限>\" --why \"<延ばす理由>\" / {coord} wait drop {w['id']} --why \"<理由>\"", None))
        elif verdict == 'look':
            checker = parse_check(w['check'])[1]
            _touch(w, now_s, asked_for=w.get('at'))
            out.append((f"WAIT-LOOK {w['id']}", f"{head} を確認する時刻 ({w.get('at')}) が来た。届いていれば {coord} wait arrived {w['id']} --evidence \"<何で確認したか>\"、"
                        f"まだなら {coord} wait again {w['id']} --at \"<次に確認する時刻>\" --note \"<今の状態>\" (期限 {w['until']})", None if checker == 'coord' else checker))
    if out and not owner_id.startswith('r-'):
        redate(row, now_s)
    return out


def event_wait(row, now_s, seq=0):
    """進める人が event:<出来事> で、開いた待つものが無いタスクに足す待つもの (窓口が見直しの時刻に確認する)。足さないなら None"""
    mover = row.get('mover') if isinstance(row.get('mover'), dict) else {}
    if mover.get('kind') != EVENT_KIND or open_waits(row):
        return None
    # 届いた・やめた・期限切れにした後は、窓口が見直しの時刻を変えるまで足し直さない (閉じた待つものを監視が開き直さない)
    if any(isinstance(w, dict) and w.get('from_revisit', '\0') == str(row.get('revisit_at') or '') for w in row.get('waits') or []):
        return None
    until_s = now_s + MAX_UNTIL_S
    revisit = _sec(row.get('revisit_at'))
    at_s = min(revisit, until_s) if revisit is not None and revisit > now_s else now_s
    w = new_wait(mover.get('name') or row.get('what') or row.get('id'), 'look:coord', 'coord', '監視 (進める人 event から)', now_s,
                 at=_fmt(at_s), until=_fmt(until_s), seq=seq)
    w['from_revisit'] = str(row.get('revisit_at') or '')
    return w


def ledger_rows(state):
    return [r for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows if isinstance(r, dict) and r.get('id')]


def find_wait(wid, data, state):
    """(持ち主の id, 持ち主の行, 待つもの) か (None, None, None)"""
    for owner_id, row in [(r['id'], r) for r in data['rows']] + [(r['id'], r) for r in ledger_rows(state)]:
        for w in row.get('waits') or []:
            if isinstance(w, dict) and w.get('id') == wid:
                return owner_id, row, w
    return None, None, None


def describe(w):
    tail = {'arrived': lambda: f" ({(w.get('arrived') or {}).get('at')} {(w.get('arrived') or {}).get('evidence')})",
            'expired': lambda: f" ({w.get('expired_at')})", 'dropped': lambda: f" ({w.get('dropped_why')})"}.get(w.get('state'), lambda: '')()
    when = f"確認する {w['at']}・" if w.get('at') else ''
    return f"{w['id']} [{STATE_TITLES.get(w.get('state'), w.get('state'))}{tail}] {w['what']} / {w['check']} / {when}期限 {w['until']} / 再開させる {w['wake']}"


# ---- コマンド (coord.py wait …) ----

def wait_cmd(a):
    import coord as _coord
    now_s = time.time()
    if a.sub == 'list':
        data, state = cr.load(), read_json(_coord.STATE, {})
        owners = [(r['id'], r) for r in data['rows']] + [(r['id'], r) for r in ledger_rows(state)]
        shown = 0
        for owner_id, row in owners:
            waits = [w for w in row.get('waits') or [] if isinstance(w, dict) and (a.all or w.get('state') in ('waiting', 'expired'))]
            for w in waits:
                print(f"{owner_id} {describe(w)}")
                shown += 1
        if not shown:
            print('開いた待つものは無い' if not a.all else '待つものは無い')
        return
    if a.sub == 'sweep':
        notices = sweep(now_s)
        if a.json:
            print(json.dumps(notices, ensure_ascii=False))
        else:
            for subject, body, to in notices:
                print(f"{subject} → {to or '窓口'}: {body}")
        return
    if a.sub == 'add':
        if not a.on:
            _coord.die('wait add --on r-…|<タスクの id> --what "<何を待つか>" --check pr:#…|ci:#…|item:…|look:<担当> --wake <担当|coord> [--at "YYYY-MM-DD HH:MM"] [--until "YYYY-MM-DD HH:MM"]')
        if not a.wake:
            _coord.die('--wake (届いたら再開させる担当。窓口なら coord) が要る')
        if a.wake != 'coord' and a.wake not in ((_coord.load_config() or {}).get('children') or {}):
            _coord.die(f'担当 {a.wake} は今いない (config の children に無い)。窓口が受けるなら --wake coord')
        try:
            w = new_wait(a.what, a.check, a.wake, a.by or 'coord', now_s, a.at, a.until)
        except ValueError as e:
            _coord.die(str(e))

        def add(row):
            row.setdefault('waits', []).append(w)
            if parse_check(w['check'])[0] == 'pr' and not str(a.on).startswith('r-'):
                for key in ('revisit_at', 'revisit_why'):  # PR を待つタスクは日時でなく、PR が入った時に始める
                    row.pop(key, None)
        _edit(a.on, add, _coord, adding=True)
        print(f"{a.on} に待つものを足した: {describe(w)}")
        return
    wid = a.id or _coord.die(f'wait {a.sub} <待つものの id (wt-…)>')

    def change(row_and_wait):
        _, w = row_and_wait
        if a.sub == 'arrived':
            if w.get('state') not in ('waiting', 'expired'):
                _coord.die(f"{wid} は{STATE_TITLES.get(w.get('state'))}")
            if not (a.evidence or '').strip():
                _coord.die('--evidence に、何で確認したか (画面・メール・PR の番号) を書く')
            _touch(w, now_s, state='arrived', arrived={'at': _fmt(now_s), 'evidence': a.evidence.strip(), 'by': a.by or 'coord'})
        elif a.sub == 'again':
            if w.get('state') != 'waiting':
                _coord.die(f"{wid} は{STATE_TITLES.get(w.get('state'))}。期限切れなら wait extend で延ばす")
            at_s = _sec(a.at)
            if at_s is None or at_s <= now_s or at_s > (_sec(w['until']) or 0):
                _coord.die(f"--at は今より後で、期限 {w['until']} までの時刻にする (期限を延ばすなら wait extend)")
            _touch(w, now_s, at=_fmt(at_s), asked_for=None, last_note=' '.join((a.note or '').split())[:200], last_checked=_fmt(now_s))
        elif a.sub == 'extend':
            if w.get('state') not in ('waiting', 'expired'):
                _coord.die(f"{wid} は{STATE_TITLES.get(w.get('state'))}。延ばせるのは待っている・期限切れの待つものだけ")
            until_s = _sec(a.until)
            if not (a.why or '').strip():
                _coord.die('--why に延ばす理由を書く')
            if until_s is None or until_s <= now_s or until_s - now_s > MAX_UNTIL_S + 60:
                _coord.die('--until は今から 14 日以内の先の時刻にする')
            at_s = _sec(a.at) if a.at else None
            if a.at and (at_s is None or at_s > until_s):
                _coord.die('--at は "YYYY-MM-DD HH:MM" で、新しい期限までの時刻にする')
            if parse_check(w['check'])[0] == 'look' and at_s is None:
                _coord.die('look の待つものを延ばすときは、次に確認する時刻 --at が要る')
            w.setdefault('extended', []).append({'at': _fmt(now_s), 'from': w['until'], 'to': _fmt(until_s), 'why': a.why.strip(), 'by': a.by or 'coord'})
            fields = {'until': _fmt(until_s), 'state': 'waiting', 'asked_for': None}
            if at_s is not None:
                fields['at'] = _fmt(at_s)
            _touch(w, now_s, **fields)
        elif a.sub == 'drop':
            if not (a.why or '').strip():
                _coord.die('--why にやめる理由を書く')
            _touch(w, now_s, state='dropped', dropped_why=a.why.strip(), dropped_by=a.by or 'coord')
    _edit_wait(wid, change, _coord)
    print(f'{wid} を{ {"arrived": "届いた", "again": "まだ (次の時刻を決めた)", "extend": "延ばした", "drop": "やめた"}[a.sub] }にした')


def _edit(target, fn, _coord, adding=False):
    if str(target).startswith('r-'):
        with cr.Edit() as data:
            row = cr.find(data, target) or _coord.die(f'依頼 {target} が無い')
            if adding and row['state'] != 'open':
                _coord.die(f'{target} は閉じている ({row["state"]})。待つものは開いた依頼に付ける')
            fn(row)
        return
    with _coord.StateEdit() as state:
        row = next((r for r in ledger_rows(state) if r.get('id') == target), None) or _coord.die(f'タスク {target} が開いたタスクに無い')
        fn(row)


def _edit_wait(wid, fn, _coord):
    owner_id, _, _ = find_wait(wid, cr.load(), read_json(_coord.STATE, {}))
    if owner_id is None:
        _coord.die(f'待つもの {wid} が無い (coord.py wait list で見る)')

    def apply(row):
        w = next(x for x in row.get('waits') or [] if isinstance(x, dict) and x.get('id') == wid)
        fn((row, w))
        if not str(owner_id).startswith('r-'):
            redate(row, time.time())
    _edit(owner_id, apply, _coord)


OUTBOX = 'wait-outbox.json'


def outbox_path():
    import coord as _coord
    return os.path.join(_coord.DASH, OUTBOX)


def _post(notices):
    """通知を送り箱に足す。記録を書いた直後に置き、監視が送ったら消す (送る前に落ちても通知を失わない)"""
    if not notices:
        return
    path = outbox_path()
    with coord_common.file_lock(path):
        coord_common.write_json_atomic(path, (read_json(path, []) or []) + [list(n) for n in notices])


def take_outbox(path):
    """送り箱の通知を全部取り出して空にする"""
    with coord_common.file_lock(path):
        notices = read_json(path, []) or []
        if notices:
            coord_common.write_json_atomic(path, [])
    return [tuple(n) for n in notices if isinstance(n, list) and len(n) == 3]


def sweep(now_s, pr=None, ci=None):
    """監視: 開いた待つものを全部確認し、記録を書き換えて [(件名, 本文, 受ける担当 or None)] を返す"""
    import coord as _coord
    pr = pr or (lambda ref: cr.pr_fact(ref, now_s))
    ci = ci or ci_finished
    answers = read_json(_coord.ANSWERS, []) or []
    out = []
    if any(open_waits(r) for r in cr.load()['rows']):
        part = []
        with cr.Edit() as data:
            for row in data['rows']:
                part += sweep_owner(row['id'], row, now_s, pr, ci, answers)
        _post(part)
        out += part
    state = read_json(_coord.STATE, {})
    if any(open_waits(r) or event_wait(r, now_s) for r in ledger_rows(state)):
        part = []
        with _coord.StateEdit() as state:
            for i, row in enumerate(ledger_rows(state), 1):
                w = event_wait(row, now_s, i)
                if w:
                    row.setdefault('waits', []).append(w)
                part += sweep_owner(row['id'], row, now_s, pr, ci, answers)
        _post(part)
        out += part
    return [list(n) for n in out]
