# 担当の会話の今の状態を 60 秒ごとに dashboard/live.json に書く (読み取りだけ)。窓口の更新が遅れても、ここは実物に追従する
# 本人が担当のセッションに直接書いた新しいメッセージを見つけたら、窓口へ "DIRECT <担当>" を送る (窓口が監視しなくても届く)
import json, os, re, shutil, subprocess, sys, threading, time
import agent
if __name__ == '__main__':  # sync_notices・sync_watches が import sync_live で、動いているこのモジュールを読むように
    sys.modules.setdefault('sync_live', sys.modules['__main__'])
import coord_checks
import coord_ci_cost
import coord_cut
import coord_movers
import coord_stats
import layers
import machine
import runtime
import coord_flow
import coord_chat
import coord_compact
import coord_events
import coord_common  # noqa: E402
import sync_counts
# ANSWERS・LOWERED・inbox_messages は、分けたモジュールとテストが sync_live.<名前> で読む
from coord_common import (TODO_WAITING, ANSWERS, LOWERED, read_reports, HERE, LIVE as OUT, DASH, STATE, replace_owner_names, coord_resources_cli, load_config, notify_coordinator, read_json, write_json_atomic, file_lock, inbox_messages)

# 担当ごとに、通知済みの「本人の直接の書き込み」の時刻 (observedAt ms)。既読位置の正本
DIRECT_NOTIFIED = os.path.join(DASH, 'direct-notified.json')
# 担当ごとに、通知済みの「止まり」(実行環境の state=blocked) の開始時刻。同じ止まりで通知を重ねない
STALL_NOTIFIED = os.path.join(DASH, 'stall-notified.json')
# 本人が担当のセッションに書いた文に数えない、実行環境と窓口が担当の会話に入れる文の頭 (受信の通知・再起動の通知・利用枠が戻った後の自動の続き) は
# runtime.injected_prefixes() (使うときに読む)。数えると、実行環境が数十秒おきに入れる文を本人の書き込みと取り違える。どの文かは実行環境のアダプターが持つ
STALL_NOTIFY_AFTER_S = 600  # 操作の許可の確認・担当の画面の選択肢で 10 分止まったら窓口に通知する
HOST_NOTIFIED = None  # PC 全体の通知の記録 (None なら使う時に layers.pc_state で引く。テストでフォルダを差すときに替える)
GIB = 1024 ** 3
DISK_LOW_GIB = 30  # 既定。満杯になると書き込みが止まり、全部の worktree が止まる (どう止まるかは PC の言葉 disk_full)。値 disk_low_gib で替える
DISK_CRITICAL_GIB = 10  # 既定。値 disk_critical_gib で替える
DISK_CLEAN_EVERY_S = 3 * 3600  # 片付けを流す間隔の下限。使っている途中の物は残るので、すぐ流し直しても空きは増えない
DISK_CLEAN_TIMEOUT_S = 30 * 60
DISK_CLEAN_IN_TEST = False  # テストが試しのコマンドで流すときだけ True にする
DISK_LOW_RENOTIFY_S = 3 * 3600
DISK_CRITICAL_RENOTIFY_S = 1800
CONTAINER_CHECK_TIMEOUT_S = 20
CONTAINER_NOTIFY_AFTER_S = 600  # 起動し直しの間に鳴らさない
CONTAINER_RENOTIFY_S = 3600
SERVER_FAILS_TO_RESTART = 2  # 毎分見て、2 回続けて答えなければ再起動する (restart.sh の再起動の数秒では再起動しない)
SERVER_WATCH_EVERY_S = 5  # ダッシュボードの監視は別の糸で 5 秒ごと。2 回続けて答えなければ再起動する (最長でおよそ 15 秒。restart.sh の 1 秒の止まりでは再起動しない)
SERVER_RESTARTS_PER_HOUR = 3  # これを超えたら再起動を止めて SERVER-DOWN で通知する (再起動の繰り返しで隠さない)
# PC の負荷が高い時は、生きているサーバーの答えも遅れる。短い待ちのままだと、遅れて 200 を返す server.py を「答えない (ハング)」と見て
# 再起動し、止めたことで Connection refused が続く。
# 1 分平均が CPU の数の coord_common.busy_load_per_cpu() 倍を超えたら、待ちを延ばし、プロセスが生きている時は続けて答えない回数を増やしてから再起動する
SERVER_PROBE_TIMEOUT_S = 5
SERVER_BUSY_PROBE_TIMEOUT_S = 60  # 負荷が高いと、生きているサーバーでも /api/state に数十秒かかる
SERVER_BUSY_FAILS_TO_RESTART = 4
SERVER_WATCH_LOG = os.path.join(DASH, 'server-watch.log')


def tail(sid, n=120):
    """担当のセッションの会話の終わり (インターフェース runtime.chat_view の一般の形)。読めなければ例外 (その担当は error として書く)"""
    view = runtime.chat_view(load_config(), sid, n)
    if view is None:
        raise RuntimeError(f'{runtime.name()} から担当の会話を読めない (実行環境のアダプターが無い)')
    return view


def agent_states():
    """セッションごとの状態 (working / done / blocked) と、止まっているときのツールの名前 (インターフェース runtime.session_states)。キーはセッションの id をそろえた形"""
    return {coord_common.session_key(sid): st for sid, st in runtime.session_states(load_config()).items()}


def container_usage():
    # コンテナのメモリの使用量 (全部のコンテナの合計 / コンテナの仕組みが使えるメモリ。窓口どうしで 50 秒のコピーを共有する)。ダッシュボードのヘッダーにいつも出し、目安 (warn_ratio) を超えたら窓口へ通知する (読むだけ。止めるのは coord-resources reclaim)
    if not machine.has_containers():
        return None  # この PC はコンテナを使わない。ヘッダーにも出さない
    try:
        r = subprocess.run([coord_resources_cli(), 'usage', '--json'], capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout) if r.returncode == 0 else {'error': (r.stderr or r.stdout)[-200:]}
    except Exception as e:  # noqa: BLE001  使用量が取れなくても担当の状態は書く
        return {'error': repr(e)[:200]}


# 1 周の締め切り。 worktree の一覧と担当ごとのチャットの読み取りを並べて走らせ、締め切りまでに読めなかった担当は前の回の状態に「古い」と書き添えて書く。
# 負荷が高いと実行環境の CLI が遅く、1 人ずつ順に読むと live.json が長く書かれない
SNAPSHOT_DEADLINE_S = 90
SNAPSHOT_POOL = None


def gather(calls, deadline_s=SNAPSHOT_DEADLINE_S):
    """{キー: 関数} を並べて走らせ、締め切りまでの結果 {キー: ('ok', 値) / ('error', 例外) / ('late', None)}。遅い呼び出しは裏で走らせたまま (待たない)"""
    import concurrent.futures as cf
    global SNAPSHOT_POOL
    if SNAPSHOT_POOL is None:
        SNAPSHOT_POOL = cf.ThreadPoolExecutor(max_workers=8, thread_name_prefix='snapshot')
    futs = {k: SNAPSHOT_POOL.submit(fn) for k, fn in calls.items()}
    cf.wait(list(futs.values()), timeout=deadline_s)
    out = {}
    for k, f in futs.items():
        if not f.done():
            out[k] = ('late', None)
        elif f.exception() is not None:
            out[k] = ('error', f.exception())
        else:
            out[k] = ('ok', f.result())
    return out


def missing_marks(missing, before, last_at_ms, now_s):
    """セッションが実行環境の一覧に載っていない担当の状態に足す欄。載っていれば {}。
    実行環境が起動し直した直後は、一覧に一部の担当しか載らない。その間も会話は動いているので、載っていないだけで「無い」とは書かない。
    載らなくなってから (missing_since) と、会話の最後の動きからの、どちらも GONE_CONFIRM_S たったときだけ gone にする"""
    if not missing:
        return {}
    since = (before or {}).get('missing_since') or now_s
    return {'missing_since': since, **({'gone': True} if now_s - max(since, (last_at_ms or 0) / 1000) >= GONE_CONFIRM_S else {})}


