"""毎分の回で作業の記録・コメント・PR・混み具合を見回る関数 (watch_…)。監視の共通のエントリーポイント sync_live からも sync_live.<名前> で引ける"""
import sys as _sys
if 'sync_live' not in _sys.modules:  # 先にこちらが読まれたときは、エントリーポイントの sync_live を読み、sync_live が末尾で読み込むものをこの名前に置く (読み込みが回らないように)
    _sys.modules.pop(__name__, None)
    import sync_live  # noqa: F401,E402
import hashlib, json, os, re, subprocess, sys, threading, time
import layers
import runtime
import coord_flow
import coord_busy
import coord_wake
import coord_closed
import coord_movers
import coord_common
import coord_events
import coord_route
import ledger_central
from coord_common import (AUTO_HEADER, HERE, LIVE as OUT, file_lock, inbox_messages)

import sync_live as _sync_live  # 差し替えられる名前 (テストが patch する) は、ここから引く


DUE_NOTIFIED = os.path.join(_sync_live.DASH, 'due-notified.json')


def write_state(state, actor):
    """state.json を書く (キーの中で呼ぶ)。作業の記録は中央の記録 (ledger_central) を通し、受け付けなかった書き換えはログに出す"""
    refused = ledger_central.write_state(_sync_live.STATE, state, actor, _sync_live.write_json_atomic, _sync_live.read_json)
    for line in refused:
        print('ledger store:', line, flush=True)
    return refused


SEND_WHY = {}  # 自動の通知を送れなかった担当と、最後の理由。窓口へ回す文 (sync_notices.undelivered_notice) が読む


def send_to_child(child, subject, body):
    """窓口の設定の担当 child (作業の記録の担当・監査役など) へ、自動の通知 (件名と本文) を coord.py send で送る。送れたか。
    送れなければ理由をログに出し、SEND_WHY に残す (理由が無いと、文の内容で断られたのか相手が止まっているのかを見分けられない)"""
    coord = os.path.join(HERE, 'coord.py')
    r = subprocess.run([sys.executable, coord, 'send', child, '--text', f'{AUTO_HEADER}\n{subject}\n{body}'], capture_output=True, text=True, timeout=150)
    SEND_WHY.pop(child, None)
    if r.returncode != 0:
        SEND_WHY[child] = ' '.join((r.stderr or r.stdout or '').split())[-300:] or f'終わりの値 {r.returncode}。理由の出力が無い'
        print(time.strftime('%Y-%m-%d %H:%M:%S'), f'send error {child} ({subject[:60]}): {SEND_WHY[child]}', flush=True)
    return r.returncode == 0


def note_to_child(child, key, text):
    """返事の要らない記録を担当への次の連絡に添える (coord_common.set_note)。担当を起こさない。text が空なら、まだ届いていない記録を消す"""
    with file_lock(_sync_live.STATE):
        state = _sync_live.read_json(_sync_live.STATE, {})
        if coord_common.set_note(state, child, key, text, time.strftime('%Y-%m-%d %H:%M')):
            write_state(state, 'sync_live:返事の要らない記録')
    return True


def rules_can_wait(child, now_s):
    """添えられていない決まりを、今は送らなくてよいか。送信キューに連絡があれば、それに添わる。手が空くまで待つ担当 (別の機械) へは、
    作業が 60 分を超えるまで送らない (途中で送ると、後で内容の無い続きの依頼になる。runtime.hold_until_idle)"""
    return bool(coord_common.peek_outbox(child)) or _held_until_idle(child) and not coord_common.long_busy(child, now_s)


def send_rules(child, between=None):
    """添えられていない決まりを、作業中の担当に今の操作の後で読ませる。新しい番を作らず、返事も求めない。この送り方が無いか断られたら、ふつうの通知で送る。送れたか"""
    config = _sync_live.load_config() or {}
    sid = (config.get('children') or {}).get(child)
    rules = coord_common.pending_rules_for(_sync_live.read_json(_sync_live.STATE, {}), child)
    if not sid or not rules:
        return False
    body = f'{AUTO_HEADER}\n決まりが増えた。返事は要らない\n' + coord_common.with_pending_rules(rules, '').strip()
    code, out = (between or runtime.send_between_steps)(config, sid, coord_common.sendable(body), subject='増えた決まり (返事は要らない)',
                                                        sender=coord_flow.coordinator_handle(config.get('run_id')), tmp_dir=_sync_live.DASH)
    if code != 0:
        return _sync_live.send_to_child(child, '決まりが増えました', '今の作業から従ってください。')
    coord_common.mark_just_sent(child)
    coord_events.add('coord_send', child=child, body=body[:500], auto=True, between_steps=True)
    with file_lock(_sync_live.STATE):
        state = _sync_live.read_json(_sync_live.STATE, {})
        coord_common.mark_rules(state, child, rules)
        write_state(state, 'sync_live:届いた決まり')
    return True


# 混み具合の点に読む inbox の件数 (新しい順。child-asks と同じ数)。窓口が担当へ返した reply は宛先が担当なので、
# 窓口宛てだけを読むと返したかが見えない。全部を読む
BUSY_INBOX_LIMIT = 3000


BUSY_INBOX_TIMEOUT_S = 20  # 定期チェックの 1 周を止めない。読めない回は点を残さない


OUTBOX_REPLY_AFTER_S = 600


