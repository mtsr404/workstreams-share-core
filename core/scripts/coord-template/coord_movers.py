"""タスクの「動かす人」(mover)。抜けを後で探すのでなく、作業が生まれる・手を離れる瞬間に窓口のスクリプトが渡す・止める。

タスクの待つ相手を自由文で書くと、渡したか・相手が動いているかをスクリプトが知らず、抜けが繰り返し起きる。
そこでタスクは必ず動かす人を 1 つ持ち、次のようにスクリプトが扱う。
  child:<担当>   タスクを持たせた時点で自動で担当へ送る。見直しの時刻が来たら窓口を通さず担当へ送り直す。タスクを持つ担当は閉じられない。
                 見直しの時刻を過ぎたタスクを持つ担当は止まれない (止まる前の検査)
  owner:<チケット>   本人の一覧のチケットに載っている。チケットが一覧に無ければ持たせられない。答えが来たら窓口へ戻る
  coord          窓口が決める。見直しは 24 時間以内
  event:<出来事> / person:<人>   外を待つ。見直しは 14 日以内
"""
import os
import re
import time

import layers

KINDS = ('child', 'owner', 'coord', 'event', 'person')
COORD_MAX_S = 24 * 3600
OUTSIDE_MAX_S = 14 * 86400
FIRST_LOOK_S = 4 * 3600  # 日時を書かないタスクの見直し。翌朝に置くと、すぐ始められる作業も朝まで置かれる
REMIND_HEAD = 'あなたが持っているタスクの見直しの時刻が来た'
DUE_SUBJECT = 'CHILD-LEDGER-DUE'  # 見直しの時刻を過ぎたタスクを、持っている担当へ送る通知の件名の頭 (sync_notices.due_notifications)
REMIND_LIMIT = 2  # 担当へ 2 回送り直しても動かなければ窓口へ上げる
ROW_MARK = '[タスク {}]'
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分


def parse(spec):
    """'child:api-fix' → {'kind': 'child', 'name': 'api-fix'}。形が違えばエラーの文"""
    spec = str(spec or '').strip()
    kind, _, name = spec.partition(':')
    if kind not in KINDS:
        return None, f'--to は {" / ".join(k + (":<名前>" if k != "coord" else "") for k in KINDS)} のどれか (受けた: {spec or "空"})'
    if kind != 'coord' and not name.strip():
        return None, f'--to {kind}:<名前> の名前が無い'
    return {'kind': kind, **({'name': name.strip()} if kind != 'coord' else {})}, None


def _s(text):
    return time.mktime(time.strptime(str(text)[:16], '%Y-%m-%d %H:%M'))


def _fmt(sec):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(sec))


def self_limit(name):
    """待つ出来事の名前が、AI の側の都合 (レイヤーの値 self_limit_wait_words の正規表現。利用枠の類) か。値が無ければ見ない"""
    pat = layers.value('self_limit_wait_words')
    try:
        return bool(pat and re.search(str(pat), str(name or ''), re.I))
    except re.error:
        return False


def errors(mover, state, children, revisit, now_s):
    """持たせられない理由。children は config の今いる担当"""
    kind, name = mover['kind'], mover.get('name')
    if kind == 'child' and name not in (children or {}):
        return [f'担当 {name} は今いない (config の children に無い)。閉じた担当には持たせない']
    if kind == 'owner':
        items = {t.get('id') for k in ('todo', 'todo_waiting', 'todo_drafts') for t in state.get(k) or []}
        if name not in items:
            return [f'本人の一覧・待ち・下書きにチケット {name} が無い。本人を待つタスクは、質問を一覧のチケットにしてからその id で持たせる (一覧に無い「本人待ち」は誰も動かさない)']
    if kind in ('event', 'person') and self_limit(name):
        return [f'「{name}」は外の出来事でない (AI の側の都合)。それを待つ形でタスクを先へ送らない' + layers.note('coord_movers_errors_self_limit')]
    if revisit:
        left = _s(revisit) - now_s
        if kind == 'coord' and left > COORD_MAX_S:
            return ['窓口が持つタスクの見直しは 24 時間以内にする' + layers.note('coord_movers_errors', ' (窓口が決めると書いたまま決めずに残るタスクを作らない)')]
        if kind in ('event', 'person') and left > OUTSIDE_MAX_S:
            return ['外を待つタスクの見直しは 14 日以内にする']
    elif kind in ('event', 'person'):
        return ['外を待つタスクは --revisit (待つ相手の状態を見る時刻) が要る']
    return []


