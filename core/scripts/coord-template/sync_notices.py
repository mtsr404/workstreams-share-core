"""毎分の回で窓口へ通知する内容を決める関数 (…_notification)。監視の共通のエントリーポイント sync_live からも sync_live.<名前> で引ける"""
import sys as _sys
if 'sync_live' not in _sys.modules:  # 先にこちらが読まれたときは、エントリーポイントの sync_live を読み、sync_live が末尾で読み込むものをこの名前に置く (読み込みが回らないように)
    _sys.modules.pop(__name__, None)
    import sync_live  # noqa: F401,E402
import glob, json, os, re, subprocess, sys, threading, time
import agent
import layers
import machine
import runtime
import coord_decisions
import coord_flow
import coord_night
import coord_rejections
import coord_wake
import coord_compact
import coord_cut
import coord_events
import coord_stalled
import coord_movers
import coord_requests
import coord_chat
import coord_chat_flags
import coord_owner_words
import coord_route
import coord_common
import coord_trials
import sync_counts
from coord_common import (OWNER_ASK_NOT_STARTED, owner_ask_event, DEFER_REASON, TODO_WAITING, TODO_WAITING_DUE_S, AUDIT_READ, answers_pending, owner_work_due, close_candidates, ledger_due_rows, new_audit_rows, HERE, LIVE as OUT, OWNER_ASKS, file_lock, child_handles, inbox_messages)

import sync_live as _sync_live  # 差し替えられる名前 (テストが patch する) は、ここから引く


def _ask_kind():
    """担当が窓口へ答えを待つ質問を送るメッセージの種類の呼び名 (実行環境の言葉。無ければ「質問」)"""
    return runtime.word('ask_kind')


LEDGER_RENOTIFY_S = 3 * 3600  # 見直しの時刻が来た作業の記録を、片付くまで 3 時間ごとに通知し直す


LEDGER_NOTIFY_ROWS = 12


CLOSE_RENOTIFY_S = 6 * 3600  # 使わなくなった担当の候補を 6 時間ごとに通知する


AUDIT_INTERVAL_S = 3600  # 一覧に新しいチケットか本人のコメントがあれば、1 時間ごとに監査役へ通知する


OWNER_WORK_RENOTIFY_S = 1800  # 約束の時刻を過ぎた本人の作業・処理されない答えは、片付くまで 30 分ごと (増えたらすぐ)




def auditor_name():
    try:
        return (_sync_live.load_config() or {}).get('auditor')
    except (OSError, ValueError):
        return None


def mentions_item(event, item):
    """担当の返し (件名・本文) がチケットの id か、題の頭 12 字を含むか"""
    text = f"{event.get('subject') or ''} {event.get('body') or ''}"
    title = re.sub(r'\s+', '', str(item.get('title') or ''))[:12]
    return bool(item.get('id') and item['id'] in text) or bool(title and title in re.sub(r'\s+', '', text))


def waits_on_open_owner_item_row(state, row):
    """タスクが、一覧に開いている本人のチケットの答えを待っているか (mover が owner:<チケット>)。
    答えが来れば窓口のスクリプトが待ちを外すので、見直しの時刻が過ぎても作業の記録の担当には動かせない"""
    mover = row.get('mover') if isinstance(row, dict) else None
    if not (isinstance(mover, dict) and mover.get('kind') == 'owner' and mover.get('name')):
        return False
    return any(isinstance(t, dict) and t.get('id') == mover['name'] for k in ('todo', coord_common.TODO_WAITING) for t in state.get(k) or [])


def open_item_ids(state):
    """一覧に開いている本人のチケットの id (答えを待つ間の列も含む)"""
    return {t['id'] for k in ('todo', coord_common.TODO_WAITING) for t in state.get(k) or []
            if isinstance(t, dict) and t.get('id') and t.get('status', 'open') == 'open'}


ID_TOKEN = re.compile(r'[A-Za-z0-9][\w-]*', re.A)


def child_row_waits_on_open_item(state, row, open_ids=None, prs=None):
    """担当のタスクが答えを待っている、一覧に開いている本人のチケットの id。待っていなければ None。次のどれかで当てる:
    - タスクの今 (status。担当の「<id> 続ける: …」が入る) が名指ししている
    - 名指ししたチケットは置き換えで閉じたが、後の案が開いている (今の文の id は書き換わらない)
    - 本人の番のチケット (todo) が、task か ledger_row の欄でこのタスクに結ばれている。
      ただし、待つと書いた PR (prs: row_pr_states の形) が全部閉じたタスクは、次の作業が始められるので待ちとみなさない
    答えが来れば受け渡しの文が担当を起こすので、開いている間に見直しの期限を送っても、担当は起きて「続ける」と書くだけ。
    チケットとタスクの残りの作業が別の話のこともあるので、送らないタスクも窓口の ledger due には理由を添えて出す"""
    mover = row.get('mover') if isinstance(row, dict) else None
    if not (isinstance(mover, dict) and mover.get('kind') == 'child'):
        return None
    ids = open_item_ids(state) if open_ids is None else open_ids
    if not ids:
        return None
    kids = {c.get('key') for c in state.get('children') or [] if isinstance(c, dict)} | {mover.get('name')}
    replaced = coord_common.replaced_items(state)
    for word in dict.fromkeys(ID_TOKEN.findall(str(row.get('status') or ''))):
        if word in kids:  # 今の文の頭には担当の名前が入る。担当と同じ名前のチケットの話ではない
            continue
        hit = next((i for i in coord_common.item_versions(word, replaced) if i in ids), None)
        if hit:
            return hit
    if prs and not any(is_open for is_open, _ in prs.values()):
        return None
    return next((t['id'] for t in state.get('todo') or [] if isinstance(t, dict) and t.get('id') in ids
                 and row.get('id') in (coord_common.item_task(t, kids), t.get('ledger_row'))), None)


def waits_on_pr_text(text):
    """今の文が、PR が入るのを待つと書いているか (「#12 が入ったら」「#12 の取り込み待ち」)。番号が出るだけの文は、担当が自分で直している PR のこともあるので待ちとみなさない"""
    return bool(re.search(coord_common.pr_num(2, 5) + r'(?!\d)[^。#]{0,30}?(?:(?:OPEN|開いている|開いたまま)。\s*)?'
                          r'(?:入ったら|入ってから|入った(?:日|後)|入る(?:のを待|まで|$|\s*/)|入り待ち|(?:マージ|取り込み)(?:待ち|を待|の後))', text))


TURN_RENOTIFY_S = 24 * 3600  # 順番を待つタスクは、PR が動かなくても 24 時間に 1 回は送る (順番のほかに作業が残るタスクを、止まったまま見落とさない)
WAITS_ON_TURN = re.compile(r'順番(?:の(?:通知|声)|待ち|を待|が来(?:た|る|たら))')


def waits_on_turn_text(text):
    """今の文が、PR を入れる順番を待つと書いているか (「#12 は順番待ち」「順番の通知が来た時に入れる」)。順番が来れば監視が担当へ通知する (coord_ask_gates.turns_come)"""
    return bool(WAITS_ON_TURN.search(text))


def own_prs(refs, child, state):
    """refs のうち、担当 child の PR (タスクの記録から引く)。順番を待つ文には前に並ぶほかの担当の PR も出るが、それが動いても順番の通知が来るまで担当のすることは無い"""
    import coord_ask_gates
    kids = {c.get('key') for c in state.get('children') or [] if isinstance(c, dict)} | {child}
    return [r for r in refs if '#' not in str(r).lstrip('#') and coord_ask_gates.ledger_child(str(r).lstrip('#'), state, kids) == child]


def row_pr_states(state, row, pr=None):
    """担当のタスクが待つ PR の今の状態 {PR: (開いているか, 状態のフラグ)}。欄 pr と、今の文が PR か PR を入れる順番を待つと書いていれば文に出る PR の全部。
    待つ PR が無い・どれかが読めなければ None"""
    mover = row.get('mover') if isinstance(row, dict) else None
    if not (isinstance(mover, dict) and mover.get('kind') == 'child'):
        return None
    pr = pr or coord_common.pr_state
    text = str(row.get('status') or '')
    refs = [row['pr']] if row.get('pr') else []
    turn = waits_on_turn_text(text)
    if turn or waits_on_pr_text(text):
        home = next((c.get('repo') or '' for c in state.get('children') or [] if isinstance(c, dict) and c.get('key') == mover.get('name')), '')
        refs += coord_common.text_pr_refs(text, home, pr, urls=turn)  # 順番を待つ文は、PR を URL だけで書くことがある
        if turn and not waits_on_pr_text(text):
            refs = own_prs(refs, mover.get('name'), state) or refs
    out = {}
    for ref in refs:
        p = pr(ref)
        if not isinstance(p, dict):
            return None
        out[str(ref).lstrip('#')] = (p.get('state') == 'open', '|'.join(str(p.get(k) or '') for k in ('state', 'merged_at', 'base')))
    return out or None


def prs_unmoved(now, sent):
    """待つ PR が、前に送った時 (sent: {PR: フラグ}) から動いていないか。開いている PR が無ければ、待つ物は無いので False (閉じた PR では止めない)。
    前に無かった PR は、開いていれば動いたとみなし、閉じていれば経緯として書いただけなので見ない"""
    if not isinstance(sent, dict) or not any(is_open for is_open, _ in now.values()):
        return False
    return all(sent.get(ref) == sig for ref, (is_open, sig) in now.items() if is_open or ref in sent)


def due_notifications(state, notified, now_s, now_str, pr=None):
    """時刻が来た点検とタスクから、窓口へ送る (件名, 本文) を返す。notified を更新する。pr は PR の状態を引く関数 (試しで差し替える)"""
    out = []
    for c in state.get('scheduled_checks') or []:
        if not c.get('done') and c['due'] <= now_str and c['id'] not in notified.setdefault('checks', []):
            notified['checks'].append(c['id'])
            if c.get('owner') and c.get('owner') == _sync_live.auditor_name():
                continue  # 監査役の点検は、監査役のエージェントが止まる前の処理で監査役に渡る。窓口のまとめに載せない
            out.append((f"CHECK {c['id']}", f"{c['due']} 担当 {c['owner']}: {c['what']}\n済んだら coord.py check done {c['id']}"))
    rows = ledger_due_rows(state, now_str)
    rows = [(sec, r) for sec, r in rows if sec != OWNER_ASKS and not waits_on_open_owner_item_row(state, r)]
    # 担当のタスクは、開いたチケットの答え待ちなら送らず、待つ PR が開いていれば前に送った時からどれかが動いたときだけ送る (順番を待つタスクは 24 時間に 1 回も送る)
    open_ids = open_item_ids(state)
    sent_pr = notified.setdefault('ledger_pr', {})
    sent_pr_at = notified.setdefault('ledger_pr_at', {})  # 最後に送った時刻
    pr_now = {}
    kept = []
    for sec, r in rows:
        if coord_movers.status_says_done(r):
            continue  # 担当は済んだと返した。担当へ送り直さず、窓口の側の MOVER-DUE の「済んだと返した」で、確認して閉じる
        if (r.get('mover') or {}).get('kind') == 'child' and coord_movers.just_reported(r, now_s):
            continue
        prs = row_pr_states(state, r, pr)
        if child_row_waits_on_open_item(state, r, open_ids, prs):
            continue
        if prs is not None:
            day_passed = waits_on_turn_text(str(r.get('status') or '')) and now_s - sent_pr_at.get(r['id'], 0) >= TURN_RENOTIFY_S
            if prs_unmoved(prs, sent_pr.get(r['id'])) and not day_passed:
                continue
            pr_now[r['id']] = {ref: sig for ref, (_, sig) in prs.items()}
        kept.append((sec, r))
    rows = kept
    # 本人の指摘の追跡は、まだのタスク (30 分を超えたもの) を古い順に出し、作業中のタスクは件数だけにする。
    # 受けるのは作業の記録の担当 (STEWARD_SUBJECTS)。いなければ窓口
    stale, working = owner_asks_due(state, now_s, now_str)
    if (stale or working) and now_s - notified.get('owner_asks_s', 0) >= LEDGER_RENOTIFY_S:
        notified['owner_asks_s'] = now_s
        lines = [f"{r['id']} ({r.get('added_at')} から): {str(r.get('what'))[:60]} (元: {r.get('from')})" for r in stale[:LEDGER_NOTIFY_ROWS]]
        tail = f"\nほかに作業中で見直しの時刻を過ぎたタスク {len(working)} 件 (coord.py asks)" if working else ''
        out.append((f'OWNER-ASK-DUE まだ {len(stale)} 件・作業中 {len(working)} 件', '\n'.join(lines) + tail + '\n'
                    f'本人の指摘に、答えも作業もまだ出ていないタスクが古い順に上。埋める作業を{layers.child_word()}へ返すか、入るかを一覧で聞いて、'
                    f'coord.py ledger done <id> --note … --verified "<何で確認したか>" で閉じる (チケットの id か「{layers.child_word()}へ返した」「本人に答えた」)。作業中なら ledger set --status --revisit で次の時刻を決める'))
    # タスクの持ち主ごとに送り分ける: 担当のタスクはその担当へ、窓口のタスクは窓口へ、それ以外 (人・出来事・進める人なし) は作業の記録の担当へ
    groups = {}
    for sec, r in rows:
        mover = r.get('mover') if isinstance(r.get('mover'), dict) else {}
        if mover.get('kind') == 'child' and mover.get('name'):
            key = ('child', mover['name'])
        elif mover.get('kind') in ('coord', 'owner'):
            key = ('coord', '')  # 閉じた本人のチケットを待つタスクも窓口が次を決める (開いたチケットを待つタスクは上で外した)
        else:
            key = ('steward', '')
        groups.setdefault(key, []).append((sec, r))
    for (kind, name), due in sorted(groups.items()):
        stamp = {'steward': 'ledger_s', 'coord': 'ledger_coord_s'}.get(kind) or f'ledger_child_s:{name}'
        # カードの wait-until に先の時刻を書いた担当で、持つタスクがこの 1 つだけなら、その待ちはこのタスクの物なので 1 日 1 回にする
        # (2 つ以上持つ担当のカードの待ちは、どのタスクの物か分からない。タスクごとの待ちは報告の「次は <日時>」で決まる)
        alone = kind == 'child' and waits_until_card_field(state, name, now_s) and len(coord_movers.rows_of_child(state, name)) == 1
        if now_s - notified.get(stamp, 0) < (TURN_RENOTIFY_S if alone else LEDGER_RENOTIFY_S):
            continue
        notified[stamp] = now_s
        sent_pr.update({r['id']: pr_now[r['id']] for _, r in due if r['id'] in pr_now})
        sent_pr_at.update({r['id']: now_s for _, r in due if r['id'] in pr_now})
        lines = [f"[{sec}] {r['id']} ({r.get('status')}): {str(r.get('what'))[:60]}" for sec, r in due[:LEDGER_NOTIFY_ROWS]]
        more = f'\nほか {len(due) - LEDGER_NOTIFY_ROWS} 件' if len(due) > LEDGER_NOTIFY_ROWS else ''
        subject = {'steward': f'LEDGER-DUE {len(due)} 件', 'coord': f'COORD-LEDGER-DUE {len(due)} 件'}.get(kind) or f'{coord_movers.DUE_SUBJECT} {name} {len(due)} 件'
        # 担当のローカルに coord.py は無いので、担当へは担当が打つコマンドで書く (coord.py ledger done と書いて探させる往復があった)
        how = (f"1 件ずつ、済んだら {layers.skill_path('scripts', 'coord-report')} \"<タスクの id> 済み: <何で済んだか>\"。"
               f"本人の判断が要るなら材料を揃えて質問で窓口へ、続けるなら次に何をいつするかを coord-report に書く (「次は <月/日 時:分> に見る」と書くと、その時刻まで通知しない。4 時間より先なら、何を待つかも書く)。"
               f"引き受けられないならタスクの id を書いて質問で窓口へ返す") if kind == 'child' else \
              '1 件ずつ、本人の判断が要るなら材料を揃えて一覧へ、済んだら coord.py ledger done、待つなら ledger set --revisit で次の時刻を決める (4 時間より先は --why に待つ理由)。全件は coord.py ledger due'
        out.append((subject, '\n'.join(lines) + more + '\n' + how))
    return out


