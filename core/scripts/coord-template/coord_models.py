"""一覧のチケットの内容を作るのに使ったモデルを、担当の会話の記録から拾う。

本人が気づかないうちに軽いモデルで作られたチケットを見分けられるよう、一覧のカードに使ったモデルのラベルを付ける。担当の自己申告にせず、
worktree の会話の記録の応答のモデルを数える (数え方はインターフェース agent.model_counts)。範囲は、そのチケットの前の案
(同じチケットの前の書き直し・同じ id の頭の古い案・同じ担当の 1 つ前のチケット) を出してから今の案までの間。拾えなければ「不明」(空欄にしない)。
worktree の引き方: 担当の下書きのファイルの場所 → config の担当のセッション → 窓口の隣の同じ名前の worktree → 返事先 (reply_to) のメッセージの送り主のセッション
(担当の欄にタスクの id が入ったチケット・窓口が下書きを /tmp などへコピーして足したチケット)。窓口の PC に会話の記録が無い担当 (別の機械で動く担当) は、
担当の側の coord-checkpoint list が今の会話から数えて下書きに書いた分 (by: child) を使い、それも無ければレイヤーが登録した別の機械の数え
(REMOTE_MODEL_COUNTS。別の機械の会話の記録を読む) を呼ぶ。別の機械の担当の下書きは、窓口の worktree の中にコピーがあっても、窓口の会話で数えない。
窓口が自分のファイルから足したチケットで、担当の会話に応答が無ければ、窓口の会話を数える (文を書いたのは窓口なので)。

チケットの models の欄: {label: 一覧に出す文, main: {モデル: 応答の数}, sub: {モデル: 本数}, since, until, worktree, session}
窓口のスクリプトが書く: coord.py todo publish (出すとき) と監視 (1 分ごとに、欄の無いチケットと書き直されたチケット)。
"""
import os
import re
import time

import agent
import runtime

UNKNOWN = '不明'
MIN_WINDOW_S = 30 * 60  # 前の版とほぼ同時に出したチケットでも、この長さは見る (2 件を続けて出すと 2 件目の範囲が空になる)
MAX_WINDOW_S = 24 * 3600  # 前の版が見つからない・古すぎるときの範囲
KINDS = ('todo', 'todo_drafts', 'todo_waiting')


def local_s(text):
    """「YYYY-MM-DD HH:MM[:SS]」(ローカル時刻) を秒に。読めなければ None"""
    text = str(text or '').strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M'):
        try:
            return time.mktime(time.strptime(text[:19] if fmt.endswith('%S') else text[:16], fmt))
        except ValueError:
            continue
    return None


def label_of(main, sub):
    """「<本体のモデル> / 下請け <モデル> (<本数> 本)」の形。本体が拾えなければ「不明」。モデルの呼び名はインターフェース agent.model_label"""
    if not main:
        return UNKNOWN
    head = '・'.join(dict.fromkeys(agent.model_label(m) for m, _ in sorted(main.items(), key=lambda kv: -kv[1])))
    if not sub:
        return f'{head} / 下請けなし'
    parts = [f'{agent.model_label(m)} ({n} 本)' for m, n in sorted(sub.items(), key=lambda kv: -kv[1])]
    return f"{head} / 下請け {'・'.join(parts)}"


def stamp_of(item):
    """チケットの今の案の時刻 (書き直した時刻か、下書きに置いた時刻)。出した時刻 (published_at) は内容が変わらないので数えない
    (数えると、下書きで拾った後に出しただけで範囲が数秒に縮む)。どちらも無い古いチケットだけ出した時刻を使う"""
    got = [s for s in (local_s(item.get('revised_at')), local_s(item.get('drafted_at'))) if s]
    return max(got) if got else local_s(item.get('published_at'))


def all_items(state):
    for key in KINDS + ('questions',):
        for t in (state or {}).get(key) or []:
            if isinstance(t, dict):
                yield t


def stem(item_id):
    return re.sub(r'-\d+$', '', str(item_id or ''))


def dedicated_root(path):
    """担当だけの worktree (インターフェース runtime.worktree_path_pattern の形のパス) の頭。形が無い・その形でなければ None"""
    pattern = runtime.worktree_path_pattern()
    m = re.match(pattern, str(path or '')) if pattern else None
    return m.group(1) if m else None