def default_revisit(mover, now_s):
    if not mover:
        return None
    return first_look(now_s) if mover['kind'] in ('child', 'coord') else None


def first_look(now_s):
    """日時を書かないタスクの見直しの時刻"""
    return _fmt(now_s + FIRST_LOOK_S)


def label(mover):
    if not mover:
        return '動かす人なし'
    return mover['kind'] + (f":{mover['name']}" if mover.get('name') else '')


def hand_text(rows, child, reminded=False):
    import runtime
    from coord_common import spaced
    from coord_item_checks import ORIGIN_HEAD  # 出所の書き方は、質問の止めるチェック (origin_missing_errors) と同じ形
    ask = spaced(runtime.word('ask_kind'))  # 担当が窓口へ答えを待つ質問として送るメッセージの種類 (実行環境の言葉)
    lines = [f'タスクを {len(rows)} 件あなたに持たせた (窓口が決めた。タスクの id で窓口へ返す)。' if not reminded else
             f'{REMIND_HEAD} ({len(rows)} 件)。進みを返す。']
    for r in rows:
        lines.append(f"- {ROW_MARK.format(r['id'])} {str(r.get('what') or '')[:160]}" + (f" / 要るもの: {str(r.get('needs'))[:100]}" if r.get('needs') else ''))
    lines.append('全文 (切れていない内容・元の 1 通の本文・その id を書いた commit) は coord-report task <タスクの id> で読む (読むだけ)。')
    lines.append(f'このタスクを本人に聞くチケットにするときは、説明の冒頭に{ORIGIN_HEAD}を書く (タスクの id は本人に要らないので本文に書かない) '
                 f"(古いタスクは本人には文脈の無い話に見える{layers.note('hand_text')})。")
    lines.append('受けたら今の作業の後に並べ、カードの next にタスクの id を書く。済んだら coord-report で「<タスクの id> 済み: <何で済んだか>」。'
                 f'引き受けられない・別の担当のもの・本人の答えが要るなら、タスクの id を書いて{ask}で窓口へ返す。'
                 '見直しの時刻を過ぎたタスクを持ったままでは止まれない (止まる前の検査)')
    return '\n'.join(lines)


def open_rows(state):
    return [(sec, r) for sec, rows in (state.get('ledger') or {}).items() for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]


def rows_of_child(state, child):
    return [r for _, r in open_rows(state) if (r.get('mover') or {}).get('kind') == 'child' and r['mover'].get('name') == child]


def overdue(rows, now_s):
    return [r for r in rows if r.get('revisit_at') and _s(r['revisit_at']) <= now_s]


def sections_without_mover():
    """動かす人が無くてよい作業の記録の区分。保留 (本人の言葉が進める人) と、レイヤーの値 ledger_sections_without_mover
    (例: 組織のほかの人が持つ作業の区分)。使う時に読む"""
    return ('on_hold',) + tuple(layers.value('ledger_sections_without_mover') or ())


def missing(state, skip=None):
    """動かす人の無い開いたタスク (sections_without_mover() の区分は除く)"""
    skip = sections_without_mover() if skip is None else skip
    return [(sec, r) for sec, r in open_rows(state) if sec not in skip and not r.get('mover')]