def owner_work_notification(state, answers, notified, now_s, now_str):
    """約束の時刻を過ぎても一覧に無い本人の作業と、処理されないまま 10 分たった本人の答えを窓口へ通知する [(件名, 本文)]。"""
    out = []
    work = owner_work_due(state, now_str, _sync_live.read_json(_sync_live.LOWERED, {}), answers)
    keys = sorted(str(r['id']) for r, _ in work)
    if work and (keys != notified.get('owner_work_left') or now_s - notified.get('owner_work_s', 0) >= OWNER_WORK_RENOTIFY_S):
        notified['owner_work_left'], notified['owner_work_s'] = keys, now_s
        lines = [f"{r['id']}: {str(r.get('what'))[:60]} ({why})" for r, why in work[:LEDGER_NOTIFY_ROWS]]
        out.append((f'OWNER-WORK-DUE {len(work)} 件', '\n'.join(lines) + '\n本人の作業のタスクが、約束の時刻を過ぎても一覧に無い。todo add --ledger-row <タスクの id> で一覧に出すか、'
                    'ledger set <タスクの id> --show-at で約束の時刻を直す (本人に約束した時刻を黙って遅らせない)。済んだタスクは ledger done'))
    pend = answers_pending(answers, now_s)
    keys = [i for i, _ in pend]
    if pend and (keys != notified.get('answers_left') or now_s - notified.get('answers_s', 0) >= OWNER_WORK_RENOTIFY_S):
        notified['answers_left'], notified['answers_s'] = keys, now_s
        lines = [f"[{i}] {a.get('at')} {a.get('question_id')}: {' / '.join(a.get('choices') or [])} {coord_cut.cut(a.get('note'), 60, coord_cut.answer_how(i))}" for i, a in pend[:LEDGER_NOTIFY_ROWS]]
        out.append((f'ANSWER-PENDING-DUE {len(pend)} 件', '\n'.join(lines) + f'\n本人の答えが 10 分以上処理されていない。relay で{layers.child_word()}へ渡すか、窓口で片付けて coord.py answers done <番号>'))
    return out


OWNER_ASK_STALE_S = 1800


def owner_asks_due(state, now_s, now_str):
    """本人の指摘の追跡で通知するタスク: (まだのまま 30 分を超えたタスク (古い順), 作業中で見直しの時刻を過ぎたタスク)"""
    cutoff = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s - OWNER_ASK_STALE_S))
    rows = (state.get('ledger') or {}).get(OWNER_ASKS, [])
    stale = sorted((r for r in rows if str(r.get('status') or '').startswith(OWNER_ASK_NOT_STARTED) and str(r.get('added_at') or '') <= cutoff),
                   key=lambda r: str(r.get('added_at') or ''))
    working = [r for r in rows if not str(r.get('status') or '').startswith(OWNER_ASK_NOT_STARTED) and (not r.get('revisit_at') or r['revisit_at'] <= now_str)
               and not coord_movers.status_says_done(r)]  # 済んだと返したタスクは MOVER-DUE の閉じる候補に出す
    return stale, working


def inbox_by_child(config):
    """担当から窓口の inbox へ届いた連絡 {担当: [(「YYYY-MM-DD HH:MM」, 件名)]}。読めなければ {}"""
    messages, _ = inbox_messages(config, 500, timeout=60)
    names = child_handles(config)
    out = {}
    for m in messages or []:
        child = names.get(m.get('from_handle'))
        if child and m.get('to_handle') == runtime.run_handle(config.get('run_id')) and m.get('created_at'):
            out.setdefault(child, []).append((time.strftime('%Y-%m-%d %H:%M', time.localtime(coord_common.message_time_s(m))), m.get('subject')))
    return out


ASK_ADVANCE_POLL_S = 120


def advance_owner_asks(notified, now_s, inbox=inbox_by_child):
    """本人の指摘の追跡のまだのタスクを、出所のチケット・担当に後から起きたこと (本人の答え・担当へ渡した・担当の報告と連絡) で「作業中: …」に書き換える。
    書き換えたタスクの id を返す。状態を書き換えるだけで、消さない"""
    if now_s - notified.get('ask_advance_s', 0) < ASK_ADVANCE_POLL_S:
        return []
    notified['ask_advance_s'] = now_s
    state = _sync_live.read_json(_sync_live.STATE, {})
    pending = [r for r in (state.get('ledger') or {}).get(OWNER_ASKS, []) if str(r.get('status') or '').startswith(OWNER_ASK_NOT_STARTED)]
    if not pending:
        return []
    config = _sync_live.load_config() or {}
    items = {t.get('id'): t for k in ('todo', 'todo_drafts', 'questions', TODO_WAITING) for t in state.get(k, [])}
    reports = {c: _sync_live.read_reports(c) for c in config.get('children') or {}}
    messages = inbox(config)
    answers = _sync_live.read_json(_sync_live.ANSWERS, [])
    events = {r['id']: e for r in pending if (e := owner_ask_event(r, items, answers, reports, messages))}
    if not events:
        return []
    with file_lock(_sync_live.STATE):
        s = _sync_live.read_json(_sync_live.STATE, {})
        for r in (s.get('ledger') or {}).get(OWNER_ASKS, []):
            if r['id'] in events and str(r.get('status') or '').startswith(OWNER_ASK_NOT_STARTED):
                r['status'] = events[r['id']]
        _sync_live.write_state(s, 'sync_live:本人の指摘の進み')
    return sorted(events)


RULES_FLUSH_S = 2 * 3600


def stale_rule_children(state, live_children, now_str_cutoff):
    """2 時間たっても添えられていない決まりがある、作業中の担当 [担当]。待機中の担当は、次に窓口が送る文に添わるので再開させない"""
    out = []
    for r in state.get('pending_rules', []):
        if r.get('note'):  # 返事の要らない記録は、次の連絡に添わるまで置く
            continue
        if str(r.get('at') or '') > now_str_cutoff:
            continue
        for child in r.get('targets', []):
            if child not in r.get('delivered', []) and (live_children.get(child) or {}).get('working') and child not in out:
                out.append(child)
    return out


def flush_stale_rules(state, live_children, notified, now_s, send=None, save=None, wait=None):
    """窓口の連絡が 2 時間無い作業中の担当に、添えられていない決まりをまとめて 1 通で読ませる (sync_watches.send_rules。今の操作の後に届き、番を増やさない)。
    送れても送信キューに入っただけなら、まだ届いていない。毎分の回で積み足さないように、同じ担当へは 2 時間あける。
    送った時刻は送る前に save で書く (この後の処理が落ちて記録が消えると、次の回にまた送る)"""
    cutoff = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s - RULES_FLUSH_S))
    sent = {c: at for c, at in (notified.get('rules_flushed_s') or {}).items() if now_s - at < RULES_FLUSH_S}
    children = [c for c in stale_rule_children(state, live_children, cutoff) if c not in sent and not (wait or _sync_live.rules_can_wait)(c, now_s)]
    if not children:
        return []
    notified['rules_flushed_s'] = {**sent, **dict.fromkeys(children, now_s)}
    if save:
        save(notified)
    send = send or _sync_live.send_rules
    return [c for c in children if send(c)]


def waiting_notification(state, notified, now_s):
    """本人に見えない待ちに 2 時間以上あるチケットを窓口へ通知する。待ちに入れたまま忘れて、本人の決めることが消えないように"""
    cutoff = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s - TODO_WAITING_DUE_S))
    rows = [t for t in state.get(TODO_WAITING, []) if (t.get('waiting_since') or '') <= cutoff]
    if not rows or now_s - notified.get('waiting_s', 0) < LEDGER_RENOTIFY_S:
        return None
    notified['waiting_s'] = now_s
    lines = [f"{t['id']} ({t.get('waiting_since')} から): {str(t.get('title'))[:50]} / 待つもの: {str(t.get('waiting_reason'))[:60]}" for t in rows[:LEDGER_NOTIFY_ROWS]]
    return (f'TODO-WAITING-DUE {len(rows)} 件', '\n'.join(lines) + f'\n本人に見えない待ちのチケットが 2 時間たった。{layers.child_word()}の結果を確認、来ていれば本文 (題・決めること・説明・選択肢・図) をコメントに合わせて作り直し、答えを todo edit <id> --field reply で書いて一覧へ戻す (返事だけでは戻らない)。'
            '要らなくなったら todo close')


def layer_notices(state, notified, now_s):
    """レイヤーのアダプターが足す監視 (登録の並び DUE_NOTICES。製品の流れ・実行環境の運用に結び付いた通知) の [(通知, 受ける役, 置く所)]。
    どの関数も (state, notified, now_s) → (件名, 本文) か None。関数の属性 receiver に窓口の設定のキー (例 'auditor') を置くと、
    そのキーの担当が受ける (無い・送れなければ窓口)。属性 after にコアの監視の名前 (notify_due の並びの名前) を置くと、
    その監視のすぐ後ろに送る (無い・知らない名前なら、待ちの監視の後ろのレイヤーの通知の所)。1 つが落ちてもほかの監視は止めない"""
    out = []
    for kind in layers.KINDS:
        impl = layers.impl(kind)
        for fn in (getattr(impl, 'DUE_NOTICES', None) or ()) if impl else ():
            try:
                out.append((fn(state, notified, now_s), getattr(fn, 'receiver', None), getattr(fn, 'after', None)))
            except Exception as e:  # noqa: BLE001
                print('layer notice error', getattr(fn, '__name__', fn), e, flush=True)
    return out


def place_layer_notices(core, layered):
    """コアの監視の並び [(名前, 通知, 受ける担当)] に、レイヤーの通知 [(通知, 受ける担当, 置く所)] を入れた [(通知, 受ける担当)]。
    置く所がコアの名前なら、その名前の最後の通知のすぐ後ろ (同じ所は登録の順)。置く所が無い・その回の並びに無い名前なら、並びの中の名前 LAYER_NOTICES の所"""
    last = {name: i for i, (name, _, _) in enumerate(core)}
    out = []
    for i, (name, notice, to) in enumerate(core):
        if name != LAYER_NOTICES:
            out.append((notice, to))
        out += [(m, t) for m, t, after in layered if last.get(after) == i or (name == LAYER_NOTICES and after not in last)]
    return out


LAYER_NOTICES = 'layer_notices'  # コアの並びの中の、置く所を決めないレイヤーの通知を入れる所の名前


WAITING_RESULT_GRACE_S = 900  # 担当が返してから 15 分たっても待ちのままなら通知する


def waiting_result_notification(state, notified, now_s, events=None):
    """本人に見えない待ちのチケットの担当が、待ちに入った後に報告・質問を返していたら、2 時間を待たずに窓口へ通知する (件名, 本文)。
    同じ報告では 1 度だけ。担当が結果を通知 (実行環境の種類の名前は runtime.word('status_kind')) で返し本人の画面に開いただけでは、チケットは一覧に戻らない"""
    rows = state.get(TODO_WAITING) or []
    if not rows:
        return None
    if events is None:
        events = coord_events.load().values()
    cutoff = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s - WAITING_RESULT_GRACE_S))
    seen = notified.setdefault('waiting_result', {})
    lines = []
    for t in rows:
        child = t.get('child') or t.get('task')
        since = str(t.get('waiting_since') or '')
        back = [e for e in events if e.get('kind') in ('child_flag', 'child_ask') and e.get('child') == child
                and since < str(e.get('at') or '') <= cutoff]
        if not child or not back:
            continue
        # 返しの題がそのチケットの id か題を含むものだけ (別の件の返しで、同じチケットが 30 分ごとに繰り返し載らないように)
        back = [e for e in back if mentions_item(e, t)]
        if not back:
            continue
        last = max(back, key=lambda e: str(e.get('at')))
        if seen.get(t['id']) == last.get('id'):
            continue
        seen[t['id']] = last.get('id')
        lines.append(f"{t['id']} 「{str(t.get('title'))[:40]}」: 担当 {child} が {str(last.get('at'))[11:][:5]} に返した「{str(last.get('subject'))[:60]}」"
                     f" / 待つもの: {str(t.get('waiting_reason'))[:80]}")
    if not lines:
        return None
    return (f'WAITING-RESULT-BACK {len(lines)} 件', '\n'.join(lines) + '\n本人に見えない待ちのチケットの担当が、待ちに入った後に返している。'
            'その返しが待つものの結果なら、本文を本人の文に合わせて作り直し、答えを todo edit <id> --field reply で書いて一覧へ戻す '
            f"(担当が{runtime.word('owner_view_short')}に開いただけでは本人に届かない)。" f'別の件の返しなら、担当に待つものの結果を {_ask_kind()} で送らせる。要らなくなったら todo close')


