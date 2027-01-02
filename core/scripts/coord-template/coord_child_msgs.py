"""担当からの質問・inbox・会話の記録・報告を読む関数。窓口のスクリプトの共通のエントリーポイント coord_common からも同じ名前で引ける"""
import json, os, re, time
import agent
import layers
import runtime

import coord_common as _coord_common  # 差し替えられる名前 (テストが patch する) は、ここから引く
import coord_route


# 担当の進捗の報告 (inbox に入れない連絡)。coord-report が dashboard/reports/<担当>.jsonl に足す
REPORTS = os.path.join(_coord_common.DASH, 'reports')


REPORTS_READ = os.path.join(_coord_common.DASH, 'reports-read.json')


# 監査役の記録 (本人の指摘と窓口への指摘) と、audit-items の既読の時刻。
# ここで決めた保存先 (REPORTS・REPORTS_READ・AUDIT_LOG) も、関数は coord_common.<名前> から引く (テストが coord_common の名前を差し替える)
AUDIT_LOG = os.path.join(_coord_common.DASH, 'audit-log.jsonl')


def read_reports(child):
    # 壊れた行があっても読める行は返す (呼ぶ側は担当の状態の取得と点検なので、ここで落とさない)。既読の位置が動かないよう壊れた行も 1 行に数える
    try:
        with open(os.path.join(_coord_common.REPORTS, f'{child}.jsonl'), encoding='utf-8', errors='replace') as f:
            lines = [line for line in f if line.strip()]
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            rows.append({'at': '?', 'text': '(読めない行) ' + line.strip()[:200]})
    return rows


def unread_reports():
    """担当ごとの、窓口がまだ読んでいない進捗の報告。閉じた担当の分も読めるよう、config.json でなく報告のファイルから引く"""
    seen = _coord_common.read_json(_coord_common.REPORTS_READ, {})
    names = [f[:-len('.jsonl')] for f in sorted(os.listdir(_coord_common.REPORTS)) if f.endswith('.jsonl')] if os.path.isdir(_coord_common.REPORTS) else []
    rows = {name: read_reports(name)[seen.get(name, 0):] for name in names}
    return {name: r for name, r in rows.items() if r}


def new_audit_rows(state, answers, since):
    """since より後に一覧へ出た・直されたチケットと、本人のコメントを返す。時刻は秒まで比べる"""
    items = [t for k in ('todo', 'questions') for t in state.get(k, []) if max(t.get('published_at') or (t.get('coldread') or {}).get('at') or '', t.get('revised_at') or '') > since]
    comments = [x for x in answers if (x.get('note') or '').strip() and (x.get('at') or '') > since]
    return items, comments


def read_audit_log(include_withdrawn=False, path=None):
    """audit-log の行。取り消しの行 (withdraw) と、取り消された記録は既定で除く (元の行は消さずに残る)"""
    rows = _coord_common.read_jsonl(path or _coord_common.AUDIT_LOG)
    if include_withdrawn:
        return rows
    # 取り消しの行に target_kind があれば、その種類の記録だけを外す
    withdrawn = [(r.get('item'), str(r.get('target_at'))[:16], r.get('target_kind')) for r in rows if r.get('withdraw')]
    def is_withdrawn(r):
        return any(r.get('item') == item and str(r.get('at'))[:16] == at and (kind is None or r.get('kind') == kind) for item, at, kind in withdrawn)
    return [r for r in rows if not r.get('withdraw') and not is_withdrawn(r)]


# ---- 担当の質問への返し漏れ (CHILD-ASK-DUE) と、端末の取れない担当の状態 (CHILD-IDLE-DUE) ----
CHILD_ASK_DUE_S = 1800


CHILD_ASK_WINDOW_S = 3 * 86400