def unblock(state, item_id, now_s):
    """本人の答えが item_id に届いたとき、その答えを待っていた行から待ちを外す。
    外したタスクを返す: [(タスク, 送る担当 or None)]。進める人が owner:<item_id> なら窓口へ戻す (答えを読んで次を決める)"""
    out = []
    pat = re.compile(r'(^|[\s(（:])' + re.escape(item_id) + r'($|[\s)）])')
    for _, r in open_rows(state):
        deps = r.get('blocked_by') or []
        keep = [d for d in deps if not pat.search(str(d.get('on') or ''))]
        mover = r.get('mover') or {}
        owner_wait = mover.get('kind') == 'owner' and mover.get('name') == item_id
        if len(keep) == len(deps) and not owner_wait:
            continue
        if len(keep) != len(deps):
            if keep:
                r['blocked_by'] = keep
            else:
                r.pop('blocked_by', None)
        if owner_wait:
            r['mover'] = {'kind': 'coord', 'from_owner_item': item_id}
        r['revisit_at'] = _fmt(now_s)
        r['status'] = f"{_fmt(now_s)[5:]} 窓口の{layers.scripts_word()}: 待っていた本人の答え ({item_id}) が届いた。" + str(r.get('status') or '')[:300]
        out.append((r, mover.get('name') if mover.get('kind') == 'child' else None))
    return out


def children_said(names, dash):
    """担当が窓口へ返した文 {担当: [(時刻, 文)]}: 報告 (dashboard/reports/<担当>.jsonl) と、受付の記録の担当の質問・通知。
    受付の記録は長いので、何人分でも 1 回だけ読む"""
    import json
    import os
    out = {n: [] for n in names}
    for name, said in out.items():
        try:
            with open(os.path.join(dash, 'reports', f'{name}.jsonl'), encoding='utf-8') as f:
                said += [(str(r.get('at') or ''), str(r.get('text') or '')) for r in map(json.loads, filter(str.strip, f))]
        except (OSError, ValueError):
            pass
    try:
        with open(os.path.join(dash, 'events.jsonl'), encoding='utf-8') as f:
            for line in f if out else ():
                if 'child_ask' not in line and 'child_flag' not in line:
                    continue
                e = json.loads(line)
                if e.get('child') in out and e.get('kind') in ('child_ask', 'child_flag'):
                    out[e['child']].append((str(e.get('at') or ''), f"{e.get('subject') or ''}\n{e.get('body') or ''}"))
    except (OSError, ValueError):
        pass
    return out


def child_said(child, dash):
    return children_said([child], dash)[child]


def answered(row, said):
    """持たせた後に、担当がタスクの id を書いて返したか"""
    since = str((row.get('mover') or {}).get('handed_at') or (row.get('mover') or {}).get('at') or '')[:16]
    return any(row['id'] in text and at[:16] >= since and after_reopened(row, at) for at, text in said)


def after_reopened(row, at):
    """時刻 at の報告が、済みと返した後に本人の指摘が書き足された時刻 (reopened_at) より後か。書き足されていなければ真"""
    return not row.get('reopened_at') or str(at or '')[:16] > str(row['reopened_at'])[:16]


def names_done(row, text):
    """文に「<タスクの id> 済」があるか。id の続きが違う別のタスク (F-a に対する F-a-2) の済みは読まない"""
    return bool(re.search(r'(?<![A-Za-z0-9_-])' + re.escape(str(row.get('id'))) + r'(?![A-Za-z0-9_-])\S{0,4}\s*済', str(text or '')))


def said_done(row, said):
    return done_text(row, said) is not None


def done_text(row, said):
    """持たせた後の「<タスクの id> 済み」の報告のうち、いちばん新しい文。無いか、その後に今の文が替わっていれば None。
    今の文へ転記した報告 (reported_at) より新しい「済み」は、転記を待つ間の物なので数える"""
    since = str((row.get('mover') or {}).get('handed_at') or '')[:16]
    hits = [(at, text) for at, text in said
            if names_done(row, text) and at[:16] >= since and after_reopened(row, at)]
    if not hits:
        return None
    at, text = max(hits)
    told = str((row.get('mover') or {}).get('reported_at') or '')[:16]
    return text if not told or at[:16] > told or status_says_done(row) else None


