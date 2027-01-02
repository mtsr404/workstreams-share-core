"""本人が保留にしたチケット。閉じたチケットの一覧 (state.questions) に held の欄を付けて置き、保留の画面にチケットのまま出す。
保留の言い方は言い回しの表 (coord_lang の hold_note・hold_asks・hold_also_go・hold_choice・hold_lifts)"""
import os
import re
import shutil

import coord_closed
import coord_lang
from coord_common import DASH, HEAVY_ITEM_KEYS, TODO_WAITING

HELD_FILES = os.path.join(DASH, 'held-files')  # 保留のチケットの図のコピー。担当の worktree が消えても見えるように
ARCHIVE = os.path.join(os.path.dirname(DASH), 'archived-scratch')  # 閉じた担当の .scratch のコピー
HOMES = os.path.dirname(os.path.expanduser('~')) + os.sep  # ローカルのファイルの道の頭 (画面の道「/app/…」と見分ける)

NOT_A_CHOICE = ('コメント', '済んだ')


def note_declares(note):
    """本人の文が、このチケットを保留にすると言い切っているか。引用 (> の行・「」の中) と質問は数えない"""
    text = '\n'.join(x for x in str(note or '').splitlines() if not x.lstrip().startswith(('>', '＞')))
    text = re.sub(r'「[^」]*」|『[^』]*』', '', text)
    # 「?」は文の終わりに残す (質問は保留の言い方の末尾に当たらない)
    sentences = [s.strip() for s in re.split(r'[。！!\n]|(?<=[?？])', text) if s.strip()]
    says, asks, also_go = (coord_lang.pattern(k) for k in ('hold_note', 'hold_asks', 'hold_also_go'))
    # 同じコメントの別の文で進める依頼もしているなら、全体の保留かどうかはスクリプトで決めない
    return any(says.search(s) and not asks.search(s) for s in sentences) and not any(also_go.search(s) for s in sentences)


def declared(entry):
    """本人の答えが保留の宣言か。選んだ選択肢があるときは選択肢で決め、記述の「保留」は一部の話かもしれないので見ない"""
    picked = [str(c) for c in entry.get('choices') or [] if c not in NOT_A_CHOICE]
    if picked:
        hold_re, lifts = coord_lang.pattern('hold_choice'), coord_lang.pattern('hold_lifts')
        return all(hold_re.search(c) and not lifts.search(c) for c in picked)
    return note_declares(entry.get('note'))


def held_items(state):
    return coord_closed.held(state)


def rows_of(item):
    """チケットにつながるタスクの id"""
    return list(dict.fromkeys([str(r) for r in (item.get('held') or {}).get('rows') or []] + [str(r) for r in item.get('ledger_rows') or []]
                              + ([str(item['ledger_row'])] if item.get('ledger_row') else [])))


def _take(state, item_id, places, only=lambda t: True):
    for k in places:
        for i, t in enumerate(state.get(k) or []):
            if isinstance(t, dict) and t.get('id') == item_id and only(t):
                return state[k].pop(i)
    return None


def archived(path):
    """消えた worktree のファイルのコピー (< worktree >/.scratch/<道> → archived-scratch/< worktree >/<道>)。無ければ None"""
    m = re.search(r'/([^/]+)/\.scratch/(.+)$', str(path or ''))
    p = os.path.join(ARCHIVE, m.group(1), m.group(2)) if m else ''
    return p if os.path.isfile(p) else None


def keep_files(item):
    """チケットの図を保留のフォルダ (held-files) にコピーし、道を付け替える。ローカルに無くなった「開く」は外す"""
    boxes = [('path', item.get('images')), ('image', item.get('options'))] + [('path', f.get('steps')) for f in item.get('flows') or [] if isinstance(f, dict)]
    for key, box in boxes:
        for im in box or []:
            path = im.get(key) if isinstance(im, dict) else None
            src = path if path and os.path.isfile(path) else archived(path)
            if not src or src.startswith(HELD_FILES + os.sep):
                continue
            folder = os.path.join(HELD_FILES, re.sub(r'[^\w.-]', '_', str(item.get('id'))))
            os.makedirs(folder, exist_ok=True)
            dest = os.path.join(folder, os.path.basename(src))
            if os.path.exists(dest):
                dest = os.path.join(folder, f'{len(os.listdir(folder))}-{os.path.basename(src)}')
            shutil.copy2(src, dest)
            im[key] = dest
    kept = []
    for o in item.get('open') or []:
        path = str(o.get('path') or '') if isinstance(o, dict) else ''
        if path == '/' or (path.startswith(HOMES) and not os.path.exists(path)):
            if not archived(path):
                continue
            o = {**o, 'path': archived(path)}
        kept.append(o)
    if 'open' in item:
        item['open'] = kept


def hold(state, item_id, at, said='', answer=None, rows=()):
    """チケットを保留にする。一覧・待ちに無ければ、閉じたチケットを保留に戻す。移したチケットを返す (無ければ None)"""
    t = _take(state, item_id, ('todo', TODO_WAITING, 'questions'))
    if t is None:
        return None
    t['held'] = {'at': at, 'said': said, 'answer': answer, 'rows': list(rows)}
    t['status'] = 'closed'
    t['closed_note'] = t.get('closed_note') or f'本人が {at[:16]} に保留にした'
    for k in ('waiting_since', 'waiting_reason'):
        t.pop(k, None)
    try:
        keep_files(t)
    except OSError:
        pass  # 図を写せなくても保留にはする
    state.setdefault('questions', []).append(t)
    return t