def snapshot(deadline_s=SNAPSHOT_DEADLINE_S, previous=None, now_s=None):
    live, raw_direct = {}, {}
    now_s = time.time() if now_s is None else now_s
    children = load_config()['children']
    # 監視が送った要約のコマンドは、本人の書き込みに数えない
    compact_seen = read_json(os.path.join(DASH, coord_compact.COMPACT_STATE), {})
    got = gather({'__ps__': agent_states, '__containers__': container_usage, **{name: (lambda sid=sid: tail(sid)) for name, sid in children.items()}}, deadline_s)
    kind, states = got['__ps__']
    if kind != 'ok':
        print('ps error', states if kind == 'error' else f'{deadline_s} 秒で終わらない', flush=True); states = {}
    prev = (read_json(OUT, {}) if previous is None else previous).get('children') or {}
    for name, sid in children.items():
        kind, p = got[name]
        if kind == 'late':
            # 締め切りに間に合わなかった。前の回の状態に古いと書き添えて残す (live.json の書き込みを止めない)
            live[name] = {**(prev.get(name) or {}), 'stale': f'{deadline_s} 秒で読めなかった (前の回の状態)'}
            continue  # 本人の直接の書き込みは、読めた回にだけ見る (空を入れると既読の記録が崩れる)
        if kind == 'error':
            e = p
            live[name] = {'error': str(e)[:200], **missing_marks(coord_common.session_gone(sid, set(states)), prev.get(name), None, now_s)}; continue
        pending, pending_item, last_text, last_at, direct, direct_at = [], None, '', None, '', None
        for q in p.get('questions') or []:  # 担当の画面に出て答えを待っている選択肢のウィンドウ (いちばん新しいもの)
            pending, pending_item = list(q.get('headers') or []), q.get('id')
        for m in p.get('messages') or []:
            text = m.get('text') or ''
            # 本人が担当のセッションに直接書いたもの。送り手の分からない文は本人の文に数えない
            same = [o for o, x in children.items() if x and x == sid] or [name]
            if m.get('role') == 'user' and text and m.get('sender') == 'owner' and not text.lstrip().startswith(agent.injected_prefixes()) \
                    and not coord_compact.sent_by_watch(compact_seen, same, text, m.get('at_ms')):
                direct, direct_at = text, m.get('at_ms')
            if m.get('role') == 'assistant' and text:
                last_text, last_at = text, m.get('at_ms')
        live[name] = {'working': bool(p.get('working')), 'pending_in_session': pending, 'pending_item': pending_item,
                      'last_text': replace_owner_names(last_text[-400:]),
                      'last_at': time.strftime('%H:%M', time.localtime(last_at / 1000)) if last_at else None,
                      'last_at_ms': last_at,
                      'direct_user_text': replace_owner_names(direct[:300]), 'direct_user_at_ms': direct_at}
        reports = read_reports(name)
        if reports:
            live[name]['last_report'] = {'at': reports[-1].get('at'), 'text': replace_owner_names(str(reports[-1].get('text'))[:300])}
        st = states.get(coord_common.session_key(sid)) or {}
        # worktree かセッションを閉じたのに登録に残っている担当は gone (送っても届かない)
        live[name].update(missing_marks(coord_common.session_gone(sid, set(states)), prev.get(name), last_at, now_s))
        if st.get('state') == 'blocked':
            # 操作の許可の確認か担当の画面の選択肢で止まっている (どちらで止まるかはエージェントと実行環境の設定による)。止まっている間、窓口からの連絡は届かない
            live[name]['blocked'] = {'since': time.strftime('%m-%d %H:%M', time.localtime(st['since_ms'] / 1000)) if st.get('since_ms') else None,
                                     'since_ms': st.get('since_ms'), 'tool': st.get('tool'), 'tool_input': replace_owner_names(st.get('tool_input') or '')}
        raw_direct[name] = (direct, direct_at)
    kind, containers = got['__containers__']
    containers = containers if kind == 'ok' else {'error': f'{deadline_s} 秒で読めなかった' if kind == 'late' else repr(containers)[:200]}
    return {'checked_at': time.strftime('%H:%M:%S'), 'children': live, 'containers': containers}, raw_direct


# 担当やその監視が、ほかの担当の会話に送る文の書き出し。本人の書き込みではない (送った記録は events の coord_send に via=担当 で残す)
WORKER_SEND_HEAD = re.compile(r'窓口の担当 (\S+?) (?:の監視|の見張り)?から')


def not_owner_writing(text):
    """窓口に通知しない文か: 会話を要約するコマンドだけの文 (仕事の指示でない) と、窓口の頭書きで始まる文 (セッションを起動し直した時の
    最初の文など、coord.py send を通らずに窓口が入れたもの)"""
    s = str(text or '').strip()
    return bool(s) and (s == agent.compact_command() or s.startswith(coord_common.COORD_HEADER))


def notify_new_direct(raw_direct):
    notified = read_json(DIRECT_NOTIFIED, {})
    # 初めて見る担当 (config.json に足した担当) は、今ある書き込みを既読として始める (起動直後に古い書き込みで通知を撒かない)
    fresh = {name: at for name, (_, at) in raw_direct.items() if name not in notified}
    notified.update(fresh)
    changed = bool(fresh)
    sent = read_json(os.path.join(DASH, 'sent-by-coord.json'), {})
    sids = (load_config() or {}).get('children') or {}
    for name, (text, at) in raw_direct.items():
        # 同じセッションを 2 つの担当の名前で持つことがある。片方の名前で送った文も窓口の文
        mine = [x for other, s in sids.items() if s and s == sids.get(name) for x in sent.get(other, [])] or sent.get(name, [])
        if at and at > (notified.get(name) or 0) and ' '.join((text or '').split())[:200] in mine:
            # 窓口が coord.py send で送った文。本人の書き込みではないので通知せずに既読にする
            notified[name] = at; changed = True
            continue
        if at and at > (notified.get(name) or 0) and not_owner_writing(text):
            notified[name] = at; changed = True
            continue
        sender = WORKER_SEND_HEAD.match(str(text or '').lstrip())
        if at and at > (notified.get(name) or 0) and sender:
            try:
                coord_events.add('coord_send', child=name, body=str(text)[:1500], via=f'担当 {sender.group(1)}', auto=True, key=f'worker-send:{name}:{at}')
            except Exception as e:  # noqa: BLE001  記録できなくても監視は止めない
                print('events record error', e, flush=True)
            notified[name] = at; changed = True
            continue
        if at and at > (notified.get(name) or 0) and name == (load_config() or {}).get('auditor'):
            # 監査役のセッションへの本人の書き込みは監査役が自分で読んで動く。窓口へ回すと窓口の inbox が埋まるだけ
            notified[name] = at; changed = True
            continue
        if at and at > (notified.get(name) or 0):
            when = time.strftime('%m-%d %H:%M', time.localtime(at / 1000))
            queue_direct(name, f'[{when}] 本人が{layers.child_word()}の{session_place()} ({name}) に直接書いた:\n{coord_cut.cut(text, 1500, coord_cut.chat_how(time.strftime("%Y-%m-%d %H:%M", time.localtime(at / 1000)), name), lines=True)}', time.time())
            # 通知の成否にかかわらず既読にする (失敗は notify.log に残る。coord.py resume が NG を拾う)
            notified[name] = at; changed = True
    if changed:
        write_json_atomic(DIRECT_NOTIFIED, notified)
    flush_direct(time.time())


DIRECT_DIGEST_S = 1800  # 同じ担当のセッションへの書き込みは 30 分に 1 通にまとめる


def direct_pending_path():
    return os.path.join(DASH, 'direct-pending.json')