def status_says_done(row):
    """担当のタスクの今の文が「<タスクの id> 済み」の報告か (報告はスクリプトが今の文へ転記する)。
    後から「続ける」と書いたとき・窓口が今の文を書き直したときは、今の文が替わるので当たらない。報告の後に持たせ直したタスクにも当てない"""
    mover = row.get('mover') or {}
    return mover.get('kind') == 'child' and str(mover.get('reported_at') or '')[:16] >= (str(mover.get('handed_at') or '')[:16] or '0') \
        and after_reopened(row, mover.get('reported_at')) and names_done(row, row.get('status'))


DONE_TEXT_MAX = 200


def close_candidate_lines(found, state, answers):
    """担当が済んだと返したタスク [(タスク, 報告の文)] を並べる: (閉じる候補の行, 本人の質問への返事を確認する行)。
    報告の文は候補に挙げる理由で、閉じる根拠ではない。閉じるには、確認した内容を ledger done --verified に書く"""
    from coord_common import owner_question_left
    close, ask = [], []
    for r, text in found:
        said = ' '.join(str(text or r.get('status') or '').split())
        line = f"{r['id']} ({(r.get('mover') or {}).get('name')}): {said[:DONE_TEXT_MAX]}"
        left = owner_question_left(r, state, answers)
        if left:
            ask.append(f'{line}\n    本人の質問: {left}')
        else:
            close.append(line)
    return close, ask


CLOSE_HOW = '1 件ずつ、報告の文でなく実物 (PR・画面・記録) で確認し、ledger done <タスクの id> --note "<何で済んだか>" --verified "<何で確認したか>" で閉じる'
ASK_HOW = ('本人の質問への返事が記録に無い。どこで答えたかを確認し、答えていれば ledger set <タスクの id> --status に、今の文を残したまま'
           '「質問への返事: <どこで答えたか>」を書き足す (書くと閉じる候補へ移る)。答えていなければ本人に答える')


def due_ids(text):
    """見直しの時刻の催促 (hand_text の reminded と、件名 DUE_SUBJECT の通知) が挙げるタスクの id。催促でない文と、全部を挙げていない催促 (「ほか N 件」) は空"""
    lines = str(text or '').splitlines()
    if any(ln.startswith(REMIND_HEAD) for ln in lines[:3]):
        return [m.group(1) for ln in lines if (m := re.match(r'- ' + re.escape(ROW_MARK).replace(re.escape('{}'), r'([\w.-]+)'), ln))]
    if any(ln.startswith(DUE_SUBJECT + ' ') for ln in lines[:3]) and not any(re.match(r'ほか \d+ 件$', ln) for ln in lines):
        return [m.group(1) for ln in lines if (m := re.match(r'\[[^\]]*\] ([\w.-]+) \(', ln))]
    return []


def settled_reminder(text, at, rows, reports):
    """時刻 at に送信キューに入れた催促 text が、もう要らないか。挙げたタスクのどれも、担当の手を離れた (閉じた・移した) か、担当が at 以後に id を書いて返した"""
    ids, held = due_ids(text), {r['id'] for r in rows}
    return bool(ids) and all(i not in held or any(str(r.get('at') or '')[:16] >= str(at or '')[:16] and re.search(r'(?<![\w-])' + re.escape(i) + r'(?![\w-])', str(r.get('text') or ''))
                                                  for r in reports) for i in ids)


def fresh_outbox(child, state, dash=None):
    """担当 child の送信キューの文のうち、今も送る物。待つ間に担当が返した催促は、渡す直前にここで消す"""
    import coord_common
    rows = coord_common.peek_outbox(child, dash)
    if not any(due_ids(r.get('text')) for r in rows):
        return rows
    mine, reports = rows_of_child(state, child), coord_common.read_reports(child)
    old = [r for r in rows if settled_reminder(r.get('text'), r.get('at'), mine, reports)]
    if old:
        coord_common.drop_outbox(child, old, dash)
        print(time.strftime('%Y-%m-%d %H:%M:%S'), f'{child} への催促 {len(old)} 通は、待つ間に担当が返したので送らない', flush=True)
    return [r for r in rows if r not in old]