def session_places(config):
    """{セッションの id (runtime.session_key の形): (worktree の絶対パス, セッションの id)}。実行環境の worktree の一覧の全部のセッション。読めなければ {}"""
    try:
        rows = runtime.workspace_rows(runtime.worktree_ps(config))
    except Exception:  # noqa: BLE001
        return {}
    return {runtime.session_key(a.get('sid')): (w.get('path'), a.get('sid')) for w in rows for a in w.get('agents') or [] if a.get('sid') and w.get('path')}


def child_places(config):
    """{担当: (worktree の絶対パス, セッションの id)}。config の children のセッションを、実行環境の worktree の一覧で引く。読めなければ {}"""
    try:
        rows = runtime.workspace_rows(runtime.worktree_ps(config))
    except Exception:  # noqa: BLE001  一覧が読めなければ worktree は分からない (チケットは「不明」になる)
        return {}
    path_of = {}
    for w in rows:
        for a in w.get('agents') or []:
            path_of[runtime.session_key(a.get('sid'))] = w.get('path')
    return {child: (path_of[runtime.session_key(sid)], sid) for child, sid in ((config or {}).get('children') or {}).items()
            if path_of.get(runtime.session_key(sid))}


def locator(config, places=None, provider=None):
    """チケット → (worktree の絶対パス, 絞るエージェントの会話の id か None)。担当ごとに 1 回だけ引く。
    担当だけの worktree は worktree の記録を全部見る (会話を空にする前の会話も同じ担当の仕事)。
    リポジトリの本体など、ほかのセッションと共有する worktree は担当のセッションの会話だけを見る (インターフェース runtime.agent_conversation_id)"""
    cache = {}
    provider = provider or (lambda sid: runtime.agent_conversation_id(config, sid))

    def lookup(child):
        nonlocal places
        if child in cache:
            return cache[child]
        if places is None:
            places = child_places(config)
        path, sid = places.get(child, (None, None))
        out = None
        if path and dedicated_root(path.rstrip('/') + '/'):
            out = (path.rstrip('/'), None)
        elif path:
            out = (path.rstrip('/'), provider(sid))
        cache[child] = out
        return out

    senders = {}

    def by_sender(item):
        """チケットの返事先 (reply_to、担当が窓口へ送ったメッセージ) の送り主のセッションの worktree。
        担当の欄にタスクの id が入ったチケットや、窓口が下書きを /tmp などへコピーして足したチケットも、書いた担当の worktree を引ける"""
        msg = str(item.get('reply_to') or '')
        if not msg:
            return None
        if msg not in senders:
            got = None
            try:
                sender = (runtime.inbox_message(msg) or {}).get('from_handle')
                if sender:
                    if 'all' not in senders:
                        senders['all'] = session_places(config)
                    got = senders['all'].get(runtime.session_key(sender))
            except Exception:  # noqa: BLE001  引けなければ「不明」のまま (監視が後で取り直す)
                got = None
            senders[msg] = got
        got = senders[msg]
        if not got:
            return None
        path, sid = got[0].rstrip('/'), got[1]
        if dedicated_root(path + '/'):
            return path, None
        conv = provider(sid)
        return (path, conv) if conv else None

    def locate(item):
        if copied_draft(item, config):
            return None, None  # 別の機械の担当の会話は、item_models がレイヤーの数えで数える
        own = dedicated_root(str(item.get('from_child') or ''))
        if own:
            return own, None
        child = item.get('child') or item.get('task')
        root = str((config or {}).get('coordinator_worktree') or '').rstrip('/')
        if not child:
            return (root or None), None  # 窓口が自分で書いたチケット
        got = lookup(child) if child in ((config or {}).get('children') or {}) else None
        if got and (got[1] or dedicated_root(got[0] + '/')):
            return got
        sibling = os.path.join(os.path.dirname(root), str(child)) if root else ''
        if sibling and os.path.isdir(sibling):
            return sibling, None
        sent = by_sender(item)
        if sent:
            return sent
        # 共有の worktree で担当の会話が引けない・閉じて config から外れた担当は、ほかの会話や窓口のモデルを数えず「不明」にする
        return None, None
    return locate


