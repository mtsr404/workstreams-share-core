"""一覧の頭の 1 本のバーの途中・誰の番か・見直しの遅れ・誤りを数える (放置は監視が毎分数える state.ledger_neglect)。
途中: まだ閉じていないタスクの数 (state.ledger の全部の欄)。by_mover は、途中の数を「誰が進めるか」(本人・窓口・担当・社内の人・外の出来事・なし) で分けたもの。
ぶら下がる先: units は、保留でない行を進める人の種類ごとに {n: 先の数 (担当・社内の人は人数、外の出来事は出来事の数), rows: 行の数, top: 多い順の 3 つ [名前, 行の数]}。
1 枚のチケットや 1 人に何十行もぶら下がるので、バーは行の数でなく先の数で出す。held は保留の欄の行の数 (バーの末尾に小さく)。
本人の一覧: owner_items は、本人の一覧に開いているチケットの枚数。by_mover の owner はチケットに結んだタスクの行の数 (1 枚に何行も結ぶ) なので、バーの本人の欄はこちらを主にする。
見直しの遅れ: 見直しの時刻を過ぎたタスク。保留の欄は待つと決めた物なので、遅れにも誤りにも数えない (誤りの一種だが、記録が壊れたのではなく見直しが遅れているだけなので、バーでは分けて出す。late と、番の人 turn を付ける)。
誤り: 記録が食い違っているタスク。見直しの時刻を過ぎた・一覧に無いチケットを待っている・進める人が無い (保留と本人の欄は除く)"""

import coord_closed

NO_MOVER_OK = ('on_hold', 'human')  # 保留と、本人が自分で進めるタスクの欄は、進める人が無くてよい
ITEM_LISTS = ('todo', 'todo_waiting', 'todo_drafts', 'questions')  # 本人の一覧・待ち・下書き・保留 (閉じたチケット)


def _rows(state):
    for sec, rows in (state.get('ledger') or {}).items():
        if isinstance(rows, list):
            for r in rows:
                if isinstance(r, dict):
                    yield sec, r


def _error(sec, row, now, items):
    mover = row.get('mover') if isinstance(row.get('mover'), dict) else {}
    revisit = str(row.get('revisit_at') or '')
    if sec == 'on_hold':  # 保留は待つと決めた物。見直しの時刻を過ぎても、本人が畳んだチケットを待っていても、遅れ・誤りにしない
        return None
    if revisit and revisit[:16] < now:
        return f'見直しの時刻 {revisit[5:][:11]} を過ぎた'
    if mover.get('kind') == 'owner' and mover.get('name') not in items:
        return '一覧に無いチケットを待っている'
    if not mover and sec not in NO_MOVER_OK:
        return '進める人が無い'
    return None


def summary(state, now):
    """{open: 途中の数, errors: [{id, what, why, who}]}。now は 'YYYY-MM-DD HH:MM' (記録の時刻と同じローカルの時刻)"""
    items = {t.get('id') for k in ITEM_LISTS if k != coord_closed.KEY for t in state.get(k) or [] if isinstance(t, dict)} | coord_closed.ids(state)
    total, errors, by_mover = 0, [], {}
    for sec, row in _rows(state):
        total += 1
        mover = row.get('mover') if isinstance(row.get('mover'), dict) else {}
        kind = mover.get('kind') or 'none'
        by_mover[kind] = by_mover.get(kind, 0) + 1
        why = _error(sec, row, now, items)
        if why:
            errors.append({'id': row.get('id'), 'what': str(row.get('what') or '')[:80], 'why': why, 'who': mover.get('name') or mover.get('kind') or '',
                           'late': why.startswith('見直しの時刻'), 'turn': kind})
    return {'open': total, 'errors': errors, 'by_mover': by_mover}