RECENT_REPORT_S = 1800


def just_reported(row, now_s):
    """担当がこのタスクの進みを返したばかりか。次に見る時刻を書かずに「続ける」と返したタスクへ、直後に催促を送らない"""
    at = str((row.get('mover') or {}).get('reported_at') or '')
    return bool(at) and at[:16] >= str((row.get('mover') or {}).get('handed_at') or '')[:16] and after_reopened(row, at) and 0 <= now_s - _s(at[:16]) < RECENT_REPORT_S


def waiting_on_child(state, child, now_s, said):
    """見直しの時刻を過ぎ、持たせた後に担当が返していないタスク"""
    return [r for r in overdue(rows_of_child(state, child), now_s) if not answered(r, said)]


_ROW_ID = r'[A-Za-z][\w.-]{2,80}'
# 報告の頭のタスクの id。「A・B 続ける: …」のように並べて書いた形も読む
ROW_HEAD = re.compile(rf'^\s*(?:\[(?:タスク|台帳の行)\s*)?({_ROW_ID}(?:\s*[・、,]\s*{_ROW_ID})*)\]?[\s:：]')
# 根拠の無い報告にスクリプトが付けるラベル (coord_report.UNVERIFIED_HEAD と、前の版の書き方)。この後ろが担当の書いた頭
UNVERIFIED_LABEL = re.compile(r'^\s*担当の\S{1,6}\s*\(確認していない\)[:：]\s*')
STATUS_TIME = re.compile(r'^\s*(?:\d{4}-)?(\d{1,2})[/-](\d{1,2})(?:\s+(\d{1,2}):(\d)([\dx]))?(?![\d/-])')


def report_rows(text, held):
    """報告の頭に id を書いたタスクのうち、担当が持つもの (held: {id: タスク})"""
    m = ROW_HEAD.match(UNVERIFIED_LABEL.sub('', str(text or '')))
    return [held[i] for i in re.split(r'\s*[・、,]\s*', m.group(1)) if i in held] if m else []


def newer_than_status(row, at):
    """まだ 1 度も報告を反映していないタスクに、時刻 at の報告を反映してよいか。持たせる前の報告と、今の文の頭の時刻より古い報告は反映しない
    (窓口が後から書いた今の文を、たまっていた古い報告で上書きしないため)。
    分の 1 の位をぼかした時刻は 9 分の側、日付だけならその日の終わり (足した日なら足した時刻) とみなす"""
    mover, at = row.get('mover') or {}, str(at or '')[:16]
    if at < max(str(mover.get(k) or '')[:16] for k in ('handed_at', 'reported_at')):
        return False
    m = STATUS_TIME.match(str(row.get('status') or ''))
    if not m or not re.match(r'\d{4}-\d\d-\d\d \d\d:\d\d', at):
        return True
    month, day = int(m.group(1)), int(m.group(2))
    clock = f'{int(m.group(3)):02d}:{m.group(4)}{m.group(5).replace("x", "9")}' if m.group(3) else '24:00'
    added = str(row.get('added_at') or '')[_MD_HM]
    if not m.group(3) and added[:5] == f'{month:02d}-{day:02d}':  # 足した日の日付だけの文は、足した時に書いた物とみなす (その日の終わりとみなすと、足した直後の最初の報告が捨てられる)
        clock = added[6:]
    head = f'{month:02d}-{day:02d} {clock}'
    if abs(month - int(at[5:7])) > 6:  # 年をまたいだ
        return month > int(at[5:7])
    return at[_MD_HM] >= head


