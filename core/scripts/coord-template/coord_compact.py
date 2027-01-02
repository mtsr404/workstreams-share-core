"""本人の答え待ちに入った担当の会話を、その時点で要約にする (エージェントの要約のコマンド agent.compact_command を送る)。

本人の答えが届くまで時間が空くことがあり、その間にエージェントの会話のコピー (prompt cache) は切れる。起きた最初の応答で会話の全体を
読み直し、その後も大きいまま読み直すので、待ちに入った時点で要約にしておけば、起きた後の読み直しが減る。

送る条件 (全部):
  - カードが閉じていない・保留でない。担当が本人の一覧に開いたチケットを持ち、カードがその待ちを書いている (waits_on_owner_item)
  - 担当の手が空いて COMPACT_IDLE_S 以上 (作業中・実行環境のセッションが working / blocked でない)
  - すぐまた動く担当でない: バックグラウンドの作業・下位のエージェント・worktree のプロセスが動いていない、待つと書いた PR のチェックが終わっていない
  - 本人が 30 分以内にその担当のセッションで話していない (coord_common.OWNER_CHAT_QUIET_S。本人が話している担当に別件を送らない)
  - 会話の文脈が COMPACT_MIN_CONTEXT 以上 (小さい会話を要約しても減らない。大きさはインターフェース agent.context_size で読む)
  - 同じ待ち (開いたチケットの id の組) で 2 回送らない
送ったこと・送らなかった理由は events に child_compact で残し、待ちの記録は dashboard/compact-state.json に置く。
"""
import os
import time

import agent
import codehost
import coord_wake
import runtime

COMPACT_STATE = 'compact-state.json'
COMPACT_IDLE_S = 5 * 60  # 手が空いてからこれだけ待つ (窓口の受け取りの返事ですぐ動くことがある)。コピーが切れる 1 時間より十分前
COMPACT_MIN_CONTEXT = 120_000
COMPACT_SEND_RETRIES = 3  # 送れなかったときに、同じ待ちで送り直す回数
COMPACT_MAX_PER_TICK = 2  # 1 回の監視で送る数 (要約は担当ごとに 1〜2 分かかる。まとめて走らせない)
COMPACT_ECHO_S = 180  # 送った時刻と、担当の会話にコマンドが残った時刻のずれの許し。広げると本人の打ったコマンドを落とす
COMPACT_SENT_KEEP_S = 24 * 3600  # sent_log に残す長さ
COMPACT_SEND_TIMEOUT_S = 30  # 監視の 1 周を止めないよう、送りの時間切れは短くする


def context_tokens(path):
    """会話の記録の最後の本体の応答の文脈の大きさ (インターフェース agent.context_size)。読めなければ 0"""
    return agent.context_size(path)


def owner_talking(events, child, now_s):
    """本人がこの 30 分にその担当のセッションで話したか (監視が owner_child_chat で残す)"""
    import coord_common
    for e in events or []:
        if e.get('kind') != 'owner_child_chat' or e.get('child') != child or not e.get('at'):
            continue
        try:
            at = time.mktime(time.strptime(str(e['at'])[:19], '%Y-%m-%d %H:%M:%S'))
        except ValueError:
            continue
        if now_s - at < coord_common.OWNER_CHAT_QUIET_S:
            return True
    return False


def open_item_ids(state, child):
    return sorted(str(t.get('id')) for t in (state or {}).get('todo') or []
                  if isinstance(t, dict) and t.get('status', 'open') == 'open' and (t.get('child') or t.get('task')) == child)


def waits_on_owner_item(state, child):
    """担当が本人の一覧に開いたチケットを持ち、カードがその待ちを書いている (sync_notices.waits_on_open_owner_item と違い、待ちのチケットとほかの担当のチケットは見ない)"""
    ids = open_item_ids(state, child)
    if not ids:
        return False
    card = coord_wake.card_of(state, child)
    text = ' '.join(str(card.get(k) or '') for k in ('stage', 'now'))
    return '待ち' in text or any(i in text for i in ids)


def soon_moves(child, path, tail, now_s, processes, ci):
    """すぐまた動く担当か。動くなら理由の文、動かなければ None"""
    if tail.get('background'):
        return f"バックグラウンドの作業 {tail['background']} 件の終わりを待っている"
    busy = coord_wake.busy_reason(child, path, now_s, processes)
    if busy:
        return busy
    named = coord_wake.names_wait_other(tail.get('text'))
    m = coord_wake.ci_wait().search(named or '')
    if m and ci(m.group(1) or m.group(2)) is not False:
        return f'PR {codehost.pr_mark()}{m.group(1) or m.group(2)} の CI を待っている'
    return None


def shared_paths_of(config, roots=None, locate=None):
    """worktree の名前で記録が見つからない担当 (リポジトリの本体などをほかのセッションと共有する担当) の記録を、
    実行環境のセッションから引いたエージェントの会話の id で探す (coord_models.locator・インターフェース agent.session_transcripts)"""
    import coord_common
    import coord_models
    locate = locate or coord_models.locator(config)

    def paths_of(child):
        found = coord_common.transcript_paths(child)
        if found:
            return found
        wt, session = locate({'child': child})
        if not (wt and session):
            return []
        return agent.session_transcripts(wt, session, roots=roots)
    return paths_of


