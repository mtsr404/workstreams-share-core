# 本人が画面で押した物 (答え・差し戻し・高中低) の番号と、押した時に見えていた内容。
# 本人の答えは断らない。画面は、送れなかった物を番号ごとブラウザに残して送り直すので、ここで次を見る:
#   - 同じ番号がもう届いていれば、2 回目は数えない (書いた後に返事だけが切れた時・同時に 2 回届いた時)
#   - 押した時に見えていた内容 (seen) と今のチケットが違う・別の答えが先に届いた・一覧から外れている時は、選んだ物を late の欄に分けて受け取る。
#     choices は「コメント」だけにするので、選択を読むどの所でも承認・決定に数えない (古い内容への答えが、新しいコミットへの承認にならないように)
# 窓口には、本人が見ていた内容と今の違いを添えて渡す。窓口が比べて同じ意味なら adopt で選択にし、違えば窓口が合わせる (本人に答え直させない)
# 受け取れなかった物 (壊れた要求など。0 件のはず) は dashboard/press-refused.jsonl に残す
import hashlib
import json
import os
import re
import time

import coord_approved
import coord_common
import coord_item_checks
from coord_common import DASH, TODO_WAITING

REFUSED = os.path.join(DASH, 'press-refused.jsonl')
SEEN_DIR = os.path.join(DASH, 'seen-items')  # 画面に渡したチケットの内容 (指紋ごとに 1 つ)
SEEN_KEEP_S = 30 * 24 * 3600
LATE = {'changed': '見ていた間に、チケットの内容が替わった', 'answered': '別の答えが先に届いていた', 'closed': 'チケットが一覧から外れていた'}
COMMENT = 'コメント'
SEEN_FIELDS = ('how', 'steps', 'pr', 'approval', 'reply', 'acts')  # 本文の指紋 (coord_item_checks.BODY_FIELDS) に入らない、答えの意味を変える欄


def seen(item):
    """チケットの、本人に見えている内容の指紋と PR のコミット。一覧に付けて画面へ渡し、押した物と一緒に戻ってくる"""
    body = [coord_common.item_body_hash(item), {k: item.get(k) for k in SEEN_FIELDS + (('pick',) if item.get('pick') else ())}]
    return {'stamp': hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20],
            'heads': dict((item.get('pr_head') or {}).get('heads') or {})}


def _mark(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8]


def parts(item):
    """seen の指紋を欄ごとに分けた物 {欄: 指紋}。どの欄が違ったかを残すためだけに使い、同じ内容かの判定には使わない。
    図は、並びと説明 (images) と、ファイルの更新時刻 (image_times) に分ける"""
    images = [im for im in coord_item_checks.with_option_images(item).get('images') or [] if isinstance(im, dict) and not im.get('judge_round')]
    times = [os.path.getmtime(im['path']) if im.get('path') and os.path.isfile(str(im['path'])) else None for im in images]
    values = {**{k: item.get(k) for k in (*coord_item_checks.BODY_FIELDS, *SEEN_FIELDS)}, 'images': images, 'image_times': times}
    return {k: _mark(v) for k, v in values.items()}


def shown(item):
    """一覧に付けて画面へ渡す物: 判定に使う指紋 (seen) と、欄ごとの指紋 (parts)"""
    return {**seen(item), 'parts': parts(item)}


def changed_fields(then, item):
    """押した時に見えていた内容と今のチケットで違う欄の名前。コミットが違えば「heads:<PR>」。欄ごとの指紋の無い答え (前の画面から) は None"""
    old = then.get('parts')
    if not isinstance(old, dict) or not item:
        return None
    heads, now = then.get('heads') or {}, seen(item)['heads']
    return [k for k, v in parts(item).items() if old.get(k) != v] + [f'heads:{n}' for n, sha in now.items() if heads.get(n) and heads[n] != sha]


def same_content(then, item):
    """押した時に見えていた内容 (seen) が、今のチケットと同じか。コミットは両方に記録がある PR だけを比べる
    (出した直後は、まだ記録が無い。後から入る記録は、出した時の先頭)"""
    now = seen(item)
    heads = then.get('heads') or {}
    return then.get('stamp') == now['stamp'] and not any(heads.get(n) and heads[n] != sha for n, sha in now['heads'].items())


def item_of(state, item_id, places=('todo',)):
    return next((t for k in places for t in state.get(k) or [] if isinstance(t, dict) and t.get('id') == item_id and t.get('status', 'open') == 'open'), None)


def taken(rows, press):
    """番号 press の物がもう届いているか"""
    return bool(press) and any(r.get('press') == press for r in rows)


_KEPT = set()


