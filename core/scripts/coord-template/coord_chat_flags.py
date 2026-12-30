# 窓口の返事の差し戻しのボタン (「窓口とのやりとり」のタブの組と、一覧のチケットの返事の欄)。
# 窓口に伝える種類は 3 つ: 答えになっていない・違うものが入っている・返事が無い。
# 押した物は dashboard/chat-flags.jsonl に 1 行ずつ足す (書き換えない)。行の種類:
#   押した:       {"id", "at", "kind", "where", "pair_at", "said", "asked" (owed_comments), "reply", "reply_at", "item_id", "title", "note", "from"}
#   一言を足した: {"note_for": <id>, "at", "note"}
#   通知し直した: {"told": <id>, "at"}
#   答え直した:   {"done": <id>, "at", "answer_at", "by", "note"}
# 画面 (dashboard/index.html) は view() のラベルを組とチケットに付け、監視 (sync_notices) は 15 分ごとの通知し直しと、
# 返事を待つ組の 10 分の通知を出し、統計のページ (stats.html) は summary() を出す
# 一覧のチケットで押すと、答え直すまでチケットを本人の一覧から下げ (lower_item)、答え直したと閉じた時に元の場所へ戻す (restore_item)。
# 答え直しを求める文だけを見ると何への返事か読めないので、画面と通知には、まだ答えていない元のコメントも一緒に出す (owed_comments)
# 下げたチケットには flag_wait {"ids", "reply" (押した時の返事), "at", "place" (一覧の何番目にあったか)} が付く
import hashlib
import json
import os
import re
import time

import coord_common
import coord_cut
import coord_lang
from coord_common import DASH, TODO_WAITING, file_lock

FLAGS = os.path.join(DASH, 'chat-flags.jsonl')
KINDS = {'not_answer': '答えになっていない', 'wrong': '違うものが入っている', 'no_reply': '返事が無い'}
REPLY_KINDS = ('not_answer', 'wrong')  # 返事の付いた組・チケットの返事の欄で押せる種類 (返事が無い組は no_reply だけ)
WHERES = ('chat', 'item')
RENOTIFY_S = 15 * 60   # 答え直しが無いまま、これだけたったら窓口へ通知し直す
RENOTIFY_MAX = 4       # 通知し直しの上限 (1 時間)。超えたら統計のページの「開いている」に残すだけ
WAIT_S = 10 * 60       # 返事を待つ組がこれだけ続いたら窓口へ通知する (本人が押す前に窓口が気づく)
WAIT_RECENT_S = 6 * 3600  # これより古い返事待ちは通知しない (監視が止まっていた間の古い組を一度に流さない)
DAILY_REPORT_OVER = 3  # 同じ種類が 1 日にこれを超えたら、朝の報告 (夜の整理の結果) に出す
NOTE_MAX = 1000
TEXT_MAX = 8000        # 記録に持つ本人の文と返事の長さの上限 (返事の全文を窓口へ渡す。極端に長い物だけ切る)
QUOTE_HEAD = 30        # 窓口が答え直しの 1 行目に引く本人の文の頭の長さ (coordinator-rules-core の引き方と同じ)


def _now(now_s=None):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s if now_s is not None else time.time()))