def compact_due(config, state, live_children, now_s, seen, events=(), agents=None, paths_of=None, processes=None,
                ci=coord_wake.ci_pending, context_of=context_tokens):
    """要約を送る担当 [(担当, 待ちの記録, 文脈の大きさ)] と、見送った担当 [(担当, 理由)] (理由は待ちに入った担当だけ)。seen を更新する"""
    if paths_of is None:
        import coord_common
        paths_of = coord_common.transcript_paths
    send, skipped = [], []
    marks = seen.setdefault('children', {})
    for child in (config or {}).get('children') or {}:
        card = coord_wake.card_of(state, child)
        stage = str(card.get('stage') or '')
        if card.get('phase') == 'done' or stage.startswith(coord_wake.CLOSED_STAGES) or coord_wake.is_held(stage):
            continue
        if not waits_on_owner_item(state, child):
            marks.pop(child, None)  # 待ちが終わった。次の待ちでまた送れる
            continue
        mark = '|'.join(open_item_ids(state, child))
        before = marks.get(child) or {}
        if before.get('mark') == mark:
            if before.get('sent') or (before.get('failed') or 0) >= COMPACT_SEND_RETRIES:
                continue
            if 'context' in before and before.get('mtime') == transcript_mtime(before.get('transcript')):
                continue  # 小さいと見たまま会話が進んでいない。進んでいれば測り直す
        if (live_children or {}).get(child, {}).get('working') or any(p.get('state') in ('working', 'blocked', 'waiting') for p in (agents or {}).get(child) or []):
            continue
        path = coord_wake.newest_transcript(child, paths_of, now_s)
        if not path:
            continue
        tail = coord_wake.transcript_tail(path)
        if tail['role'] != 'assistant' or now_s - tail['at'] < COMPACT_IDLE_S:
            continue
        if owner_talking(events, child, now_s):
            skipped.append((child, f"本人がこの 30 分に{runtime.word('session_place')}で話した"))
            continue
        if processes is None:
            processes = coord_wake.process_lines()
        moving = soon_moves(child, path, tail, now_s, processes, ci)
        if moving:
            skipped.append((child, moving))
            continue
        size = context_of(path)
        if size < COMPACT_MIN_CONTEXT:
            # 小さいまま待つ。会話が進むまでは同じ待ちで読み直さない
            marks[child] = {'mark': mark, 'at': now_s, 'sent': False, 'context': size, 'transcript': path, 'mtime': transcript_mtime(path),
                            'failed': before.get('failed') or 0}
            skipped.append((child, f'文脈が {size // 1000}k で小さい'))
            continue
        if len(send) >= COMPACT_MAX_PER_TICK:
            continue
        marks[child] = {'mark': mark, 'at': now_s, 'sent': True, 'context': size, 'transcript': path, 'failed': before.get('failed') or 0}
        send.append((child, mark, size))
    return send, skipped


def transcript_mtime(path):
    try:
        return os.path.getmtime(path) if path else None
    except OSError:
        return None


def note_failed(seen, child):
    """送れなかった。待ちの記録を「送っていない」に戻し、次の回に送り直す (COMPACT_SEND_RETRIES 回まで)"""
    mark = (seen.get('children') or {}).get(child)
    if mark:
        mark['sent'] = False
        mark['failed'] = (mark.get('failed') or 0) + 1
        mark.pop('context', None)


def note_sent(seen, child, now_s):
    """監視が要約のコマンドを送った時刻を残す。待ちの記録 (children) は待ちが終わると消えるので、別の欄に置く"""
    log = seen.setdefault('sent_log', {})
    log[child] = (log.get(child) or []) + [now_s]
    for c in list(log):  # 閉じた担当の古い時刻も消す
        log[c] = [t for t in log[c] if now_s - t < COMPACT_SENT_KEEP_S]
        if not log[c]:
            del log[c]


def sent_by_watch(seen, children, text, at_ms):
    """担当の会話に出た文が、監視の送った要約のコマンドか。children は同じセッションを持つ担当の名前 (片方の名前で送ることがある)。
    本人が自分で打ったときは、監視の送った時刻から離れているので本人の書き込みのまま"""
    command = agent.compact_command()
    if not command or ' '.join(str(text or '').split()) != command or not at_ms:
        return False
    log = (seen or {}).get('sent_log') or {}
    return any(abs(at_ms / 1000 - t) <= COMPACT_ECHO_S for c in children for t in log.get(c) or [])


def send_compact(config, sid):
    """担当のセッション sid に要約のコマンド (インターフェース agent.compact_command) を送る (インターフェース runtime.send_command)。
    手が空いているのは確認してあるので待たない (作業中なら送らずに失敗で返る)。成否。コマンドが無ければ送らずに失敗"""
    command = agent.compact_command()
    if not command:
        return False
    try:
        code, _ = runtime.send_command(config, sid, command, timeout=COMPACT_SEND_TIMEOUT_S)
    except Exception:  # noqa: BLE001  送れなければ失敗で返し、次の回に送り直す
        return False
    return code == 0
