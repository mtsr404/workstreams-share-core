# 本人が画面で押した物 (答え・差し戻し・高中低) の番号と、押した時に見えていた内容。
# 画面は、送れなかった物を番号ごとブラウザに残して送り直す。送り直しは遅れて届くので、ここで次を見る:
#   - 同じ番号がもう届いていれば、2 回目は受け取らない (書いた後に返事だけが切れた時・同時に 2 回届いた時)
#   - 押した時に見えていた内容 (seen) と今のチケットが違えば、答えとして受け取らない (古い内容への答えが、新しいコミットへの承認にならないように)
#   - チケットが閉じている・別の答えがもう届いているなら、上書きしない
# 受け取らなかった物は dashboard/press-refused.jsonl に残し、画面がそのチケットに理由を出す (中継を通るスマホには、断った返事が届かないため)
import hashlib
import json
import os
import time

import coord_approved
import coord_common
import coord_item_checks
from coord_common import DASH, TODO_WAITING

REFUSED = os.path.join(DASH, 'press-refused.jsonl')
REFUSED_SHOW_S = 24 * 3600
WHY = {'changed': '押した後に内容が変わりました。見直してください',
       'answered': '別の答えがもう届いているので、この答えは受け取っていません',
       'closed': 'このチケットは一覧から外れているため、受け取っていません'}
LOST = '答えを受け取らないまま、チケットが閉じました'
SEEN_FIELDS = ('how', 'steps', 'pr', 'approval', 'reply', 'acts')  # 本文の指紋 (coord_item_checks.BODY_FIELDS) に入らない、答えの意味を変える欄


def seen(item):
    """チケットの、本人に見えている内容の指紋と PR のコミット。一覧に付けて画面へ渡し、押した物と一緒に戻ってくる"""
    body = [coord_common.item_body_hash(item), {k: item.get(k) for k in SEEN_FIELDS}]
    return {'stamp': hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20],
            'heads': dict((item.get('pr_head') or {}).get('heads') or {})}


def _mark(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8]


def parts(item):
    """seen の指紋を欄ごとに分けた物 {欄: 指紋}。断った時に、どの欄が違ったかを残すためだけに使い、受け取るかの判定には使わない。
    図は、並びと説明 (images) と、ファイルの更新時刻 (image_times) に分ける"""
    images = [im for im in item.get('images') or [] if isinstance(im, dict) and not im.get('judge_round')]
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


def answer_refusal(data, state, answers):
    """答えを受け取らない理由 (WHY のキー)。受け取るなら None。内容の指紋の無い答え (前の画面・保留の画面から) は見ない"""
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


def flag_refusal(data, state):
    """チケットの返事の差し戻しを受け取らない理由。一言は、下げた後にも届くので見ない"""
    then = data.get('press_seen')
    if not isinstance(then, dict) or str(data.get('note') or '').strip():
        return None
    item = item_of(state, data.get('item_id'))
    if item:
        return None if same_content(then, item) else 'changed'
    return None if item_of(state, data.get('item_id'), (TODO_WAITING,)) else 'closed'


def refuse(why, item_id, press, said, state, path=None, now=None, then=None):
    """受け取らなかった物を残す。同じ番号は 1 回だけ。then (押した時に見えていた内容) があれば、内容が変わった断りに、違った欄 (fields) も残す。返す: 画面に出す文"""
    path = path or REFUSED
    with coord_common.file_lock(path):
        if not taken(coord_common.read_jsonl(path), press) or not press:
            item = next((t for k in ('todo', TODO_WAITING, 'questions') for t in state.get(k) or [] if isinstance(t, dict) and t.get('id') == item_id), {})
            fields = {'fields': changed_fields(then, item)} if why == 'changed' and isinstance(then, dict) else {}
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': now or time.strftime('%Y-%m-%d %H:%M:%S'), 'press': press, 'item': item_id, 'title': item.get('title') or item_id,
                                    'why': why, 'said': str(said or '')[:200], **fields}, ensure_ascii=False) + '\n')
    return WHY[why]


TELL_WHY = {'answered': '別の答えがもう届いていたので', 'closed': 'チケットが一覧から外れていたので'}


def tell_text(place, item_id, said, why=''):
    """受け取らなかった答えを窓口へ渡す文。place は押した所 (画面・スマホ)、why は WHY のキー"""
    return (f"本人が{place}でチケット {item_id} に答えたが、{TELL_WHY.get(why, '見ていた間に担当が内容を差し替えたので')}、答えとして受け取っていない。"
            f"承認とみなさない。{'' if why == 'closed' else 'チケットは一覧に残っている。'}コメントがあれば答える:\n「{said}」")


def tell(item_id, said, why, press, notify):
    """パソコンの画面で押して受け取らなかった答えを窓口へ渡し、渡せたら残す。渡せなければ画面の通知が残る。スマホの分は中継が渡す"""
    if notify('OWNER-PC 受け取らなかった答え', tell_text('パソコンの画面', item_id, said, why)):
        mark_told(press)


def mark_told(press, path=None):
    """受け取らなかった物 (番号 press) を、窓口へ渡せたと残す。渡した所が呼ぶ"""
    path = path or REFUSED
    if press:
        with coord_common.file_lock(path), open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'told': press, 'at': time.strftime('%Y-%m-%d %H:%M:%S')}, ensure_ascii=False) + '\n')


def refused(answers, state=None, now_s=None, path=None):
    """画面に出す、受け取らなかった物 {チケットの id: 行}。次は出さない:
    - 断った後に、そのチケットへ本人の答えが届いた
    - 窓口へ渡した記録 (mark_told) があり、チケットが閉じたか、断った後に返事が付いた。記録の無い物は、本人の言葉が消えないように残す"""
    since = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime((now_s or time.time()) - REFUSED_SHOW_S))
    rows = coord_common.read_jsonl(path or REFUSED, tail_bytes=200_000)
    told = {r['told'] for r in rows if r.get('told')}
    out = {r['item']: {**r, 'text': WHY.get(r.get('why'), '')} for r in rows
           if r.get('item') and str(r.get('at') or '') >= since}
    for a in answers if out else ():
        r = out.get(a.get('question_id'))
        if r and str(a.get('at') or '') > r['at']:
            del out[a['question_id']]
    for i, r in list(out.items()) if state is not None else ():
        item = item_of(state, i, ('todo', TODO_WAITING))
        if r.get('press') in told and (not item or str(item.get('reply_at') or '') > r['at']):
            del out[i]
        elif not item and r['why'] != 'closed':
            r['text'] = LOST
    return out