def keep_seen(items):
    """画面に渡したチケットの内容を、指紋ごとに残す。替わった後に届いた答えに、本人が見ていた内容を添えるため"""
    new = [t for t in items or [] if isinstance(t, dict) and (t.get('press_seen') or {}).get('stamp') not in _KEPT]
    if not new:
        return
    os.makedirs(SEEN_DIR, exist_ok=True)
    if not _KEPT:
        old = time.time() - SEEN_KEEP_S
        for name in os.listdir(SEEN_DIR):
            path = os.path.join(SEEN_DIR, name)
            if os.path.getmtime(path) < old:
                os.remove(path)
    for t in new:
        path = os.path.join(SEEN_DIR, t['press_seen']['stamp'] + '.json')
        if os.path.exists(path):
            os.utime(path)
        else:
            coord_common.write_json_atomic(path, {k: v for k, v in t.items() if k != 'press_seen'})
        _KEPT.add(t['press_seen']['stamp'])


def seen_path(then):
    """本人が見ていた内容のファイル。残っていなければ None"""
    stamp = str((then or {}).get('stamp') or '') if isinstance(then, dict) else ''
    path = os.path.join(SEEN_DIR, stamp + '.json')
    return path if re.fullmatch(r'[0-9a-f]{20}', stamp) and os.path.isfile(path) else None


def seen_item(then):
    path = seen_path(then)
    return coord_common.read_json(path, {}) if path else {}


def late_reason(data, state, answers):
    """選択をそのまま答えにできない理由 (LATE のキー)。できるなら None。内容の指紋の無い答え (保留の画面から) は見ない"""
    then = data.get('press_seen')
    if not isinstance(then, dict):
        return None
    item = item_of(state, data.get('question_id'))
    if not item:
        return 'closed'
    last = max((str(a.get('at') or '') for a in answers if a.get('question_id') == item['id']), default='')
    if last > str(data.get('last_at') or ''):  # last_at は、押した時の画面が知っていた最後の答えの時刻
        return 'answered'
    return None if same_content(then, item) else 'changed'


def any_item(state, item_id):
    return next((t for k in ('todo', TODO_WAITING, 'questions', 'todo_drafts') for t in state.get(k) or [] if isinstance(t, dict) and t.get('id') == item_id), {})


def late_entry(why, data, state):
    """選択を late に分けた答えの欄。why は LATE のキー"""
    then, item = data.get('press_seen'), any_item(state, data.get('question_id'))
    then = {k: then.get(k) for k in ('stamp', 'heads', 'parts')} if isinstance(then, dict) else {}
    return {'choices': [COMMENT], 'late': {'why': why, 'choices': [str(c) for c in data.get('choices') or [] if c != COMMENT],
                                           'fields': changed_fields(then, item) or [], 'seen': then}}


def _plain(value):
    if isinstance(value, list):
        value = ' / '.join(str(v.get('label') or v.get('caption') or v) + (f" ({v['description']})" if v.get('description') else '') if isinstance(v, dict) else str(v) for v in value)
    return ' '.join(str(value if value is not None else '').split())


def _differ(old, new):
    """違う所の前後だけを切り出した 2 つの文"""
    old, new, k = _plain(old), _plain(new), 0
    while k < min(len(old), len(new)) and old[k] == new[k]:
        k += 1
    k = max(0, k - 20)
    return tuple(('…' if k and x else '') + x[k:k + 160] + ('…' if len(x) > k + 160 else '') or '(空)' for x in (old, new))


def picked_late(answer):
    """替わる前の内容を見て選んだ物の 1 行。無ければ空"""
    late = answer.get('late') or {}
    return f"{' / '.join(late.get('choices') or [])} (前の内容を見て選んだ。承認・決定に数えない)" if late.get('choices') and not late.get('adopted') else ''


def late_note(idx, answer, state):
    """替わる前の内容への答えを窓口に見せる文。そうでなければ空"""
    late = answer.get('late') or {}
    if not late:
        return ''
    if late.get('adopted'):
        return f"前の内容を見て選んだ物を、窓口が比べて答えにした: {late['adopted'].get('compared')}"
    now, was, path = any_item(state, answer.get('question_id')), seen_item(late.get('seen')), seen_path(late.get('seen'))
    lines = [f"{LATE.get(late.get('why'), '')}。本人が選んだ物: {' / '.join(late.get('choices') or []) or '無し (コメントだけ)'}。このままでは承認・決定に数えない"]
    for k in late.get('fields') or []:
        if k.startswith('heads:'):
            n = k.split(':', 1)[1]
            lines.append(f"  コミットが違う (PR {n}): 見ていた {str((late['seen'].get('heads') or {}).get(n))[:9]} → 今 {str(seen(now)['heads'].get(n))[:9]}")
        elif was and k in was or now.get(k):
            old, new = _differ(was.get(k), now.get(k))
            lines.append(f'  {k}: 見ていた「{old}」 → 今「{new}」' if was else f'  {k} が違う')
        else:
            lines.append(f'  {k} が違う')
    if path:
        lines.append(f'  見ていた内容の全文: {path}')
    lines.append('窓口が本人の答えを今の内容に合わせる。本人に同じ答えを求めない' + (
        f'。比べて同じ意味なら coord.py answers adopt {idx} --compared "<何を比べ、何が分かったか>" (コミット・承認の種類・選んだ選択肢が違えば断る)' if late.get('choices') else ''))
    return '\n'.join(lines)