def stall_notification(notified, now_s, state=None, events=None, start=None):
    """決まった時刻 (coord_stalled.due_slot) に止まっているタスクの洗い出しを別のプロセスで流し (coord_stalled)、終わったら手を打っていないタスクを窓口へ通知する。
    手を打つまで 3 時間ごとに通知し直す。抜けを人の注意でなく仕組みで防ぐ"""
    done = notified.setdefault('stall_slots', [])
    slot = coord_stalled.due_slot(now_s, done)
    if slot:
        done.append(slot)
        del done[:-10]
        (start or start_stall_sweep)()
    sweep = _sync_live.read_json(coord_stalled.SWEEP, {})
    if not sweep:
        return None
    left = coord_stalled.unresolved(sweep, _sync_live.read_json(_sync_live.STATE, {}) if state is None else state,
                                    coord_events.load().values() if events is None else events)
    fresh = sweep.get('at') != notified.get('stall_seen_at')
    if not left or (not fresh and now_s - notified.get('stall_s', 0) < coord_stalled.RENOTIFY_S):
        notified['stall_seen_at'] = sweep.get('at')
        return None
    notified['stall_seen_at'] = sweep.get('at')
    notified['stall_s'] = now_s
    return (f'STALLED-ROWS {len(left)} 件', f"洗い出し {str(sweep.get('at'))[5:][:11]} (開いている {sweep.get('open_rows')} 件): 誰も動かしていないタスク\n"
            + '\n'.join(coord_stalled.lines(left)) + '\n' + coord_stalled.HANDLE)


WORDS_COLLECT_EVERY_S = 600


def collect_owner_words(notified, now_s, collect=None):
    """本人の発言を 10 分ごとに記録へ足す (さかのぼりは監査役が手の空いたときに coord.py words trace)"""
    if now_s - notified.get('words_s', 0) < WORDS_COLLECT_EVERY_S:
        return None
    notified['words_s'] = now_s
    try:
        (collect or coord_owner_words.collect)()
        if collect is None:
            coord_owner_words.mark_duplicates()  # 引き継いだセッションのコピーにある同じ発言を重複と記録する
            coord_owner_words.follow_routed()  # 渡した先 (チケット・タスク・PR) が閉じたか、48 時間止まっていないかを見る
    except Exception as e:  # noqa: BLE001  集められなくても監視は止めない
        print('owner words error', e, flush=True)
    return None


MOVER_REMIND_EVERY_S = 600


def mover_notification(state, notified, now_s, remind=None):
    """担当が持つタスクの見直しの時刻が来たら、窓口を通さず担当へ送り直す (coord.py ledger remind)。
    2 回送り直しても動かないタスクと、動かす人の無いタスクは窓口へ (3 時間に 1 回)"""
    if now_s - notified.get('mover_remind_s', 0) >= MOVER_REMIND_EVERY_S:
        notified['mover_remind_s'] = now_s
        due = [r for _, r in coord_movers.open_rows(state) if (r.get('mover') or {}).get('kind') == 'child'
               and coord_movers.overdue([r], now_s) and int(r['mover'].get('reminded') or 0) < coord_movers.REMIND_LIMIT]
        said = coord_movers.children_said({r['mover']['name'] for r in due}, _sync_live.DASH) if due else {}
        if any(not coord_movers.answered(r, said[r['mover']['name']]) for r in due):
            (remind or (lambda: subprocess.run([sys.executable, os.path.join(HERE, 'coord.py'), 'ledger', 'remind'], capture_output=True, text=True, timeout=300, cwd=HERE)))()
    if now_s - notified.get('mover_s', 0) < coord_stalled.RENOTIFY_S:
        return None  # 担当の報告と受付の記録を読むのは重いので、送る番でなければ読まない
    held = [r for _, r in coord_movers.open_rows(state) if (r.get('mover') or {}).get('kind') == 'child']
    said = coord_movers.children_said({r['mover']['name'] for r in held}, _sync_live.DASH)
    # 担当が「<タスクの id> 済み」と返したタスク。窓口が確認して閉じないと、開いたまま残る
    # その後に「続ける」と書いたか、窓口が今の文を書き直したタスクは候補にしない (見直しの通知のほうに出る)
    done = [(r, text) for r in held if (text := coord_movers.done_text(r, said[r['mover']['name']])) is not None]
    done_ids = {r['id'] for r, _ in done}
    stuck = [r for r in held if r['id'] not in done_ids and int(r['mover'].get('reminded') or 0) >= coord_movers.REMIND_LIMIT and coord_movers.overdue([r], now_s)]
    miss = coord_movers.missing(state)
    if not (stuck or miss or done):
        return None
    notified['mover_s'] = now_s
    lines = [f"動かない: {r['id']} (担当 {r['mover'].get('name')} に 2 回送り直した) {str(r.get('what'))[:50]}" for r in stuck[:15]]
    # 担当へは送り直さないので、ここに出なければ誰も閉じない。初めて出すタスクは報告の文を付け、同じ報告の 2 回目からは id だけを全件出す (同じ文を何度も読ませない)
    told = notified.get('close_told') or {}
    fresh = [(r, text) for r, text in done if told.get(r['id']) != text[:coord_movers.DONE_TEXT_MAX]]
    notified['close_told'] = {r['id']: text[:coord_movers.DONE_TEXT_MAX] for r, text in done}
    close, ask = coord_movers.close_candidate_lines(fresh, state, _sync_live.read_json(_sync_live.ANSWERS, []) if fresh else [])
    if close:
        lines += [f'閉じる候補 {len(close)} 件。{coord_movers.CLOSE_HOW}'] + ['- ' + x for x in close]
    if ask:
        lines += [f'質問への返事を確認する {len(ask)} 件。{coord_movers.ASK_HOW}'] + ['- ' + x for x in ask]
    if len(done) > len(fresh):
        new_ids = {r['id'] for r, _ in fresh}
        lines.append(f'前にも出した、済んだと返したタスク {len(done) - len(fresh)} 件 (報告の文と分け方は coord.py ledger due): ' + ' '.join(r['id'] for r, _ in done if r['id'] not in new_ids))
    if miss:
        lines.append(f"動かす人の無いタスク {len(miss)} 件: " + ' '.join(r['id'] for _, r in miss[:40]))
    return (f'MOVER-DUE 無し {len(miss)} 件・動かない {len(stuck)} 件・済んだと返した {len(done)} 件', '\n'.join(lines) + '\n'
            'タスクごとに coord.py ledger hand <タスクの id>... --to child:<担当> / owner:<一覧のチケットの id> / coord / event:<出来事> --revisit / person:<人> --revisit で持たせる '
            f'(担当なら{layers.scripts_word()}が送る。'
            '動かないタスクはほかの担当へ移すか、本人に聞くチケットにする)。済んでいれば ledger done、本人の保留なら on_hold へ')


def absorb_row_reports(notified, now_s):
    """担当の持つタスクの進みの報告を、窓口が読まなくてもタスクの状態に書き写す (1 分ごと)"""
    try:
        state = coord_movers.take_row_reports(_sync_live.STATE, 'sync_live:担当のタスクの報告', now_s)
        everyone = {os.path.basename(f)[:-6] for f in glob.glob(os.path.join(coord_common.REPORTS, '*.jsonl'))}
        coord_owner_words.close_said_done(state, {c: coord_common.read_reports(c) for c in everyone})  # 担当がタスクか報告で「w-… 済み」と返した発言を一覧でも片付ける
    except Exception as e:  # noqa: BLE001  取り込めなくても監視は止めない (窓口が今までどおり読む)
        print('row reports error', e, flush=True)
    return None


DECISION_REMINDED = os.path.join(_sync_live.DASH, 'decision-reminded.json')


def words_followup_hour():
    """本人の言葉の送り直しを流す時 (レイヤーの値 words_followup_hour。既定 13)"""
    return int(layers.value('words_followup_hour', 13))


def words_sample_weekday():
    """本人の言葉の抜き取りの点検を立てる曜日 (レイヤーの値 words_sample_weekday。0 が月曜。既定 0)"""
    return int(layers.value('words_sample_weekday', 0))


def auditor_check_adder(auditor, now_local):
    """監査役 auditor に、今の時刻を期限にした点検を立てる関数 (id, 何をするか) → 立てられたか。レイヤーの監視も同じ形で点検を立てる"""
    return lambda cid, what: subprocess.run(
        [sys.executable, os.path.join(HERE, 'coord.py'), 'check', 'add', '--id', cid, '--due', time.strftime('%Y-%m-%d %H:%M', now_local),
         '--owner', auditor, '--what', what], capture_output=True, text=True, timeout=60).returncode == 0


REQUEST_EVERY_S = 600
REQUEST_TELL_S = 3600
REQUEST_RETELL_S = 12 * 3600


def request_gap_notification(notified, now_s, report):
    """出典 → 要求 → タスク → 結果 の抜け (coord_requests.gaps) の通知 (件名, 本文) か None。窓口だけに出し、本人には出さない。
    新しく切れた所があるときだけ、1 時間に 1 通まで。直った所は外し、また切れたら通知する。
    分けていない出典は REQUEST-UNSORTED が通知するので、それだけでは出さない (数には入れる)"""
    kinds = [k for k in coord_requests.GAP_KINDS if k != 'words']
    keys = {f"{k}|{g['key']}" for k in kinds for g in report['gaps'][k]}
    told = set(notified.get('request_gaps') or [])
    fresh = keys - told
    if not fresh:
        notified['request_gaps'] = sorted(told & keys)
        return None
    if now_s - notified.get('request_gaps_s', 0) < REQUEST_TELL_S:
        return None
    notified['request_gaps'], notified['request_gaps_s'] = sorted(keys), now_s
    counts = ' / '.join(f"{coord_requests.GAP_TITLES[k]} {report['counts'][k]}" for k in coord_requests.GAP_KINDS)
    lines = [f"- [{coord_requests.GAP_TITLES[k]}] {g['key']} {g.get('what') or ''}".rstrip()
             for k in kinds for g in report['gaps'][k] if f"{k}|{g['key']}" in fresh]
    how = ' / '.join(f"{coord_requests.GAP_TITLES[k]}: {coord_requests.GAP_HOW[k]}" for k in kinds if any(x.startswith(k + '|') for x in fresh))
    return (f'REQUEST-GAPS 出典から結果までの切れた所 {len(keys)} 件 (新しく {len(fresh)} 件)',
            f'数: {counts}。新しく切れた所:\n' + '\n'.join(lines[:6]) + (f'\nほか {len(lines) - 6} 件' if len(lines) > 6 else '')
            + f'\n直し方: {how}。全部は coord.py request gaps。本人には出さない (窓口が結ぶか理由を書いて片付ける)')