REPORT_DATE = re.compile(r'(?<![\d/-])(?:(\d{4})[-/])?(1[0-2]|0?[1-9])[-/](3[01]|[12]\d|0?[1-9])\s+([01]?\d|2[0-3]):([0-5]\d)(?!\d)')
REASON_FREE_S = 4 * 3600  # ここまでの先の時刻は、待つ理由が無くてもよい (coord_ledger_cmd と同じ)
OWNER_TIED_S = 24 * 3600  # 本人の依頼に結ばれたタスクを、担当が自分で先へ送れる長さ (coord_ledger_cmd.long_wait_error と同じ)


def _written_look(text, now_s):
    """報告に「次に見る」と書いた日時の (これから来る最も近い時刻か None, 使えない日時の書いたままの文か None)"""
    import coord_common
    import coord_lang
    text, times, unusable = str(text or ''), [], None
    before, after = coord_lang.pattern('next_look_before'), coord_lang.pattern('next_look_after')
    for m in REPORT_DATE.finditer(text):
        said = after.search(text[m.end():m.end() + 48])
        if not said and not before.search(text[max(0, m.start() - 48):m.start()]):
            continue
        year, month, day, hour, minute = m.groups()
        try:
            at = time.mktime(time.strptime(f'{year}-{month}-{day} {hour}:{minute}', '%Y-%m-%d %H:%M')) if year else coord_common.near_year_s(month, day, hour, minute, now_s)
        except ValueError:
            at = 0
        if at > now_s:
            times.append(at)
        elif said:  # 過ぎた日時は済んだ話にも書くので、「…に見る」と続くときだけ
            unusable = m.group(0)
    return min(times, default=None), unusable


def _far_without_reason(text, at, now_s):
    """4 時間より先なのに、待つ相手 (人・会議・たまるデータなど) も、入るのを待つ PR の番号も書いていないか"""
    import codehost
    import coord_item_checks
    import coord_lang
    return at - now_s > REASON_FREE_S and not (coord_item_checks.wait_reason_given(text)
                                               or coord_lang.pattern('wait_pr', pr=codehost.pr_mark()).search(str(text or '')))


def next_look(text, now_s, tied=False):
    """担当の報告に書いた「次に見る時刻」のうち、これから来る最も近い物 'YYYY-MM-DD HH:MM'。無ければ None。
    4 時間より先なのに何を待つかが書いていなければ None (_far_without_reason。今までどおり期限の通知を送る)。
    本人の依頼に結ばれたタスク (tied) は、24 時間より先へは送らない (それより待たせるかは本人が決める)"""
    at, _ = _written_look(text, now_s)
    if at is None or _far_without_reason(text, at, now_s):
        return None
    return _fmt(min(at, now_s + OWNER_TIED_S) if tied else at)


def unused_look(text, now_s):
    """報告に「次に見る」と書いたのに next_look が採らない日時があれば、書いた担当に返す 1 行。無ければ None"""
    import codehost
    at, unusable = _written_look(text, now_s)
    if at is not None:
        return (f'次に見る時刻 {_fmt(at)} は使われない ({REASON_FREE_S // 3600} 時間より先で、何を待つかを読めない)。'
                f'待つ相手 (人・担当の名前・会議・たまるデータ) か「{codehost.pr_mark()}<番号> が入る」を書いて残し直す') if _far_without_reason(text, at, now_s) else None
    return f'次に見る時刻 {unusable} は使われない (もう過ぎているか、無い日時)。先の時刻を書いて残し直す' if unusable else None