# 答えが届くまで進めてはいけない事 (費用・承認・本番・外部への書き込み・削除・マージ) が出てくる質問か。下書きの PR や commit の話だけの質問には返さない。
# プロジェクトの呼び名はレイヤーの値 ask_hold_words (正規表現の一覧) で足す
ASK_HOLD_WORDS = re.compile(r'費用|有料|課金|\d ?円|承認|許可|本番|外部[^。\n]{0,12}(?:書き|書く|送|出す|出し|公開|投稿)|削除|消して|消す|マージ')
ASK_HOLD_HEAD = '受け取りました。まだ答えではなく、許可でもありません。'
# 待つ範囲。「この件」とだけ書くと、結果の報告に返したときも、前に承認された作業まで止まった
ASK_HOLD_SCOPE = ('答えが届くまで待つのは、この質問で聞いた事と、その答えで中身が変わる作業だけです。'
                  '本人か窓口が前に承認した作業は、この質問で聞いていなければ、止めずに続けてください。聞いた事の無い報告なら、止める作業はありません。')
ASK_HOLD_TEXT = (ASK_HOLD_HEAD + 'これはスクリプトの自動の文です。' + ASK_HOLD_SCOPE +
                 'この後に「自分で決めてよい」という自動の連絡が届いても、答えではありません。')
# 窓口は片付けたのに実行環境が答え済みと記録していない質問に返す文 (send --re の返事は記録されない)。保留の文を送ると答えを取り消されたと読まれ、
# 何も送らないと、答えの後に実行環境の自動の文だけが届く
ASK_SETTLED_HEAD = 'この質問は窓口が片付けました。窓口の答えは別の連絡で届きます'
ASK_SETTLED_TEXT = (ASK_SETTLED_HEAD + ' (もう届いていれば、それが有効です)。' + ASK_HOLD_SCOPE +
                    'この後に「自分で決めてよい」という自動の連絡が届いても、答えではありません。')
ASK_HOLDS_FILE = 'child-ask-holds.json'  # 保留の文を返した記録 {質問の id: {at, tries, ok}}
ASK_HOLD_WINDOW_S = 600  # これより前に届いた質問には返さない (監視を起動し直したとき、古い質問へまとめて返さない)
ASK_HOLD_TRIES = 3
ASK_REPLYING_FILE = 'child-ask-replying.json'  # 窓口が返事を送り始めた質問 {質問の id: {at, via}}。via は reply (実行環境の返事) か send (coord.py の --re)
ASK_REPLYING_S = 120  # 送り始めてからこの間は保留の文を送らない。返事が届かなかったときは、過ぎた後の回で送る
COORDINATOR_SETTLED = ('done', 'send', 'relay')  # 片付けた記録のうち窓口が答えた物。スクリプトの送り (route) と案の取り替え (superseded) は答えではない


def not_an_answer(m):
    """窓口の名前で質問の筋に届いた文のうち、答えではない物 (スクリプトの保留の文と、実行環境が自動で出す文)"""
    return str((m or {}).get('body') or '').lstrip().startswith((ASK_HOLD_HEAD, ASK_SETTLED_HEAD, *runtime.not_answer_prefixes()))


def wants_hold(m):
    text = f"{m.get('subject') or ''} {m.get('body') or ''}"
    return bool(ASK_HOLD_WORDS.search(text)) or any(re.search(w, text) for w in layers.value_lists('ask_hold_words'))


def mark_replying(ids, via, dash=None, now_s=None):
    """窓口が返事を送り始めた質問を残す。返事が届いて答え済みと記録されるまでの数秒に、保留の文が答えの後に届くのを防ぐ"""
    now_s = time.time() if now_s is None else now_s
    path = os.path.join(dash or _coord_common.DASH, ASK_REPLYING_FILE)
    with _coord_common.file_lock(path):
        rows = {k: v for k, v in _coord_common.read_json(path, {}).items() if now_s - v.get('at', 0) < ASK_REPLYING_S}
        _coord_common.write_json_atomic(path, {**rows, **{i: {'at': int(now_s), 'via': via} for i in ids}})


def being_answered(msg_id, replying, now_s, settled=False):
    """窓口が今この質問へ返事を送っているか。coord.py で送って片付けた質問は、片付けたと伝える文を待たせない (実行環境に答え済みと残らず、自動の文が先に届く)"""
    row = (replying or {}).get(msg_id) or {}
    return bool(row) and 0 <= now_s - row.get('at', 0) < ASK_REPLYING_S and not (settled and row.get('via') != 'reply')


