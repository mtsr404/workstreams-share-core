"""窓口の詰まり具合を 1 分ごとに 1 点ずつ残し、ダッシュボードの上のグラフに出す (dashboard/busy.jsonl)。
1 点は waiting (担当の質問・本人の回答・待ちの時間を過ぎた下書き (coord_common.draft_due_s) と報告の和)・oldest_min・arrived_10m・asks・answers・drafts・reports。
受信箱の未読のフラグは使わない (フラグは窓口が読んだかどうかを表すとは限らない)。担当の質問は直近 6 時間に届いたものだけ数える。
"""
import hashlib
import re
import json
import os
import time

import coord_common
import coord_cut
import layers
import runtime
from coord_common import DASH, message_time_s

BUSY = os.path.join(DASH, 'busy.jsonl')
KEEP_S = 24 * 3600  # 1 日分を残す
SHOW_S = 6 * 3600  # ダッシュボードには直近 6 時間
ARRIVED_WINDOW_S = 600
ASK_WINDOW_S = SHOW_S  # 処理待ちに数える担当の質問は、グラフに出す 6 時間に届いたものだけ


def answer_s(a):
    """回答の at (ローカルの時刻 'YYYY-MM-DD HH:MM:SS') を秒に。読めなければ None"""
    try:
        return time.mktime(time.strptime(str(a.get('at'))[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return None


def overdue_drafts(state, now_s):
    """一覧に出していない下書きのうち、置いて (直して) から coord_common.draft_due_s() (DRAFT-DUE と同じ) を過ぎたもの [(秒, 下書き)]。
    待つ理由を書いたものは数えない"""
    out, due = [], coord_common.draft_due_s()
    for d in (state or {}).get('todo_drafts') or []:
        if not isinstance(d, dict):
            continue
        t = coord_common.item_time_s(d, 'revised_at') or coord_common.item_listed_time_s(d)
        if t is None or now_s - t < due or coord_common.DEFER_REASON.search(json.dumps(d, ensure_ascii=False)):
            continue
        out.append((now_s - t, d))
    return out


def report_s(r):
    try:
        return time.mktime(time.strptime(str(r.get('at'))[:16], '%Y-%m-%d %H:%M'))
    except ValueError:
        return None


# 「窓口に頼むこと: <窓口にしてほしいこと>」は担当の報告の決まった 1 行 (references/child-protocol.md)
REPORT_NO_ASK = re.compile(r'(?:窓口に頼むこと|窓口の手)\s*[:：]\s*(なし|無し|不要|特になし)')


LEDGER_TAG = re.compile(r'\[(?:タスク|台帳の行)\s+([A-Za-z][\w-]+)\]')
COORD_HAND = re.compile(r'(?:窓口に頼むこと|窓口の手)\s*[:：](.*)', re.S)
HAND_ITEM = re.compile(r'(?<![\w-])([a-z][a-z0-9]*(?:-[a-z0-9]+)+)(?![\w-])')  # 「窓口に頼むこと」に書いたチケットの id (英小文字と - の名前。末尾が数のバージョンも含む)


def report_listed(r, state):
    """報告の「窓口に頼むこと」に書いたチケットが、報告の後に一覧か待ちに出ていれば、依頼は片付いた
    (窓口がチケットを出した後も BUSY-DUE で鳴り続け、監査役が手で閉じることにならないように)"""
    m = COORD_HAND.search(str(r.get('text') or ''))
    t = report_s(r)
    if not m or t is None or not state:
        return False
    listed = {i.get('id'): i for k in ('todo', coord_common.TODO_WAITING) for i in state.get(k) or [] if isinstance(i, dict)}
    for item_id in HAND_ITEM.findall(m.group(1)):
        # 書いたチケットそのものか、その新しい版 (login-form-fix → login-form-fix-2) が報告の後に出ていれば片付いた
        stem = VERSION_TAIL.sub('', item_id)
        for lid, item in listed.items():
            if lid != item_id and VERSION_TAIL.sub('', lid) != stem:
                continue
            shown = coord_common.item_time_s(item, 'published_at') or coord_common.item_listed_time_s(item)
            if shown and shown >= t:
                return True
    return False


def last_coord_replies(events=None):
    """{担当: 窓口が最後にその担当へ送った秒}。coord.py send と、担当の質問への返事 (実行環境の返事のインターフェースで送ったもの。フックが coord_send via reply で記録)。
    監視・ダッシュボードの自動の送り (auto) は数えない"""
    if events is None:
        try:
            import coord_events
            events = coord_events.load(os.path.join(DASH, 'events.jsonl')).values()
        except Exception:  # noqa: BLE001  記録が読めなければ今までどおり数える
            return {}
    out = {}
    for e in events:
        if e.get('kind') != 'coord_send' or e.get('auto') or not e.get('child'):
            continue
        try:
            t = time.mktime(time.strptime(str(e.get('at'))[:19], '%Y-%m-%d %H:%M:%S'))
        except ValueError:
            continue
        out[e['child']] = max(out.get(e['child'], 0), t)
    return out


def waits_beyond(text, t_report, now_s, pr=None):
    """報告の「窓口に頼むこと」が、途中のブランチに入っただけの PR がその先へ届くのを待つ依頼か (レイヤーの値 pr_waits_beyond)。
    届くまで窓口にできることは無いので、待ちに数えない。依頼の行の PR が全部そのブランチに入っただけのときに限る。
    報告から 24 時間を過ぎたら数え直す (届いた通知を窓口が忘れても鳴り直す)"""
    beyond = coord_common.pr_waits_beyond()
    if not beyond or t_report is None or now_s - t_report > 24 * 3600:
        return False
    pr = pr or coord_common.pr_state
    for line in str(text or '').splitlines():
        if not COORD_HAND.search(line):
            continue
        bases = {base for base, wait in beyond if wait.search(line)}
        if not bases:
            continue
        states = [pr(ref) for ref in coord_common.text_pr_refs(line, '', pr)]
        return bool(states) and all(p and p.get('state') == 'merged' and p.get('base') in bases for p in states)
    return False


def overdue_reports(now_s, unread=None, answered=None, state=None, replies=None, pr=None):
    """窓口が読んでいない担当の報告のうち、待ちに数えるもの [(秒, 担当, 報告)]。数えるのは依頼 (coord_common.report_asks) を書いた報告だけで、届いたときから数える。
    依頼の無い報告 (「窓口に頼むこと: なし」の確認・行の無い途中経過) は窓口の判断が要らないので、何時間たっても数えない。
    報告の後に窓口がその担当へ返事 (送り・reply) をしていれば、依頼は片付いたとして数えない
    (答えたのに BUSY-DUE に残り、監査役が手で外すことにならないように)"""
    unread = coord_common.unread_reports() if unread is None else unread
    replies = last_coord_replies() if replies is None else replies
    answered = coord_common.read_json(coord_common.REPORTS_ANSWERED, {}) if answered is None else answered
    out = []
    closed = {r.get('id') for r in (state or {}).get('ledger_done') or [] if isinstance(r, dict)}
    for child, rows in (unread or {}).items():
        # 同じタスクの報告は最新だけ数える (古い版の報告が後の版と並んで鳴らないように)
        latest = {}
        for i, r in enumerate(rows):
            m = LEDGER_TAG.search(str(r.get('text') or ''))
            if m:
                latest[m.group(1)] = i
        for i, r in enumerate(rows):
            m = LEDGER_TAG.search(str(r.get('text') or ''))
            if m and latest.get(m.group(1)) != i:
                continue
            if m and m.group(1) in closed:
                continue  # タスクがもう閉じている (タスクを閉じる前の報告を待ちに残さない)
            if report_key(child, r) in answered:
                continue  # 依頼はほかの道で片付いた (coord.py reports done)。報告は窓口が読むまで未読で残る
            if report_listed(r, state):
                continue
            t = report_s(r)
            if t is not None and replies.get(child, 0) >= t:
                continue  # 報告の後に窓口がこの担当へ返事をした
            if REPORT_NO_ASK.search(str(r.get('text') or '')):
                continue  # 「窓口に頼むこと: なし」と書いた報告は何時間たっても待ちに数えない (カードへ回した確認が後で BUSY-DUE で鳴り直さないように)
            if t is None:
                continue
            if waits_beyond(r.get('text'), t, now_s, pr):
                continue  # 途中のブランチに入った PR がその先へ届くまで、窓口に頼むことは無い
            # 窓口への依頼が無い報告は数えない (カードで読めば足りる)
            if coord_common.report_asks(r.get('text')):
                out.append((now_s - t, child, r))
    return out


def report_key(child, r):
    return f"{child} {r.get('at')} {hashlib.sha1(str(r.get('text') or '').encode()).hexdigest()[:10]}"


def point(now_s, run_id, messages, answers, state=None, done=None, unread_reports=None):
    """1 分の 1 点。messages は inbox の全部の行 (窓口が担当へ返した reply も要る)、done は child-asks done の記録"""
    pending = [a for a in answers if not a.get('processed_at')]
    mine = [m for m in messages if m.get('to_handle') == runtime.run_handle(run_id) and runtime.normalize_message(m).get('created_at')]
    open_asks = coord_common.open_child_asks(messages, run_id, state or {}, done or {}, now_s, due_s=0, window_s=ASK_WINDOW_S)
    ages = [r['age_min'] * 60 for r in open_asks] + [now_s - t for t in map(answer_s, pending) if t is not None]
    arrived = sum(1 for m in mine if now_s - message_time_s(m) <= ARRIVED_WINDOW_S)
    asks, answers_n = len(open_asks), len(pending)
    n = asks + answers_n
    drafts = overdue_drafts(state, now_s)
    reports = overdue_reports(now_s, unread_reports, state=state)
    ages = list(ages) + [age for age, _ in drafts] + [age for age, _, _ in reports]
    return {'t': int(now_s), 'waiting': n + len(drafts) + len(reports), 'oldest_min': int(max(ages) // 60) if ages else 0, 'arrived_10m': arrived,
            'asks': asks, 'answers': answers_n, 'drafts': len(drafts), 'reports': len(reports)}


BUSY_DUE_MIN = 30  # 一番古い待ちがこれを超えたら監査役へ通知する
BUSY_DUE_RENOTIFY_S = 1800


def waiting_rows(now_s, run_id, messages, answers, state=None, done=None, unread_reports=None):
    """処理待ちの内容 (古い順の 1 行ずつ)。監査役が閉じ忘れか本当の待ちかを分けられるように、質問の id・担当・答えのチケットを書く"""
    rows = []
    for r in coord_common.open_child_asks(messages, run_id, state or {}, done or {}, now_s, due_s=0, window_s=ASK_WINDOW_S):
        rows.append((r['age_min'] * 60, f"{layers.child_word()}の質問 {r['id']} {r['child']}: {str(r['subject'])[:60]}"))
    for a in answers:
        t = answer_s(a)
        if not a.get('processed_at') and t is not None:
            rows.append((now_s - t, f"本人の答え {a.get('question_id')}"))
    for age, d in overdue_drafts(state, now_s):
        rows.append((age, f"出していない下書き {d.get('id')} {d.get('child') or ''}: {str(d.get('title') or '')[:60]}"))
    for age, child, r in overdue_reports(now_s, unread_reports, state=state):
        rows.append((age, f"{layers.child_word()}の依頼 (報告に書いた) {child} [{r.get('at')}]: {' '.join(str(r.get('text') or '').split())[-80:]}"))
    return [f'{int(age // 60)} 分 {text}' for age, text in sorted(rows, key=lambda x: -x[0])]


def busy_notification(p, rows, notified, now_s):
    """一番古い待ちが 30 分を超えたら、監査役へ送る通知 (30 分に 1 回まで)。窓口へは送らない"""
    if not p or p.get('oldest_min', 0) < BUSY_DUE_MIN or now_s - notified.get('busy_due_s', 0) < BUSY_DUE_RENOTIFY_S:
        return None
    notified['busy_due_s'] = now_s
    return (f"BUSY-DUE 最古 {p['oldest_min']} 分・待ち {p['waiting']} 件",
            '窓口の処理待ち (古い順):\n' + '\n'.join(rows[:15]) + (f'\nほか {len(rows) - 15} 件' if len(rows) > 15 else '')
            + '\n閉じ忘れ (返し済み・一覧に出し済み) か本当の待ちかを分け、閉じ忘れは coord.py child-asks done で閉じる。本当の待ちだけを窓口へ 1 行で送る。'
            f'{layers.child_word()}の依頼・読んでいない報告は、窓口に coord.py reports で読ませる (依頼は{layers.child_word()}の質問と同じく返す)。'
            '報告の依頼が窓口のほかの道で片付いていたら coord.py reports done <担当> "<報告の時刻>" --note "<何で>" で処理待ちから外す')


def oldest_t(path):
    """先頭の点の時刻 (読めなければ None)"""
    try:
        with open(path, encoding='utf-8') as f:
            r = json.loads(f.readline())
        t = r.get('t') if isinstance(r, dict) else None
        return t if isinstance(t, (int, float)) else None
    except (OSError, ValueError):
        return None


def append(p, path=None, now_s=None):
    """1 点を足す。先頭の点が 1 日と 1 時間より古くなったら、1 日より古い点を落として書き直す (書き直しは 1 時間に 1 回ほど)"""
    path = path or BUSY
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(p) + '\n')
    now_s = p['t'] if now_s is None else now_s
    first = oldest_t(path)
    # 先頭が読めない行なら書き直して取り除く (残すと毎回ここを通って伸び続ける)
    if first is None or now_s - first > KEEP_S + 3600:
        rows = read(path, KEEP_S, now_s)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.writelines(json.dumps(r) + '\n' for r in rows)
        os.replace(tmp, path)


def read(path=None, within_s=SHOW_S, now_s=None):
    path = path or BUSY
    now_s = time.time() if now_s is None else now_s
    return [r for r in coord_common.read_jsonl(path) if isinstance(r.get('t'), (int, float)) and now_s - r['t'] <= within_s]


# ---- 窓口へ 1 件ずつ渡すキュー ----
# 窓口が列から借りに行く形にすると、指示が届くまで時間がかかり、窓口に仕事が集中する。そこで次の形にする:
#   - 本人の答えは担当へその場で届ける (config の route が live のとき。届けた記録は受付の記録の deliver)。列には自動で渡せなかった答えだけが入り、いつも先頭に置く (本人の話は列より先)
#   - 窓口が借りに行く形にしない。窓口が応答を終えるとき、エージェントのアダプターの止まる前の処理 (coord_turn_rules.live_queue を呼ぶ) が先頭の 1 件を渡す
#   - 同じ担当の同じチケットの版違い (login-form-3 と -4 など) は最新だけ渡す
#   - 済みは返信の有無で取らない。担当の質問は一覧に出した・--re・reply_to・child-asks done のどれかで、通知 (status) は列に入れない
# config の coord_queue が live のときだけ渡す。
QUEUE = os.path.join(DASH, 'coord-queue.json')
QUEUE_FRESH_S = 300  # 監視が書いた列がこれより古ければ止まる前の処理は渡さない (監視が止まっている)
VERSION_TAIL = re.compile(r'-\d+$')


def version_key(child, draft):
    """同じ担当の同じチケットのバージョン (login-form-3.json と login-form-4.json) を 1 つにまとめるキー。下書きが無ければ None"""
    if not draft:
        return None
    stem = os.path.splitext(os.path.basename(draft))[0]
    return f'{child}:{VERSION_TAIL.sub("", stem)}'


def queue_rows(now_s, run_id, messages, answers, state=None, done=None, names=None, holds=None):
    """列の内容を渡す順に。(rows, superseded): superseded は新しいバージョンがある古い質問の id (済みと記録してよい)。
    holds は保留の文を返した記録 (coord_child_msgs.ASK_HOLDS_FILE)"""
    rows = []
    for a in answers:
        t = answer_s(a)
        if not a.get('processed_at') and t is not None:
            rows.append({'kind': 'answer', 'id': a.get('question_id'), 'age_min': int((now_s - t) // 60),
                         'title': f"本人の答え {a.get('question_id')}: {coord_cut.cut(a.get('note'), 60, coord_cut.item_how(a.get('question_id')))}",
                         'how': 'coord.py relay で担当へ渡す (本人の答えは列の先頭)'})
    asks = coord_common.open_child_asks(messages, run_id, state or {}, done or {}, now_s, names, due_s=0, window_s=ASK_WINDOW_S)
    newest, superseded = {}, []
    for r in sorted(asks, key=lambda x: x['age_min']):  # 新しい順
        key = version_key(r['child'], r.get('draft'))
        if key and key in newest:
            superseded.append(r['id'])
            continue
        if key:
            newest[key] = r['id']
        unheld = coord_common.unheld_note(r['id'], holds)
        rows.append({'kind': 'ask', 'id': r['id'], 'child': r['child'], 'age_min': r['age_min'], **({'unheld': True} if unheld else {}),
                     'title': f"{layers.child_word()}の質問 {r['child']}: {str(r['subject'])[:70]}" + (f' [{unheld}]' if unheld else ''),
                     'how': f"一覧に出す (todo add --reply-to {r['id']}) / 担当へ返す (send <担当> --re {r['id']}) / 片付いていれば child-asks done {r['id']} --note"})
    for age, d in overdue_drafts(state, now_s):
        rows.append({'kind': 'draft', 'id': d.get('id'), 'child': d.get('child'), 'age_min': int(age // 60),
                     'title': f"出していない下書き {d.get('id')} {d.get('child') or ''}: {str(d.get('title') or '')[:60]}",
                     'how': f"todo publish {d.get('id')}、出さないなら下書きに「待つ理由: …」を書く"})
    order = {'answer': 0, 'ask': 1, 'draft': 1}
    rows.sort(key=lambda r: (order[r['kind']], not r.get('unheld'), -r['age_min']))  # 保留の文が届いていない質問は、答えの次に先に渡す
    return rows, superseded


def write_queue(rows, now_s, path=None):
    # 列は BUSY と同じフォルダに書く (普段は dashboard の QUEUE)
    path = path or os.path.join(os.path.dirname(BUSY), os.path.basename(QUEUE))
    coord_common.write_json_atomic(path, {'at': int(now_s), 'rows': rows})


def queue_lines(rows, limit=8):
    lines = [f"{i}. {r['title']} ({r['age_min']} 分)" for i, r in enumerate(rows[:limit], 1)]
    if len(rows) > limit:
        lines.append(f'ほか {len(rows) - limit} 件')
    return lines