def window_of(state, item, until_s):
    """(since_s, until_s)。前の案: 同じチケットの前に拾った案 → 同じ id の頭の古い案 → 同じ担当の 1 つ前のチケット。
    同じチケットの書き直しのほかは、前の案とほぼ同時に出しても MIN_WINDOW_S は見る"""
    prev = (item.get('models') or {}).get('until')
    if prev and prev < until_s and until_s - prev <= MAX_WINDOW_S:
        return prev, until_s  # 同じチケットの書き直し: 前に拾った版の時刻から
    child = item.get('child') or item.get('task')
    same, other = [], []
    for t in all_items(state):
        if t is item or t.get('id') == item.get('id'):
            continue
        at = stamp_of(t)
        if not at or at >= until_s:
            continue
        if stem(t.get('id')) == stem(item.get('id')):
            same.append(at)
        elif child and (t.get('child') or t.get('task')) == child:
            other.append(at)
    prev = max(same) if same else max(other) if other else None
    since = until_s - MAX_WINDOW_S if not prev or until_s - prev > MAX_WINDOW_S else prev
    return min(since, until_s - MIN_WINDOW_S), until_s


def coordinator_root(config):
    return str((config or {}).get('coordinator_worktree') or '').rstrip('/')


def copied_draft(item, config):
    """チケットの下書きが、窓口の worktree の中に置いた担当の下書きのコピーなら、その担当の名前。パスに担当の名前のフォルダがあるかで見る
    (窓口の worktree の中にあるので、パスの頭だけで見ると窓口が書いた物に見え、担当のチケットに窓口のモデルが付いた)"""
    root, path = coordinator_root(config), str(item.get('from_child') or '')
    if not root or not path.startswith(root + '/'):
        return None
    parts = path[len(root) + 1:].split('/')[:-1]
    names = [*((config or {}).get('child_hosts') or {}), item.get('child'), item.get('task')]
    return next((n for n in names if n and n in parts), None)


def coordinator_counts(item, config, since, until, roots=None):
    """窓口が自分のファイルから足したチケット (担当の worktree の下書きでない) を、窓口の会話で数える。((本体, 下請け), 数えた範囲の始め) か None。
    窓口はほかの仕事も続けているので、まず直前の MIN_WINDOW_S だけを見て、応答が無いときだけ範囲を広げる"""
    root, own = coordinator_root(config), dedicated_root(str(item.get('from_child') or ''))
    if not root or copied_draft(item, config) or (own and own != root):
        return None
    for start in dict.fromkeys((max(since, until - MIN_WINDOW_S), since)):
        got = agent.model_counts(root, start, until, None, roots=roots)
        if got[0]:
            return got, start
    return None


def item_models(state, item, config, roots=None, locate=None):
    """チケットの models の欄を作る。 worktree が分からない・記録に応答が無ければ「不明」"""
    until = stamp_of(item) or time.time()
    since, until = window_of(state, item, until)
    wt, session = (locate or locator(config))(item)
    main, sub = agent.model_counts(wt, since, until, session, roots=roots) if wt else ({}, {})
    far = None
    if not main and config:
        far = remote_child_of(item, config)
        got = remote_counts(config, far, since, until) if far else None
        if got:
            main, sub = got
            wt = far
    before = item.get('models') if isinstance(item.get('models'), dict) else {}
    if not main and config and before.get('by') != 'child':
        got = coordinator_counts(item, config, since, until, roots)
        if got:
            (main, sub), since = got
            wt, session, far = coordinator_root(config), None, None
    label = label_of(main, sub)
    if label == UNKNOWN and before.get('by') == 'child' and before.get('label') not in (None, UNKNOWN):
        # 窓口の PC に会話の記録が無い担当 (別の機械で動く担当) は、担当の側の coord-checkpoint list が数えた分を使う
        return {**before, 'checked_at': time.time()}
    tries = (before.get('tries') or 1) + 1 if label == UNKNOWN and before.get('label') == UNKNOWN and before.get('until') == until \
        and before.get('ver') == MODELS_VER else 1
    out = {'label': label, 'main': main, 'sub': sub, 'since': since, 'until': until, 'checked_at': time.time(), 'tries': tries,
           'worktree': os.path.basename(wt) if wt else None, 'session': session, 'ver': MODELS_VER}
    if far and label != UNKNOWN:
        out['remote'] = far  # 別の機械の担当の会話の記録から数えた
    return out