def asks_to_hold(messages, run_id, holds, now_s, skip=(), config=None, done=None, replying=None):
    """保留の文を返す質問と、返す文 [(質問, 文)]。窓口宛てで届いたばかり・語がある・まだ返していない・実行環境に答えの記録が無い物。skip は送り手 (窓口自身・監査役)。
    答えの記録は、同じ thread の返事か、質問の行の answered (別の機械の担当への返事は inbox に載らない)。
    答えの記録が無くても、片付けた記録 done (read_child_asks) に窓口の分があれば、保留の文でなく ASK_SETTLED_TEXT を返す。
    窓口が返事を送り始めた質問 (replying) には返さない。
    実行環境が自動の文を出さない担当 (runtime.auto_answers が偽) には返さない"""
    out = []
    for m in map(runtime.normalize_message, messages or []):
        if m.get('type') != 'question' or not m.get('id') or m.get('to_handle') != runtime.run_handle(run_id) or m.get('from_handle') in skip:
            continue
        held = holds.get(m['id']) or {}
        if held.get('ok') or held.get('tries', 0) >= ASK_HOLD_TRIES:
            continue
        try:
            if now_s - message_time_s(m) > ASK_HOLD_WINDOW_S:
                continue
        except (ValueError, TypeError):
            continue
        settled = ((done or {}).get(m['id']) or {}).get('via') in COORDINATOR_SETTLED
        answered = m.get('answered') or any(
            x.get('thread_id') == m['id'] and x.get('id') != m['id'] and x.get('from_handle') != m.get('from_handle') for x in messages)
        if not answered and not being_answered(m['id'], replying, now_s, settled) and wants_hold(m) and runtime.auto_answers(config, m):
            out.append((m, ASK_SETTLED_TEXT if settled else ASK_HOLD_TEXT))
    return out


def unheld_note(msg_id, holds):
    """保留の文を ASK_HOLD_TRIES 回送れなかった質問に添える、窓口向けの 1 行。無ければ空"""
    held = (holds or {}).get(msg_id) or {}
    if held.get('ok') or held.get('tries', 0) < ASK_HOLD_TRIES:
        return ''
    code = re.search(r'"code"\s*:\s*"([\w-]+)"', str(held.get('why') or ''))
    return f"保留の文が{layers.child_word()}に届いていない{f' ({code.group(1)})' if code else ''}。「自分で決めてよい」の自動の文が先に届くことがあるので、早めに答える"


def hold_asks(messages, config, now_s, read, own=None, send=None, dash=None):
    """答えが要る質問が届いたら、窓口のスクリプトが「まだ答えではない」とすぐ 1 通返す。返した件数。
    窓口が答えずに応答を終えると、実行環境が窓口の名前で「自分で決めてよい」と送ることがあり、担当がそれを答えと読むのを防ぐ。
    窓口の応答が先に終わると自動の文も出るので、返す文に、その文は答えではないと書いてある。
    messages を読んだ後に窓口が答えることがあるので、1 通送るたびに直前に read() -> (messages, 読めない理由) で読み直し、答えがあれば送らず、窓口が片付けていれば文を替える
    (答えの後にこの文が届くと、担当は答えを取り消されたと読む)。窓口が返事を送り始めた時の記録 (ASK_REPLYING_FILE) も、そのときに読む。読み直せなければ、この回は送らずに次の回に回す。
    質問は片付いた扱いにしない (窓口の答えていない質問に残る)。返せなければ次の回にもう 1 度送る (ASK_HOLD_TRIES 回まで)"""
    path = os.path.join(dash or _coord_common.DASH, ASK_HOLDS_FILE)
    auditor = ((config or {}).get('children') or {}).get((config or {}).get('auditor'))
    skip = {h for h in (own, runtime.session_handle(auditor) if auditor else None) if h}
    n = 0

    def due(rows):
        # 送り始めた記録は now_s より後に書かれることがある。読む時点の時刻で比べる
        replying = {i: {**v, 'at': min(v.get('at', 0), now_s)} for i, v in _coord_common.read_json(os.path.join(dash or _coord_common.DASH, ASK_REPLYING_FILE), {}).items()}
        return asks_to_hold(rows, config['run_id'], _coord_common.read_json(path, {}), now_s, skip, config, read_child_asks(dash), replying)
    for first, _ in due(messages):
        latest, _ = read()
        m, text = next((x for x in due(latest) if x[0]['id'] == first['id']), (None, None))
        if not m:
            continue
        ok, why = (send or runtime.hold_question)(config, m, text, sender=own)
        with _coord_common.file_lock(path):
            holds = {k: v for k, v in _coord_common.read_json(path, {}).items() if now_s - v.get('at', 0) < CHILD_ASK_WINDOW_S}
            holds[m['id']] = {'at': int(now_s), 'tries': (holds.get(m['id']) or {}).get('tries', 0) + 1, 'ok': bool(ok), **({} if ok else {'why': str(why)[:200]})}
            _coord_common.write_json_atomic(path, holds)
        n += bool(ok)
    return n