def queue_direct(name, text, now_s):
    """本人が担当のセッションに書いた文を、担当ごとに溜める (窓口へは担当ごとに 30 分に 1 通のまとめで足りる)。flush_direct で出す"""
    try:
        coord_flow.record_owner_child_chat(name, text)
    except Exception as e:  # noqa: BLE001
        print('events record error', e, flush=True)
    pending = read_json(direct_pending_path(), {})
    pending.setdefault('items', {}).setdefault(name, []).append(text)
    write_json_atomic(direct_pending_path(), pending)


DIRECT_BODY = 4000


def direct_body(name, texts):
    """溜めた文を新しい方から DIRECT_BODY 字まで入れる。入らない古い文は、件数と全文を読むコマンドを頭に書く"""
    keep, total = [], 0
    for t in reversed(texts):
        if keep and total + len(t) > DIRECT_BODY:
            break
        keep.append(t)
        total += len(t)
    left = len(texts) - len(keep)
    head = [f'(古い {left} 件はここに入れていない。全文: coord-transcript {name} --who owner --full)'] if left else []
    return '\n\n'.join(head + keep[::-1])


def flush_direct(now_s, send=None):
    send = send or notify_coordinator
    pending = read_json(direct_pending_path(), {})
    items, last = pending.get('items') or {}, pending.setdefault('last_sent', {})
    flushed = False
    for name in list(items):
        if not items[name] or now_s - float(last.get(name) or 0) < DIRECT_DIGEST_S:
            continue
        texts = items.pop(name)
        subject = f'DIRECT {name}' + (f' ({len(texts)} 件)' if len(texts) > 1 else '')
        send(subject, direct_body(name, texts))
        last[name] = now_s
        flushed = True
    if flushed:
        write_json_atomic(direct_pending_path(), pending)


GONE_NOTIFIED = os.path.join(DASH, 'gone-notified.json')
GONE_CONFIRM_S = 300  # 一覧に載らないまま会話も動かずにこれだけたったら、セッションが無いと数える (missing_marks)


def notify_gone_children(data, notify=None):
    """登録に残っているのにセッションがどこにも開いていない担当を、窓口へ 1 回通知する (開き直したら次に消えたときにまた通知する)。
    通知しないと、閉じた担当へ送り続けてどれも届かない。起動し直しの間だけ載っていない担当は、gone にならない (missing_marks)"""
    notify = notify or notify_coordinator
    notified = read_json(GONE_NOTIFIED, {})
    gone = sorted(n for n, l in data['children'].items() if l.get('gone'))
    told = []
    for name in gone:
        if name in notified:
            continue
        held = len(coord_common.peek_outbox(name))
        role = '監査役' if name == (load_config() or {}).get('auditor') else '担当'
        notify(f'CHILD-GONE {name}',
               f"{role} {name} は config.json の登録に残っているが、{session_place()}がどこにも開いていない。送っても届かない"
               + (f" (送信キューに {held} 通: dashboard/child-outbox/{name}.jsonl)" if held else '')
               + f"。閉じたなら coord.py child archive {name} で外し、仕事が残っていれば引き継ぐ担当を立てて送信キューを送る。作り直したなら config.json のセッションを替える")
        told.append(name)
    keep = {n: v for n, v in notified.items() if n in gone}
    keep.update({n: time.strftime('%Y-%m-%d %H:%M') for n in told})
    if keep != notified:
        write_json_atomic(GONE_NOTIFIED, keep)
    hand_gone_children(keep, notify)
    return told


GONE_HANDED = os.path.join(DASH, 'gone-handed.json')


def hand_gone_children(gone_since, notify, now_s=None):
    """セッションが無くなって 30 分たった担当の、作業の記録のタスクを窓口へ移して通知する (閉じる処理を通らずに消えた担当の持ち物を残す)。
    担当を閉じたら、持っているタスクは窓口へ移る"""
    now_s = now_s or time.time()
    handed = read_json(GONE_HANDED, {})
    done = []
    for name, since in gone_since.items():
        try:
            since_s = time.mktime(time.strptime(since, '%Y-%m-%d %H:%M'))
        except (TypeError, ValueError):
            continue
        if handed.get(name) == since or now_s - since_s < coord_movers.GONE_HAND_S:
            continue
        rows = coord_movers.hand_to_coord(STATE, name, f'{session_place()}が {since} から無い', now_s)
        handed[name] = since
        done.append(name)
        if rows:
            notify(f'CHILD-GONE-HANDED {name}',
                   f"{name} の{session_place()}が {since} から無いので、持っていたものを窓口へ移した。作業の記録のタスク {len(rows)} 件"
                   + f" ({' '.join(rows[:10])})。\n"
                   + '続ける担当を決めて ledger set で渡すか、窓口で片付ける。担当が戻ったなら渡し直す')
    keep = {n: v for n, v in handed.items() if n in gone_since}
    if done or keep != handed:
        write_json_atomic(GONE_HANDED, keep)
    return done


def notify_stalls(data):
    notified = read_json(STALL_NOTIFIED, {})
    changed = False
    for name, l in data['children'].items():
        b = l.get('blocked')
        if not b or not b.get('since_ms'):
            continue
        if time.time() - b['since_ms'] / 1000 < STALL_NOTIFY_AFTER_S or notified.get(name) == b['since_ms']:
            continue
        what = f"ツール {b['tool']} の許可待ち: {b['tool_input']}" if b.get('tool') and b['tool'] != agent.ask_ui_tool() else f"{session_place()}の選択肢: {' / '.join(pending_choices(l)) or b.get('tool') or '不明'}"
        notify_coordinator(f'STALLED {name}', f"{b['since']} から止まっている ({what})。止まっている間は{layers.parent_word()}からの連絡が届かない。本人に{session_place()}で答えてもらう必要がある")
        notified[name] = b['since_ms']; changed = True
    if changed:
        write_json_atomic(STALL_NOTIFIED, notified)


# 担当の画面に出た選択肢のウィンドウ (エージェントの選択肢のツール) は、見つけたらすぐ取り消し、画面で聞かずに窓口へ送らせる (インターフェース runtime.cancel_question)。
# ウィンドウが出ている間、担当は止まり、窓口からの連絡も届かない。
# エージェントのフックがウィンドウを出させないのが先で、これはフックをすり抜けたウィンドウの後始末。監査役と、本人が担当のセッションで「選択肢で聞いて」と言った担当は外す
QUESTION_CANCELLED = os.path.join(DASH, 'question-cancelled.json')
# 取り消した後、その担当のチケットが一覧に出るまで監視する (取り消しだけで終えると、担当がセッションの本文で本人に聞き続けてチケットが出ない。正常な流れに戻すところまでやる)
QUESTION_FOLLOWUP = os.path.join(DASH, 'question-cancel-followup.json')
QUESTION_FOLLOWUP_S = 20 * 60


def owner_asked_for_choices():
    """本人が「選択肢で聞いて」と頼むときの言い回し (レイヤーの値 owner_asked_for_choices。無ければ空で、どの担当も外さない)"""
    return tuple(layers.value('owner_asked_for_choices') or ())


def auditor_child(config):
    a = (config or {}).get('auditor')
    return a.get('child') if isinstance(a, dict) else a


def _ask_kind():
    """担当が窓口へ答えを待つ質問を送るメッセージの種類の呼び名 (実行環境の言葉。無ければ「質問」)"""
    return runtime.word('ask_kind')


def run_cancel_question(sid):
    """担当のセッション sid の選択肢のウィンドウを取り消す。(取り消せたか, 説明の文)"""
    return runtime.cancel_question(load_config(), sid)