def remote_child_of(item, config):
    """チケットを書いた担当が別の機械の担当 (config の child_hosts) なら、その名前。担当の欄か、返事先のメッセージの送り主のセッションで引く"""
    hosts = (config or {}).get('child_hosts') or {}
    if not hosts:
        return None
    child = copied_draft(item, config) or str(item.get('child') or item.get('task') or '')
    if child in hosts:
        return child
    msg = str(item.get('reply_to') or '')
    if not msg:
        return None
    try:
        sender = runtime.session_key((runtime.inbox_message(msg) or {}).get('from_handle'))
    except Exception:  # noqa: BLE001
        return None
    kids = (config or {}).get('children') or {}
    for name, h in hosts.items():
        if isinstance(h, dict) and sender and sender in (runtime.session_key(h.get('session')), runtime.session_key(kids.get(name))):
            return name
    return None


def remote_counts(config, child, since, until):
    """レイヤーが登録した別の機械の数え (REMOTE_MODEL_COUNTS: (config, 担当, since, until) → (本体, 下請け) か None) の最初の答え"""
    import layers
    for kind in layers.KINDS:
        for fn in getattr(layers.impl(kind), 'REMOTE_MODEL_COUNTS', None) or ():
            try:
                got = fn(config, child, since, until)
            except Exception:  # noqa: BLE001  数えられなくても「不明」のまま続ける
                got = None
            if got and got[0]:
                return got
    return None


def own_models(worktree_path, since_s=None, now_s=None):
    """担当の側 (coord-checkpoint list) で、今の会話のモデルを数えた models の欄。今の会話は、worktree の会話の記録のうち
    いちばん新しく書かれたもの (list を流している会話がいちばん新しい)。数える範囲は since_s (前の下書きの時刻) から今まで
    (MIN_WINDOW_S〜MAX_WINDOW_S)。数えられなければ None"""
    now = now_s or time.time()
    files = [p for p in agent.transcript_files(os.path.basename(str(worktree_path).rstrip('/'))) if os.path.isfile(p)]
    if not files:
        return None
    session = os.path.splitext(os.path.basename(max(files, key=os.path.getmtime)))[0]
    since = min(now - MIN_WINDOW_S, max(since_s or 0, now - MAX_WINDOW_S))
    main, sub = agent.model_counts(str(worktree_path).rstrip('/'), since, now, session)
    label = label_of(main, sub)
    if label == UNKNOWN:
        return None
    return {'label': label, 'main': main, 'sub': sub, 'since': since, 'until': now, 'checked_at': now, 'tries': 1,
            'worktree': os.path.basename(str(worktree_path).rstrip('/')), 'session': session, 'by': 'child'}


UNKNOWN_RETRY_S = 10 * 60
UNKNOWN_RETRIES = 6
# 数え方の版。数え方を足したら上げる。前の版で「不明」になったチケットは、取り直しの回数を使い切っていても新しい版で 1 回数え直す
# (別の機械の数えを足す前に 6 回数えて止まったチケットが、入れ替えの後も「不明」のまま残った)。担当の下書きのコピーに窓口のモデルが付いたチケットも 1 回数え直す
MODELS_VER = 3


def draft_place(item, config=None):
    """担当の下書きのファイルから worktree が分かるチケットは (worktree, None)。ほかは None (実行環境に聞く要るので、監視に任せる)。
    窓口の worktree の中のコピーも None (別の機械に聞くので、監視に任せる)"""
    own = None if copied_draft(item, config) else dedicated_root(str(item.get('from_child') or ''))
    return (own, None) if own else None


def needs_models(item, now_s=None, config=None):
    """欄が無いか、拾った後に書き直されたか、「不明」で取り直しの間を過ぎた (実行環境が一時答えなかった等) チケット"""
    got = item.get('models')
    if not isinstance(got, dict) or not got.get('label'):
        return True
    now = stamp_of(item)
    if now and got.get('until') and now > got['until'] + 1:
        return True
    if got.get('ver') != MODELS_VER and (got['label'] == UNKNOWN or (got.get('by') != 'child' and copied_draft(item, config))):
        return True
    return got['label'] == UNKNOWN and (got.get('tries') or 1) < UNKNOWN_RETRIES \
        and (now_s or time.time()) - (got.get('checked_at') or 0) > UNKNOWN_RETRY_S


def fill(state, config, roots=None, limit=20, locate=None):
    """一覧・下書き・待ちのチケットのうち、欄が無いか書き直されたものに models を書く。書いたチケットの id を返す"""
    done = []
    locate = locate or locator(config)
    for key in KINDS:
        for t in (state or {}).get(key) or []:
            if len(done) >= limit:
                return done
            if isinstance(t, dict) and needs_models(t, config=config):
                t['models'] = item_models(state, t, config, roots, locate)
                done.append(t.get('id'))
    return done