ADOPT_SAME = ('decide', 'how', 'steps', 'pr', 'approval', 'acts', 'plan_file')  # 違えば、選んだ意味が変わる欄


def adopt_errors(answer, item, answers, compared):
    """前の内容を見て選んだ物を、今の内容への答えにしてはいけない理由。空ならしてよい"""
    late = answer.get('late') or {}
    if not late.get('choices') or late.get('adopted'):
        return ['前の内容を見て選んだ物が無い' if not late.get('choices') else 'もう答えにしてある']
    was = seen_item(late.get('seen'))
    if not item or not was:
        return ['チケットが見つからない' if not item else '本人が見ていた内容の記録が無いので、比べられない']
    out = [f'{k} が違う' for k in ADOPT_SAME if (was.get(k) or None) != (item.get(k) or None)]
    # 1 件ずつ 2 つのボタンで決めるチケット (欄 pick) の選択は「<名前>: <ボタンの名前>」
    picked = lambda t: {c: o for o in t.get('options') or [] if isinstance(o, dict) for c in [f"{o.get('label')}: {w}" for w in t.get('pick') or ()] or [str(o.get('label'))] if c in late['choices']}  # noqa: E731
    if picked(was) != picked(item) or set(picked(item)) != set(late['choices']):
        out.append('選んだ選択肢が違う')
    old, now = late['seen'].get('heads') or {}, seen(item)['heads']
    out += [f'PR {n} のコミットが違うか、見ていた時の記録が無い' for n in sorted({*map(str, coord_approved.asked_prs(item)), *now, *old}) if not old.get(n) or old.get(n) != now.get(n)]
    since = coord_approved.shown_at(item)
    if any(a is not answer and a.get('question_id') == answer.get('question_id') and str(a.get('at') or '') >= since and [c for c in a.get('choices') or [] if c != COMMENT] for a in answers):
        out.append('同じチケットに別の選択の答えがある')
    if len(' '.join(str(compared or '').split())) < 10:
        out.append('--compared に、何を比べて何が分かったかを 1 文で書く')
    return out


def adopt(answer, compared):
    answer['choices'] = list(answer['late']['choices'])
    answer['late']['adopted'] = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'compared': ' '.join(compared.split())}


def no_commit(data, state):
    """押した時に見えていた内容に、コミットの記録がまだ無かった PR。答えに残す欄 {'no_commit': [PR]} (無ければ空)。
    出した直後は記録がまだ入っていないので、答えは受け取る。その答えがどのコミットを指すかは、窓口がチケットの本文のコミットと照らす"""
    then = data.get('press_seen')
    item = item_of(state, data.get('question_id')) if isinstance(then, dict) else None
    left = [n for n in coord_approved.asked_prs(item) if not (then.get('heads') or {}).get(n)] if item else []
    return {'no_commit': left} if left else {}


def no_commit_note(answer):
    """窓口に見せる、コミットの記録がまだ無かった答えの 1 行。無ければ空"""
    left = answer.get('no_commit') or []
    return (f"コミットの記録がまだ無かった (PR {', '.join(map(str, left))}): 押した時の画面に、コミットの記録が入っていなかった。"
            '承認として渡す前に、チケットの本文のコミットと照らす') if left else ''


def flag_late(data, state):
    """返事の差し戻しを押した時に見ていた返事が、今と違うか (LATE のキー)。一言は、下げた後にも届くので見ない"""
    then = data.get('press_seen')
    if not isinstance(then, dict) or str(data.get('note') or '').strip():
        return None
    item = item_of(state, data.get('item_id'))
    if item:
        return None if same_content(then, item) else 'changed'
    return None if item_of(state, data.get('item_id'), (TODO_WAITING,)) else 'closed'


def note_failed(path, code, error, data):
    """本人の押した物を受け取れなかった記録。0 件のはずで、あれば不具合"""
    data = data if isinstance(data, dict) else {}
    said = ' / '.join([*map(str, data.get('choices') or []), str(data.get('note') or '').strip()]).strip(' /')
    with coord_common.file_lock(REFUSED), open(REFUSED, 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'press': data.get('press'), 'item': data.get('question_id') or data.get('item_id'), 'why': 'failed',
                            'path': path, 'code': code, 'error': str(error)[:200], 'said': said[:2000]}, ensure_ascii=False) + '\n')