def cancel_child_questions(data, raw_direct, config=None, run=run_cancel_question, notify=None, now_s=None):
    """ウィンドウが出ている担当のウィンドウを取り消し、窓口へ 1 行で通知する。同じウィンドウは 1 回だけ試す (失敗も通知して、繰り返さない)。
    run(セッション) → (取り消せたか, 説明の文)"""
    config = config or load_config()
    notify = notify or notify_coordinator
    children, auditor = config.get('children') or {}, auditor_child(config)
    tried = read_json(QUESTION_CANCELLED, {})
    changed = False
    for name, l in (data.get('children') or {}).items():
        item = l.get('pending_item')
        if not item or not pending_choices(l) or name == auditor or name not in children or tried.get(name) == item:
            continue
        direct = ((raw_direct or {}).get(name) or ('', None))[0] or ''
        if any(w in direct for w in owner_asked_for_choices()):
            continue
        ok, detail = run(children[name])
        what = ' / '.join(pending_choices(l))[:80]
        if ok:
            notify(f'QUESTION-CANCELLED {name}', f'{name} の{session_place()}の選択肢のウィンドウ ({what}) を自動で取り消し、{session_place()}で聞かずに {_ask_kind()} で窓口へ送るよう答えた。'
                   f'窓口は届いた質問を一覧のチケットにする ({QUESTION_FOLLOWUP_S // 60} 分たってもチケットが出なければ通知する)')
            follow = read_json(QUESTION_FOLLOWUP, {})
            follow[name] = {'at_s': now_s if now_s is not None else time.time(), 'what': what}
            write_json_atomic(QUESTION_FOLLOWUP, follow)
        else:
            notify(f'QUESTION-CANCEL-FAILED {name}', f'{name} の{session_place()}の選択肢のウィンドウ ({what}) を取り消せなかった: {str(detail)[:200]}。ウィンドウは残っている')
        tried[name] = item; changed = True
    if changed:
        write_json_atomic(QUESTION_CANCELLED, tried)


def question_cancel_followups(state, now_s, notify=None):
    """取り消した担当のチケットが、取り消しの後に一覧 (待ちを含む) に出たら監視を終える。出ないまま QUESTION_FOLLOWUP_S を過ぎたら窓口へ 1 回通知する"""
    notify = notify or notify_coordinator
    follow = read_json(QUESTION_FOLLOWUP, {})
    if not follow:
        return
    items = [t for k in ('todo', TODO_WAITING) for t in state.get(k) or [] if isinstance(t, dict)]
    changed = False
    for name, f in list(follow.items()):
        since = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(f.get('at_s') or 0))
        if any((t.get('child') or t.get('task')) == name and str(t.get('published_at') or '') >= since for t in items):
            follow.pop(name); changed = True
        elif now_s - (f.get('at_s') or 0) >= QUESTION_FOLLOWUP_S:
            notify(f'QUESTION-CANCELLED-NO-ITEM {name}',
                   f'{since[11:][:5]} に {name} の選択肢のウィンドウ ({f.get("what")}) を取り消したが、{QUESTION_FOLLOWUP_S // 60} 分たっても {name} のチケットが一覧に出ていない。'
                   f'担当が{session_place()}の本文で本人に聞いて待っていないかを見て、同じ質問を {_ask_kind()} で送らせ (届いていれば) 一覧のチケットにする')
            follow.pop(name); changed = True
    if changed:
        write_json_atomic(QUESTION_FOLLOWUP, follow)


def pending_choices(live_child):
    """担当のセッションに出たまま答えの無い選択肢の並び (live.json の pending_in_session。前のバージョンの欄の名前は値 old_field_names で読み替える)"""
    return layers.renamed_fields('live', live_child).get('pending_in_session') or []


def session_place():
    """担当のセッションが開く場所の呼び名 (実行環境の言葉 session_place。既定「セッション」)。通知の文に使う"""
    return runtime.word('session_place')


def container_alert():
    """コンテナが応答しないときの通知の名前。件名 (<大文字>-DOWN) と、PC 全体の通知の記録のキー (<名前>_seen・<名前>_down_since・<名前>_down) の頭。
    記録は窓口どうしで共有するので、PC のアダプターの言葉 container_alert で、同じ PC のほかの窓口と同じ名前にそろえる"""
    return machine.word('container_alert')


def container_status():
    """コンテナの仕組みのサーバーの応答。'ok' / 'timeout' (固まっている) / 'down' (接続できない) / 'none' (この PC はコンテナを使わない)"""
    return machine.container_status(CONTAINER_CHECK_TIMEOUT_S)


LOAD15_HIGH = 20  # 負荷の 15 分平均の既定の目安。これを超えたまま LOAD15_HIGH_FOR_S 続いたら窓口へ 1 回 (高い負荷が続くと担当の手の監視が時間の上限で止まる)
LOAD15_HIGH_FOR_S = 30 * 60


def load15_high():
    """負荷の 15 分平均の目安。PC のコアの数で変わるので、レイヤーの値 load15_high で替えられる (既定 LOAD15_HIGH)"""
    return layers.value('load15_high', LOAD15_HIGH)


def load15_high_for_s():
    """目安を超えたまま何秒続いたら通知するか。レイヤーの値 load15_high_for_s で替えられる (既定 LOAD15_HIGH_FOR_S)"""
    return layers.value('load15_high_for_s', LOAD15_HIGH_FOR_S)


def load_alert(load15, notified, now_s):
    """15 分平均の負荷が目安 (load15_high) を超えたまま load15_high_for_s 続いたら (キー, 件名, 本文)。下がるまでは 1 回だけ。下がったら記録を消す"""
    high = load15_high()
    if load15 is None or load15 <= high:
        notified.pop('load_high_since', None)
        notified.pop('load_high', None)
        return None
    since = notified.setdefault('load_high_since', now_s)
    if now_s - since < load15_high_for_s() or notified.get('load_high'):
        return None
    return ('load_high', f'LOAD-HIGH 15 分平均 {load15:.1f}',
            f'PC の負荷の 15 分平均が {load15:.1f} (目安 {high}) で、{int((now_s - since) // 60)} 分続いている。'
            f"{machine.word('process_list')} で重いものを見て、担当の裏の処理・テスト・{machine.word('container')} のどれかを確認する。消す・止めるのは{layers.value('load_high_ask', '本人')}に聞いてから")


def disk_low_bytes():
    """PC の空きの目安 (これを下回ったら通知する)。PC の大きさで変わるので、レイヤーの値 disk_low_gib (GiB) で替えられる (既定 DISK_LOW_GIB)"""
    return layers.value('disk_low_gib', DISK_LOW_GIB) * GIB


def disk_critical_bytes():
    """PC の空きがもうすぐ満杯と言う目安。レイヤーの値 disk_critical_gib (GiB) で替えられる (既定 DISK_CRITICAL_GIB)"""
    return layers.value('disk_critical_gib', DISK_CRITICAL_GIB) * GIB


def disk_clean_command():
    """空きが減ったときに、聞かずに流してよい片付けのコマンド (レイヤーの値 disk_clean_command。引数の並び。~ はホーム)。無ければ None。
    何を消してよいかはそのコマンドが決める。ここは流す時期と、流した後の空きだけを見る"""
    cmd = layers.value('disk_clean_command')
    if 'unittest' in sys.modules and not DISK_CLEAN_IN_TEST:  # テストが、この PC の本物の片付けを流さないように
        return None
    return [os.path.expanduser(str(x)) for x in cmd] if isinstance(cmd, list) and cmd else None


def disk_clean_due(free_bytes, notified, now_s):
    """片付けを流す時か: 空きが値 disk_clean_gib を切り、前に流し始めてから DISK_CLEAN_EVERY_S たった"""
    line = layers.value('disk_clean_gib')
    return bool(disk_clean_command() and line and free_bytes < line * GIB and now_s - notified.get('disk_clean_at', 0) >= DISK_CLEAN_EVERY_S)