CHILD_ASKS_FILE = 'child-asks.json'  # 片付けた記録 {msg id: {at, via, child?, note?}}。send・relay の --re と child-asks done が書く


CHILD_IDLE_DUE_S = 1800


def ask_kind():
    """担当が窓口へ答えを待つ質問として送るメッセージの種類の呼び名 (実行環境の言葉。使う時に読む)"""
    return runtime.word('ask_kind')


def waiting_coord():
    """担当の最後の本文が窓口の答えを待っている言い方 (質問を送った・inbox のメッセージの id を書いた も含む。id は文に書かれる形 message_id_written)"""
    return re.compile(r'窓口の(返事|答え|判断|承認|手)|返事を待|答えを待|' + re.escape(ask_kind()) + r' を送|' + runtime.pattern('message_id_written')
                      + r'|窓口に[^。\n]{0,40}頼|頼んで(止ま|待)')


# 担当の報告 (coord-report) のうち、窓口への依頼・止まっていることを書いたもの。担当の質問と同じに詰まりへ数える。
# 「止まっています」「待っています」は、同じ文に窓口か本人があるときだけ。「窓口に頼むこと: …」は担当の報告の決まった 1 行 (references/child-protocol.md)
REPORT_ASKS = re.compile(r'して(ほ|欲)しい|頼(みたい|みます|んで(止|待))|用意して(ほ|欲|くだ)|(?:窓口に頼むこと|窓口の手)\s*[:：](?!\s*(なし|無し|不要|要らない|いらない))')  # 「窓口に頼むこと: なし」は依頼でない


REPORT_WAITS = re.compile(r'(止まって|待って)います')  # 担当が自分のことを言う形だけ (「待っている間」のような説明では鳴らさない)


def report_asks(text):
    """報告に窓口への依頼か、窓口・本人を待って止まっていることが書いてあるか"""
    text = str(text or '')
    return bool(REPORT_ASKS.search(text)) or any(REPORT_WAITS.search(s) and re.search(r'窓口|本人', s) for s in re.split(r'[。\n]', text))


SESSION_WINDOW_S = 6 * 3600  # 最後に話した会話記録を探すのは、直近 6 時間に書かれたもの


def read_child_asks(dash=None):
    return _coord_common.read_json(os.path.join(dash or _coord_common.DASH, CHILD_ASKS_FILE), {})


def mark_child_asks(ids, via, child=None, note=None, dash=None, now=None):
    path = os.path.join(dash or _coord_common.DASH, CHILD_ASKS_FILE)
    with _coord_common.file_lock(path):
        done = _coord_common.read_json(path, {})
        for i in ids:
            done[i] = {'at': now or time.strftime('%Y-%m-%d %H:%M:%S'), 'via': via, **({'child': child} if child else {}), **({'note': note} if note else {})}
        _coord_common.write_json_atomic(path, done)