def request_notifications(notified, now_s, refresh=None, state=None, gap_report=None):
    """本人の要求の監視 [(件名, 本文)]。窓口だけに出し、本人の一覧には出さない。
    付いていない言葉は 30 分で (新しい物があるときだけ、1 時間に 1 回まで)、止まっている所 (coord_requests.stalled) と閉じたチケットを待つタスクは 1 時間に 1 通にまとめる。同じ所は 12 時間に 1 回、同じ待ちは 1 回だけ。
    出典から結果までの抜け 7 つ (gap_report。無ければ refresh を差し替えていないときだけ coord_requests.gap_report) は、新しい抜けがあるときだけ 1 時間に 1 通"""
    if now_s - notified.get('request_s', 0) < REQUEST_EVERY_S:
        return []
    notified['request_s'] = now_s
    try:
        _, unsorted, stalled = (refresh or coord_requests.refresh)(now_s)
    except Exception as e:  # noqa: BLE001  見られなくても監視は止めない
        print('request error', e, flush=True)
        return []
    out = []
    told = set(notified.get('request_unsorted') or [])
    if {w['id'] for w in unsorted} - told and now_s - notified.get('request_unsorted_s', 0) >= REQUEST_TELL_S:
        notified['request_unsorted'], notified['request_unsorted_s'] = [w['id'] for w in unsorted], now_s
        out.append((f'REQUEST-UNSORTED 要求に付いていない本人の言葉 {len(unsorted)} 件',
                    'coord.py request todo で見て、新しい要求 (request new)・続き (request add)・応える物が無い (request none) のどれかを付ける。例: '
                    + ' / '.join(f"{w['id']}「{coord_cut.cut(w['text'], 40, coord_cut.word_how(w['id']))}」" for w in unsorted[-3:])))
    report_of = gap_report or (coord_requests.gap_report if refresh is None else None)
    if report_of is not None:
        try:
            gap = request_gap_notification(notified, now_s, report_of(now_s))
        except Exception as e:  # noqa: BLE001  数えられなくても監視は止めない
            print('request gaps error', e, flush=True)
            gap = None
        if gap:
            out.append(gap)
    key = lambda r, rid: f"{r['id']}|{rid}"  # noqa: E731
    last = {k: v for k, v in (notified.get('request_stalled') or {}).items() if any(key(r, rid) == k for r, rid, _ in stalled)}
    due = [(r, rid, why) for r, rid, why in stalled if now_s - last.get(key(r, rid), 0) >= REQUEST_RETELL_S]
    state = _sync_live.read_json(_sync_live.STATE, {}) if state is None else state
    waits = coord_requests.waits_on_closed(state)
    what = {r['id']: str(r.get('what') or '') for _, r in coord_movers.open_rows(state) if r.get('id')}
    woken = [(rid, item) for rid, item in waits if f'{rid}|{item}' not in (notified.get('request_waits') or [])]
    if not due and not woken:
        notified['request_stalled'] = last
        return out
    if now_s - notified.get('request_stalled_s', 0) < REQUEST_TELL_S:  # 1 時間に 1 通にまとめる
        return out
    notified['request_stalled_s'] = now_s
    notified['request_stalled'] = {**last, **{key(r, rid): now_s for r, rid, _ in due}}
    counts, made = notified.setdefault('request_stall_n', {}), notified.setdefault('request_stall_task', [])
    todo = 0
    for r, rid, why in due:  # 同じ所の通知が 2 回目になったら、通知でなくタスクにする (閉じるまで残る)。依頼ごとに 1 回・1 回の監視で 5 件まで (監視を詰まらせない)
        k = key(r, rid)
        counts[k] = counts.get(k, 0) + 1
        if counts[k] >= 2 and r['id'] not in made and todo < 5:
            todo += 1
            if coord_requests._run_coord(coord_requests.stall_task_args(r, why)):
                made.append(r['id'])
    notified['request_waits'] = [f'{rid}|{item}' for rid, item in waits]
    parts = [f"{r['id']}{' のタスク ' + rid if rid else ''} {(what.get(rid) or r['what'])[:40]}: {why}" for r, rid, why in due] + [f'タスク {rid}: 待っていたチケット {item} は閉じた' for rid, item in woken]
    _sync_live.write_json_atomic(coord_requests.STALLED_FILE, {'at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), 'lines': parts})
    out.append((f'REQUEST-STALLED 止まっている所 {len(parts)} 件',
                '担当を決めて進めさせるか、済んでいれば request done r-… --evidence で閉じる。全部は coord.py request stalled\n'
                + '\n'.join(f'- {x}' for x in parts[:6]) + (f'\nほか {len(parts) - 6} 件' if len(parts) > 6 else '')))
    return out


def request_daily_hour():
    """前日の要求の数を毎朝窓口へ出す時 (レイヤーの値 request_daily_hour。既定 9)"""
    return int(layers.value('request_daily_hour', 9))


def request_daily_notification(notified, now_s, data=None, words=None):
    """毎朝 request_daily_hour() 時に、前日の要求の数と本人の「どうなった」の数を窓口へ (件名, 本文)。1 日 1 回"""
    lt = time.localtime(now_s)
    today = time.strftime('%Y-%m-%d', lt)
    if lt.tm_hour < request_daily_hour() or notified.get('request_daily') == today:
        return None
    notified['request_daily'] = today
    end = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    c = coord_requests.daily_counts(end - 86400, end, data, words)
    if not any(c.values()):
        return None
    return (f"REQUEST-DAILY 開いた要求 {c['open']} 件・本人の「どうなった」{c['asked_again']} 回",
            f"前日 ({time.strftime('%m/%d', time.localtime(end - 86400))}) に増えた要求 {c['opened']} 件、済んだ要求 {c['done']} 件、今開いている要求 {c['open']} 件。"
            f"本人が進みや抜けを聞き直した回数 {c['asked_again']} 回")


def not_built_notification(notified, now_s, dash=None, state=None):
    """朝 request_daily_hour() 時に、前の日までに閉じた物のうち済んだかを読めない行を、窓口が分けるよう通知する。分ける行が無く、作らずに終えた物があれば、1 枚を出すよう通知する。
    分ける期限を過ぎたら、もう 1 回通知する (分けなかった行は 1 枚に載る)。(件名, 本文)。どちらも 1 日 1 回"""
    import coord_no_drop
    hour, today = request_daily_hour(), time.strftime('%Y-%m-%d', time.localtime(now_s))
    day = time.strftime('%Y-%m-%d', time.localtime(now_s - 86400))
    late = now_s >= coord_no_drop.deadline({'at': day}, hour)
    if time.localtime(now_s).tm_hour < hour or notified.get('not_built_late' if late else 'not_built') == today:
        return None
    notified['not_built_late' if late else 'not_built'] = today
    dash = dash or _sync_live.DASH
    state = _sync_live.read_json(_sync_live.STATE, {}) if state is None else state
    if coord_no_drop.sheet_made(dash, day, state):
        return None

    def steps(ids):
        import ledger_central
        try:
            return ledger_central.steps_list(dash, ids=ids)
        except ledger_central.LedgerUnavailable:
            return []  # 読めない続きは、本人の 1 枚に載せる側で数える
    got = coord_no_drop.sort_rows(dash, day, state, now_s, hour, steps)
    make = 'coord.py not-built --draft で 1 枚の下書きを作り、出力に出た todo publish <id> で本人の一覧に出す'
    if got['wait']:
        return (f"NOT-BUILT 済んだかを読めない {len(got['wait'])} 件を分ける", '\n'.join(coord_no_drop.triage_lines(got['wait']))
                + f'\n12 時間のうちに分けなかった物は、本人の 1 枚に載る。分け終えたら {make} (作らずに終えた物が 0 件なら、1 枚は作られない)')
    return (f"NOT-BUILT 作らずに終えた {len(got['shown'])} 件", make) if got['shown'] else None


def chat_question_notification(notified, now_s, data=None):
    """窓口が本人への返事を質問で終えたら、その質問を一覧に出すよう窓口へ通知する (件名, 本文)。返事は差し戻さない。同じ返事は 1 回だけ"""
    found = coord_chat.open_question(_sync_live.read_json(coord_chat.CHAT_FILE, {}) if data is None else data, now_s)
    if not found or notified.get('chat_question_at') == found[0]:
        return None
    notified['chat_question_at'] = found[0]
    return ('CHAT-QUESTION 返事が質問で終わった',
            f'{found[0][slice(11, 16)]} の本人への返事が質問で終わっている:「{found[1][-200:]}」。本人がチャットで答えなくて済むよう、この質問を一覧のチケットに出す。'
            '調査すれば分かることは調査して決める。もう一覧に出ているか、質問でなければ何もしない。チャットの返事は書き直さない')


def chat_flag_notification(now_s, path=None):
    """本人が差し戻しのボタンで押した件のうち、答え直し (coord.py chat-flag done) が無いまま 15 分たった件を、まとめて窓口へ通知し直す (件名, 本文)"""
    due = coord_chat_flags.due_renotify(now_s, path=path)
    if not due:
        return None
    if len(due) == 1:
        return coord_chat_flags.notice(due[0], again=True)
    bodies = [coord_chat_flags.notice(f, again=True)[1] for f in due]
    return (f"CHAT-FLAG-AGAIN 答え直していない差し戻し {len(due)} 件", '\n\n'.join(bodies))


CHAT_WAIT_TOLD_KEEP = 50


def chat_wait_notification(notified, now_s, data=None, flags_path=None):
    """本人の文に窓口の返事が無いまま 10 分たった組を窓口へ通知する (件名, 本文)。同じ組は 1 回だけ。本人が「返事が無い」を押した組は、押した通知が届いているので出さない"""
    data = _sync_live.read_json(coord_chat.CHAT_FILE, {}) if data is None else data
    told = notified.get('chat_wait_told') or []
    flagged = set(coord_chat_flags.view(path=flags_path)['chat'])
    found = coord_chat_flags.waiting_pairs(coord_chat.pairs(data)[:20], now_s, told=set(told), flagged=flagged)
    if not found:
        return None
    notified['chat_wait_told'] = (told + [p['at'] for p in found])[-CHAT_WAIT_TOLD_KEEP:]
    return coord_chat_flags.wait_notice(found, now_s)


def words_followup(state, config, notified, now_s, now_local=None, send=None, add_check=None):
    """本人の言葉の取りこぼし (毎日の送り直しと週 1 回の抜き取りを両方する)。
    毎日 words_followup_hour() 時を過ぎたら 1 回: 渡して 48 時間閉じていない発言を、担当へまとめて送り直す。担当の分からない分と、
    送り直して 1 日たっても閉じない分は、窓口への通知 (一覧に 1 チケットで出す) にする。
    毎週 words_sample_weekday() の曜日の words_followup_hour() 時を過ぎたら 1 回: 片付いたとした発言から 40 件を抜き取って確認する点検を監査役に立てる。返り値は窓口への通知か None"""
    now_local = now_local or time.localtime(now_s)
    if now_local.tm_hour < words_followup_hour():
        return None
    day = time.strftime('%Y-%m-%d', now_local)
    auditor = config.get('auditor')
    if now_local.tm_wday == words_sample_weekday() and notified.get('words-sample-day') != day and auditor:
        notified['words-sample-day'] = day
        add_check = add_check or auditor_check_adder(auditor, now_local)
        add_check(f'chk-words-sample-{day.replace("-", "")}',
                  f"本人の言葉の抜き取り (週 1 回{layers.note('words_followup_sample')}): owner-words-trace.json で state が handled の発言から 40 件を無作為に選び、"
                  f"経緯を知らない{agent.word('subagent', '下位のエージェント')}"
                  'に会話の記録・PR・作業の記録・答えで本当に片付いたかを確認させる。「40 件中 n 件が片付いていなかった」を '
                  '一覧のチケット (kind=action、題に件数) にし、片付いていなかった発言は words mark で open に戻して担当へ渡す。'
                  'あわせて state が open (残り) の発言を全部確認、実は答え済みだった数も数える'
                  + layers.note('words_followup_answered', ' (窓口がチャットで答えていたのに残りと判定されることがある)'))
    if notified.get('words-resend-day') == day:
        return None
    notified['words-resend-day'] = day
    try:
        trace = _sync_live.read_json(coord_owner_words.TRACE, {})
        words = {}
        for line in open(os.path.join(_sync_live.DASH, 'owner-words.jsonl'), encoding='utf-8', errors='replace'):
            try:
                w = json.loads(line)
            except ValueError:
                continue
            r = trace.get(w.get('id')) or {}
            # 担当へ送り直す文は全文 (記録で切れた長い発言は元から引く)
            words[w.get('id')] = coord_owner_words.full_text(w) if r.get('state') == 'stuck' and not r.get('resent_s') else w.get('text')
        rows = {r.get('id'): r for sec in (state.get('ledger') or {}).values() if isinstance(sec, list) for r in sec if isinstance(r, dict)}
        groups = coord_owner_words.stuck_resend_groups(trace, words, config.get('children') or {}, rows)
        overdue = coord_owner_words.overdue_after_resend(trace, now_s)
    except OSError as e:
        print('words followup error', e, flush=True)
        return None
    send = send or (lambda child, text: subprocess.run([sys.executable, os.path.join(HERE, 'coord.py'), 'send', child, '--queue', '--text', text],
                                                      capture_output=True, text=True, timeout=180).returncode == 0)
    sent = []
    for child, items in groups.items():
        if child and send(child, coord_owner_words.resend_text(items)):
            sent += [wid for wid, _, _ in items]
    if sent:
        coord_owner_words.mark_resent(sent, now_s)
    loose = groups.get(None) or []
    if loose:
        coord_owner_words.mark_resent([wid for wid, _, _ in loose], now_s)
    if overdue:
        coord_owner_words.mark_resent(overdue, now_s, field='listed_s')
    if not (loose or overdue):
        return None
    body = []
    if overdue:
        body.append(f'送り直して 1 日たっても閉じていない本人の言葉 {len(overdue)} 件。本人の一覧に 1 チケットで出す (題に件数、発言ごとに渡した先と止まっている理由): '
                    + ', '.join(overdue[:20]))
    if loose:
        body.append(f'渡して 48 時間閉じていないが、担当が分からない本人の言葉 {len(loose)} 件 (人・会議・PR に渡したもの)。窓口が本人に確認するか一覧に出す:\n'
                    + '\n'.join(f'- {wid} (渡した先 {ref}): {coord_cut.cut(text, 120, coord_cut.word_how(wid))}' for wid, text, ref in loose[:20]))
    return ('WORDS-FOLLOWUP 本人の言葉の取りこぼし', '\n'.join(body))


def remind_unmarked_decisions(state, notified, now_s, send=None):
    """渡してから 24 時間を過ぎても記録 (mark) の無い本人の決定を、担当へ直接届ける (1 時間ごとに見て、同じ決定は 12 時間に 1 度。手が空いたときに届ける)。
    定期チェックが監査役に件数を見せるだけだと、担当には届かず何日も残る"""
    if now_s - float(notified.get('decision-remind-at') or 0) < 3600:
        return None
    notified['decision-remind-at'] = now_s
    try:
        rows = _sync_live.read_json(os.path.join(_sync_live.DASH, coord_decisions.DECISIONS_FILE), [])
        reminded = _sync_live.read_json(_sync_live.DECISION_REMINDED, {})
        active = {c.get('key') for c in state.get('children') or []}
        send = send or (lambda child, text: subprocess.run([sys.executable, os.path.join(HERE, 'coord.py'), 'send', child, '--queue', '--text', text],
                                                          capture_output=True, text=True, timeout=180).returncode == 0)
        for child, due in coord_decisions.unmarked_reminders(rows, active, now_s, reminded).items():
            if send(child, coord_decisions.unmarked_reminder_text(due)):
                for r in due:
                    reminded[r['id']] = now_s
        _sync_live.write_json_atomic(_sync_live.DECISION_REMINDED, reminded)
    except Exception as e:  # noqa: BLE001  届けられなくても監視は止めない (定期チェックが監査役に見せる)
        print('decision remind error', e, flush=True)
    return None


ROUTE_LOCK = threading.Lock()  # 監視の 1 周とinbox のスレッドが、同じ質問を同時に出さない
INBOX_INTAKE_S = 20
INBOX_INTAKE_LIMIT = 200


def intake_inbox(seen, inbox=None, now_s=None):
    """inbox の新しい連絡だけを受付の記録に写し、すぐ振り分ける。写した件数。seen は見た id の集合 (呼ぶ側が持つ)。
    監視の 1 周 (100 秒ほど) を待たずに出すためのもの"""
    config = _sync_live.load_config() or {}
    if config.get('route', 'shadow') == 'off' or not config.get('run_id'):
        return 0

    def read():
        return (inbox or inbox_messages)(config, INBOX_INTAKE_LIMIT, None, 20)
    messages, reason = read()
    if reason or not messages:
        return 0
    try:
        coord_common.hold_asks(messages, config, now_s or time.time(), read=read, own=coord_flow.coordinator_handle(config['run_id']))
    except Exception as e:  # noqa: BLE001  保留の文を返せなくても、質問の記録と振り分けは続ける
        print('ask hold error', e, flush=True)
    to = runtime.run_handle(config['run_id'])
    new = [m for m in messages if m.get('id') and m['id'] not in seen and m.get('to_handle') == to]
    if not new:
        return 0
    added = coord_flow.record_inbox(new, config['run_id'], child_handles(config), config.get('auditor'), now_s=now_s, own=coord_flow.coordinator_handle(config['run_id']))
    seen.update(m['id'] for m in new)  # 写せてから見たことにする
    if added:
        shadow_routes({}, now_s or time.time(), wait=True)
    return len(added)


def inbox_intake_loop():
    seen = set()
    while True:
        try:
            intake_inbox(seen)
        except Exception as e:  # noqa: BLE001  読めない回は次の回に読む
            print('inbox intake error', e, flush=True)
        time.sleep(INBOX_INTAKE_S)


def order_turns():
    """本人の答えが済んだ PR の順番が来たら、担当へ通知する (担当を決められない PR だけ窓口へ)"""
    try:
        import coord_ask_gates
        coord_ask_gates.turns_come(_sync_live.send_to_child, _sync_live.notify_coordinator, note=_sync_live.note_to_child)
    except Exception as e:  # noqa: BLE001  通知できなくても監視は止めない
        print('order turns error', e, flush=True)
    return None


def shadow_routes(notified, now_s, wait=False):
    """振り分けを 1 つずつ流す。もう流れていれば、監視の 1 周は待たずに飛ばす (次の周で拾う)"""
    if not ROUTE_LOCK.acquire(blocking=wait):
        return None
    try:
        return _shadow_routes(notified, now_s)
    finally:
        ROUTE_LOCK.release()


def _shadow_routes(notified, now_s):
    """窓口の受け方: 新しい出来事 (担当の質問・通知) を 1 分ごとに振り分ける。config の route が
    live なら担当の質問を窓口のスクリプトが一覧に出し・止めた理由を担当へ返す (coord_route.act)。
    shadow (既定) は振り分けを記録するだけで、窓口が手で受ける (前のバージョンの窓口と同じ受け方。前のバージョンとの互換)。off なら何もしない"""
    try:
        mode = (_sync_live.load_config() or {}).get('route', 'shadow')
        if mode not in ('shadow', 'live'):
            return None
        state = _sync_live.read_json(_sync_live.STATE, {})
        act_fn = (lambda row: coord_route.act(row, _sync_live.read_json(_sync_live.STATE, {}), replied=coord_route.coordinator_replied)) if mode == 'live' else None
        coord_route.shadow_new(list(coord_events.load().values()), state, act_fn=act_fn)
    except Exception as e:  # noqa: BLE001  振り分けの記録が落ちても監視は止めない
        print('route shadow error', e, flush=True)
    return None


def start_stall_sweep():
    os.makedirs(os.path.join(_sync_live.DASH, 'night'), exist_ok=True)
    with open(os.path.join(_sync_live.DASH, 'night', 'stall-sweep.log'), 'a', encoding='utf-8') as log:
        log.write(f"\n== {time.strftime('%Y-%m-%d %H:%M:%S')} stalled run\n")
        log.flush()
        subprocess.Popen([sys.executable, os.path.join(HERE, 'coord.py'), 'stalled', 'run'], stdout=log, stderr=subprocess.STDOUT, cwd=HERE, start_new_session=True)




DRAFT_RENOTIFY_S = 3600  # 同じ下書きは 1 時間に 1 回まで


TRIAL_CHECK_S = 3600       # 試しの期限を見に行く間隔
TRIAL_RENOTIFY_S = 24 * 3600  # 一覧に出ていない期限の下書きを通知し直す間隔
TRIAL_NOTIFY_MAX = 3       # 通知し直す回数の上限 (越えたら夜の整理の範囲の外の件で拾う)


def _trial_in_hand(name, path, state, told_s):
    """通知した下書きを、別の id のチケットかタスクで受け持っているか。下書きの id か、通知した後に足した物の文にあるチェックの名前で見る"""
    ledger = state.get('ledger') or {}
    rows = [r for v in [*ledger.values(), *state.values()] if isinstance(v, list) for r in v if isinstance(r, dict)]
    told = time.strftime('%Y-%m-%d %H:%M', time.localtime(told_s))
    word = lambda s: re.compile(r'(?<![\w-])' + re.escape(s) + r'(?![\w-])', re.A)  # noqa: E731  日本語の字が続いても 1 語と読む
    by_id, by_name = word(coord_trials.item_id(path)), word(name)
    for r in rows:
        text = '\n'.join(str(r.get(k) or '') for k in ('what', 'from', 'needs', 'title', 'decide', 'why', 'checked'))
        if by_id.search(text) or (str(r.get('added_at') or r.get('drafted_at') or '')[:16] >= told and by_name.search(text)):
            return True
    return False


def trial_notification(state, notified, now_s, out_dir=None):
    """試しのチェックの期限が来た・残したチェックが弊害の許容幅を超えた、の下書きを作り、一覧に出ていなければ窓口へ通知する (件名, 本文)。
    下書きは coord-checkpoint の形で、窓口は todo add --from-child でそのまま出す (言い直さない)。下書きは PC 全体で 1 つで、
    最初に作った窓口だけが通知する"""
    if now_s - notified.get('trial_check_s', 0) < TRIAL_CHECK_S:
        return None
    notified['trial_check_s'] = now_s
    try:
        made = coord_trials.write_drafts(out_dir, owner=os.path.abspath(_sync_live.DASH))
    except Exception as e:  # noqa: BLE001  試しの記録が読めなくても監視は止めない
        print('trial drafts error', e, flush=True)
        return None
    # 一覧に足し済みか: 下書きの道かチケットの id (閉じた質問は夜の整理が from_child を外すので、id でも見る)
    rows_all = [t for v in state.values() if isinstance(v, list) for t in v if isinstance(t, dict)]
    taken = {t.get('from_child') for t in rows_all} | {t.get('id') for t in rows_all}
    sent = notified.setdefault('trial_sent', {})
    rows = []
    for name, path in made:
        path = os.path.abspath(path)
        times = sent.get(path) or []
        if path in taken or coord_trials.item_id(path) in taken or (times and _trial_in_hand(name, path, state, times[0])) or len(times) >= TRIAL_NOTIFY_MAX or (times and now_s - times[-1] < TRIAL_RENOTIFY_S):
            continue
        sent[path] = times + [now_s]
        rows.append((name, path))
    if not rows:
        return None
    lines = [f"coord.py todo add --id {coord_trials.item_id(path)} --from-child {path}" for _, path in rows]
    return (f'TRIAL-DUE {len(rows)} 件', '\n'.join(lines) + '\n試しのチェックの期限が来た (残したチェックは弊害の許容幅を超えた)。下書きを上のコマンドで取り込み、todo publish で出す。'
            '別の id のチケットで出すときは、受け持つタスクの what か from に上の --id の名前を書く (書いてあれば、もう通知しない)。'
            '同じ日の分をまとめた下書き (together-due) は、出す前に止めた記録を読み、正しく止めた数と間違って止めた数を数えて案を直す。記録の行の item がチケットの id。'
            '根拠の文書 (実測の表と止めた例) は下書きの evidence にある')


def draft_notification(state, notified, now_s):
    """下書きに置いたまま coord_common.draft_due_s() (値 draft_due_s) たって一覧に出ていないチケットを窓口へ通知する (件名, 本文)。「待つ理由: …」(10 字以上) を書いた下書きは鳴らさない。
    時刻の無い古い下書きは、監視が初めて見た時刻から数える"""
    seen = notified.setdefault('draft_seen', {})
    sent = notified.setdefault('draft_due_s', {})
    drafts = state.get('todo_drafts', [])
    ids = {t.get('id') for t in drafts}
    for key in [k for k in seen if k not in ids]:
        seen.pop(key)
        sent.pop(key, None)
    rows = []
    for t in drafts:
        since = t.get('revised_at') or t.get('drafted_at')
        start = time.mktime(time.strptime(since, '%Y-%m-%d %H:%M:%S')) if since else seen.setdefault(t['id'], now_s)
        if now_s - start < coord_common.draft_due_s() or DEFER_REASON.search(json.dumps(t, ensure_ascii=False)):
            continue
        if now_s - sent.get(t['id'], 0) < DRAFT_RENOTIFY_S:
            continue
        rows.append((t, int((now_s - start) // 60)))
    if not rows:
        return None
    for t, _ in rows:
        sent[t['id']] = now_s
    lines = [f"{t['id']} ({minutes} 分): {str(t.get('title'))[:60]}" for t, minutes in rows[:LEDGER_NOTIFY_ROWS]]
    return (f'DRAFT-DUE {len(rows)} 件', '\n'.join(lines) + f'\n下書きのまま {coord_common.draft_due_s() // 60} 分たち、本人に見えていない。todo publish で出すか、'
            '要らなければ todo close。待つなら下書きに「待つ理由: <何を待つか>」を書く')


CHILD_ASK_POLL_S = 300


CHILD_ASK_RENOTIFY_S = 3600  # 同じ質問は 1 時間に 1 回まで


INBOX_FAIL_LIMIT = 3  # 5 分ごとに読むので 15 分


def inbox_fail_notification(reason, notified):
    """inbox が 3 回 (15 分) 続けて読めなかったら、担当の質問の点検が動いていないと 1 回通知する。読めたら数え直す。"""
    if reason is None:
        notified.pop('inbox_fail_count', None)
        notified.pop('inbox_fail_notified', None)
        return None
    notified['inbox_fail_count'] = notified.get('inbox_fail_count', 0) + 1
    if notified['inbox_fail_count'] < INBOX_FAIL_LIMIT or notified.get('inbox_fail_notified'):
        return None
    notified['inbox_fail_notified'] = True
    return ('CHILD-ASK-CHECK-DOWN', f"{layers.child_word()}の質問の点検が動いていない: inbox が {notified['inbox_fail_count']} 回続けて読めない ({reason})。"
            f'このままだと返していない{layers.child_word()}の {_ask_kind()} が 0 件に見える。{runtime.cmd("inbox_full")} が動くかを確認する')


def child_ask_notification(rows, notified, now_s):
    """30 分を過ぎて片付いていない担当の質問 (件名, 本文)。同じ質問は 1 時間に 1 回まで"""
    sent = notified.setdefault('child_ask_due_s', {})
    rows = [r for r in rows or [] if now_s - sent.get(r['id'], 0) >= CHILD_ASK_RENOTIFY_S]
    if not rows:
        return None
    for r in rows:
        sent[r['id']] = now_s
    return (f'CHILD-ASK-DUE {len(rows)} 件', f'{layers.child_word()}の {_ask_kind()} に 30 分以上返していない (読んだだけでは片付かない):\n'
            + '\n'.join(coord_common.child_ask_lines(rows)))


REJECTIONS_DUE_S = 3 * 3600


REJECTIONS_DUE_MIN = 31  # 30 件を超えたときだけ


def rejections_notification(left, notified, now_s):
    """本人のコメントで、まだ差し戻しか分けていないものが溜まったら (件名, 本文)。3 時間に 1 回まで"""
    last = notified.get('rejections_due_s')
    if left < REJECTIONS_DUE_MIN or (last is not None and now_s - last < REJECTIONS_DUE_S):
        return None
    notified['rejections_due_s'] = now_s
    return (f'REJECTIONS-DUE {left} 件', f'本人のコメントで、差し戻しか・何を・理由をまだ分けていないものが {left} 件ある (統計のページの差し戻しの欄に出ない)。'
            f"coord.py rejections request の文をそのまま{agent.subagent_words()['how']}に渡し、返ってきた{agent.subagent_words()['id']}を coord.py rejections record で残す。"
            '無くなるまでまとめごとに繰り返す')


def child_idle_reuse_rule():
    """手の空いた担当に別の作業を回すかの、持ち主の決まりの文 (値 child_idle_reuse_rule。「。」で始める)。注 (値 child_idle_notification_note) を
    括弧の中に足す。無ければ空 (決まりを言わない)"""
    rule = str(layers.value('child_idle_reuse_rule') or '')
    return rule + layers.note('child_idle_notification') + ')' if rule else ''


def waits_on_open_owner_item(state, child):
    """担当が本人の一覧に開いたチケットを持ち、カードがその待ちを書いている (段階か今に「待ち」かチケットの id)。
    本人の答えを待っているだけの担当で、監査役が見ても「カードどおり」で終わる (通知すると監査役の利用枠を使うだけ)"""
    card = next((c for c in (state or {}).get('children') or [] if isinstance(c, dict) and c.get('key') == child), {})
    text = ' '.join(str(card.get(k) or '') for k in ('stage', 'now'))
    open_items = [i for k in ('todo', coord_common.TODO_WAITING) for i in (state or {}).get(k) or []
                  if isinstance(i, dict) and i.get('status', 'open') == 'open' and i.get('id')]
    if '待' in text and any(str(i['id']) in text for i in open_items):  # ほかの担当が出した本人のチケットの答えを待つ担当も同じ
        return True
    ids = [str(i['id']) for i in open_items if (i.get('child') or i.get('task')) == child]
    if not ids:
        return False
    return '待ち' in text or any(i in text for i in ids)


def waits_until_card_time(state, child, now_s):
    """カードの段階が「待ち」と先の日時 (時刻まで) を書いている。過ぎたら定期チェック (past_card_next) と、ここの通知が出る。
    時刻を待つ担当に、その時刻まで 2 時間ごとに通知が来て、監査役は「カードどおり」と返すだけだった"""
    card = next((c for c in (state or {}).get('children') or [] if isinstance(c, dict) and c.get('key') == child), {})
    stage = str(card.get('stage') or '')
    return '待ち' in stage and any(m.group(3) and coord_common.card_date_s(m, now_s) > now_s for m in coord_common.CARD_DATE.finditer(stage))


def waits_until_card_field(state, child, now_s):
    """カードの wait-until 欄 (coord-report card wait-until) に先の時刻を書いた担当"""
    card = next((c for c in (state or {}).get('children') or [] if isinstance(c, dict) and c.get('key') == child), {})
    until = coord_wake.wait_until(card)
    return bool(until) and coord_wake.until_s(until[0]) > now_s


MARKED_WAITING = '手が空いたので窓口のスクリプトが書いた'  # mark_idle_cards_waiting が書いた段階を見分ける文
MARKED_IDS = re.compile(r'待ち: チケット (\S+) の本人の答え')


def answered_mark(card, listed):
    """窓口のスクリプトが「待ち: チケット <id> の本人の答え」と書いたカードで、そのチケットが全部一覧から無くなっていれば、無くなった id の文。ほかは空。
    書いた後に消していなかったので、答えの出たチケットの「本人の答え待ち」がカードに残り続けた"""
    stage = str(card.get('stage') or '')
    m = MARKED_IDS.match(stage) if MARKED_WAITING in stage and card.get('phase') != 'done' else None
    return m.group(1) if m and not listed & set(m.group(1).split('・')) else ''


def mark_idle_cards_waiting(states, now_s, state_path=None):
    """手が空いて 30 分を過ぎ、自分の出したチケットが一覧に開いているのに、カードが待ちを書いていない担当の段階を
    「待ち: チケット <id> の本人の答え」に書き換える (相手が本人の答えしか無いので、窓口のスクリプトが書ける)。書き換えた担当の名前を返す。
    前に書いた待ちのチケットが一覧から無くなっていれば、待ちを外す"""
    idle = [k for k, st in states.items() if st.get('state') == '手が空いて待っている']
    path, done = state_path or _sync_live.STATE, []
    with file_lock(path):
        s = _sync_live.read_json(path, {})
        open_by = {}
        for i in s.get('todo') or []:
            if isinstance(i, dict) and i.get('status', 'open') == 'open' and i.get('id'):
                open_by.setdefault(i.get('child') or i.get('task'), []).append(str(i['id']))
        listed = {str(i.get('id')) for k in ('todo', coord_common.TODO_WAITING) for i in s.get(k) or [] if isinstance(i, dict) and i.get('status', 'open') == 'open'}
        for c in s.get('children') or []:
            k, ids = c.get('key'), open_by.get(c.get('key'))
            gone = answered_mark(c, listed)
            if gone:
                c['stage'], c['phase'] = f'チケット {gone} は一覧に無い (答えが出たか、下げた。窓口のスクリプトが書いた。今の段階は担当が書く)', 'working'
                done.append(k)
            if k not in idle or not ids or waits_on_open_owner_item(s, k):
                continue
            c['stage'], c['phase'] = f"待ち: チケット {'・'.join(ids[:3])} の本人の答え ({MARKED_WAITING}。作業を続けるなら担当が直す)", 'human_waiting'
            if k not in done:
                done.append(k)
        if done:
            s['updated_at'] = time.strftime('%Y-%m-%d %H:%M')
            _sync_live.write_json_atomic(path, s)
    return done


def child_idle_notification(states, open_asks, notified, now_s, state=None):
    """手が空いて 30 分を過ぎた担当 (件名, 本文)。同じ担当の同じ待ちは 1 回だけ。返していない質問がある担当は CHILD-ASK-DUE に任せる。
    本人の一覧のチケットの答えを待つとカードに書いた担当 (waits_on_open_owner_item) と、カードの段階・wait-until 欄か最後の本文の waiting: に書いた先の時刻を待つ担当は出さない"""
    sent = notified.setdefault('child_idle_due', {})
    asking = {r['child'] for r in open_asks or []}
    rows = []
    for child, st in sorted(states.items()):
        if st['state'] not in ('手が空いて待っている', '窓口の返事待ち') or child in asking:
            continue
        if state is not None and (waits_on_open_owner_item(state, child) or waits_until_card_time(state, child, now_s)):
            continue
        if coord_common.waiting_line_until_s(st.get('text'), now_s) or waits_until_card_field(state, child, now_s):
            continue  # 最後の本文の waiting: かカードの wait-until に書いた先の時刻まで待つ
        key = f"{child}:{int(st['since_s'] or 0)}"
        if sent.get(child) == key:
            continue
        sent[child] = key
        rows.append(f"{child} ({st['state']}、{int((now_s - st['since_s']) // 60)} 分): {' '.join(str(st['text']).split())[:80]}")
    if not rows:
        return None
    return (f'CHILD-IDLE-DUE {len(rows)} 人', f'手が空いて 30 分を過ぎた{layers.child_word()} (端末が取れない{layers.child_word()}は会話記録の最後から):\n' + '\n'.join(rows)
            # 手の空いた担当に別の作業を回すかは持ち主の運用 (値 child_idle_reuse_rule。注は値 child_idle_notification_note。決まりがあるときだけ足す)
            + f'\n終わった{layers.child_word()}は閉じる候補として窓口へ返す' + child_idle_reuse_rule()
            + f'。同じタスク・同じ PR の続きが止まっているときだけ進めさせ、待っているなら待つ理由を{layers.child_word()}のカードに書く。'
            '本人の判断が要るときだけ窓口へ 1 行で送る')


def watched_config(config):
    """再開させる・形の崩れ・並行のセッションを見る担当だけの config。窓口のスクリプトが口を出さない担当 (quiet_children) は外す (元の config は変えない)"""
    quiet = coord_common.quiet_children(config)
    return {**config, 'children': {k: v for k, v in (config.get('children') or {}).items() if k not in quiet}}


def queued_children(state, config):
    """順番の表に、まだ済んでいない PR がある担当 (PR を待つタスクから引く)"""
    import coord_ask_gates
    children = set((config or {}).get('children') or {})
    return {coord_ask_gates.ledger_child(coord_ask_gates.pr_number(r['pr']), state or {}, children) for r in coord_ask_gates.order_rows() if r.get('state') != 'done'} - {None, ''}


def wake_children(config, state, live_children, asks, now_s, send=None, notify=None, processes=None, ask=None, agents=None, ps=None):
    """手の空いた担当を外から再開させる (coord_wake.py)。窓口を通さず担当へ直接送り、2 回再開させても動かない担当だけ窓口へ 1 行で上げる。
    本人が「やめる」と決めた後に止めた担当は再開させず、カードの閉じ忘れを窓口へ 1 行で上げる (本人の言葉に止める語があり、開いた PR も順番待ちの PR も無いときだけ)。
    1 つの worktree に並行のセッションがあり、最後に話したもの以外が 30 分以上止まっていれば、再開させず窓口へ 1 行で上げる (PARALLEL-SESSION)。
    worktree の形の崩れ (既定のブランチ (main_branches) やマージ済みのブランチのまま手が空いている・孫の worktree ・セッションが 2 つ以上。製品の流れに固有の崩れはレイヤーの登録 WORKSPACE_SHAPE_CHECKS) も 1 行で上げる (WORKSPACE-SHAPE)。
    マージ済みのブランチのままだけは、残りの仕事のある担当へ直接送り、2 時間たっても直らないときに上げる。
    再開させたこと・上げたことは events に child_wake で残す。返す: (再開させた担当, 上げた担当)"""
    send = send or _sync_live.send_to_child
    notify = notify or _sync_live.notify_coordinator
    path = os.path.join(_sync_live.DASH, coord_wake.WAKE_STATE)
    seen = _sync_live.read_json(path, {})
    if ps is None:
        try:
            ps = runtime.worktree_ps(config)
        except (OSError, ValueError, subprocess.SubprocessError):
            ps = None
    wake, up, forgot = coord_wake.wake_due(config, state, _sync_live.read_json(_sync_live.ANSWERS, []), live_children, now_s, asks, seen=seen, processes=processes, ask=ask,
                                            has_pr=lambda child: coord_wake.has_open_pr(child, ps, now_s, seen, queued=queued_children(state, config)))
    for child, reason in wake:
        ok = send(child, 'CHILD-WAKE', coord_wake.wake_text(reason))
        coord_events.add('child_wake', now_s=now_s, child=child, verdict='wake', reason=reason, sent=bool(ok))
    for child, reason in up:
        notify(f'CHILD-WAKE-FAILED {child}', f'{child} を {coord_wake.WAKE_LIMIT} 回再開させても、待つ理由の無いまま止まっている ({reason})。{layers.child_word()}の{_sync_live.session_place()}を見るか、次の作業を送る')
        coord_events.add('child_wake', now_s=now_s, child=child, verdict='escalate', reason=reason)
    if agents is None and ps is not None:
        agents = coord_wake.worktree_agents(ps)

    def idle(child):
        panes = (agents or {}).get(child) or []
        return not (live_children or {}).get(child, {}).get('working') and not any(p['state'] in ('working', 'blocked', 'waiting') for p in panes)
    try:  # 本人の答え待ちに入った担当の会話を要約にする (起きた後の読み直しを減らす)
        compact_waiting_children(config, state, live_children, now_s, agents=agents, processes=processes)
    except Exception as e:  # noqa: BLE001  送れなくても再開させる・形の監視は止めない
        print('compact error', e, flush=True)
    closed = {c.get('key') for c in (state or {}).get('children') or [] if c.get('phase') == 'done'}
    direct = []
    shapes = coord_wake.shape_due(config, ps, now_s, seen, idle, closed=closed, has_work=coord_common.has_work(state or {}), direct=direct) if ps is not None else []
    for child, text in direct:
        ok = send(child, 'WORKSPACE-SHAPE', text)
        coord_events.add('child_wake', now_s=now_s, child=child, verdict='shape_direct', reason='マージ済みのブランチのまま', sent=bool(ok))
    for child, problems in shapes:
        notify(f'WORKSPACE-SHAPE {child}', f"{child} の worktree の形が崩れている: {'・'.join(problems)}。直す (ブランチを {coord_common.layer_value('BASE_BRANCH', None) or '作業の元のブランチ'} から切り直す・孫の worktree は窓口の子にする・セッションを 1 つにまとめる)")
        coord_events.add('child_wake', now_s=now_s, child=child, verdict='shape', reason='・'.join(problems))
    for child, sid, minutes in coord_wake.parallel_due(config, now_s, seen, agents=agents):
        notify(f'PARALLEL-SESSION {child}', f'{child} に並行のセッション「{sid}」があり {minutes} 分止まっている。1 つにまとめる (要るほうに引き継ぎ、もう片方の{_sync_live.session_place()}を閉じる)')
        coord_events.add('child_wake', now_s=now_s, child=child, verdict='parallel', reason=f'並行のセッション「{sid}」が {minutes} 分止まっている')
    for child in forgot:
        notify(f'CARD-CLOSE-FORGOTTEN {child}', f'{child} は本人の「やめる」の後に止めたと返したが、カードが閉じていない。カードを閉じる')
        coord_events.add('child_wake', now_s=now_s, child=child, verdict='forgot_close', reason=f'本人の決定が「やめる」で{layers.child_word()}は止めた')
    _sync_live.write_json_atomic(path, seen)
    return [c for c, _ in wake], [c for c, _ in up]


def compact_waiting_children(config, state, live_children, now_s, agents=None, send=None, events=None, processes=None, paths_of=None):
    """本人の答え待ちに入った担当に会話の要約のコマンドを送る (coord_compact.py)。送った・見送ったことは events に child_compact で残す。
    送った担当の名前を返す"""
    path = os.path.join(_sync_live.DASH, coord_compact.COMPACT_STATE)
    seen = _sync_live.read_json(path, {})
    if events is None:
        # 本人が担当のセッションで話した記録 (owner_child_chat) は直近 30 分だけ要る。events.jsonl は大きくなるので後ろだけ読む
        events = [r for r in coord_common.read_jsonl(os.path.join(_sync_live.DASH, 'events.jsonl'), tail_bytes=2 << 20) if r.get('kind') == 'owner_child_chat']
    due, skipped = coord_compact.compact_due(watched_config(config), state, live_children, now_s, seen, events=events, agents=agents, processes=processes,
                                             paths_of=paths_of or coord_compact.shared_paths_of(config))
    sent = []
    for child, mark, size in due:
        sid = (config.get('children') or {}).get(child)
        ok = bool(sid) and (send or (lambda s: coord_compact.send_compact(config, s)))(sid)
        if not ok:
            coord_compact.note_failed(seen, child)
        else:
            coord_compact.note_sent(seen, child, now_s)
        coord_events.add('child_compact', now_s=now_s, child=child, verdict='sent' if ok else 'failed', items=mark, context=size)
        if ok:
            sent.append(child)
    told = seen.setdefault('skipped', {})
    for child, why in skipped:
        key = f"{(seen['children'].get(child) or {}).get('mark') or '|'.join(coord_compact.open_item_ids(state, child))}|{why}"
        if told.get(child) != key:  # 同じ待ちの同じ理由の見送りは 1 回だけ残す
            told[child] = key
            coord_events.add('child_compact', now_s=now_s, child=child, verdict='skipped', reason=why)
    _sync_live.write_json_atomic(path, seen)
    return sent


def undelivered_notice(notice, child):
    """担当へ届かなかった通知を窓口へ回すときの (件名, 本文)。件名の頭で届かなかったことを示し、窓口が最初の 1 回で動けるようにする"""
    import sync_watches
    subject, body = notice
    why = sync_watches.SEND_WHY.pop(child, '')
    return (f'{child} に届かず: {subject}',
            f'{child} へ送れなかったので窓口へ回した。' + (f'理由: {why}。' if why else '')
            + f'理由が文の内容なら、直して送り直す。そうでなければ {child} の{runtime.word("session_place")}が動いているかを見て送り直すか、窓口が代わりに見る。\n\n{body}')


# 作業の記録と本人の要求の見直しの通知。窓口でなく作業の記録の担当 (config の ledger_steward) が受け、本人の判断が要る物だけを窓口へ送る
STEWARD_SUBJECTS = ('LEDGER-NEGLECT', 'LEDGER-POSTPONED', 'OWNER-ASK-DUE', 'COORD-LEDGER-DUE', 'MOVER-DUE', 'WAIT-LOOK',
                    'REQUEST-GAPS', 'REQUEST-STALLED', 'REQUEST-UNSORTED', 'ROWS-PR-MERGED', 'STALLED-ROWS')


def steward_receiver(subject, config):
    """件名 subject の通知を受ける作業の記録の担当。受けない通知か、担当がいなければ None (窓口が受ける)"""
    name = (config or {}).get('ledger_steward')
    return name if name and str(subject).startswith(STEWARD_SUBJECTS) and name in ((config or {}).get('children') or {}) else None


def steward_body(body):
    return (f'{body}\nあなた (作業の記録の担当) が 1 件ずつ片付ける。窓口への途中の報告は要らない。'
            f'本人の判断が要る物と、担当どうしで決められない物だけ、材料を揃えて {_ask_kind()} で窓口へ送る')


STEWARD_DIGEST_S = 1800  # 作業の記録の担当へは 30 分に 1 通へまとめる
STEWARD_DIGEST_TOTAL = 12000  # 1 通の長さの上限。超えた分は次の 1 通へ回す
# タスク・依頼の id で始まる行。id の前の「- 」「[区分] 」「済んだと返した: 」「ledger:」は飛ばす
ROW_LINE = re.compile(r'^\s*(?:-\s+)?(?:\[[^\]]*\]\s*)?(?:[^\s:：]{1,12}[:：]\s*)?([A-Za-z][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)+)(?=[\s:：(]|$)')


def steward_digest_path():
    return os.path.join(_sync_live.DASH, 'steward-digest.json')


def steward_digest_wait_s(now_s):
    """次のまとめが出るまでの秒数 (前に出してから 30 分たっていれば 0)"""
    return max(0, STEWARD_DIGEST_S - (now_s - float((_sync_live.read_json(steward_digest_path(), {}) or {}).get('last_sent_s') or 0)))


def steward_digest_text(items):
    """溜めた通知を 1 通の文に。同じタスク・依頼の行は最初の 1 回だけ載せ、ほかの通知にも出たときは通知の種類を行の終わりに足す。片付け方の文も同じものは 1 回"""
    parts, at, seen = [], {}, set()
    for it in items:
        kind, lines = it['subject'].split(' ')[0], []
        for line in str(it['body']).splitlines():
            m = ROW_LINE.match(line)
            if m and m.group(1) in at:
                place, n, kinds = at[m.group(1)]
                if kind not in kinds:
                    kinds.append(kind)
                    place[n] += f' (ほかの通知: {kind})'
            elif m:
                lines.append(line)
                at[m.group(1)] = (lines, len(lines) - 1, [kind])
            elif line.strip() and line not in seen:
                seen.add(line)
                lines.append(line)
        parts.append((f"[{it['at']}] {it['subject']}", lines))
    return '\n\n'.join('\n'.join([head] + lines) for head, lines in parts if lines)


def flush_steward_digest(now_s):
    """溜めた通知を 1 通にまとめて作業の記録の担当へ送る。30 分たっていなければ送らない。送れなければ、同じ 1 通を届かなかったと分かる件名で窓口へ。
    担当がいなくなっていれば 1 件ずつ窓口へ"""
    digest = _sync_live.read_json(steward_digest_path(), {}) or {}
    items = digest.get('items') or []
    if not items or steward_digest_wait_s(now_s):
        return None
    take = 1
    while take < len(items) and len(steward_digest_text(items[:take + 1])) <= STEWARD_DIGEST_TOTAL:
        take += 1
    subject = f"作業の記録のまとめ {take} 件: " + ' / '.join(sorted({it['subject'].split(' ')[0] for it in items[:take]}))
    name = steward_receiver(items[0]['subject'], _sync_live.load_config())
    if not name:
        for it in items[:take]:
            _sync_live.notify_coordinator(it['subject'], it['body'])
    else:
        body = steward_digest_text(items[:take])
        if not _sync_live.send_to_child(name, subject, steward_body(body)):
            _sync_live.notify_coordinator(*undelivered_notice((subject, body), name))
    _sync_live.write_json_atomic(steward_digest_path(), {'items': items[take:], 'last_sent_s': now_s})
    return subject


def deliver_to_steward(subject, body):
    """作業の記録の担当への通知を溜める (30 分に 1 通。flush_steward_digest が送る)。担当がいなければ窓口へ"""
    if not steward_receiver(subject, _sync_live.load_config()):
        return _sync_live.notify_coordinator(subject, body)
    digest = _sync_live.read_json(steward_digest_path(), {}) or {}
    digest.setdefault('items', []).append({'at': time.strftime('%H:%M'), 'subject': subject, 'body': body})
    _sync_live.write_json_atomic(steward_digest_path(), digest)
    return True


def deliver_to_steward_now(subject, body):
    """急ぎの通知 (2 回目の放置) を、溜めずに作業の記録の担当へ送る。担当がいなければ窓口へ、送れなければ届かなかったと分かる件名で窓口へ。送れたか"""
    name = steward_receiver(subject, _sync_live.load_config())
    if not name:
        return _sync_live.notify_coordinator(subject, body)
    if _sync_live.send_to_child(name, subject, steward_body(body)):
        return True
    return _sync_live.notify_coordinator(*undelivered_notice((subject, body), name))


def deliver_to_auditor(notice, auditor):
    """監査役・作業の記録の担当などの担当が受ける通知 (手が空いた担当・使用量・作業の記録の見直し) をその担当へ送る。送れなければ届かなかったと分かる件名で窓口へ"""
    if auditor and _sync_live.send_to_child(auditor, *notice):
        return
    _sync_live.notify_coordinator(*(undelivered_notice(notice, auditor) if auditor else notice))


def close_notification(state, live_children, notified, now_s):
    """閉じる候補がいれば、窓口へ送る (件名, 本文) を返す。notified を更新する"""
    if now_s - notified.get('close_s', 0) < CLOSE_RENOTIFY_S:
        return None
    import coord_idle_children
    names = close_candidates(state, live_children, now_s, *coord_idle_children.pr_facts())
    if not names:
        return None
    notified['close_s'] = now_s
    return f'CLOSE-DUE {len(names)} 件', f'使わなくなった{layers.child_word()}の候補: ' + ', '.join(names) + f'\ncoord.py audit で閉じてよいかを見て、閉じてよい{layers.child_word()}は本人に聞かずに retro して閉じ、閉じたら本人に通知する'


def patrol_material():
    """定期チェックの材料の数の組 (変わったかだけを見る)"""
    def lines(path):
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                return sum(1 for line in f if line.strip())
        except OSError:
            return 0
    # 監査役が自分で書くもの (監査の記録の by=auditor・監査役が出したチケット・監査役の報告) は数えない。数えると定期チェックのたびに材料が増え、次の定期チェックを自分で呼ぶ
    auditor = (_sync_live.load_config() or {}).get('auditor')
    state = _sync_live.read_json(_sync_live.STATE, {})
    reports = sum(lines(p) for p in glob.glob(os.path.join(_sync_live.DASH, 'reports', '*.jsonl')) if os.path.basename(p) != f'{auditor}.jsonl')
    owner_audit = sum(1 for r in coord_common.read_audit_log(path=os.path.join(_sync_live.DASH, 'audit-log.jsonl')) if r.get('by', 'owner') == 'owner')
    items = [t for t in (state.get('todo') or []) + (state.get('questions') or []) if not auditor or t.get('child') != auditor]
    return [lines(os.path.join(_sync_live.DASH, 'owner-words.jsonl')), len(_sync_live.read_json(_sync_live.ANSWERS, [])), owner_audit, reports, len(items)]


def patrol_notification(config, live_children, notified, now_s):
    """監査役の手が PATROL_IDLE_S 空いたら、定期チェックを頼む (件名, 本文)。PATROL_INTERVAL_S に 1 回まで
    (定期チェックを人の覚えに頼らず仕組みにする)"""
    auditor = config.get('auditor')
    live = (live_children or {}).get(auditor) or {}
    if not auditor or not live or live.get('working'):
        return None
    last = max(float(live.get('last_at_ms') or 0), float(live.get('direct_user_at_ms') or 0)) / 1000
    if not last or now_s - last < coord_common.PATROL_IDLE_S or now_s - notified.get('patrol_s', 0) < coord_common.PATROL_INTERVAL_S:
        return None
    # 前の定期チェックから材料 (本人の発言・本人の答え・監査の記録・担当の報告・一覧のチケット) が何も増えていなければ通知しない。
    # 何も変わらないまま定期チェックを再開させると、毎回空振りしてトークンを使う
    material = _sync_live.patrol_material()
    if material == notified.get('patrol_material'):
        return None
    notified['patrol_s'] = now_s
    notified['patrol_material'] = material
    coord = os.path.join(HERE, 'coord.py')
    return ('AUDIT-PATROL 定期チェック', f"手が {int((now_s - last) // 60)} 分空いている。目的は続けて良くすること。まず {coord} words trace で本人の発言を古い順にさかのぼり、"
            f'片付いた証拠の無い発言 (words で一覧) を、担当へ渡す (ledger add … --to child:<担当>)・本人に聞くチケットにする・窓口へ {_ask_kind()} で出す。'
            '片付いていたら words mark <id> --note "<何で>"。' + layers.note('patrol_notification', '本人の発言を記録して手の空いたときにさかのぼれば、抜けを防げる。') +
            f'残りが無ければ {coord} patrol を流し、「次に直す候補」の上から 1 つ、同じ差し戻しを減らす改善 (注意・自動化・作業の流れ・決まり) を決めて入れ、improve record で残す。止めるチェックを足すかは窓口のチェックの決まりに従う。窓口の判断が要るものは {_ask_kind()} で出す')


def improve_stall_notification(config, notified, now_s, rows=None, rejections=None):
    """本人の差し戻しが続いているのに、改善の記録が IMPROVE_STALL_S 無ければ窓口へ通知する (監査役が止まっても輪が止まらないように)"""
    if now_s - notified.get('improve_stall_s', 0) < coord_common.IMPROVE_STALL_S:
        return None
    rows = rows if rows is not None else coord_common.read_jsonl(os.path.join(_sync_live.DASH, 'improvements.jsonl'))
    rejections = rejections if rejections is not None else coord_rejections.owner_rejection_rows(coord_common.read_audit_log(path=os.path.join(_sync_live.DASH, 'audit-log.jsonl')))
    last_imp = max([coord_common._ts(r.get('at')) or 0 for r in rows] or [0])
    recent = [r for r in rejections if (coord_common._ts(r.get('at')) or 0) > max(last_imp, now_s - coord_common.IMPROVE_STALL_S)]
    if now_s - last_imp < coord_common.IMPROVE_STALL_S or not recent:
        return None
    notified['improve_stall_s'] = now_s
    hours = int((now_s - last_imp) // 3600) if last_imp else None
    return ('IMPROVE-STALL', f"本人の差し戻しが {len(recent)} 件あるのに、改善の記録が{f' {hours} 時間' if hours else 'まだ'}無い。監査役に coord.py patrol の候補から 1 つ入れさせる")


def audit_notification(state, answers, since, notified, now_s):
    """監査役へ送る (件名, 本文) を返す。新しいものが無ければ None"""
    if now_s - notified.get('audit_s', 0) < AUDIT_INTERVAL_S:
        return None
    items, comments = new_audit_rows(state, answers, since)
    if not items and not comments:
        return None
    notified['audit_s'] = now_s
    return f'AUDIT-DUE {len(items) + len(comments)} 件', f"一覧のチケット {len(items)} 件、本人のコメント {len(comments)} 件。{os.path.join(HERE, 'coord.py')} audit-items で読み、{'・'.join([layers.skill_path('references', 'auditor.md')] + layers.rule_files('auditor.md'))} の手順で見る"


MEM_RENOTIFY_S = 3600


def reclaim_candidates():
    """coord-resources で止めてよいコンテナのまとまり (止めない理由が無いもの) の数。読めなければ None"""
    try:
        return len(coord_common.stoppable_stacks())
    except Exception:  # noqa: BLE001  読めなければ鳴らさない
        return None


def memory_notification(usage, notified, now_s, candidates=reclaim_candidates):
    """コンテナのメモリが目安 (使用量の warn_ratio。coord_resources.warn_ratio。無ければ判定しない) を超え、reclaim で止めてよいまとまりが 1 本以上あるとき、1 時間に 1 回まで窓口へ (件名, 本文)。
    止めてよいまとまりが無ければ鳴らさない (窓口に打つ手が無い)。下がったら記録を消す。
    本人の画面にはバーを出さない (ヘッダーにいつも出す使用量の色だけが変わる)"""
    if not usage or usage.get('ratio') is None or usage.get('warn_ratio') is None or usage['ratio'] < usage['warn_ratio']:
        notified.pop('mem_high_ratio', None)  # 下がったら、次に超えたときはすぐ鳴らす
        return None
    if now_s - notified.get('mem_high_s', 0) < MEM_RENOTIFY_S:
        return None
    ratio = usage['ratio']
    # 止められるまとまりが 0 本なら窓口のまとめに載せない (窓口に打つ手が無い。まとめの通知を減らす)
    count = candidates()
    if not count:
        return None
    notified['mem_high_s'] = now_s
    notified['mem_high_ratio'] = ratio
    gib = lambda b: f"{(b or 0) / 2 ** 30:.1f}"  # noqa: E731
    name = machine.word('container')
    return (f"MEM-HIGH {name} のメモリ {round(ratio * 100)}%",
            f"{name} のメモリが {round(ratio * 100)}% ({gib(usage.get('used_bytes'))} / {gib(usage.get('total_bytes'))} GiB)。"
            + f"止めてよい{machine.word('container_group')}が {count} 本ある。"
            + f"coord-resources reclaim --need <GiB> で止めてよい{machine.word('container_group')}を確認する")


def notify_due(live_children=None):
    notified = _sync_live.read_json(_sync_live.DUE_NOTIFIED, {})
    before = json.dumps(notified, sort_keys=True)
    now_s, now_str = time.time(), time.strftime('%Y-%m-%d %H:%M')
    advance_owner_asks(notified, now_s)
    absorb_row_reports(notified, now_s)  # 担当の最新の報告を写してから、見直しの時刻の催促を作る (後にすると、済みと返した直後のタスクにも送る)
    state, answers, config = _sync_live.read_json(_sync_live.STATE, {}), _sync_live.read_json(_sync_live.ANSWERS, []), _sync_live.load_config() or {}
    auditor = config.get('auditor')
    try:
        flush_stale_rules(state, live_children or {}, notified, now_s, save=lambda n: _sync_live.write_json_atomic(_sync_live.DUE_NOTIFIED, n))
    except Exception as e:  # noqa: BLE001  決まりを送れなくても監視は止めない
        print('rules flush error', e, flush=True)
    # (通知, 受ける担当)。受ける担当が無いか送れなければ窓口へ。窓口は担当の連絡と本人の答えで手が埋まるので、
    # 作業の記録の見直しは作業の記録の担当、使わなくなった担当・一覧の監査・使用量・手の空いた担当は監査役、材料の読み直しは読む係が受ける
    # 担当が持つ点検は、その担当へ直に届ける (窓口を経由しない。窓口だけに鳴ると、担当へ回さず時刻を逃す)。
    # 予約は窓口の予定に置き、時刻にその担当を再開させる
    check_owner = {c.get('id'): c.get('owner') for c in state.get('scheduled_checks') or []}
    kids = set(config.get('children') or {})

    def receiver(m):
        if m[0].startswith('LEDGER-DUE'):
            return config.get('ledger_steward')
        if m[0].startswith('CHILD-LEDGER-DUE '):
            name = m[0].split(' ')[1]
            return name if name in kids else None  # 担当がもういなければ窓口へ
        if m[0].startswith('CHECK '):
            owner = check_owner.get(m[0][len('CHECK '):])
            return owner if owner in kids and owner != auditor else None
        return None
    # コアの監視の並び (名前, 通知, 受ける担当)。名前はレイヤーの通知の置く所 (登録の関数の after) に使う
    core = [('due_notifications', m, receiver(m)) for m in due_notifications(state, notified, now_s, now_str)]
    core += [('owner_work_notification', m, None) for m in owner_work_notification(state, answers, notified, now_s, now_str)]
    core += [('request_notifications', m, None) for m in sync_counts.take(_sync_live.DASH)]  # 要求の抜け・PR が入ったタスク。数えるのは別のプロセス
    core += [('wait_notifications', (subject, body), to if to in kids else None) for subject, body, to in wait_notifications(notified, now_s)]
    core += [('memory_notification', memory_notification(_sync_live.read_json(OUT, {}).get('containers'), notified, now_s), None),
             ('waiting_notification', waiting_notification(state, notified, now_s), None)]
    layered = [(m, config.get(to) if to else None, after) for m, to, after in _sync_live.layer_notices(state, notified, now_s)]
    core += [(LAYER_NOTICES, None, None),
             ('waiting_result_notification', waiting_result_notification(state, notified, now_s), None),
             ('stall_notification', stall_notification(notified, now_s, state), None),
             ('chat_question_notification', chat_question_notification(notified, now_s), None),
             ('chat_flag_notification', chat_flag_notification(now_s), None),
             ('chat_wait_notification', chat_wait_notification(notified, now_s), None),
             ('mover_notification', mover_notification(state, notified, now_s), None),
             ('request_daily_notification', request_daily_notification(notified, now_s), None),
             ('not_built_notification', not_built_notification(notified, now_s), None),
             ('shadow_routes', shadow_routes(notified, now_s), None),
             ('order_turns', order_turns(), None),
             ('remind_unmarked_decisions', remind_unmarked_decisions(state, notified, now_s), None),
             ('words_followup', words_followup(state, config, notified, now_s), None),
             ('close_notification', close_notification(state, live_children or {}, notified, now_s), None),
             ('audit_notification', audit_notification(state, answers, _sync_live.read_json(AUDIT_READ, {}).get('at', ''), notified, now_s) if auditor else None, auditor),
             ('intake_notification', intake_notification(config, notified, now_s, time.localtime(), calendar=today_calendar), config.get('intake_steward')),
             ('minutes_unread_notification', minutes_unread_notification(config, notified, now_s), config.get('intake_steward') or _intake_worker(config)),
             ('later_decisions_notification', later_decisions_notification(notified, now_s, now_str), None),
             ('draft_notification', draft_notification(state, notified, now_s), None),
             ('trial_notification', trial_notification(state, notified, now_s), None)]
    try:
        core.append(('night_notifications', night_notifications(config, notified, time.localtime()), None))
    except Exception as e:  # noqa: BLE001  夜の整理が落ちても監視は止めない
        print('night tidy error', e, flush=True)
    core.append(('patrol_notification', patrol_notification(config, live_children or {}, notified, now_s), auditor))
    core.append(('improve_stall_notification', improve_stall_notification(config, notified, now_s), None))
    if now_s - notified.get('child_ask_poll_s', 0) >= CHILD_ASK_POLL_S:
        notified['child_ask_poll_s'] = now_s
        core += [('inbox_notifications', m, to) for m, to in inbox_notifications(config, state, notified, now_s)]
    for notice, to in place_layer_notices(core, layered):
        if notice and not to and steward_receiver(notice[0], config):
            deliver_to_steward(*notice)
        elif notice:
            deliver_to_auditor(notice, to)
    # 監視の読んだ時刻 (child_ask_poll_s・minutes_poll_s) も残す。通知が無い回も書かないと、毎分コードホストと記録を読み直す
    if json.dumps(notified, sort_keys=True) != before:
        _sync_live.write_json_atomic(_sync_live.DUE_NOTIFIED, notified)


WAIT_POLL_S = 300  # 待つものを確認する間 (PR の事実は coord_requests.pr_fact がコピーで持つ)


def wait_notifications(notified, now_s, run=None):
    """待つもの (coord_waits) を確認する coord.py wait sweep を流し、送り箱の [(件名, 本文, 受ける担当 or None)] を返す。
    通知は sweep が記録を書いた直後に送り箱へ置くので、sweep が途中で落ちても次の回に送る。落ちても監視は止めない"""
    import coord_waits
    if now_s - notified.get('wait_sweep_s', 0) < WAIT_POLL_S:
        return []
    notified['wait_sweep_s'] = now_s
    try:
        r = (run or subprocess.run)([sys.executable, os.path.join(HERE, 'coord.py'), 'wait', 'sweep'],
                                    capture_output=True, text=True, timeout=300, cwd=HERE)
        if r.returncode != 0:
            print('wait sweep error', r.returncode, (r.stderr or '')[-500:], flush=True)
    except Exception as e:  # noqa: BLE001
        print('wait sweep error', e, flush=True)
    try:
        return coord_waits.take_outbox(os.path.join(coord_common.DASH, coord_waits.OUTBOX))
    except Exception as e:  # noqa: BLE001
        print('wait outbox error', e, flush=True)
        return []


def inbox_notifications(config, state, notified, now_s):
    """inbox を読んで、担当の質問の返し漏れ・差し戻しの分け・手の空いた担当の通知 [(通知, 受ける担当)] を作り、手の空いた担当を再開させる"""
    messages, reason = inbox_messages(config)
    out = [(inbox_fail_notification(reason, notified), None)]
    if messages is None:
        return out
    names, run_id = child_handles(config), config.get('run_id')
    try:  # 担当の質問・通知と監査役の文を受付の記録にコピーする (同じ msg は 1 件)
        coord_flow.record_inbox(messages, run_id, names, config.get('auditor'), own=coord_flow.coordinator_handle(run_id))
    except Exception as e:  # noqa: BLE001  記録に書けなくても監視は止めない
        print('inbox record error', e, flush=True)
    asks = coord_common.open_child_asks(messages, run_id, state, coord_common.read_child_asks(), now_s, names)
    # ダッシュボードの依存の図に、窓口が返していない担当の質問を今のまま出す (30 分を待たない)
    _sync_live.write_json_atomic(os.path.join(_sync_live.DASH, coord_common.OPEN_ASKS_FILE), coord_common.open_child_asks(messages, run_id, state, coord_common.read_child_asks(), now_s, names, due_s=0))
    out += [(child_ask_notification(asks, notified, now_s), None), (rejections_notification(coord_rejections.summary()['unclassified'], notified, now_s), None)]
    live_now = _sync_live.read_json(OUT, {}).get('children', {})
    processes = coord_wake.process_lines()
    try:
        wake_children(watched_config(config), state, live_now, asks, now_s, processes=processes)
    except Exception as e:  # noqa: BLE001  再開させる判定が落ちても、ほかの監視は止めない
        print('child wake error', e, flush=True)
    states = coord_common.child_states(config, live_now, now_s, asks, state=state, busy=coord_wake.busy_of(processes))
    try:
        if mark_idle_cards_waiting(states, now_s):
            state = _sync_live.read_json(_sync_live.STATE, {})
    except Exception as e:  # noqa: BLE001  書き換えられなくても通知は今どおり出す
        print('idle card error', e, flush=True)
    return out + [(child_idle_notification(states, asks, notified, now_s, state=state), config.get('auditor'))]


def _intake_worker(config):
    """config に intake_steward が無いとき、議事録を読む担当 (レイヤーの値 intake_worker) が担当にいればその名前"""
    name = layers.value('intake_worker')
    return name if name and name in (config.get('children') or {}) else None


def intake_notification(config, notified, now_s, now_tm, rows=None, calendar=None):
    """毎日の材料の読み直しの時刻 (config の intake_times、既定は coord_common.intake_times()) を過ぎて記録が無ければ通知する (件名, 本文)。
    同じ時刻の分は 1 時間ごとに鳴らし直す。初めて入れた日は、その時点で過ぎた時刻を鳴らさない"""
    rows = coord_common.intake_rows() if rows is None else rows
    times = tuple(config.get('intake_times') or coord_common.intake_times())
    slot = coord_common.intake_due_slot(rows, times, now_tm)
    if 'intake_since' not in notified:
        notified['intake_since'] = time.strftime('%Y-%m-%d %H:%M', now_tm)
        return None
    if not slot or slot < notified['intake_since'] or now_s - notified.get('intake_s', 0) < coord_common.INTAKE_RENOTIFY_S:
        return None
    notified['intake_s'] = now_s
    sources = config.get('intake_sources') or layers.value('intake_sources') or ['前の読み直しから後に入った材料 (会議の議事録・本人とのやりとり)']
    cal = calendar(time.strftime('%Y-%m-%d', now_tm)) if calendar else ''
    return (f'INTAKE-DUE {slot[-5:]}',
            f'{slot[-5:]} の材料の読み直しがまだ。前の読み直しから後の材料を原文で読み、やること・決めたこと・宿題・懸念を拾って地図{layers.note("intake_notification_map")}と作業の記録に足す。'
            f"拾い直しは別の読み手 ({agent.word('subagent', '下位のエージェント')}) にもさせる (SKILL.md の「1. 材料を読む」「2. 地図を作る」)。\n読むもの:\n- " + '\n- '.join(sources)
            + (f'\n今日の予定:\n{cal}' if cal else '')
            + (f"\n済んだら窓口へ 1 通で、読んだもの・足した件数・会議ごとの「<議事録の URL>=<突き合わせの表 .md>」を通知する (窓口が intake done で記録する{layers.note('intake_notification')})"
               if config.get('intake_steward') else f"\n済んだら {os.path.join(HERE, 'coord.py')} intake done --read \"<読んだもの>\" ... --picked <足した件数> --map <地図>"))


MINUTES_POLL_S = 3600


def _layer_fn(name):
    """レイヤーのアダプターが置いた関数 name (議事録の保存先・予定の読み方は、使う文書と予定のサービスで決まる)。
    名前: minutes_documents() → [(日付, 題, 文書の id)]・today_calendar(day) → その日の予定の文。どのレイヤーに置いてもよい (後のレイヤーが勝つ)。無ければ None"""
    fn = layers.impl_value(name)
    return fn if callable(fn) else None


def minutes_documents():
    """議事録の保存先にある会議の議事録 [(日付, 題, 文書の id)] (レイヤーのアダプターの minutes_documents)。
    アダプターが無い・読めなければ None"""
    fn = _layer_fn('minutes_documents')
    try:
        return fn() if fn else None
    except Exception:  # noqa: BLE001  読めない回は通知しない
        return None


def minutes_unread_notification(config, notified, now_s, rows=None, listing=minutes_documents):
    """議事録の保存先にあるのに取り込みの記録 (intake done --minutes) に無い議事録を、取り込みの担当へ 1 本 1 度だけ通知する (件名, 本文)。
    (取り込みが同じ日のほかの会議の議事録を読み漏らしても、ここで拾う)"""
    if now_s - notified.get('minutes_poll_s', 0) < MINUTES_POLL_S:
        return None
    notified['minutes_poll_s'] = now_s
    docs = listing()
    if not docs:
        return None
    since = notified.setdefault('minutes_since', time.strftime('%Y-%m-%d', time.localtime(now_s)))  # 入れた日より前の議事録は数えない
    read = ' '.join(m for r in (coord_common.intake_rows() if rows is None else rows) for m in r.get('minutes') or [])
    told = notified.setdefault('minutes_told', [])
    new = [(day, title, did) for day, title, did in docs if day >= since and did not in read and did not in told]
    if not new:
        return None
    told += [did for _, _, did in new]
    doc_url = layers.value('doc_url_format') or '{id}'  # 文書の id から開く URL の形 (レイヤーの値。使う文書のサービスで決まる)
    lines = [f'{title} ' + doc_url.format(id=did) for _, title, did in new]
    place = layers.value('minutes_place') or '議事録の保存先'  # 本人に通じるフォルダの呼び名 (レイヤーの値)
    return (f'MINUTES-UNREAD {len(new)} 本',
            f'{place} にあるのに取り込みの記録 (intake done --minutes) に無い議事録:\n' + '\n'.join(lines)
            + '\n会議ごとに突き合わせの表を作り、そろったら窓口へ 1 通で「<議事録の URL>=<表 .md>」を通知する (窓口が intake done --minutes で記録する' + layers.note('minutes_unread_notification') + ')。'
              '対象外の会議なら、その理由を同じ 1 通に書く')


def run_night():
    """夜の整理を別のプロセスで流す (コンテナを止めるのに数分かかることがあり、1 分の定期チェックを止めない)"""
    os.makedirs(coord_night.NIGHT_DIR, exist_ok=True)
    with open(os.path.join(coord_night.NIGHT_DIR, 'run.log'), 'a', encoding='utf-8') as log:
        log.write(f"\n== {time.strftime('%Y-%m-%d %H:%M:%S')} night run\n")
        log.flush()
        subprocess.Popen([sys.executable, os.path.join(HERE, 'coord.py'), 'night', 'run'], stdout=log, stderr=subprocess.STDOUT, cwd=HERE, start_new_session=True)


def night_report_notification(day):
    """朝の受け渡し (件名, 本文): 結果のチケットと、担当が下書きした本人が決める件を一覧へ出すよう窓口へ"""
    r = subprocess.run([sys.executable, os.path.join(HERE, 'coord.py'), 'night', 'report', '--day', day], capture_output=True, text=True, timeout=60, cwd=HERE)
    path = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ''
    items = (coord_night.read_report(day).get('steward') or {}).get('items') or []
    coord = os.path.join(HERE, 'coord.py')
    summary = coord_night.summary_lines(coord_night.read_report(day))
    if path == 'NO-ITEM':
        # 本人が決める件が無い朝は、一覧に出さず窓口への報告だけ
        lines = [f'夜の整理 ({day}) が済んだ。本人が決める件は無いので、一覧には出さない (報告だけ):'] + summary
    else:
        lines = [f'夜の整理 ({day}) が済んだ。本人が決める件があるので、結果のチケットを一覧に出す (内容は{layers.scripts_word()}が書いた。直さずに出してよい):',
                 f'{coord} todo add --id night-{day} --from-child {path}' if path else f'結果のチケットを書けなかった: {(r.stderr or r.stdout).strip()[-200:]}',
                 '', '窓口向けの内容:'] + summary
    if items:
        lines += ['', f'作業の記録の担当が下書きした、本人が決める件 {len(items)} 件 (いつもの{layers.child_word()}のチケットと同じく点検して出す):'] + [f'チケット: {i}' for i in items]
    return f'NIGHT-TIDY-REPORT {day}', '\n'.join(lines)


def night_notifications(config, notified, now_tm, run=run_night, report=night_report_notification):
    """夜の整理の時刻 (config の night_tidy_at、既定は coord_night.night_at()) に夜の整理を流し、朝の時刻 (night_report_at、既定は coord_night.report_at()) に結果を窓口へ渡す。夜の間は窓口を再開させない"""
    day = coord_night.night_day(now_tm)
    if coord_night.due(now_tm, notified, config, 'night_tidy_day', config.get('night_tidy_at') or coord_night.night_at(), coord_night.night_until()):
        notified['night_tidy_day'] = day
        run()
    if coord_night.due(now_tm, notified, config, 'night_report_day', config.get('night_report_at') or coord_night.report_at()) and coord_night.read_report(day).get('tidy'):
        notified['night_report_day'] = day
        return report(day)
    return None


def today_calendar(day):
    """その日の予定の題と時刻 (レイヤーのアダプターの today_calendar。1500 字まで)。無い・読めなければ空"""
    fn = _layer_fn('today_calendar')
    try:
        return str(fn(day) or '').strip()[:1500] if fn else ''
    except Exception:  # noqa: BLE001  予定が読めなくても通知は出す
        return ''


def later_decisions_notification(notified, now_s, now_str):
    """「後にする」と記録した本人の決定で、見直しの時刻が来たものを窓口へ通知する"""
    rows = coord_decisions.due_later(coord_decisions.read_rows(_sync_live.DASH), now_str)
    if not rows or now_s - notified.get('later_decisions_s', 0) < LEDGER_RENOTIFY_S:
        return None
    notified['later_decisions_s'] = now_s
    lines = [f"[{r['child']}] {coord_decisions.row_line(r, coord_decisions.coord_how)} / 待つもの: {r['mark'].get('wait')}" for r in rows[:LEDGER_NOTIFY_ROWS]]
    return (f'DECISION-LATER-DUE {len(rows)} 件', '\n'.join(lines) + f'\n後にした本人の決定の見直しの時刻が来た。{layers.child_word()}に作る手順を聞くか、時期を本人に聞く。'
            '一覧は coord.py decisions list --all')