def disk_cleaning(notified, now_s):
    """片付けが流れている途中か。監視が途中で起動し直すと終わりが残らないので、DISK_CLEAN_TIMEOUT_S を過ぎたら終わった物とする"""
    started = notified.get('disk_clean_at', 0)
    return bool(started) and notified.get('disk_clean_end', 0) < started and now_s - started < DISK_CLEAN_TIMEOUT_S + 60


def run_disk_clean(before, path=None, run=subprocess.run, free=lambda: shutil.disk_usage('/').free):
    """片付けを流し、終わった時刻を残して、前後の空きだけを窓口へ送る。監視を待たせないよう、別のスレッドで呼ぶ"""
    path = path or host_notified_path()
    env = {**os.environ, 'PATH': os.environ.get('PATH', '') + ':/usr/bin:/bin:/usr/sbin:/sbin'}
    try:
        r = run(['nice', '-n', '10', *disk_clean_command()], capture_output=True, text=True, errors='replace', timeout=DISK_CLEAN_TIMEOUT_S, env=env)
        failed = '' if r.returncode == 0 else f'終了コード {r.returncode}: {(r.stderr or r.stdout or "").strip()[-300:]}'
    except (OSError, subprocess.SubprocessError) as e:
        failed = repr(e)[:300]
    after = free()
    with file_lock(path):
        notified = read_json(path, {})
        notified['disk_clean_end'] = time.time()
        write_json_atomic(path, notified)
    amount = f'{before / GIB:.1f} GB → {after / GIB:.1f} GB'
    if failed:
        notify_coordinator('DISK-CLEAN-FAILED', f'空きの片付けが最後まで流れなかった (空き {amount})。{failed}')
    else:
        notify_coordinator(f'DISK-CLEANED 空き {after / GIB:.1f} GB', f'空きが {layers.value("disk_clean_gib")} GB を切ったので、作り直せる物を片付けた。空き {amount}。することは無い')


def host_alerts(free_bytes, container, notified, now_s, load15=None):
    """PC の空きとコンテナの仕組みの通知を (記録のキー, 件名, 本文) で返す。消す操作はしない。notified の継続の記録だけ更新する。
    片付けのコマンド (disk_clean_command) がある PC では、片付けが終わっても空きが目安を切っているときだけ通知する。
    満杯になったときの文には、レイヤーの注 host_alerts_disk_full (例 その PC で前に止まった時間) を添える"""
    alerts = []
    disk_cmd = machine.container_cmd('disk')
    disk_hint = f"{' '.join(disk_cmd)} と" if disk_cmd else ''
    free = f'{free_bytes / GIB:.1f} GB'
    critical = free_bytes < disk_critical_bytes()
    if free_bytes >= disk_low_bytes():
        notified.pop('disk_low', None)
        notified.pop('disk_critical', None)
    elif disk_clean_command() and (disk_cleaning(notified, now_s) or disk_clean_due(free_bytes, notified, now_s)):
        pass  # 片付けの途中か、この後に流す。終わった後の空きで決める
    elif now_s - notified.get('disk_critical' if critical else 'disk_low', 0) >= (DISK_CRITICAL_RENOTIFY_S if critical else DISK_LOW_RENOTIFY_S):
        alerts.append(('disk_critical' if critical else 'disk_low', f'DISK-LOW 空き {free}',
                       f"PC の空きが {free} です{'。もうすぐ満杯です' if critical else ''}。満杯になると {machine.word('disk_full')}{layers.note('host_alerts_disk_full')}。"
                       f"{'作り直せる物の片付けは済んでいて、それでも足りません。' if disk_clean_command() else ''}{disk_hint}大きい場所を測り、消す案を一覧で本人に聞いてください。本人の答えなしに消さないでください。"))
    name = container_alert()
    if container == 'ok':
        notified[f'{name}_seen'] = True
        notified.pop(f'{name}_down_since', None)
        notified.pop(f'{name}_down', None)
    elif notified.get(f'{name}_seen'):  # 一度も応答していない PC では鳴らさない
        since = notified.setdefault(f'{name}_down_since', now_s)
        if now_s - since >= CONTAINER_NOTIFY_AFTER_S and now_s - notified.get(f'{name}_down', 0) >= CONTAINER_RENOTIFY_S:
            state = '応答しません' if container == 'timeout' else 'に接続できません'
            alerts.append((f'{name}_down', f'{name.upper()}-DOWN {int((now_s - since) / 60)} 分',
                           f"{machine.word('container')} {state} ({int((now_s - since) / 60)} 分続いています)。空きは {free} です。{machine.word('container')} を使う{layers.child_word()}は止まります。"
                           f"{machine.word('container_app')} のログで原因を確認、再起動が要るなら一覧で本人に聞いてください。本人が終了させたのなら、そのままで構いません。"))
    load = load_alert(load15, notified, now_s)
    if load:
        alerts.append(load)
    return alerts


def host_notified_path():
    """PC 全体の通知の記録。窓口どうしで共有し、同じ通知を 1 つの窓口にだけ送る"""
    return HOST_NOTIFIED or layers.pc_state('coord-host-notified.json')


def notify_host():
    container = container_status()
    # 窓口どうしで同じファイルを読み書きする。囲まないと、同時に書いた窓口の一時ファイルが先に移されて落ちる
    path = host_notified_path()
    with file_lock(path):
        notified = read_json(path, {})
        now_s = time.time()
        try:
            load15 = os.getloadavg()[2]
        except OSError:
            load15 = None
        free = shutil.disk_usage('/').free
        clean = disk_clean_due(free, notified, now_s)
        for key, subject, body in host_alerts(free, container, notified, now_s, load15):
            if notify_coordinator(subject, body):
                notified[key] = now_s
        if clean:  # 始めた時刻を先に残す (窓口が 2 つあっても 1 つだけが流す)
            notified['disk_clean_at'] = now_s
        write_json_atomic(path, notified)
    if clean:
        threading.Thread(target=run_disk_clean, args=(free,), daemon=True).start()


def server_pid_alive():
    """server.pid の pid が生きているか ((pid, 生きているか))。生きていて答えないならハング、死んでいれば落ちた"""
    pid = coord_common.pid_alive('server.pid')
    return pid, bool(pid)


SERVER_RESTART_TIMEOUT_S = 60
SERVER_BUSY_RESTART_TIMEOUT_S = 300
SERVER_RESTART_OUT = os.path.join(DASH, 'restart-server.out')
RESTARTING = {}  # 走らせたままの restart.sh server ({'proc': Popen})