def item_reply_ids(state):
    """一覧のチケット (todo・下書き・待ち・閉じたチケット) が返事として指す質問の id"""
    ids = set()
    for k in ('todo', 'todo_drafts', _coord_common.TODO_WAITING, 'questions'):
        for t in state.get(k, []):
            for key in ('reply_to', 'orig_reply_to'):
                v = t.get(key)
                ids.update(v if isinstance(v, list) else [v] if v else [])
    return ids


def child_handles(config):
    """受信箱の送り手の名前 → 担当の名前"""
    return {runtime.session_handle(sid): key for key, sid in ((config or {}).get('children') or {}).items()}


def inbox_messages(cfg=None, limit=3000, to=None, timeout=120, run=None):
    """(inbox の全部のメッセージ, 読めなかった理由)。メッセージは type・thread_id・to_handle つき。読めなければ (None, 理由)。
    cfg は窓口の設定 (実行環境の呼び方は実行環境のインターフェースが決める)。宛先 to を渡すとその宛先の分だけ読む"""
    try:
        return runtime.inbox(cfg, limit, to, timeout=timeout, run=run), None
    except Exception as e:  # noqa: BLE001  inbox が読めなくても監視は止めない
        return None, f'{type(e).__name__}: {str(e)[:120]}'


def message_time_s(m):
    """inbox のメッセージを送った時刻 (秒)。created_at (UTC) を読む。形のそろわないメッセージは実行環境のアダプターがそろえる"""
    import calendar
    return calendar.timegm(time.strptime(str(runtime.normalize_message(m).get('created_at'))[:19], '%Y-%m-%dT%H:%M:%S'))  # UTC


CHILD_ASK_ITEM_LINE = re.compile(r'^\s*(?:項目|チケット)\s*[:：]\s*(\S+\.json)\s*$', re.M)


LISTED_ASK_MARGIN_S = 120  # チケットの下書きの時刻と質問の時刻のずれ (ローカルの時計と実行環境の記録)


