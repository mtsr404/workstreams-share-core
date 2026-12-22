"""受付の記録 (dashboard/events.jsonl)。本人の回答・担当の質問・担当の worktree の会話での本人の発言・自動の通知を 1 行ずつ追記する。

行は add (出来事) と set (状態の変化) の 2 種類で、追記だけする。今の姿は add に set を重ねて作る (fold)。
記録するだけで、届ける順番や担当への割り当ては持たない。担当が受け取った記録は、エージェントのフック (届いたことを通知するもの) が ack を呼んで付ける。
"""
import json
import os
import time

import layers
from coord_common import DASH, file_lock, read_jsonl

EVENTS = os.path.join(DASH, 'events.jsonl')
# child_compact は本人の答え待ちに入った担当へ会話の要約を送った記録 (coord_compact.py)。
# child_wake は監視が手の空いた担当を外から再開させた記録 (列に積まない・送らない。監査役が回数と外れを見る。coord_wake.py)
CORE_KINDS = ('answer', 'child_ask', 'child_flag', 'owner_child_chat', 'notice', 'coord_send', 'coord_send_gone', 'coord_interrupt', 'auditor', 'deliver_check', 'child_wake',
              'child_compact')


def kinds():
    """書いてよい出来事の種類。製品の流れなどが書く種類 (例: リリースの流れの出来事) は、レイヤーのアダプターの登録の並び EVENT_KINDS に並べる"""
    return CORE_KINDS + tuple(k for kind in layers.KINDS for k in getattr(layers.impl(kind), 'EVENT_KINDS', ()) or ())


def now_str(now_s=None):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s if now_s is not None else time.time()))


def _read_lines(path=None):
    return read_jsonl(path or EVENTS)


def fold(rows):
    """行を重ねて、id ごとの今の姿を返す (追記の順 = 番号の順)"""
    view = {}
    for r in rows:
        if r.get('op') == 'add':
            ev = {k: v for k, v in r.items() if k != 'op'}
            ev['history'] = []
            view[r['id']] = ev
        elif r.get('op') == 'set' and r.get('id') in view:
            ev = view[r['id']]
            change = {k: v for k, v in r.items() if k not in ('op', 'id')}
            ev['history'].append(change)
            ev.update({k: v for k, v in change.items() if k != 'at'})
            ev['updated_at'] = r.get('at')
    return view


def load(path=None):
    return fold(_read_lines(path))


def _append(row, path=None):
    path = path or EVENTS
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
        f.flush()
        os.fsync(f.fileno())


def add(kind, *, now_s=None, key=None, path=None, **fields):
    """出来事を追記して id を返す。key が同じ出来事が前にあれば、足さずにその id を返す (同じ回答を 2 度受けても 1 件)"""
    if kind not in kinds():
        raise ValueError(f'知らない種類: {kind}')
    path = path or EVENTS
    with file_lock(path):
        rows = _read_lines(path)
        if key:
            hit = next((r['id'] for r in rows if r.get('op') == 'add' and r.get('key') == key), None)
            if hit:
                return hit
        n = sum(1 for r in rows if r.get('op') == 'add') + 1
        ev_id = f'ev-{n:06d}'
        row = {'op': 'add', 'id': ev_id, 'at': now_str(now_s), 'kind': kind, **({'key': key} if key else {})}
        row.update({k: v for k, v in fields.items() if v is not None})
        _append(row, path)
        return ev_id


def ack(ev_id, child=None, now_s=None, path=None):
    """担当の受け取り。2 度目以降は何もせず False を返す (担当は同じ件を 2 度処理しない)"""
    path = path or EVENTS
    with file_lock(path):
        ev = fold(_read_lines(path)).get(ev_id)
        if not ev or ev.get('deliver') == 'acked':
            return False
        _append({'op': 'set', 'id': ev_id, 'at': now_str(now_s), 'deliver': 'acked', 'acked_by': child}, path)
        return True