def restart_server(timeout=SERVER_RESTART_TIMEOUT_S, popen=subprocess.Popen):
    """restart.sh server を切り離して走らせ、timeout まで終わりを待つ。(起こせたか, 出力)。終わらなければ (None, 理由) で、殺さない。
    負荷が高いと時間切れが続き、restart.sh が server.py を SIGTERM で止めた後、起動の途中で殺されて
    止まったままになり、次の定期チェックでまた再起動する、をくり返す"""
    with open(SERVER_RESTART_OUT, 'w') as out:
        p = popen([os.path.join(HERE, 'restart.sh'), 'server'], stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        RESTARTING['proc'] = p
        return None, f'restart.sh server が {timeout} 秒で終わらない (殺さずに走らせたまま。終わるまで次の再起動はしない)'
    try:
        with open(SERVER_RESTART_OUT, encoding='utf-8', errors='replace') as f:
            text = f.read().strip()[-300:]
    except OSError:
        text = ''
    return p.returncode == 0, text


def restart_running():
    """走らせたままの restart.sh server がまだ動いているか。終わっていれば記録を外す"""
    p = RESTARTING.get('proc')
    if p is None:
        return False
    if p.poll() is None:
        return True
    RESTARTING.pop('proc', None)
    return False


def watch_server(state, now_s, probe=coord_common.probe_server, alive=server_pid_alive, restart=restart_server, busy=coord_common.machine_busy, running=restart_running):
    """本人のダッシュボード (server.py) が答えなくなったら再起動し、窓口へ通知する (件名, 本文) か None。
    PC が混んでいる時は待ちを延ばし、プロセスが生きていれば続けて答えない回数を増やしてから再起動する。
    再起動を打ち止めた後の SERVER-DOWN は、答えるようになるまでに 1 回だけ出す"""
    port = (load_config() or {}).get('port')
    if not port:
        return None
    if running():
        return None  # 前に走らせた restart.sh server がまだ起動の途中。重ねて再起動しない
    is_busy, load1 = busy()
    ok, what = probe(port, timeout=SERVER_BUSY_PROBE_TIMEOUT_S if is_busy else SERVER_PROBE_TIMEOUT_S)
    if not ok and not is_busy and what.startswith('TimeoutError'):
        # 短い待ちで答えなくても、プロセスが生きていれば長い待ちでもう 1 回聞く。答えたら遅いだけでハングではない。
        # 混んでいるかの見分け (1 分平均が CPU の数の busy_load_per_cpu 倍を超える) は外れることがある
        # (CPU の数の倍に届かない高い負荷で短い待ちのまま打ち切り、生きているサーバーを続けて再起動したことがある)
        pid, living = alive()
        if living:
            started = time.time()
            ok, slow_what = probe(port, timeout=SERVER_BUSY_PROBE_TIMEOUT_S)
            if ok:
                stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
                with open(SERVER_WATCH_LOG, 'a', encoding='utf-8') as f:
                    f.write(f'{stamp} 遅かった: {SERVER_PROBE_TIMEOUT_S} 秒で答えず、もう 1 回聞くと {time.time() - started:.1f} 秒で答えた '
                            f'(pid {pid}。{machine.word("machine")} の 1 分平均 {load1:.0f})。ハングとみなさない\n')
            else:
                what = slow_what
    if ok:
        state['fails'] = 0
        state.pop('down_told', None)
        return None
    state['fails'] = state.get('fails', 0) + 1
    if state['fails'] < SERVER_FAILS_TO_RESTART:
        return None
    pid, living = alive()
    if living and is_busy and state['fails'] < SERVER_BUSY_FAILS_TO_RESTART:
        return None  # 混んでいて遅いだけかもしれない。生きているので、もう少し続けて答えないかを見る
    state['fails'] = 0
    kind = f'pid {pid} は生きているが答えない (ハング)' if living else f'プロセスが無い (落ちた。前の pid {pid or "不明"})'
    if is_busy:
        kind += f"。{machine.word('machine')} の 1 分平均 {load1:.0f} (混んでいるので {SERVER_BUSY_PROBE_TIMEOUT_S} 秒待った)"
    recent = [t for t in state.get('restarts', []) if now_s - t < 3600]
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    if len(recent) >= SERVER_RESTARTS_PER_HOUR:
        state['restarts'] = recent
        if state.get('down_told'):
            return None  # 打ち止めの後は、答えるようになるまで同じ通知を繰り返さない
        state['down_told'] = now_s
        line = f'{stamp} 答えない ({what})。{kind}。1 時間に {len(recent)} 回再起動したので、これ以上は再起動しない'
        with open(SERVER_WATCH_LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
        return ('SERVER-DOWN', line + '\nダッシュボードが再起動しても続けて止まる。server.log と server-watch.log を見て原因を直す (答えるようになるまで、この通知は繰り返さない)')
    recent.append(now_s)  # 起動が終わる前でも 1 回に数える (数えないと打ち止めが効かない)
    state['restarts'] = recent
    done, out = restart(timeout=SERVER_BUSY_RESTART_TIMEOUT_S if is_busy else SERVER_RESTART_TIMEOUT_S)
    result = {True: '再起動した', False: '再起動できなかった', None: 'まだ起動の途中'}[done]
    line = f'{stamp} 答えない ({what})。{kind}。restart.sh server: {result} {out}'
    with open(SERVER_WATCH_LOG, 'a', encoding='utf-8') as f:
        f.write(line + '\n')
    return ('SERVER-DOWN' if done is False else 'SERVER-RESTARTED', line + '\n止まった理由は server.log (シグナル・スタック) と server-watch.log に残る')


SERVER_WATCH = {}


def refresh_stats(now_s=None):
    """統計のページの数を 10 分ごとに積み直す (coord_stats)"""
    now_s = time.time() if now_s is None else now_s
    path = os.path.join(DASH, coord_stats.STATS_FILE)
    stats = read_json(path, {})
    if now_s - stats.get('measured_at_s', 0) < coord_stats.STATS_POLL_S:
        return
    write_json_atomic(path, coord_stats.update(stats, load_config() or {}, now_s))


# ---- 窓口への自動の連絡は 30 分に 1 通へまとめる ----
# 連絡は 1 通ごとに窓口の作業の途中に割り込み、窓口は本人に答える前に次の連絡を読む。急ぎ (止まる・壊れる) のほかは溜めて、30 分に 1 通で渡す。
# 本人の答え (ANSWER) は server.py が直接送るので、ここを通らず遅れない
_send_to_coordinator_now = notify_coordinator
COORD_DIGEST_S = 1800


def urgent_subjects():
    """溜めずにすぐ送る通知の件名の頭。コンテナの通知の名前は PC のアダプターの言葉なので、使う時に読む"""
    return ('LOAD-HIGH', 'SYNC-SLOW', 'COMMENT-STALL', 'PROC-CRASHED', 'PROC-AFTER-REBOOT', 'SERVER-DOWN', f"{container_alert().upper()}-DOWN", 'DISK-LOW',
            'CHILD-ASK-CHECK-DOWN', 'CHILD-GONE', 'OUTBOX-STUCK', 'CHAT-QUESTION', 'CHECK ',
            'LEDGER-NEGLECT')  # 放置はまとめを待つと、本人が一覧で先に見つける  # 点検 (CHECK <id>) は時刻が決まっているので、まとめに入れると遅れる


COORD_DIGEST_BODY = 500
COORD_DIGEST_TOTAL = 6000


def coord_digest_path():
    return os.path.join(DASH, 'coord-digest.json')


def notify_coordinator(subject, body):  # noqa: F811  急ぎ以外は溜める
    urgent = subject.startswith(urgent_subjects())
    try:
        coord_flow.record_notice(subject, body, urgent=urgent)
    except Exception as e:  # noqa: BLE001  記録に書けなくても通知は落とさない
        print('events record error', e, flush=True)
    if urgent:
        return _send_to_coordinator_now(subject, body)
    digest = read_json(coord_digest_path(), {})
    digest.setdefault('items', []).append({'at': time.strftime('%H:%M'), 'subject': subject, 'body': body})
    write_json_atomic(coord_digest_path(), digest)
    with open(os.path.join(DASH, 'coord-digest-log.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M'), 'subject': subject, 'body': body}, ensure_ascii=False) + '\n')
    return True


def flush_coord_digest(now_s, send=None):
    """溜めた自動の連絡を 1 通にまとめて窓口へ送る。前に送ってから 30 分たっていなければ送らない"""
    send = send or _send_to_coordinator_now
    digest = read_json(coord_digest_path(), {})
    items = digest.get('items') or []
    if not items or now_s - float(digest.get('last_sent_s') or 0) < COORD_DIGEST_S:
        return None
    parts, total = [], 0
    for it in items:
        text = f"[{it['at']}] {it['subject']}\n{coord_cut.cut(it['body'], COORD_DIGEST_BODY, 'dashboard/coord-digest-log.jsonl', lines=True)}"
        if total + len(text) > COORD_DIGEST_TOTAL:
            parts.append(f'ほか {len(items) - len(parts)} 件は dashboard/coord-digest-log.jsonl')
            break
        parts.append(text)
        total += len(text)
    subject = f"まとめ {len(items)} 件: " + ' / '.join(sorted({it['subject'].split(' ')[0] for it in items}))[:120]
    if not send(subject, '直近 30 分の自動通知のまとめ。上から順に対応する。返信は不要。\n\n' + '\n\n'.join(parts)):
        return None  # 送れなかったら消さずに、次の回にもう一度送る
    write_json_atomic(coord_digest_path(), {'items': [], 'last_sent_s': now_s})
    return subject