def item_time_s(t, key):
    try:
        return time.mktime(time.strptime(str(t.get(key))[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return None


def item_listed_time_s(t):
    """チケットを一覧に出した時刻 (drafted_at)"""
    return item_time_s(t, 'drafted_at')


def listed_ask_ids(messages, state, names=None):
    """「チケット: <ファイル>」で送られた担当の質問のうち、窓口がそのチケットを一覧 (todo・下書き・待ち・閉じたチケット) に出したもの。
    同じチケット: 担当のファイルの道が一致するか、窓口がコピーから出したときは同じ担当・同じ題。質問より前に出したチケット (同じ題の前の案) は数えない"""
    names = names or {}
    items = [t for k in ('todo', 'todo_drafts', _coord_common.TODO_WAITING, 'questions') for t in state.get(k, []) if isinstance(t, dict)]
    out = set()
    for m in messages:
        hit = CHILD_ASK_ITEM_LINE.search(str(m.get('body') or '')) if m.get('type') == 'question' else None
        if not hit:
            continue
        path = os.path.abspath(hit.group(1))
        try:
            with open(path, encoding='utf-8') as f:
                raw = json.load(f)
            title = ((raw.get('item') if isinstance(raw.get('item'), dict) else raw) or {}).get('title')
        except (OSError, ValueError, AttributeError):
            title = None
        try:
            asked = message_time_s(m)
        except (ValueError, TypeError):
            continue
        try:
            written = os.path.getmtime(path)
        except OSError:
            written = None
        child = names.get(m.get('from_handle'))
        for t in items:
            drafted, revised = item_time_s(t, 'drafted_at'), item_time_s(t, 'revised_at')
            new = drafted is not None and drafted >= asked - LISTED_ASK_MARGIN_S
            same = t.get('from_child') == path or (title and t.get('title') == title and (not child or t.get('child') == child))
            # 出し直しは、質問の後に直し、担当のファイルがその直しより前に書いたものなら閉じる (コピーも同じ担当・同じ題なら同じに見る)
            redone = revised is not None and revised >= asked - LISTED_ASK_MARGIN_S and written is not None and written <= revised + LISTED_ASK_MARGIN_S
            if same and (new or redone):
                out.add(m['id'])
                break
    return out


def open_child_asks(messages, run_id, state, done, now_s, names=None, due_s=CHILD_ASK_DUE_S, window_s=CHILD_ASK_WINDOW_S):
    """窓口宛ての質問 (type が question) のうち、due_s (既定 30 分) を過ぎて片付いていないもの [{id, child, subject, age_min}]。直近 window_s (既定 3 日)。
    片付いた: 窓口の reply (同じ thread_id。not_an_answer の文は除く)・一覧のチケットの reply_to・send / relay の --re・child-asks done・質問のチケットを一覧に出した"""
    names = names or {}
    threaded = {m.get('thread_id') for m in messages if m.get('thread_id') and m.get('thread_id') != m.get('id') and not not_an_answer(m)}
    replied, out = item_reply_ids(state), []
    for m in messages:
        if m.get('type') != 'question' or m.get('to_handle') != runtime.run_handle(run_id) or m.get('thread_id') not in (None, '', m.get('id')):
            continue
        try:
            age = now_s - message_time_s(m)
        except (ValueError, TypeError):
            continue
        if age < due_s or age > window_s or m['id'] in threaded or m['id'] in replied or m['id'] in done:
            continue
        draft = coord_route.DRAFT_PATH.search(f"{m.get('subject') or ''} {m.get('body') or ''}")
        out.append((m, {'id': m['id'], 'child': names.get(m.get('from_handle'), m.get('from_handle')), 'subject': m.get('subject') or '', 'age_min': int(age // 60),
                        **({'draft': draft.group(1)} if draft else {})}))
    # チケットのファイルを読むのは、ほかで片付いていない質問だけ (inbox の全部を毎分読まない)
    listed = listed_ask_ids([m for m, _ in out], state, names)
    return sorted((r for m, r in out if m['id'] not in listed), key=lambda x: -x['age_min'])


def child_ask_lines(rows, limit=12):
    lines = [f"{r['id']} {r['child']} ({r['age_min'] // 60} 時間 {r['age_min'] % 60} 分): {str(r['subject'])[:70]}" for r in rows[:limit]]
    if len(rows) > limit:
        lines.append(f'ほか {len(rows) - limit} 件 (coord.py child-asks で全部)')
    return lines + [f'片付け方: {runtime.cmd("reply")} で答える / 本人に聞くなら todo add --reply-to <id> / {layers.child_word()}へ返すなら send <{layers.child_word()}> --re <id> /'
                    ' もう片付いていれば coord.py child-asks done <id>... --note "<どう片付けたか 15 字以上>"']


def transcript_paths(worktree_name, roots=None):
    """worktree の会話記録 (エージェントのアダプターの transcript_files)。フォルダの候補が同じ実体を指すことがあるので、実体のパスで 1 つにする"""
    paths = {}
    for p in agent.transcript_files(worktree_name, roots or agent.transcript_roots()):  # 会話の記録の保存先の候補 (エージェントのアダプター。使う時に読む)
        paths.setdefault(os.path.realpath(p), p)
    return list(paths.values())


def tail_of_file(path, tail_bytes=400 * 1024):
    """会話記録の 1 ファイルの最後の発言 (role, 本文, 時刻の秒)。行はエージェントのアダプターの transcript_row で読む"""
    with open(path, 'rb') as f:
        f.seek(max(0, os.path.getsize(path) - tail_bytes))
        lines = f.read().decode('utf-8', 'replace').splitlines()
    for line in reversed(lines):
        row = agent.transcript_row(line)
        if not row or row['side'] or row['meta'] or row.get('summary') or row['role'] is None:
            continue
        at = row['at'] or os.path.getmtime(path)
        if row['role'] == 'assistant':
            texts = [b['text'] for b in row['blocks'] if b['type'] == 'text']
            if not texts:
                continue  # ツールの呼び出しだけの行は、まだ作業の途中
            text = texts[-1]
        else:
            text = ' '.join(b.get('text', '') for b in row['blocks'])
        return row['role'], text, at
    if tail_bytes < os.path.getsize(path) and tail_bytes < TAIL_RETRY_BYTES:
        # 後ろの 1 行が読む幅より長いと、1 つも発言が取れない
        return tail_of_file(path, tail_bytes=TAIL_RETRY_BYTES)
    return None


TAIL_RETRY_BYTES = 16 * 1024 * 1024


def transcript_tail_state(worktree_name, roots=None, now_s=None):
    """worktree で最後に話した会話記録の最後の発言 (role, 本文, 時刻の秒)。記録が無ければ None。
    書き換えの時刻でなく最後の発言の時刻で選ぶ (前の日の記録に付帯の行だけが書き足されても、最後に話したものを読む)"""
    paths = _coord_common.transcript_paths(worktree_name, roots)
    recent = [p for p in paths if os.path.getmtime(p) >= (now_s or time.time()) - SESSION_WINDOW_S] or sorted(paths, key=os.path.getmtime)[-1:]
    tails = [t for t in map(tail_of_file, recent) if t]
    return max(tails, key=lambda t: t[2]) if tails else None


def report_s(report):
    """担当の最後の報告 {'at': 'YYYY-MM-DD HH:MM'} の時刻 (秒)。読めなければ 0"""
    try:
        return time.mktime(time.strptime(str((report or {}).get('at') or '')[:16], '%Y-%m-%d %H:%M'))
    except ValueError:
        return 0


def child_states(config, live_children, now_s, open_asks=(), tail_of=transcript_tail_state, state=None, busy=None):
    """担当ごとの状態: 作業中 / 手が空いて待っている / 窓口の返事待ち / 状態が分からない。実行環境の今の状態が取れない担当は会話記録の最後から出す。
    1 つの worktree の 2 つ目のセッションの止まりは sync_notices の PARALLEL-SESSION が見る。
    返す: {担当: {'state', 'since_s', 'text', 'source'}}。source は live (実行環境の今の状態)・transcript (会話記録)・none。閉じた担当 (phase done) は数えない"""
    done = {c.get('key') for c in (state or {}).get('children', []) if c.get('phase') == 'done'} | _coord_common.quiet_children(config)
    asking = {r['child'] for r in open_asks}
    out = {}
    for child in (config.get('children') or {}):
        if child in done or child == config.get('auditor'):
            continue
        v = live_children.get(child) or {}
        if v and not v.get('error'):
            if v.get('working'):
                out[child] = {'state': '作業中', 'since_s': None, 'text': '', 'source': 'live'}
                continue
            since = max(float(v.get('last_at_ms') or 0), float(v.get('direct_user_at_ms') or 0)) / 1000
            text, source = str(v.get('last_text') or ''), 'live'
            last_role = 'assistant' if float(v.get('last_at_ms') or 0) >= float(v.get('direct_user_at_ms') or 0) else 'user'
            if not since:  # 会話を要約した直後などは、実行環境に最後の動きの時刻が無い。0 から数えず、会話記録か最後の報告の時刻を使う
                since = (tail_of(child) or (None, '', 0))[2] or report_s(v.get('last_report'))
            if not since:
                out[child] = {'state': '状態が分からない', 'since_s': None, 'text': text, 'source': 'none'}
                continue
        else:
            tail = tail_of(child)
            if not tail:
                out[child] = {'state': '状態が分からない', 'since_s': None, 'text': '', 'source': 'none'}
                continue
            last_role, text, since = tail
            source = 'transcript'
        if last_role != 'assistant' or now_s - since < CHILD_IDLE_DUE_S:
            out[child] = {'state': '作業中', 'since_s': since, 'text': text, 'source': source}
            continue
        running = busy(child) if busy else None
        if running:
            # 担当が自分で流している処理 (下位のエージェント・裏の処理・worktree のテストや録画) が動いている間は手が空いていない
            out[child] = {'state': '作業中', 'since_s': since, 'text': text, 'source': source, 'busy': running}
            continue
        kind = '窓口の返事待ち' if child in asking or waiting_coord().search(text) else '手が空いて待っている'
        out[child] = {'state': kind, 'since_s': since, 'text': text, 'source': source}
    return out