def _outbox_failed(child, why):
    """担当への送りが届かなかった理由を、担当の名前・連絡の時刻と一緒に sync_live.log と outbox-failed.json に残す。続けて何回目かを数える"""
    path = os.path.join(_sync_live.DASH, OUTBOX_FAILED)
    rows, failed = coord_common.peek_outbox(child), _sync_live.read_json(path, {})
    why = ' '.join(str(why).split())[:300] or '理由の出力が無い'
    failed[child] = {'n': (failed.get(child) or {}).get('n', 0) + 1, 'why': why, 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
    _sync_live.write_json_atomic(path, failed)
    print(f"{failed[child]['at']} outbox error {child} ({len(rows)} 通、古い物は {str(rows[0].get('at'))[_MD_HM] if rows else '無い'}、続けて {failed[child]['n']} 回目): {why}", flush=True)


def _outbox_sent(child):
    path = os.path.join(_sync_live.DASH, OUTBOX_FAILED)
    failed = _sync_live.read_json(path, {})
    if failed.pop(child, None):
        _sync_live.write_json_atomic(path, failed)


def reply_outbox_while_busy(child, now_s=None, inbox=None, reply=None, between=None, queue=None):
    """作業中の担当の送信キューを渡す。渡せたら True。
    - 手が空くまで送信キューに置く担当 (runtime.hold_until_idle。別の機械の担当) へは、作業が 60 分を超えたときと、待たせない連絡が
      送れずに戻ったときだけ、今のツールの呼び出しが終わった所で読ませる
    - 作業中でも相手の側で次の番に積める担当 (runtime.queue_turn) へは、待たずに積む
    - ほかの担当へは、送信キューが 10 分を過ぎたら、担当が窓口へ送った最新の質問・報告への返事で渡す。返事ができなければ、本人の答えと同じ送り方
      (今のツールの呼び出しが終わった所で読まれる) で渡す。応答を終えて裏の処理を待つ担当は、実行環境の状態が作業中のまま変わらず、手が空くのを待つと届かない
    1 つの送り方が断られたら次を試す。理由を残さず同じ送り方だけを繰り返すと、届かないまま何時間も溜まる"""
    now_s = time.time() if now_s is None else now_s
    rows = coord_movers.fresh_outbox(child, _sync_live.read_json(_sync_live.STATE, {}))
    config = _sync_live.load_config() or {}
    sid = (config.get('children') or {}).get(child)
    if not rows or not sid:
        return False
    rules = coord_common.pending_rules_for(_sync_live.read_json(_sync_live.STATE, {}), child)  # coord.py send を通らないので、ここで添える
    body, me, whys = coord_common.outbox_body(rows, rules), coord_flow.coordinator_handle(config.get('run_id')), []

    def tried(how, code, out):
        if code != 0 and code is not None:
            whys.append(f'{how}: {out}')
        return code == 0
    how, ok = {}, False
    until_idle = runtime.hold_until_idle(config, sid)
    if until_idle:
        if not (any(r.get('soon') for r in rows) or coord_common.long_busy(child, now_s)):
            return False  # 手が空くのを待つ
        code, out = (between or runtime.send_between_steps)(config, sid, body, subject='作業中に届いた連絡', sender=me, tmp_dir=_sync_live.DASH)
        ok, how = tried('作業の途中で読ませる送り', code, out), {'between_steps': True}
    if not ok:
        code, out = (queue or runtime.queue_turn)(config, sid, body)
        ok = tried('次の番に積む送り', code, out)
        how = {'queued_turn': True} if ok else {}
    if not ok and not until_idle and now_s - (coord_common.item_time_s(rows[0], 'at') or now_s) >= OUTBOX_REPLY_AFTER_S:
        handle = next((h for h, k in coord_common.child_handles(config).items() if k == child), None)
        messages, _ = (inbox or coord_common.inbox_messages)(config, 300, None, 30) if handle else (None, None)
        mine = [m for m in messages or [] if coord_common.session_key(m.get('from_handle')) == coord_common.session_key(handle)
                and m.get('to_handle') == runtime.run_handle(config.get('run_id')) and m.get('type') in ('question', 'status')]
        if mine:
            last = max(mine, key=coord_common.message_time_s)['id']
            done, out = (reply or runtime.reply)(config, last, body, me)
            ok, how = tried(f'{last} への返事', 0 if done else 1, out), {'via': 'reply'}
        if not ok:
            code, out = (between or runtime.send_between_steps)(config, sid, body, subject='作業中に届いた連絡', sender=me, tmp_dir=_sync_live.DASH)
            ok, how = tried('作業の途中で読ませる送り', code, out), {'between_steps': True}
    if whys:
        _outbox_failed(child, ' / '.join(whys))
    if ok:
        coord_common.drop_outbox(child, rows)  # 送れてから消す (送る途中で止まっても行は残る)
        coord_common.restart_busy(child, now_s)
        coord_common.mark_just_sent(child, now_s)
        coord_common.record_outbox_wait(child, rows, next(iter(how), 'reply'), now_s)
        _outbox_sent(child)
        coord_events.add('coord_send', child=child, body=body[:500], auto=True, **how)  # coord.py send を通らないので、届けた記録をここで残す
        if rules:
            with file_lock(_sync_live.STATE):
                state = _sync_live.read_json(_sync_live.STATE, {})
                coord_common.mark_rules(state, child, rules)
                write_state(state, 'sync_live:届いた決まり')
    return ok


def _send_command(child, text):
    r = subprocess.run([sys.executable, os.path.join(HERE, 'coord.py'), 'send', child, '--text', text], capture_output=True, text=True, timeout=180,
                       env={**os.environ, 'COORD_OUTBOX_FLUSH': '1'})
    if r.returncode != 0:
        raise RuntimeError(f'coord.py send の終わりの値 {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[:250]}')
    return 0


def flush_outbox(live=None, send=None):
    """送信キュー (coord_common.hold_for_busy_child) の文を、手が空いた担当へ 1 通にまとめて送る。送れなければ送信キューへ戻す"""
    live = _sync_live.read_json(OUT, {}).get('children', {}) if live is None else live
    coord_common.reset_queued_for_idle(live)
    coord_common.track_busy(live)
    known, sent = (_sync_live.load_config() or {}).get('children'), []
    for child in coord_common.outbox_children():
        if known and child not in known:  # 閉じた担当の分。送り先が無いので、毎分送ろうとせずに残しておく (引き継ぐ担当へ窓口が送る)
            _outbox_sent(child)
            continue
        try:  # 1 人への送りが例外で落ちても、名前の順で後ろの担当へは送る
            if _flush_child(child, live, send or _send_command):
                sent.append(child)
        except Exception as e:  # noqa: BLE001
            _outbox_failed(child, repr(e))
    return sent


OUTBOX_FAILED = 'outbox-failed.json'  # {担当: {n: 続けて届かなかった回数, why, at}}。届いたら消える
OUTBOX_FAILS_TOLD = 2  # 続けてこの回数 (監視は 1 分ごと) 届かなければ、待たずに窓口へ通知する
OUTBOX_STUCK_S = 900  # 断られていなくても、これより長く残っていれば通知する (作業中の担当へは 10 分から送り始める)
OUTBOX_TOLD_AGAIN_S = 1800  # 通知した後も残っているとき、もう一度通知するまでの長さ
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分


def notify_stuck_outbox(live=None, now_s=None, notify=None):
    """送信キューの連絡が続けて断られたか、長く残っていることを窓口へ通知する。残っている間は 30 分ごとにもう一度 (1 回だけだと、読み落とすと何時間も気付かない)。
    セッションの無い担当は notify_gone_children が通知する"""
    live = _sync_live.read_json(OUT, {}).get('children', {}) if live is None else live
    now_s = time.time() if now_s is None else now_s
    path = os.path.join(_sync_live.DASH, 'outbox-stuck-notified.json')
    told, keep, stuck = _sync_live.read_json(path, {}), {}, []
    failed = _sync_live.read_json(os.path.join(_sync_live.DASH, OUTBOX_FAILED), {})
    for child in coord_common.outbox_children():
        rows = coord_common.peek_outbox(child)
        state, bad = live.get(child), failed.get(child) or {}
        if not rows or state is None or state.get('gone'):
            continue
        # 手が空くまで置く担当の連絡は、作業が 60 分続くまで残っているのがふつう
        limit = OUTBOX_STUCK_S + (coord_common.LONG_BUSY_S if state.get('working') and _held_until_idle(child) else 0)
        if bad.get('n', 0) < OUTBOX_FAILS_TOLD and now_s - (coord_common.item_time_s(rows[0], 'at') or now_s) < limit:
            continue
        last = told.get(child) if isinstance(told.get(child), dict) else {}
        keep[child] = last
        if last.get('at') != rows[0]['at'] or now_s - last.get('told_s', 0) >= OUTBOX_TOLD_AGAIN_S:
            keep[child] = {'at': rows[0]['at'], 'told_s': now_s}
            stuck.append(f"- {child}: {len(rows)} 通、古い物は {rows[0]['at'][_MD_HM]} ({'作業中' if state.get('working') else '手が空いている'})。"
                         + (f"続けて {bad['n']} 回断られた: {bad.get('why')}" if bad else '断られた記録は無い'))
    if stuck and not (notify or _sync_live.notify_coordinator)(
            f'OUTBOX-STUCK {len(stuck)} 人', '担当への連絡が、送信キューに残っている (届いていない)。監視は 1 分ごとに送り直す。\n' + '\n'.join(stuck)
            + '\n内容は dashboard/child-outbox/<担当>.jsonl。急ぐ連絡は coord.py send --interrupt "<理由>" で送る。続く間は 30 分ごとに通知する'):
        return []
    if keep != told:
        _sync_live.write_json_atomic(path, keep)
    return stuck


def _held_until_idle(child):
    config = _sync_live.load_config() or {}
    sid = (config.get('children') or {}).get(child)
    return bool(sid) and runtime.hold_until_idle(config, sid)


def _flush_child(child, live, send):
    """担当 1 人の送信キューを流す。渡せたら True"""
    state = live.get(child) or {}
    if any(state.get(k) for k in ('gone', 'missing_since')):
        return False  # 一覧に載っていない担当へは送れない (送ると送信キューに同じ文が増える)。載れば次の回に送る。無くなったままなら notify_gone_children が窓口へ通知する
    if state.get('working'):
        # 作業を続けたまま窓口へ送り続ける担当は、手が空かず送信キューが出ない (届かないまま、移した仕事を重ねて作ってしまう)。作業中でも届く送り方で渡す
        return reply_outbox_while_busy(child)
    rows = coord_movers.fresh_outbox(child, _sync_live.read_json(_sync_live.STATE, {}))
    if not rows or _held_until_idle(child) and coord_common.just_sent(child):  # 送った直後は、記録がまだ作業中に替わっていないことがある
        return False
    code = send(child, coord_common.outbox_body(rows))
    if code != 0:
        _outbox_failed(child, f'終わりの値 {code}')
        return False  # 送れなければ送信キューに残したまま、次の回にもう一度送る
    coord_common.record_outbox_wait(child, rows, 'idle')
    coord_common.drop_outbox(child, rows)  # 送れてから消す (取り出した後の送りの途中で監視を入れ直すと、行が消える)
    _outbox_sent(child)
    return True


def record_busy(now_s, inbox=None, unread_reports=None, send=None):
    """窓口の詰まり具合を 1 点残す。inbox が読めない回は残さない (グラフに穴があけば読めなかったと分かる)"""
    config = _sync_live.load_config() or {}
    if not config.get('run_id'):
        return None
    messages, reason = (inbox or inbox_messages)(config, BUSY_INBOX_LIMIT, None, BUSY_INBOX_TIMEOUT_S)
    if messages is None:
        return None
    state, answers, done = _sync_live.read_json(_sync_live.STATE, {}), _sync_live.read_json(_sync_live.ANSWERS, []), coord_common.read_child_asks()
    unread = (unread_reports or coord_common.unread_reports)()
    p = coord_busy.point(now_s, config.get('run_id'), messages, answers, state, done, unread_reports=unread)
    coord_busy.append(p)
    # 窓口へ 1 件ずつ渡す列 (窓口が止まる前の処理が coord_turn_rules.live_queue で読む)。同じチケットの古い版は済みにする (新しい版だけ渡す)
    holds = _sync_live.read_json(os.path.join(_sync_live.DASH, coord_common.ASK_HOLDS_FILE), {})
    rows, superseded = coord_busy.queue_rows(now_s, config.get('run_id'), messages, answers, state, done, coord_common.child_handles(config), holds)
    if superseded:
        coord_common.mark_child_asks(superseded, 'superseded', note='同じ担当の同じチケットの新しい案が届いた (列は最新の案だけ渡す)')
    # スクリプトがこれから振り分ける下書きは渡さない (窓口は 10 分まで片付けられないので、渡すとフックが同じ件を繰り返す)
    not_yet = coord_route.waiting_drafts(messages, config, now_s)
    coord_busy.write_queue([r for r in rows if r['id'] not in not_yet], now_s)
    remote_card_now(config, messages)
    # 詰まりは監査役が先に見る (窓口へは送らない。窓口の待ちを増やすだけになる)
    auditor = config.get('auditor')
    if auditor and p.get('oldest_min', 0) >= coord_busy.BUSY_DUE_MIN:
        notified = _sync_live.read_json(_sync_live.DUE_NOTIFIED, {})
        fresh = unread
        notice = coord_busy.busy_notification(coord_busy.point(now_s, config.get('run_id'), messages, answers, state, done, unread_reports=fresh),
                                              coord_busy.waiting_rows(now_s, config.get('run_id'), messages, answers, state, done, unread_reports=fresh),
                                              notified, now_s)
        if notice and (send or _sync_live.send_to_child)(auditor, *notice):
            _sync_live.write_json_atomic(_sync_live.DUE_NOTIFIED, {**_sync_live.read_json(_sync_live.DUE_NOTIFIED, {}), 'busy_due_s': notified['busy_due_s']})
    return p


REMOTE_NOW_KINDS = ('status', 'question', 'worker_done')
REMOTE_NOW_MAX = 200


def remote_card_now(config, messages):
    """別の機械の担当 (config の child_hosts) のカードの now を、その担当から窓口へ届いたいちばん新しい連絡の頭の 1 行 (無ければ件名) にする。
    カードを自分で直さない担当の now が、空か古いまま残らないようにする。同じ連絡では書き直さない (コピーした連絡の id をカードの now_from に残す)。
    担当が自分で now を直していれば (now_set_at)、その後に送った連絡だけをコピーする。コピーしたカードの名前を返す"""
    remote = set((config or {}).get('child_hosts') or {})
    if not remote:
        return []
    handles = coord_common.child_handles(config)
    newest = {}
    for m in messages or []:
        child = handles.get(m.get('from_handle'))
        if child in remote and m.get('type') in REMOTE_NOW_KINDS and m.get('id'):
            t = coord_common.message_time_s(m) or 0
            if t >= newest.get(child, (-1, None))[0]:
                newest[child] = (t, m)
    if not newest:
        return []
    done = []
    with file_lock(_sync_live.STATE):
        s = _sync_live.read_json(_sync_live.STATE, {})
        for c in s.get('children') or []:
            hit = newest.get(c.get('key'))
            if not hit or c.get('now_from') == hit[1]['id']:
                continue
            if c.get('now_set_at') and hit[0] <= time.mktime(time.strptime(c['now_set_at'], '%Y-%m-%d %H:%M:%S')):
                continue
            m = hit[1]
            line = next((ln.strip() for ln in str(m.get('body') or '').splitlines() if ln.strip()), '') or str(m.get('subject') or '')
            stamp = time.strftime('%H:%M', time.localtime(hit[0])) if hit[0] else ''
            c['now'] = (f'{stamp} ' if stamp else '') + ' '.join(line.split())[:REMOTE_NOW_MAX]
            c['now_from'] = m['id']
            done.append(c['key'])
        if done:
            write_state(s, 'sync_live:別の機械の担当の now')
    return done


COMMENT_SEEN = os.path.join(_sync_live.DASH, 'comment-followups.json')


def watch_comments(live_children, now_s=None, send=None, notify=None, busy=None):
    """本人のコメントを渡した後、作り直されないまま止まったチケットを担当へ催促し、続けば窓口へ急ぎで通知する (coord_common.comment_followups)"""
    now_s = now_s or time.time()
    send = send or (lambda child, text: subprocess.run([sys.executable, os.path.join(HERE, 'coord.py'), 'send', child, '--queue', '--text', text],
                                                       capture_output=True, text=True, timeout=150))
    if busy is None:
        busy = coord_wake.busy_of(coord_wake.process_lines(), now_s=now_s)
    seen = _sync_live.read_json(_sync_live.COMMENT_SEEN, {})
    remind, escalate = coord_common.comment_followups(_sync_live.read_json(_sync_live.STATE, {}), _sync_live.read_json(_sync_live.ANSWERS, []), live_children, busy, now_s, seen)
    _sync_live.write_json_atomic(_sync_live.COMMENT_SEEN, seen)
    for child, text in remind:
        send(child, text)
    for subject, body in escalate:
        (notify or _sync_live.notify_coordinator)(subject, body)
    return remind, escalate


PR_ROWS_EVERY_S = 600


PR_ROWS_SEEN = {'at': 0}


PR_ROWS_TOLD = os.path.join(_sync_live.DASH, 'pr-rows-closed-told.json')


def close_merged_pr_rows(now_s=None, pr=None, notify=None, told_path=None):
    """状態か pr の欄に PR の番号があるタスクで、PR が入ったものを閉じる (10 分ごと)。直しのタスクは「PR 入り・確認待ち」にする。
    閉じないと、PR が入った後もタスクが長く開いたまま残る"""
    now_s = now_s or time.time()
    if now_s - PR_ROWS_SEEN['at'] < PR_ROWS_EVERY_S:
        return []
    PR_ROWS_SEEN['at'] = now_s
    # PR はキーの外で先に読む (コードホストへの問い合わせは遅いので、state のキーを握ったまま呼ぶと窓口の書き込みを止める)
    nums = {n for _, rows in (_sync_live.read_json(_sync_live.STATE, {}).get('ledger') or {}).items() if isinstance(rows, list) for r in rows if isinstance(r, dict)
            for n in coord_common.pr_wait_nums(r)}
    states = {n: (pr or coord_common.pr_state)(n) for n in nums}
    if not nums:
        return []
    with coord_common.file_lock(_sync_live.STATE):
        state = _sync_live.read_json(_sync_live.STATE, {})
        done = coord_common.close_rows_on_merged_pr(state, time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), pr=lambda n: states.get(n))
        if done:
            state['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
            write_state(state, 'sync_live:PR が入ったタスク')
    # 同じタスクと PR の組は 1 回だけ通知する (足し直しで同じタスクが何度閉じても重ねない)
    told_path = told_path or _sync_live.PR_ROWS_TOLD
    told = _sync_live.read_json(told_path, {})
    done = [d for d in done if f'{d[0]}|{d[1]}' not in told]
    if done:
        told.update({f'{d[0]}|{d[1]}': now_s for d in done})
        _sync_live.write_json_atomic(told_path, dict(sorted(told.items(), key=lambda kv: kv[1])[-500:]))
    if done:
        (notify or _sync_live.deliver_to_steward)(f'ROWS-PR-MERGED {len(done)} 件', '\n'.join(
            f"{rid}: {label} {'が入った。待ちが外れたので始められる (閉じていない)' if closed == 'start' else 'が入ったので閉じた' if closed else 'が入った。直しのタスクなので確認待ち (元の会話で流し直して ledger done --verified)'}" for rid, label, closed in done)
            + '\n誤って閉じたタスクは ledger_done から ledger add で戻す')
    return done


NEGLECT_NOTIFY_ROWS = 150  # 最初の回は放置されているタスクを全部 1 通に並べる
NEGLECT_REWAKE_S = 1800  # 通知してからこれだけたっても放置のままなら、もう一度窓口を起こす

# 放置されているタスクの一言 (本人の画面の「何が止まっているか」)。タスクの説明はパス・id・転記で始まることが多く、そのままでは本人に読めない。
# LLM に読ませる設定 (config の reading_check) のある窓口では、説明から一言を作らせて dashboard/neglect_titles.json に残す
# (説明が変わったら作り直す)。作るのは裏の 1 本の流れで、毎分の定期チェックを待たせない。作れないうちは、パス・id・長い引用を外した説明の頭を出す
NEGLECT_TITLES = 'neglect_titles.json'
NEGLECT_TITLE_PER_ROUND = 3
NEGLECT_TITLE_RETRY_S = 6 * 3600  # 作れなかった説明は、説明が変わるかこの時間がたつまで作り直さない (毎分 LLM を呼び続けない)
NEGLECT_TITLE_UNSAFE = re.compile(r'`[^`]*`|https?://\S+|\S*[/\\]\S+|\b[\w.-]+\.(?:py|ts|tsx|js|mjs|php|md|json|html|sh|rb|go|java|kt|yml|yaml)\b'
                                  r'|\b[A-Z]{1,3}-[\w.-]*\d[\w.-]*\b|\b[a-z]+(?:-[a-z0-9]+){2,}\b|#\d+')
_NEGLECT_TITLE_RUN = {'busy': False}


def neglect_plain_title(what):
    """要約ができるまでの一言: パス・コード・id と引用を外した説明の最初の文 (40 字まで)。読める文が残らなければ空"""
    s = NEGLECT_TITLE_UNSAFE.sub(' ', str(what or ''))
    s = re.sub(r'[「『][^」』]*[」』]?', ' ', s)  # 引用は書き写しなので外す
    s = re.sub(r'[(（]\s*[)）]', ' ', s)
    s = re.split(r'[。\n]', ' '.join(s.split()))[0]
    s = re.sub(r'^[\s、,:：・()（）のをがはにで-]+', '', s).strip(' 、,:：・-')
    return s[:40] if len(s) >= 6 else ''


def neglect_title_prompt(what):
    return ('次は、作業の記録にあるタスク 1 件の説明です。本人がダッシュボードで「何が止まっているか」を一目で分かる一言にしてください。\n'
            '- 20 字前後。体言止めでよい\n- ファイルのパス・id・関数やテストの名前・引用の転記は書かず、何の作業かを普通の言葉で書く\n'
            '返すのは JSON だけ: {"title": "<一言>"}\n\n説明:\n' + str(what)[:800])


def _neglect_title_key(what):
    return hashlib.sha1(str(what or '').encode('utf-8')).hexdigest()[:12]


def _neglect_title_due(hit, key, now_s):
    """一言を作る (作り直す) 番か: 一言が無い・説明が変わった・前に作れなかってから NEGLECT_TITLE_RETRY_S たった"""
    if not isinstance(hit, dict) or hit.get('key') != key:
        return True
    return not hit.get('title') and now_s - float(hit.get('failed_at') or 0) >= NEGLECT_TITLE_RETRY_S


def make_neglect_titles(dash, rows, run=None, limit=NEGLECT_TITLE_PER_ROUND, keep_ids=None, now_s=None):
    """一言を作る番のタスクを limit 件まで LLM に要約させ、neglect_titles.json に足す。作れなかったものも説明のキーと時刻を残す。
    keep_ids: 残すタスクの id (今放置されているタスクの全部。無ければ rows)。呼んだ数を返す"""
    path = os.path.join(dash, NEGLECT_TITLES)
    saved = _sync_live.read_json(path, {}) or {}
    now_s = now_s or time.time()
    made = 0
    for r in rows:
        rid, what = str(r.get('id') or ''), str(r.get('what') or '')
        key = _neglect_title_key(what)
        if not rid or not what or not _neglect_title_due(saved.get(rid), key, now_s):
            continue
        if made >= limit:
            break
        made += 1
        try:
            raw = str((run or coord_common.run_reading)(neglect_title_prompt(what), 'light', 60)).strip()
            title = ' '.join(str(json.loads(re.sub(r'^```(?:json)?|```$', '', raw).strip()).get('title') or '').split())[:40]
        except Exception:  # noqa: BLE001  作れなければ時間をおいてまた試す
            title = ''
        ok = bool(title) and not NEGLECT_TITLE_UNSAFE.search(title)
        saved[rid] = {'key': key, 'title': title} if ok else {'key': key, 'failed_at': now_s}
    if made:
        live = {str(i) for i in keep_ids} if keep_ids is not None else {str(r.get('id')) for r in rows}
        coord_common.write_json_atomic(path, {k: v for k, v in saved.items() if k in live})
    return made


def neglect_titles(dash, rows, run=None, background=True):
    """放置されているタスクの一言 {タスクの id: 一言}。残した一言 (説明が同じもの) か、無ければ neglect_plain_title。
    LLM に読ませる設定のある窓口では、足りない一言を裏で作らせる (次の回から出る)"""
    saved = _sync_live.read_json(os.path.join(dash, NEGLECT_TITLES), {}) or {}
    now_s = time.time()
    out, missing = {}, []
    for r in rows:
        rid, what = str(r.get('id') or ''), str(r.get('what') or '')
        hit = saved.get(rid) or {}
        key = _neglect_title_key(what)
        if hit.get('key') == key and hit.get('title'):
            out[rid] = hit['title']
            continue
        out[rid] = neglect_plain_title(what) or '説明を短くしている途中'
        if _neglect_title_due(hit, key, now_s):
            missing.append(r)
    if missing and (run or (_sync_live.load_config() or {}).get('reading_check')) and not _NEGLECT_TITLE_RUN['busy']:
        def work():
            try:
                make_neglect_titles(dash, missing, run, keep_ids=[r.get('id') for r in rows])
            finally:
                _NEGLECT_TITLE_RUN['busy'] = False
        _NEGLECT_TITLE_RUN['busy'] = True
        if background:
            threading.Thread(target=work, daemon=True).start()
        else:
            work()
    return out



# 中央 (core/central の ledger.ts) が放置の理由に書く文。同じ文であることは test_ledger_tree.py が中央を動かして確認する
STEPS_ALL_CLOSED = '分けた作業は全部終わったのに、このタスクが閉じていない'


def waits_until_time(state, rows, now):
    """分けた作業が全部閉じたという理由の放置のうち、外の出来事か人を待っていて、見直しの時刻がまだ先のタスクの id。
    その時刻まで待つのが正しいので、時刻が来るまで通知だけを出さない (画面に出す放置の件数は変えない)"""
    ledger = {str(r.get('id')): r for part in (state.get('ledger') or {}).values() if isinstance(part, list) for r in part if isinstance(r, dict)}
    def waits(rid):
        r = ledger.get(rid) or {}
        return (r.get('mover') or {}).get('kind') in ('event', 'person') and str(r.get('revisit_at') or '') > now
    return {str(r.get('id')) for r in rows if r.get('reason') == STEPS_ALL_CLOSED and waits(str(r.get('id')))}


def watch_neglect(live_children, now_s=None, notify=None):
    """開いたタスクの放置 (進める人が動いている証拠が何も無いタスク) を毎分、中央に数えさせ、state.json の ledger_neglect に件数といちばん長いタスクを書く。
    担当が生きているか・本人の一覧に何が出ているかは、ここから中央に渡す。新しく放置になったタスクだけ窓口へ 1 通通知、
    同じタスクは放置でなくなるまで重ねない (中央が通知したタスクを覚える)。タスクが閉じられずに放置されても、通知が無いと誰も気づけない"""
    now_s = now_s or time.time()
    now = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s))
    config = _sync_live.load_config() or {}
    alive = {n for n, l in (live_children or {}).items() if isinstance(l, dict) and not l.get('gone')} & set(config.get('children') or {})
    lowered = _sync_live.read_json(_sync_live.LOWERED, {}) or {}
    dash = os.path.dirname(os.path.abspath(_sync_live.STATE))
    with file_lock(_sync_live.STATE):
        state = _sync_live.read_json(_sync_live.STATE, None)
        if not isinstance(state, dict):
            return []
        lowered = coord_common.marks_by_item(lowered, state)  # 下げた状態はタスクに付く
        # 本人の一覧に今出ているチケット (下げて畳んだチケットは本人に見えないので数えない)
        shown = {str(t.get('id')) for t in state.get('todo') or [] if isinstance(t, dict)
                 and not coord_common.lowered_in_effect(lowered.get(t.get('id')), time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s)))}
        hints = {'waiting': coord_common.row_waits(state), 'moved': coord_common.row_moved(state, now_s)}
        found = ledger_central.neglect(dash, alive, shown, now, **hints)
        if not found.get('imported') and ('ledger' in state or 'ledger_done' in state):
            write_state(state, 'sync_live:放置の検出')  # 作業の記録をまだ中央に取り込んでいなければ、取り込んでから数える
            found = ledger_central.neglect(dash, alive, shown, now, **hints)
        rows, summary = found.get('rows') or [], dict(found.get('summary') or ledger_central_summary(now))
        # 画面で放置されているタスクを全部見られるように、タスクごとの短い形も渡す (件数といちばん長いタスクだけでは、どれを直すか分からない)
        # 本人の画面に出すのは、一言 (title)・理由・次に誰が何をすれば進むか (next)・いつから。id・説明の転記は画面に出さない
        titles = neglect_titles(dash, rows)
        summary['rows'] = [{**{k: r.get(k) for k in ('id', 'section', 'reason', 'next', 'since', 'mover')}, 'title': titles.get(str(r.get('id')), '')}
                           for r in rows]
        if isinstance(summary.get('oldest'), dict):
            summary['oldest'] = {**{k: v for k, v in summary['oldest'].items() if k not in ('what', 'waitingOn')},
                                 'title': titles.get(str(summary['oldest'].get('id')), '')}
        same = lambda d: {k: v for k, v in (d or {}).items() if k != 'at'}  # noqa: E731
        if same(state.get('ledger_neglect')) != same(summary):
            state['ledger_neglect'] = summary
            state['updated_at'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
            write_state(state, 'sync_live:放置の検出')
    _sync_live.write_json_atomic(os.path.join(dash, 'neglect-count.json'), {'at': now, 'n': len(rows)})  # 放置の件数の記録 (coord_requests.record_quiet_history が読む)
    quiet = waits_until_time(state, rows, now)
    new = [r for r in found.get('fresh') or [] if str(r.get('id')) not in quiet]  # 外したタスクは中央に「通知した」と書かないので、時刻が来たら新しい放置として出る
    # 通知した時刻を記録、30 分たっても放置のままなら、もう一度窓口を起こす (通知しても手が打たれないと、本人が一覧で見つけるまで残る)
    rewake_path = os.path.join(dash, 'neglect-rewake.json')
    open_ids = {str(r.get('id')) for r in rows}
    told = {k: v for k, v in (_sync_live.read_json(rewake_path, {}) or {}).items() if k in open_ids}
    before = dict(told)
    fresh_ids = {str(r.get('id')) for r in new}
    # 見直しの時刻がまだ先の待ちの放置 (中央の rewakeAfter) は、最初の 1 回だけ通知、見直しの時刻までは起こし直さない (窓口を重くしない)
    again = [r for r in rows if str(r.get('id')) not in fresh_ids and now_s - float(told.get(str(r.get('id')), 0)) >= NEGLECT_REWAKE_S
             and not str(r.get('rewakeAfter') or '') > now and str(r.get('id')) not in quiet]
    send = notify or _sync_live.deliver_to_steward  # 作業の記録の担当へのまとめに入れる (担当がいなければ窓口へ)
    # まとめに入れた通知は、まとめが出る時刻から 30 分を数える (届いてすぐに 2 回目の通知が重ならないように)
    told_s = now_s + (0 if notify else _sync_live.steward_digest_wait_s(now_s))
    urgent_path = os.path.join(dash, 'neglect-urgent.json')  # 2 回目の放置を急ぎで送ったタスク。3 回目からはまとめに入れる
    urgent = {i for i in _sync_live.read_json(urgent_path, []) or [] if i in open_ids}
    if new and send(f'LEDGER-NEGLECT 新しく放置になったタスク {len(new)} 件 (全部で {len(rows)} 件)', neglect_body(new)):
        ledger_central.neglect_told(dash, [r['id'] for r in new], now)
        told.update({str(r['id']): told_s for r in new})
    second = [r for r in again if str(r.get('id')) not in urgent]
    for part, send_part, at in ((second, notify or _sync_live.deliver_to_steward_now, now_s), ([r for r in again if r not in second], send, told_s)):
        if part and send_part(f'LEDGER-NEGLECT {NEGLECT_REWAKE_S // 60} 分たっても放置のままのタスク {len(part)} 件 (全部で {len(rows)} 件)', neglect_body(part)):
            told.update({str(r['id']): at for r in part})
            urgent |= {str(r['id']) for r in part}
    _sync_live.write_json_atomic(urgent_path, sorted(urgent))
    if told != before:
        _sync_live.write_json_atomic(rewake_path, told)
    return new


def neglect_body(rows):
    lines = [f"{r['id']} [{r['section']}] {r['reason']}{' (待っている先: ' + r['waitingOn'] + ')' if r.get('waitingOn') else ''} / 進める人 {r['mover']} / "
             f"{r['since'] or '時刻なし'} から / {str(r.get('what') or '')[:60]}" for r in rows[:NEGLECT_NOTIFY_ROWS]]
    if len(rows) > NEGLECT_NOTIFY_ROWS:
        lines.append(f'ほか {len(rows) - NEGLECT_NOTIFY_ROWS} 件')
    return ('\n'.join(lines) + '\nタスクごとに 1 つ手を打つ: 担当へ渡す (ledger hand <タスクの id> --to child:<担当>) / 本人に聞くチケットに結ぶ (--to owner:<チケット>) / '
            '見直しの時刻を決める (ledger set <タスクの id> --revisit。人を待つタスクは --needs に何を待つかも書く。「〇〇さんの進み」だけでは書いたことにならない) / 済んだなら ledger done <タスクの id> --verified "<何で確認したか>" / '
            'やめるなら ledger drop <タスクの id> --source "<本人の発言の出典>" / 本人の保留なら on_hold へ')


POSTPONED_TIMES = 3  # 人を待つタスクの見直しを、何も変わらないままこの回数延ばしたら、延ばさずに手を決めさせる
POSTPONED_RESETS = {'mover', 'needs', 'what', 'section', 'pr', 'blocked_by'}  # 変われば延ばした回数を数え直す欄。status は「動き 0 件」と書くだけでも変わるので入れない


def postponed_times(events):
    """タスクの出来事 (ledger_central.history) から、最後に進め方が変わった後に見直しの時刻を延ばした回数。最初の 1 回は設定なので数えない"""
    sets = 0
    for e in events:
        words = set(str(e.get('detail') or '').split()) if e.get('kind') == 'changed' else set()
        if e.get('kind') != 'changed' or words & POSTPONED_RESETS:
            sets = 0
        if 'revisit_at' in words or e.get('kind') == 'added':  # 足すときは見直しの時刻も決めている
            sets += 1
    return max(sets - 1, 0)


def watch_postponed(state=None, notify=None, history=None):
    """人を待つタスクのうち、見直しを POSTPONED_TIMES 回以上延ばして何も変わっていないものを、作業の記録の担当に通知し、手を 1 つ決めさせる。
    放置の件数 (ledger_neglect) には足さない。同じタスクは、さらに POSTPONED_TIMES 回延ばすまで重ねない。
    出来事を読むのは、見直しの時刻が前の回から変わったタスクだけ"""
    state = _sync_live.read_json(_sync_live.STATE, {}) if state is None else state
    dash = os.path.dirname(os.path.abspath(_sync_live.STATE))
    path = os.path.join(dash, 'postponed.json')
    before, now, due = _sync_live.read_json(path, {}) or {}, {}, []
    for section, rows in (state.get('ledger') or {}).items():
        for r in rows if section != 'on_hold' and isinstance(rows, list) else []:
            if not isinstance(r, dict) or (r.get('mover') or {}).get('kind') != 'person':
                continue
            rid, seen = str(r.get('id')), before.get(str(r.get('id'))) or {}
            mark = [r.get('revisit_at'), r.get('needs')]
            times = seen['times'] if seen.get('mark') == mark else postponed_times((history or ledger_central.history)(dash, rid, 500))
            told = min(seen.get('told', 0), times)  # 数え直しになったら、通知した回数も戻す
            now[rid] = {'mark': mark, 'times': times, 'told': told}
            if times >= max(POSTPONED_TIMES, told + POSTPONED_TIMES):
                due.append((times, rid, r))
    due.sort(key=lambda d: (-d[0], d[1]))
    if due and (notify or _sync_live.deliver_to_steward)(f'LEDGER-POSTPONED 見直しを {POSTPONED_TIMES} 回以上延ばして変わっていないタスク {len(due)} 件', postponed_body(due)):
        for times, rid, _ in due:
            now[rid]['told'] = times
    if now != before:
        _sync_live.write_json_atomic(path, now)
    return [rid for _, rid, _ in due]


def postponed_body(due):
    return ('\n'.join(f"{rid} {times} 回 / 待つ相手 {(r.get('mover') or {}).get('name') or '名前なし'} / {str(r.get('what') or '')[:50]}" for times, rid, r in due)
            + '\n見直しの時刻だけを延ばさず、タスクごとに 1 つ決める (放置の件数には入れていない。本人の画面にも出ない):\n'
            '- 相手に聞く: だれに・何を・いつ聞くかを決めて書く (ledger set <タスクの id> --needs "<聞くことと、答えが来る時>" --revisit <時刻>)\n'
            '- やめる: ledger drop <タスクの id> --why "<理由>" (本人が頼んだタスクは --source に本人の発言の出典が要る)\n'
            '- チケットにする: 本人の判断が要る物だけ (ledger hand <タスクの id> --to owner:<チケット>)\n'
            'status を読んで、待つ物が本当に進んでいたタスクは、次に待つ物を needs に書き直す (回数は数え直しになる)')


def ledger_central_summary(now):
    return {'count': 0, 'oldest': None, 'ids': [], 'at': now}


FOLDED_SEEN = os.path.join(_sync_live.DASH, 'folded-waiting-seen.json')


def watch_folded(now_s=None, notify=None, seen_path=None, state=None, answers=None, lowered_path=None):
    """本人が下げて畳んだチケットを見る (止めない)。
    - 下げた後に本人が答え・コメントしたチケットは畳みを外す (外の中継など、画面のサーバーを通らない答えも拾う)
    - 本人の答え待ちで一覧にあるのに畳まれて 6 時間を超えたチケットを、止まっている担当の作業と一緒に窓口へ通知する。同じチケットは 6 時間ごと
    畳んだチケットが消えたままになるのを、本人の注意力に頼らずに見つける"""
    now_s = now_s or time.time()
    lowered_path = lowered_path or _sync_live.LOWERED
    state = _sync_live.read_json(_sync_live.STATE, {}) if state is None else state
    lowered = coord_common.marks_by_item(_sync_live.read_json(lowered_path, {}), state)  # 下げた状態はタスクに付く。今のチケットに広げる
    answers = _sync_live.read_json(_sync_live.ANSWERS, []) if answers is None else answers
    unfolded = [k for k in coord_common.answered_after_lowered(lowered, answers)
                if coord_common.unfold_lowered(k, '下げた後に本人が答え・コメントした (監視が外した)', path=lowered_path, state=state)]
    if unfolded:
        print('畳みを外した (下げた後に本人がコメントした): ' + ' '.join(unfolded), flush=True)
        lowered = coord_common.marks_by_item(_sync_live.read_json(lowered_path, {}), state)
    path = seen_path or FOLDED_SEEN
    seen = _sync_live.read_json(path, {})
    due = [(t, h) for t, h in coord_common.folded_waiting_items(state, lowered, now_s)
           if now_s - seen.get(t['id'], 0) >= coord_common.FOLDED_WAIT_HOURS * 3600]
    if due:
        lines = []
        for t, h in due:
            work = coord_common.work_waiting_on_item(state, t['id'])
            lines.append(f"{t['id']} (下げて {int(h)} 時間・担当 {t.get('child') or t.get('task') or '無し'}) {str(t.get('title'))[:50]}"
                         + ''.join(f'\n  止まっている作業: {w}' for w in work) + ('' if work else '\n  止まっている作業: 見つからない'))
            seen[t['id']] = now_s
        (notify or _sync_live.notify_coordinator)(f'FOLDED-WAITING 本人の答え待ちなのに畳まれて 6 時間を超えたチケット {len(due)} 件', '\n'.join(lines)
            + '\n本人には一覧の下に畳まれて見えていない。窓口が「一覧に戻した」と言っても本人には見えない。止まっている作業があれば、'
              '本人に 1 行で「下げた X で Y が止まっている」と通知するか、待たずに進められる形に直す。畳みは、本人がコメントすると' + layers.scripts_word() + 'が外す。窓口が todo edit で書き直しただけでは外れない (外すなら --unfold を付ける)')
        _sync_live.write_json_atomic(path, {k: v for k, v in seen.items() if any(t.get('id') == k for t in state.get('todo') or [])})
    return unfolded, [t['id'] for t, _ in due]


def watch_item_tasks(state=None, notify=None, children=None):
    """一覧と待ちに、開いたタスクに結ばれていないチケットがあれば窓口へ通知する (カードの左上が空になる)。受け付けで止めているので 0 枚のはずで、
    出るのは、出した後にタスクだけが閉じたとき。同じチケットの同じ理由では 1 回だけ"""
    state = _sync_live.read_json(_sync_live.STATE, {}) if state is None else state
    path = os.path.join(_sync_live.DASH, 'item-task-gaps.json')
    now = {t.get('id'): why for t, why in coord_common.items_without_task(state, children)}
    told = _sync_live.read_json(path, {})
    new = {k: v for k, v in now.items() if told.get(k) != v}
    if new and not (notify or _sync_live.notify_coordinator)(
            f'ITEM-NO-TASK {len(new)} 枚', '開いたタスクに結ばれていないチケットがある (本人の画面で、カードの左上のタスクが空か、記録に無い id になる):\n'
            + '\n'.join(f'- {k}: {v}' for k, v in new.items())
            + '\ncoord.py todo edit <チケット> --field task --value <開いたタスクの id> で結ぶ。合うタスクが無ければ coord.py ledger add で作る (近いだけの別の話には結ばない)'):
        return []
    if now != told:
        _sync_live.write_json_atomic(path, now)
    return sorted(new)


def watch_closed_items(state=None, notify=None):
    """閉じたチケットが前に見た時より減ったか、読めなくなったら窓口へ通知する。一覧へ戻した分は、減っても通知しない。
    減ったままでは、本人の答えと承認の照合が静かに外れる。同じ理由では 1 回だけ"""
    path = os.path.join(_sync_live.DASH, 'closed-items-seen.json')
    seen = _sync_live.read_json(path, {}) or {}
    send = notify or _sync_live.notify_coordinator
    state = _sync_live.read_json(_sync_live.STATE, None) if state is None else state
    if not isinstance(state, dict):
        return None
    try:
        now = {str(i) for i in coord_closed.ids(state) if i is not None}
    except coord_closed.ClosedUnreadable as e:
        if seen.get('error') != str(e) and send('CLOSED-ITEMS 閉じたチケットを読めない', f'{e}\n答えの照合と、閉じたチケットを読むコマンドはエラーで止まる。'
                                                '本人の一覧と答えの受け取りは動く。夜の控え (night/backup) から戻す'):
            _sync_live.write_json_atomic(path, {**seen, 'error': str(e)})
        return None
    before = seen.get('ids') or []
    back, lost = coord_closed.shrunk(before, state)
    if lost and not send(f'CLOSED-ITEMS 閉じたチケットが {len(before)} 件から {len(now)} 件に減った', f'一覧・待ち・下書きにも無い物が {len(lost)} 件: '
                         + ' '.join(lost[:20]) + (f'\n一覧などに戻した物は {len(back)} 件' if back else '') + '\n消した覚えが無ければ、夜の控え (night/backup) から戻す'):
        return None
    if set(before) != now or 'error' in seen:
        _sync_live.write_json_atomic(path, {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'ids': sorted(now)})
    return lost


UNOWNED_PRS_SEEN = os.path.join(_sync_live.DASH, 'unowned-prs-seen.json')


def unowned_prs_hour():
    """担当の無い PR を通知する時 (レイヤーの値 unowned_prs_hour。既定 9)。この時より後の最初の周期で 1 日 1 回"""
    return int(layers.value('unowned_prs_hour', 9))


def notify_unowned_prs(now_s=None, prs=None, notify=None, seen_path=None):
    """開いた PR (プロジェクトのリポジトリ) で --pr のタスクが作業の記録に無いものを、1 日 1 回窓口へ通知する (止めない)。
    通知しないと、担当の無い PR が --pr の無いタスクに置かれたまま長く止まる"""
    now_s = now_s or time.time()
    lt = time.localtime(now_s)
    day = time.strftime('%Y-%m-%d', lt)
    path = seen_path or UNOWNED_PRS_SEEN
    if lt.tm_hour < unowned_prs_hour() or _sync_live.read_json(path, {}).get('day') == day:
        return None
    prs = coord_common.open_prs() if prs is None else prs
    if prs is None:
        return None  # コードホストが読めない。次の周期で読み直す
    missing = coord_common.prs_without_rows(_sync_live.read_json(_sync_live.STATE, {}), prs)
    _sync_live.write_json_atomic(path, {'day': day, 'missing': [p['ref'] for p in missing]})
    if missing:
        (notify or _sync_live.notify_coordinator)(f'PR-NO-ROW 開いた PR で --pr のタスクが無いもの {len(missing)} 本', '\n'.join(
            f"{p['ref']} {p['head']} ({p['author']}) {str(p['title'])[:50]}\n  {coord_common.pr_row_add_hint(p)}" for p in missing)
            + '\n動かす人 (--to) は今その PR を持つ担当か coord。もう要らない PR は閉じる。1 日 1 回の通知')
    return missing


AUDIT_WATCH_SEEN = os.path.join(_sync_live.DASH, 'audit-watch-seen.json')


def audit_watch(config=None, answers=None, send=None, seen_path=None):
    """config の auditor_watch (監査役に監視を頼まれたチケットの id) に本人の答え・コメントが入ったら、監査役へ AUDIT-WATCH をすぐ送る。
    1 時間ごとの通知を待つと、監視を頼まれたチケットへのコメントが監査役に遅れて届く。
    初めて動いたときは今までの答えを見たことにする (古い答えをまとめて送らない)。送れなかった答えは次の周期で送り直す"""
    config = _sync_live.load_config() if config is None else config
    watch = set((config or {}).get('auditor_watch') or [])
    auditor = _sync_live.auditor_child(config)
    path = seen_path or AUDIT_WATCH_SEEN
    answers = _sync_live.read_json(_sync_live.ANSWERS, []) if answers is None else answers
    seen = _sync_live.read_json(path, None)
    if seen is None:
        _sync_live.write_json_atomic(path, {'next': len(answers)})
        return []
    start = int(seen.get('next') or 0)
    if not watch or not auditor:
        _sync_live.write_json_atomic(path, {'next': len(answers)})
        return []
    send = send or _sync_live.send_to_child
    sent, nxt = [], len(answers)
    for idx in range(start, len(answers)):
        a = answers[idx]
        if a.get('question_id') not in watch:
            continue
        choices = ' / '.join(c for c in a.get('choices') or [] if c and c != 'コメント') or '-'
        note = str(a.get('note') or '').strip()
        body = (f"監視を頼まれたチケット {a['question_id']} に本人の答えが入った: answers[{idx}] {a.get('at')} 選択: {choices}"
                + (f"\n記述: {note}" if note else '') + f"\n全文は coord.py answers show {idx}。監視が済んだら config の auditor_watch から外す")
        if not send(auditor, f"AUDIT-WATCH {a['question_id']}", body):
            nxt = idx  # 送れなかったところから次の周期でやり直す
            break
        sent.append(idx)
    _sync_live.write_json_atomic(path, {'next': nxt})
    return sent