def fill_item_models(config=None, now_s=None):
    """一覧・下書き・待ちのチケットに、内容を作るのに使ったモデル (coord_models) を書く (1 分ごと)。
    記録を読むのはキーの外で、書くときだけキーを取り、その間に書き直されたチケットは次の回に回す"""
    import coord_models
    config = config or load_config() or {}
    state = read_json(STATE, {})
    got = {}
    locate = coord_models.locator(config)
    for key in coord_models.KINDS:
        for t in state.get(key) or []:
            if isinstance(t, dict) and coord_models.needs_models(t, config=config) and len(got) < 20:
                got[t.get('id')] = (coord_models.stamp_of(t), coord_models.item_models(state, t, config, locate=locate))
    if not got:
        return []
    done = []
    with file_lock(STATE):
        state = read_json(STATE, {})
        for key in coord_models.KINDS:
            for t in state.get(key) or []:
                hit = got.get(t.get('id')) if isinstance(t, dict) else None
                if hit and coord_models.stamp_of(t) == hit[0]:
                    t['models'] = hit[1]
                    done.append(t.get('id'))
        if done:
            write_json_atomic(STATE, state)
    return done


def server_watch_loop():
    """本人が見るダッシュボードを 5 秒ごとに監視する (担当の状態の取得が遅くても止めない)。"""
    while True:
        try:
            down = watch_server(SERVER_WATCH, time.time())
            if down:
                notify_coordinator(*down)
        except Exception as e:
            print('server watch error', e, flush=True)
        time.sleep(SERVER_WATCH_EVERY_S)


# 監視の共通のエントリーポイント: 通知を作る sync_notices の名前も sync_live.<名前> で引ける (監視の本体・テスト・レイヤーは sync_live だけを読む)
from sync_notices import (  # noqa: E402,F401
    inbox_intake_loop,
    intake_inbox,
    AUDIT_INTERVAL_S,
    CLOSE_RENOTIFY_S,
    DECISION_REMINDED,
    LEDGER_NOTIFY_ROWS,
    LEDGER_RENOTIFY_S,
    advance_owner_asks,
    audit_notification,
    auditor_name,
    child_ask_notification,
    child_idle_notification,
    mark_idle_cards_waiting,
    close_notification,
    compact_waiting_children,
    deliver_to_auditor,
    deliver_to_steward,
    deliver_to_steward_now,
    flush_steward_digest,
    steward_digest_wait_s,
    steward_receiver,
    draft_notification,
    due_notifications,
    improve_stall_notification,
    inbox_fail_notification,
    intake_notification,
    LAYER_NOTICES,
    layer_notices,
    place_layer_notices,
    memory_notification,
    minutes_unread_notification,
    mover_notification,
    night_notifications,
    night_report_notification,
    notify_due,
    owner_work_notification,
    patrol_material,
    patrol_notification,
    rejections_notification,
    remind_unmarked_decisions,
    stall_notification,
    waiting_notification,
    waiting_result_notification,
    wake_children,
    watched_config,
    words_followup,
)


# 監視の共通のエントリーポイント: 監視の手順の sync_watches の名前も sync_live.<名前> で引ける
from sync_watches import (  # noqa: E402,F401
    BUSY_INBOX_TIMEOUT_S,
    COMMENT_SEEN,
    DUE_NOTIFIED,
    PR_ROWS_SEEN,
    PR_ROWS_TOLD,
    audit_watch,
    close_merged_pr_rows,
    flush_outbox,
    notify_stuck_outbox,
    notify_unowned_prs,
    record_busy,
    reply_outbox_while_busy,
    send_to_child,
    note_to_child,
    rules_can_wait,
    send_rules,
    watch_comments,
    watch_folded,
    watch_closed_items,
    watch_item_tasks,
    watch_neglect,
    watch_postponed,
    neglect_titles,
    neglect_plain_title,
    write_state,
)


# ---- 担当の状態の書き込みと、通知を作る手順を別に動かす ----
# 1 本で順に流すと、手順の 1 つが遅いだけで live.json が書かれず、監視ごと起動し直しになる。
WATCH_SLOW_S = 5 * 60    # 手順の 1 周がこれを超えたら、どの手順かを窓口へ通知する (担当の状態は書き続ける)
WATCH_STUCK_S = 15 * 60  # これを超えたら戻らないと見て live.json を書くのをやめる。書かない監視は server.py (watch_sync) が起動し直す


class WatchClock:
    """通知を作る手順の 1 周が、いつ始まり、今どの手順にいるか"""

    def __init__(self, now=time.time):
        self.now, self.started, self.name, self.since, self.took, self.told = now, None, None, None, {}, False

    def _close_step(self):
        if self.name:
            self.took[self.name] = self.took.get(self.name, 0) + self.now() - self.since

    def step(self, name):
        self._close_step()
        self.name, self.since = name, self.now()
        if self.started is None:
            self.started, self.told = self.since, False

    def end(self):
        """1 周の終わり。(かかった秒, 長かった手順 [(名前, 秒)])"""
        self._close_step()
        total = self.now() - self.started if self.started is not None else 0
        slow = sorted(self.took.items(), key=lambda x: -x[1])[:3]
        self.started, self.name, self.since, self.took = None, None, None, {}
        return total, slow

    def running_s(self):
        started = self.started
        return self.now() - started if started is not None else 0


class Latest:
    """担当の状態の最新の 1 回分を、書くスレッドから通知を作るスレッドへ渡す。遅れた分は溜めない"""

    def __init__(self):
        import threading
        self.cond, self.count, self.value = threading.Condition(), 0, None

    def put(self, value):
        with self.cond:
            self.count, self.value = self.count + 1, value
            self.cond.notify_all()

    def next(self, timeout):
        """これから届く 1 回分。timeout 秒で届かなければ None"""
        with self.cond:
            seen = self.count
            return self.value if self.cond.wait_for(lambda: self.count > seen, timeout) else None


WATCH_CLOCK = WatchClock()
COUNTER = sync_counts.Counter()


def dump_stacks():
    import faulthandler
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)


def state_round(latest, clock, notify=None, dump=dump_stacks):
    """担当の状態を 1 回読んで live.json に書き、通知を作るスレッドへ渡す。手順が遅ければ 1 周に 1 回だけ窓口へ通知する。書いたら True"""
    try:
        got = snapshot()
        wrote = clock.running_s() < WATCH_STUCK_S
        if wrote:
            write_json_atomic(OUT, got[0])
        latest.put(got)
    except Exception as e:  # noqa: BLE001  次の回に読み直す
        print('sync error', e, flush=True)
        wrote = False
    late, name = clock.running_s(), clock.name
    if late >= WATCH_SLOW_S and not clock.told:
        clock.told = True
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 通知を作る手順の 1 周が {int(late)} 秒。今は {name}。スタック:", flush=True)
        dump()
        (notify or notify_coordinator)('SYNC-SLOW', f'監視 (sync_live.py) の通知を作る手順が {int(late // 60)} 分終わっていない (今は {name})。担当の状態は書き続けているが、'
                                       f'本人のコメントの渡しと通知が遅れている。{WATCH_STUCK_S // 60} 分を超えたら起動し直しに回す。どこで待っているかは dashboard/sync_live.log')
    return wrote


def state_loop(latest, clock):
    while True:
        state_round(latest, clock)
        time.sleep(60)


def watch_neglect_safe(live_children):
    """作業の記録の放置を数えて通知する (落ちてもほかの監視は止めない)"""
    try:
        watch_neglect(live_children)
    except Exception as e:  # noqa: BLE001
        print('neglect error', e, flush=True)