def back(state, item_id, at=None):
    """保留のチケットを一覧の先頭へ戻す。at を渡すと今出した扱いになり本人に見える。答えを受けて戻すときは渡さない"""
    t = _take(state, item_id, ('questions',), lambda t: isinstance(t.get('held'), dict))
    if t is None:
        return None
    for k in ('held', 'closed_note'):
        t.pop(k, None)
    t['status'] = 'open'
    if at:
        t['revised_at'] = at
    state.setdefault('todo', []).insert(0, t)
    return t


def deferred(entry):
    """選択の無いコメントが、このチケットを今はやらないと見送る文か (「今週はやらない」)。質問と、同じコメントの進める依頼は数えない"""
    if [c for c in entry.get('choices') or [] if c not in NOT_A_CHOICE]:
        return False
    text = '\n'.join(x for x in str(entry.get('note') or '').splitlines() if not x.lstrip().startswith(('>', '＞')))
    text = re.sub(r'「[^」]*」|『[^』]*』', '', text)
    sentences = [s.strip() for s in re.split(r'[。！!\n]|(?<=[?？])', text) if s.strip()]
    says, asks, also_go = (coord_lang.pattern(k) for k in ('defer_note', 'hold_asks', 'hold_also_go'))
    return any(says.search(s) and not asks.search(s) and not s.endswith(('?', '？')) for s in sentences) and not any(also_go.search(s) for s in sentences)


def defer_due(note, at):
    """見送りの文が言った時期から、窓口が見直す時刻 ("YYYY-MM-DD HH:MM"。時刻は本人がコメントした時刻と同じ)。
    今週→来週の月曜・来週→再来週の月曜・今月→来月 1 日・来月→再来月 1 日・M/D→その日 (過ぎていれば来年)。時期が無ければ 7 日後"""
    import datetime
    try:
        now = datetime.datetime.strptime(str(at)[:16], '%Y-%m-%d %H:%M')
    except ValueError:
        now = datetime.datetime.now()
    note = str(note or '')
    monday = (now + datetime.timedelta(days=7 - now.weekday())).date()

    def first_of(months):
        y, m = now.year + (now.month - 1 + months) // 12, (now.month - 1 + months) % 12 + 1
        return datetime.date(y, m, 1)
    md = re.search(r'(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])', note)
    if md:
        try:
            day = datetime.date(now.year, int(md.group(1)), int(md.group(2)))
            day = day if day > now.date() else day.replace(year=now.year + 1)
        except ValueError:
            day = None
    else:
        day = None
    day = day or (monday + datetime.timedelta(days=7) if coord_lang.pattern('defer_next_week').search(note) else
                  monday if coord_lang.pattern('defer_this_week').search(note) else
                  first_of(2) if coord_lang.pattern('defer_next_month').search(note) else
                  first_of(1) if coord_lang.pattern('defer_this_month').search(note) else
                  (now + datetime.timedelta(days=7)).date())
    return f"{day.isoformat()} {now.strftime('%H:%M')}"


def defer(state, entry):
    """見送ったチケットを保留として閉じ (一覧からも、AI の作業待ちからも外す)、言った時期に窓口が見直す点検 (scheduled_checks) を足す。
    閉じたチケットを返す (無ければ None)"""
    note = ' '.join(str(entry.get('note') or '').split())
    t = hold(state, entry['question_id'], entry['at'], note)
    if t is None:
        return None
    due = defer_due(note, entry['at'])
    t['held']['revisit'] = due
    checks = state.setdefault('scheduled_checks', [])
    cid = f"defer-{entry['question_id']}"
    checks[:] = [c for c in checks if not (isinstance(c, dict) and c.get('id') == cid and not c.get('done'))]
    checks.append({'id': cid, 'due': due, 'owner': '窓口', 'done': False,
                   'what': f"本人が {str(entry['at'])[:16]} に見送ったチケット {entry['question_id']}「{str(t.get('title') or '')[:40]}」を出し直すか見る (本人の言葉: {note[:80]})"})
    return t


def take_answer(state, entry):
    """本人の答えを受けたときの移し替え。'held' 保留にした / 'deferred' 見送りなので保留にして見直しの点検を足した /
    'back' 保留のチケットに答えたので一覧の流れへ戻した / None"""
    if declared(entry):
        return 'held' if hold(state, entry['question_id'], entry['at'], str(entry.get('note') or '') or ' / '.join(entry.get('choices') or [])) else None
    if deferred(entry):
        return 'deferred' if defer(state, entry) else None
    return 'back' if back(state, entry['question_id']) else None


def light(state):
    """画面に送る形 (新しく保留にした順)"""
    items = [{f: v for f, v in t.items() if f not in HEAVY_ITEM_KEYS} for t in held_items(state)]
    return sorted(items, key=lambda t: str(t['held'].get('at') or ''), reverse=True)


def view(state, answers):
    """保留の画面: items 保留にしたチケット / answers そのチケットのやりとり / rows ほかの保留 (チケットがある行は出さない)"""
    items = light(state)
    ids = {t.get('id') for t in items}
    shown = {r for t in items for r in rows_of(t)}
    return {'items': items, 'answers': [a for a in answers if a.get('question_id') in ids],
            'rows': [r for r in (state.get('ledger') or {}).get('on_hold') or [] if isinstance(r, dict) and str(r.get('id')) not in shown]}