def absorb_row_reports(state, reports, seen, now_s=None, tied=()):
    """担当が自分の持つタスクの id で始めた進みの報告を、そのタスクの状態に転記する。ほかの報告が間にあっても、後ろのタスクの報告まで見る
    (そこで止めると、窓口がその報告を読むまで、担当が「続ける」と書いてもタスクの今の文が古いまま残る)。
    読んだ扱いにするのは、未読の先頭から続くタスクの報告だけ。ほかの報告から後ろは、転記したものも窓口が読む分として残す。
    どこまで見たかはタスクの mover.report_pos (報告の番号) に残し、同じ報告を 2 度転記しない。
    now_s があれば、報告に書いた次に見る時刻を、見直しの時刻にする。tied は本人の依頼に結ばれたタスクの id (next_look)
    返す: (転記した [(担当, タスクの id)], 新しい既読の位置, タスクを書き換えたか)"""
    done, new_seen, touched = [], dict(seen), False
    rows = {}
    for _, r in open_rows(state):
        m = r.get('mover') or {}
        if m.get('kind') == 'child':
            rows.setdefault(m.get('name'), {})[r['id']] = r
    for child, items in reports.items():
        first = pos = seen.get(child, 0)
        held = rows.get(child) or {}
        start = {i: (r.get('mover') or {}).get('report_pos') for i, r in held.items()}
        for n, rep in enumerate(items[first:], first):
            hit = report_rows(rep.get('text'), held)
            if hit and n == pos:
                pos += 1
            for row in hit:
                known = start[row['id']]
                if isinstance(known, int) and n < known <= len(items):
                    continue
                row.setdefault('mover', {})['report_pos'] = n + 1
                touched = True
                if not isinstance(known, int) and not newer_than_status(row, rep.get('at')):
                    continue
                text = ' '.join(str(rep.get('text') or '').split())
                row['status'] = f"{str(rep.get('at'))[_MD_HM]} {child}: {text[:400]}"
                row['mover']['reported_at'] = rep.get('at')
                look = next_look(rep.get('text'), now_s, row['id'] in tied) if now_s else None
                if look:
                    row['revisit_at'] = look
                done.append((child, row['id']))
        new_seen[child] = pos
    return done, new_seen, touched


def take_row_reports(state_path, actor, now_s=None):
    """まだ読んだ扱いでない報告を absorb_row_reports で state.json に書き写し、既読の位置を進める。監視 (1 分ごと) と coord.py reports の両方が呼ぶ。
    窓口が報告を読む側で呼ばずに既読の位置だけを進めると、監視が見る前に読まれたタスクの報告は、どこからも書き写されない。
    中央が使えなければ LedgerUnavailable を投げ、既読の位置も動かさない"""
    import coord_common
    import coord_requests
    import ledger_central
    from coord_common import file_lock, read_json, write_json_atomic
    with file_lock(state_path):
        state = read_json(state_path, {})
        seen = read_json(coord_common.REPORTS_READ, {})
        reports = {name: coord_common.read_reports(name) for name in seen.keys() | set(coord_common.unread_reports())}
        _, new_seen, touched = absorb_row_reports(state, reports, seen, now_s=now_s or time.time(), tied=coord_requests.tied_rows(os.path.dirname(state_path)))
        if touched:
            for line in ledger_central.write_state(state_path, state, actor, write_json_atomic, read_json):
                print('ledger store:', line, flush=True)
        if any(n != seen.get(c, 0) for c, n in new_seen.items()):
            write_json_atomic(coord_common.REPORTS_READ, new_seen)
    return state


GONE_HAND_S = 30 * 60  # セッションが無くなってからこれだけたったら、持ち物を窓口へ移す (起動し直しの間は移さない)


def hand_to_coord(state_path, child, why, now_s=None):
    """進める人が消えた担当の作業の記録のタスクを窓口へ移し、移したタスクの id を返す。
    担当の worktree が閉じる処理 (child archive のタスクの引き継ぎ) を通らずに消えると、その担当宛ての依頼・通知・点検がどこにも届かなくなる"""
    from coord_common import file_lock, read_json, write_json_atomic
    now_s = now_s or time.time()
    mover = {'kind': 'coord', 'at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), 'handed_from': child, 'why': why}
    ids = []
    with file_lock(state_path):
        state = read_json(state_path, None)
        if isinstance(state, dict):
            for r in rows_of_child(state, child):
                r['mover'] = dict(mover)
                r['revisit_at'] = default_revisit(mover, now_s) or r.get('revisit_at')
                ids.append(r['id'])
            if ids:
                write_json_atomic(state_path, state)
    return ids