def watch_postponed_safe():
    """見直しを延ばし続けているタスクを通知する (中央に届かなくてもほかの監視は止めない)"""
    try:
        watch_postponed()
    except Exception as e:  # noqa: BLE001
        print('postponed error', e, flush=True)


def watch_steps(live_children):
    """監視の 1 周の、通知を作る手順 [(名前, 引数なしの関数)]。名前はレイヤーの手順の置く所 (登録の関数の after) に使う"""
    return [('notify_due', lambda: notify_due(live_children)),
            ('watch_comments', lambda: watch_comments(live_children)),
            ('watch_neglect', lambda: watch_neglect_safe(live_children)),
            ('watch_postponed', watch_postponed_safe),
            ('notify_unowned_prs', notify_unowned_prs),
            ('watch_folded', watch_folded),
            ('watch_item_tasks', watch_item_tasks),
            ('watch_closed_items', watch_closed_items),
            ('audit_watch', audit_watch)]


def layer_steps(impls=None, apart=False):
    """レイヤーのアダプターが足す監視の手順 (登録の並び WATCH_STEPS)。属性 apart が真の手順は、監視の 1 周でなく別のプロセス (sync_counts) で流す"""
    impls = [layers.impl(kind) for kind in layers.KINDS] if impls is None else impls
    return [fn for impl in impls if impl for fn in (getattr(impl, 'WATCH_STEPS', None) or ()) if (getattr(fn, 'apart', False) is True) == apart]


def run_watch_steps(steps, impls=None):
    """監視の 1 周の手順 steps [(名前, 関数)] を順に流し、レイヤーのアダプターが足す手順 (登録の並び WATCH_STEPS) を間に流す。
    WATCH_STEPS の関数は引数なしで呼び、窓口への通知は自分で送る (notify_coordinator)。属性 after にコアの手順の名前を置くと
    その手順のすぐ後ろ (同じ所は種類の順・登録の順)、無い・知らない名前なら 1 周の終わり。
    通知の並び (notify_due の DUE_NOTICES) と違い、通知を作る監視全部の後や間に、自分の間隔で見に行く手順を置ける。
    コアの手順が落ちたらその周の残りは流さない。レイヤーの手順は 1 つが落ちてもほかの監視は止めない。流した手順の名前を返す"""
    layered = layer_steps(impls)
    names = {name for name, _ in steps}
    ran = []

    def place(fn):
        after = getattr(fn, 'after', None)
        return after if after in names else None

    def run_layered(after):
        for fn in layered:
            if place(fn) == after:
                WATCH_CLOCK.step(getattr(fn, '__name__', str(fn)))
                try:
                    fn()
                    ran.append(getattr(fn, '__name__', str(fn)))
                except Exception as e:  # noqa: BLE001
                    print('layer step error', getattr(fn, '__name__', fn), e, flush=True)
    for name, step in steps:
        WATCH_CLOCK.step(name)
        step()
        ran.append(name)
        run_layered(name)
    run_layered(None)
    return ran


if __name__ == '__main__':
    os.environ['COORD_AUTO_SEND'] = '1'  # この処理から呼ぶ coord.py send は自動の送り (窓口の返事に数えない)
    import faulthandler
    import signal
    faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)  # 書かなくなったとき、server.py (note_sync_stack) が止める前にスタックを残す
    with open(os.path.join(DASH, 'sync_live.pid'), 'w') as f:
        f.write(str(os.getpid()))
    import threading
    threading.Thread(target=server_watch_loop, daemon=True).start()
    threading.Thread(target=inbox_intake_loop, daemon=True).start()
    # restart.sh を通らない起動 (落ちたのを常駐の仕組みが再起動した) なら窓口へ通知する
    threading.Thread(target=coord_common.note_boot, args=('sync',), kwargs={'notify': notify_coordinator}, daemon=True).start()
    latest = Latest()
    threading.Thread(target=state_loop, args=(latest, WATCH_CLOCK), daemon=True).start()
    while True:
        got = latest.next(SNAPSHOT_DEADLINE_S + 120)  # 読めない回が続いても、担当の状態の要らない手順は流す
        try:
            WATCH_CLOCK.step('direct')
            if got:
                data, raw_direct = got
                notify_new_direct(raw_direct)
                notify_stalls(data)
                notify_gone_children(data)
                cancel_child_questions(data, raw_direct)
                question_cancel_followups(read_json(STATE, {}), time.time())
                run_watch_steps(watch_steps(data['children']))
        except Exception as e:
            print('sync error', e, flush=True)
        WATCH_CLOCK.step('counts')
        try:  # 数えるだけの重い手順は別のプロセスで流し、終わりを待たない
            COUNTER.tick(time.time(), notify_coordinator)
        except Exception as e:  # noqa: BLE001
            print('counts error', e, flush=True)
        WATCH_CLOCK.step('stats')
        try:
            refresh_stats()
        except Exception as e:
            print('stats error', e, flush=True)
        WATCH_CLOCK.step('ci_cost')
        try:
            coord_ci_cost.refresh_due()
        except Exception as e:  # noqa: BLE001
            print('ci cost error', e, flush=True)
        WATCH_CLOCK.step('checks')
        try:  # 今入っているチェックの一覧を 1 日 1 回作り直す (別のプロセス。終わりを待たない)
            coord_checks.refresh_due()
        except Exception as e:  # noqa: BLE001
            print('checks error', e, flush=True)
        WATCH_CLOCK.step('digest')
        try:
            flush_coord_digest(time.time())
            flush_steward_digest(time.time())
        except Exception as e:
            print('digest error', e, flush=True)
        WATCH_CLOCK.step('chat')
        try:  # 「窓口とのやりとり」の組を、窓口の会話記録の続きから足す
            coord_chat.refresh(os.path.basename(str((load_config() or {}).get('coordinator_worktree') or '').rstrip('/')))
        except Exception as e:
            print('chat error', e, flush=True)
        WATCH_CLOCK.step('outbox')
        try:  # 作業中に預かった窓口の送りを、手が空いた担当へ 1 通にまとめて届ける
            flush_outbox()
            notify_stuck_outbox()
        except Exception as e:
            print('outbox error', e, flush=True)
        WATCH_CLOCK.step('idle_children')
        try:  # 仕事の無い担当を数えて記録に書く (窓口のフック coord-idle-children が読んで毎回窓口に出す)
            import coord_idle_children
            if got:
                coord_idle_children.refresh(got[0]['children'])
        except Exception as e:
            print('idle children error', e, flush=True)
        WATCH_CLOCK.step('busy')
        try:  # 窓口の詰まり具合を 1 分に 1 点 (ダッシュボードの上のグラフ)
            record_busy(time.time())
        except Exception as e:
            print('busy error', e, flush=True)
        WATCH_CLOCK.step('models')
        try:  # チケットの上に出す、内容を作るのに使ったモデル
            fill_item_models()
        except Exception as e:
            print('models error', e, flush=True)
        WATCH_CLOCK.step('heads')
        try:  # 入れる承認を聞くチケットに、見せたときの PR の頭を残す
            import coord_approved
            coord_approved.record_heads(STATE)
        except Exception as e:
            print('heads error', e, flush=True)
        WATCH_CLOCK.step('host')
        try:  # 担当の状態が取れないときこそ PC の異常を通知する
            notify_host()
        except Exception as e:
            print('host check error', e, flush=True)
        # 1 周で大きなファイルを読み直した後の空きのメモリを PC へ返す (返さないと、PC がメモリの逼迫を通知するまで溜め続ける)
        machine.release_free_memory()
        took, slow = WATCH_CLOCK.end()
        if took > 60:
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 通知を作る手順の 1 周が {int(took)} 秒: " + '・'.join(f'{n} {s:.0f} 秒' for n, s in slow), flush=True)