def _s(at):
    try:
        return time.mktime(time.strptime(str(at)[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return None


def read_rows(path=None):
    path = path or FLAGS
    rows = []
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
    except OSError:
        pass
    return rows


def _append(row, path):
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')


def merged(rows):
    """{id: 押した行 + notes (足した一言) + told (通知し直した時刻) + done (答え直した行 or None)}。押した順"""
    out = {}
    for r in rows:
        if r.get('id') and r.get('kind'):
            out[r['id']] = {**r, 'notes': [], 'told': [], 'done': None}
        elif r.get('note_for') in out:
            out[r['note_for']]['notes'].append({'at': r.get('at'), 'note': r.get('note', '')})
        elif r.get('told') in out:
            out[r['told']]['told'].append(r.get('at'))
        elif r.get('done') in out and not out[r['done']]['done']:
            out[r['done']]['done'] = r
    return out


def target_of(flag):
    return flag.get('item_id') if flag.get('where') == 'item' else flag.get('pair_at')


def owed_comments(item_id, answers, flags=()):
    """チケットへの最後のコメントが答え直しを求める文のとき、まだ答えていない元のコメントからそこまでを古い順に返す
    [{'at', 'note', 'kind': question (元の質問) / comment (元のコメント) / again (答え直しを求める文)}]。さかのぼる物が無ければ空。
    答え直しを求めたと見るのは、文がそう言うとき (言葉 asks_again) と、前のコメントの後に差し戻しを押し、答え直しが済む前に次のコメントを書いたとき。
    flags は merged() の行。選択肢で答えた所より前へはさかのぼらない"""
    mine = sorted((a for a in answers or [] if a.get('question_id') == item_id and (str(a.get('note') or '').strip() or coord_common.is_decided_answer(a))), key=lambda a: str(a.get('at') or ''))
    pressed = [f for f in flags if f.get('where') == 'item' and f.get('item_id') == item_id]
    again = coord_lang.pattern('asks_again')
    out = []
    for i in range(len(mine) - 1, -1, -1):
        a = mine[i]
        if coord_common.is_decided_answer(a):
            break
        at, note = str(a.get('at') or ''), str(a['note']).strip()
        before = str(mine[i - 1].get('at') or '') if i and not coord_common.is_decided_answer(mine[i - 1]) else None
        more = before is not None and bool(again.search(note) or any(before <= str(f['at']) <= at and not (f.get('done') and str(f['done'].get('at')) <= at) for f in pressed))
        out.append({'at': at, 'note': note, 'kind': 'again' if more else 'question' if coord_lang.pattern('asks_back').search(note) else 'comment'})
        if not more:
            break
    return out[::-1] if len(out) > 1 else []


def owed_by_item(items, answers, path=None):
    """画面に渡す {チケットの id: owed_comments}。さかのぼる物があるチケットだけ"""
    ids, by = {t.get('id') for t in items or [] if isinstance(t, dict)}, {}
    for a in answers or []:
        if a.get('question_id') in ids:
            by.setdefault(a['question_id'], []).append(a)
    flags = list(merged(read_rows(path)).values()) if by else []
    return {i: got for i, got in ((i, owed_comments(i, rows, flags)) for i, rows in by.items()) if got}


ASKED_NAMES = {'question': '元の質問', 'comment': '元のコメント', 'again': 'その後の、答え直しを求める文'}


def _said_lines(flag):
    asked = flag.get('asked') or []
    return [f"{ASKED_NAMES[c['kind']]} (原文、{c['at'][slice(5, 16)]}): {c['note']}" for c in asked] or ([f"本人の文 (原文): {flag['said']}"] if flag.get('said') else [])


def _quote_line(said):
    # 文の頭の【…】(どこから来たかを示す頭。coord_chat.quotes も見ない) は引かない
    head = ' '.join(re.sub(r'^\s*【[^】]*】', '', str(said or '')).split())[:QUOTE_HEAD]
    return f'> {head}'


def notice(flag, again=False):
    """窓口へ送る (件名, 本文)。押した物をそのまま渡す (本人の文・その時の返事の全文・一言)"""
    kind = KINDS.get(flag['kind'], flag['kind'])
    where = (f"一覧のチケット「{flag.get('title') or flag.get('item_id')}」({flag.get('item_id')}) の返事の欄" if flag.get('where') == 'item'
             else f"「窓口とのやりとり」の {str(flag.get('pair_at'))[slice(5, 16)]} の組")
    notes = [flag['note']] if flag.get('note') else []
    notes += [n['note'] for n in flag.get('notes') or [] if n.get('note')]
    lines = [f"本人が {str(flag['at'])[slice(11, 16)]} に{where}で「{kind}」を押した ({flag['id']})。"]
    lines += _said_lines(flag)
    lines.append(f"その時の窓口の返事 ({str(flag.get('reply_at') or '')[slice(11, 16)] or '—'}): {flag['reply']}" if flag.get('reply') else 'その時の窓口の返事: 無し')
    if notes:
        lines.append('本人の一言: ' + ' / '.join(notes))
    if flag.get('where') == 'item':
        lines.append(f"返事の欄を読み直し、{'元の質問・コメントの全部に' if flag.get('asked') else '本人のコメントに'}答え直す (todo edit {flag.get('item_id')} --field reply)。"
                     + ('答え直しを求める文に別の話があれば、それにも答える。' if flag.get('asked') else '')
                     + ('チケットは本人の一覧から下げてある。返事を書き直して done を流すと、一覧の元の場所へ戻る (返事が前と同じ文だと戻らない)。' if flag.get('lowered') else ''))
    else:
        lines.append(f"チャットで答え直す。1 行目に「{_quote_line(flag.get('said'))}」と本人の文を引く (引くと同じ組の返事に入る)。")
    lines.append(f"答え直したら coord.py chat-flag done {flag['id']}。15 分たっても done が無ければ監視がもう一度通知する")
    subject = f"CHAT-FLAG{'-AGAIN' if again else ''} {flag['id']} {kind}"
    return subject, '\n'.join(lines)


def _new_id(at, where, target, kind):
    return 'cf-' + at[slice(2, 16)].replace('-', '').replace(' ', '').replace(':', '') + '-' + hashlib.sha1(f'{where}|{target}|{kind}|{at}'.encode()).hexdigest()[:4]


def add(kind, where, *, pair_at=None, said='', reply=None, reply_at=None, item_id=None, title='', note='', origin='pc', press=None, asked=None, now_s=None, path=None):
    """押した物を残す。asked は owed_comments。返す: (押した行を合わせた物, 'new' | 'note' | 'same' | 'dup')。dup は、同じ番号 (press) がもう届いていた。
    同じ組・チケットに同じ種類の開いた差し戻しがあれば、新しくは作らず、一言があれば足す ('note')、無ければ何もしない ('same')。
    (スマホの中継は押した行の id を返さないので、押した後の一言も同じ形で送る。続けて 2 度押しても 1 件)"""
    path = path or FLAGS
    if kind not in KINDS:
        raise ValueError(f'種類は {" / ".join(KINDS)} のどれか')
    if where not in WHERES:
        raise ValueError('where は chat か item')
    target = item_id if where == 'item' else pair_at
    if not target:
        raise ValueError('差し戻す組 (pair_at) かチケット (item_id) が要る')
    if where == 'item' and kind not in REPLY_KINDS:
        raise ValueError('チケットの返事の欄で押せるのは「答えになっていない」「違うものが入っている」')
    if where == 'chat' and (kind == 'no_reply') == bool(reply):
        raise ValueError('「返事が無い」は返事の無い組だけ、ほかの 2 つは返事の付いた組だけで押せる')
    note = str(note or '').strip()[:NOTE_MAX]
    at = _now(now_s)
    with file_lock(path):
        rows = read_rows(path)
        flags = merged(rows)
        again = next((r for r in rows if press and r.get('press') == press), None)
        if again:
            return flags[again.get('id') or again['note_for']], 'dup'
        mark = {'press': press} if press else {}
        same = next((f for f in reversed(list(flags.values())) if not f['done'] and f['where'] == where and target_of(f) == target and f['kind'] == kind), None)
        if same:
            if not note:
                return same, 'same'
            _append({'note_for': same['id'], 'at': at, 'note': note, **mark}, path)
            same['notes'].append({'at': at, 'note': note})
            return same, 'note'
        # 画面は押した時に一言を付けずに送り、一言は後から送る。書いている間に答え直しが済むと、開いた差し戻しが無い。
        # 新しい差し戻しにすると、答え直したばかりのチケットがまた下がるので、閉じた物に足す
        closed = next((f for f in reversed(list(flags.values())) if note and f['done'] and f['where'] == where and target_of(f) == target and f['kind'] == kind), None)
        if closed:
            _append({'note_for': closed['id'], 'at': at, 'note': note, **mark}, path)
            closed['notes'].append({'at': at, 'note': note})
            return closed, 'note'
        row = {'id': _new_id(at, where, target, kind), 'at': at, 'kind': kind, 'where': where, 'pair_at': pair_at, 'said': str(said or '')[:TEXT_MAX],
               'reply': str(reply)[:TEXT_MAX] if reply else None, 'reply_at': reply_at, 'item_id': item_id, 'title': title, 'note': note, 'from': origin, **({'asked': [{**c, 'note': c['note'][:TEXT_MAX]} for c in asked]} if asked else {}), **mark}
        _append(row, path)
    return {**row, 'notes': [], 'told': [], 'done': None}, 'new'


def note_notice(flag, note):
    kind = KINDS.get(flag['kind'], flag['kind'])
    return (f"CHAT-FLAG-NOTE {flag['id']} {kind}", f"本人が差し戻し {flag['id']} ({kind}・{str(flag['at'])[slice(11, 16)]}) に一言を足した (原文): {note}\n"
            + (f"この差し戻しは {str(flag['done'].get('at'))[slice(11, 16)]} に閉じてある。一言を読み、答えが足りなければ返事を直す" if flag.get('done')
               else f"答え直したら coord.py chat-flag done {flag['id']}"))


def close(fid, answer_at=None, by='coord', note='', now_s=None, path=None):
    """窓口が答え直した。answer_at は答え直しの返事の時刻 (画面のラベルから飛ぶ先。無ければ閉じた時刻)"""
    path = path or FLAGS
    with file_lock(path):
        flags = merged(read_rows(path))
        if fid not in flags:
            raise KeyError(f'差し戻し {fid} が無い (coord.py chat-flag list で見る)')
        if flags[fid]['done']:
            raise ValueError(f"差し戻し {fid} は {flags[fid]['done'].get('at')} に閉じてある")
        at = _now(now_s)
        row = {'done': fid, 'at': at, 'answer_at': answer_at or at, 'by': by, 'note': str(note or '')[:NOTE_MAX]}
        _append(row, path)
    return {**flags[fid], 'done': row}


def owner_chose(item, answers, since=None):
    """本人が、今の内容のチケットに選択肢で答えているか (答えの後に直して出し直した物は、まだ答えていない)。since を渡すと、その時刻から後の答えだけを見る"""
    mine = [a for a in answers or [] if a.get('question_id') == item.get('id') and coord_common.is_decided_answer(a)]
    return bool(mine) and max(str(a.get('at') or '') for a in mine) >= str(since or item.get('revised_at') or '')


def _reason(flag):
    notes = [x for x in [flag.get('note')] + [n.get('note') for n in flag.get('notes') or []] if x]
    return (f"本人が返事の欄で「{KINDS.get(flag['kind'], flag['kind'])}」を押した ({flag['id']})。答え直すまで一覧から下げた"
            + (': ' + ' / '.join(' '.join(x.split()) for x in notes) if notes else ''))


def lower_item(state, flag, answers):
    """差し戻したチケットを、一覧 (todo) から本人に見えない待ち (todo_waiting) へ移す。もう下げてあれば、理由に一言を足す。変えたら True。
    選択肢の答えが先に来ているチケット・閉じたチケット・別の理由で待ちにあるチケットは動かさない"""
    if flag.get('where') != 'item' or flag.get('done'):
        return False
    iid = flag.get('item_id')
    down = next((t for t in state.get(TODO_WAITING) or [] if isinstance(t, dict) and t.get('id') == iid and t.get('flag_wait')), None)
    if down:
        down['flag_wait']['ids'] = list(dict.fromkeys(down['flag_wait']['ids'] + [flag['id']]))
        down['waiting_reason'] = _reason(flag)
        return True
    todo = state.get('todo') or []
    i = next((k for k, t in enumerate(todo) if isinstance(t, dict) and t.get('id') == iid), None)
    if i is None or todo[i].get('status', 'open') != 'open' or owner_chose(todo[i], answers):
        return False
    t = todo.pop(i)
    t['flag_wait'] = {'ids': [flag['id']], 'reply': flag.get('reply') or '', 'at': flag['at'], 'place': i + 1}
    t['waiting_since'], t['waiting_reason'] = flag['at'], _reason(flag)
    state.setdefault(TODO_WAITING, []).append(t)
    return True


def flagged_item(state, fid):
    """差し戻し fid で下げてあるチケット。無ければ None"""
    return next((t for t in state.get(TODO_WAITING) or [] if isinstance(t, dict) and fid in ((t.get('flag_wait') or {}).get('ids') or [])), None)


def not_answered_again(item):
    """下げたチケットをまだ一覧へ戻せない理由。戻せるなら空"""
    reply = str(item.get('reply') or '').strip()
    if not reply or reply == str(item['flag_wait'].get('reply') or '').strip():
        return '返事が、差し戻された時と同じ文のまま'
    hit = None if item['flag_wait'].get('show') else coord_common.progress_hit(reply)  # show は、答えだと窓口が todo edit --show で言い切った物
    return f'返事の「{hit}」が作業中の通知で、答えになっていない (答えなのに止まるときは todo edit に --show を付けて書き直す)' if hit else ''


def restore_item(state, item, now, answers):
    """答え直したチケットを待ちから外し、一覧の元の場所へ戻す。戻したら True。
    下げている間に本人が選択肢で答えていれば戻さず、差し戻しの待ちだけを外す (答えたチケットとして片付ける)"""
    wait = item.pop('flag_wait')
    if owner_chose(item, answers, since=wait.get('at')):
        item['waiting_reason'] = '本人が選択肢で答えた後に、差し戻しへの答え直しが済んだ。答えを処理して todo close で閉じる'
        return False
    state[TODO_WAITING].remove(item)
    item.pop('waiting_since', None)
    item.pop('waiting_reason', None)
    item['revised_at'] = now  # 画面は、答えより新しい revised_at のチケットを出す
    item['revised_fields'] = ['reply']
    todo = state.setdefault('todo', [])
    todo.insert(max(0, min(len(todo), int(wait.get('place') or len(todo) + 1) - 1)), item)
    return True


def due_renotify(now_s, path=None):
    """通知し直す差し戻し (答え直しが無く、最後に通知してから RENOTIFY_S たった。上限 RENOTIFY_MAX 回)。通知し直した行を足して返す"""
    path = path or FLAGS
    out = []
    with file_lock(path):
        for f in merged(read_rows(path)).values():
            if f['done'] or len(f['told']) >= RENOTIFY_MAX:
                continue
            last = _s(f['told'][-1] if f['told'] else f['at'])
            if last is not None and now_s - last >= RENOTIFY_S:
                _append({'told': f['id'], 'at': _now(now_s)}, path)
                f['told'].append(_now(now_s))
                out.append(f)
    return out


def _light(f):
    d = f['done'] or {}
    return {'id': f['id'], 'kind': f['kind'], 'label': KINDS.get(f['kind'], f['kind']), 'at': f['at'], 'notes': len(f['notes']) + (1 if f.get('note') else 0),
            'done_at': d.get('at'), 'answer_at': d.get('answer_at')}


def view(path=None):
    """画面のラベル: {'chat': {組の時刻: [ラベル]}, 'item': {チケットの id: [ラベル]}}。ラベルは押した順"""
    path = path or FLAGS
    out = {'chat': {}, 'item': {}}
    for f in merged(read_rows(path)).values():
        out[f['where']].setdefault(target_of(f), []).append(_light(f))
    return out


def summary(now_s, days=14, path=None):
    """統計のページの数: 日ごと・種類ごとの押した数、開いている数、答え直すまでの分の中央。原文は持たない (一覧の行は短く)"""
    path = path or FLAGS
    since = time.strftime('%Y-%m-%d', time.localtime(now_s - (days - 1) * 86400))
    flags = [f for f in merged(read_rows(path)).values() if str(f['at'])[:10] >= since]
    per_day = {}
    for f in flags:
        per_day.setdefault(f['at'][:10], {}).setdefault(f['kind'], 0)
        per_day[f['at'][:10]][f['kind']] += 1
    mins = sorted((_s(f['done']['at']) - _s(f['at'])) / 60 for f in flags if f['done'] and _s(f['done']['at']) and _s(f['at']))
    med = (mins[len(mins) // 2] if len(mins) % 2 else (mins[len(mins) // 2 - 1] + mins[len(mins) // 2]) / 2) if mins else None
    rows = [{'at': f['at'], 'kind': f['kind'], 'where': f['where'], 'said': str(f.get('said') or f.get('title') or '')[:80], 'done_at': (f['done'] or {}).get('at')} for f in flags]
    return {'kinds': KINDS, 'days': per_day, 'open': sum(1 for f in flags if not f['done']), 'median_fix_min': round(med, 1) if med is not None else None,
            'rows': sorted(rows, key=lambda r: r['at'], reverse=True)}


def day_counts(day, path=None):
    """その日に押した数を種類ごとに (夜の整理の結果が前の日の分を朝の報告に出す)"""
    path = path or FLAGS
    out = {}
    for f in merged(read_rows(path)).values():
        if str(f['at'])[:10] == day:
            out[f['kind']] = out.get(f['kind'], 0) + 1
    return out


def report_line(day, counts):
    """同じ種類が 1 日 DAILY_REPORT_OVER 回を超えた日の、朝の報告の 1 行。超えていなければ None"""
    over = {k: n for k, n in (counts or {}).items() if n > DAILY_REPORT_OVER}
    if not over:
        return None
    return (f"- 本人がボタンで差し戻した窓口の返事 ({str(day)[5:].replace('-', '/')}): "
            + '・'.join(f'{KINDS.get(k, k)} {n} 回' for k, n in sorted(over.items(), key=lambda x: -x[1]))
            + f" (1 日 {DAILY_REPORT_OVER} 回を超えた。原文は coord.py chat-flag list --all)")


def waiting_pairs(pairs, now_s, told=(), flagged=()):
    """返事を待つ組のうち、WAIT_S を過ぎて WAIT_RECENT_S より新しく、まだ通知していない・本人が「返事が無い」を押していない組"""
    out = []
    for p in pairs:
        at = _s(p.get('at'))
        if p.get('reply') or at is None or p['at'] in told or p['at'] in flagged:
            continue
        if WAIT_S <= now_s - at <= WAIT_RECENT_S:
            out.append(p)
    return out


def wait_notice(pairs, now_s):
    lines = [f"本人の文に {WAIT_S // 60} 分以上返事が無い組が {len(pairs)} 件ある (「窓口とのやりとり」のタブで「返事を待っています」と出ている)。"]
    for p in pairs:
        lines.append(f"- {str(p['at'])[slice(11, 16)]} ({int((now_s - _s(p['at'])) // 60)} 分): {coord_cut.cut(p.get('said'), 200, coord_cut.chat_how(p['at']))}")
        lines.append(f"  答える本文の 1 行目: {_quote_line(p.get('said'))}")
    lines.append('答えたら何もしなくてよい (返事が組に入れば次から通知しない)。答える要の無い文なら、その旨を同じ引き方で 1 行返す')
    return (f'CHAT-WAIT 返事を待つ本人の文 {len(pairs)} 件', '\n'.join(lines))
