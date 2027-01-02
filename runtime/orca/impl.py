"""実行環境のアダプター: Orca。インターフェース runtime.py の関数を、Orca の CLI・本体・記録の形で実装する

CLI の場所の順: 窓口の config.json の runtime_cli (前のバージョンの orca_cli) > 環境変数 (layer.json の cli_env) > layer.json の cli。
本体の場所: config の runtime_app (前のバージョンの orca_app) > tools の orca-app (環境変数 COORD_TOOL_ORCA_APP・config の tools・個人のレイヤーの tools) > PC のアダプターの既定のフォルダ (インターフェース machine.app_path)。
本人のタブに開く引き渡しのスクリプト (tools の handoff) の書き方と合図は、持ち主ごとに違うのでレイヤーの値 handoff に置く (どのレイヤーに置いてもよい。
usage: 案内の文・ok: 終わりの合図・marks: 開いたと書いた跡)。無ければ、タブは tab create で開き、合図の語を持たない。
本人の画面の使い方から来た言葉 (dashboard_pane など) は、レイヤーの値 runtime_words が足す (どのレイヤーに置いてもよい)。
"""
import json
import os
import re
import subprocess
import time
import urllib.parse

import layers

# 値 (名前・本体の場所・言葉・コマンドの書き方・見分ける正規表現・会話に入れる文の頭) はこのアダプターの layer.json に置く。
# キーを知っているのはこのアダプターだけ (コアはインターフェース runtime.py の関数で読む)。どの値も使う時に読む (読み込みの時に定数に取らない。
# 試しや組み立てでレイヤーを替えても効くように)


def _v():
    return layers.values('runtime')


def _name():
    return _v().get('name') or 'Orca'


def _cli_default():
    return _v().get('cli') or 'orca'


def _agent_types():
    return tuple(_v().get('agent_types') or ())


def _injected(kind):
    """実行環境が担当の会話に入れる文の頭 (本人の発言に数えない)。kind: injected_prefixes・transcript_injected・transcript_injected_anywhere"""
    return tuple(_v().get(kind) or ())


# このアダプターが決める言葉 (layer.json の words の後に重ねる)
_OWN_WORDS = {
    'choice_answer': 'layers/runtime/chat-answer.mjs',  # 担当のタブに出た選択肢へ答えるスクリプト
    'message_id': 'msg_…',  # inbox のメッセージの id の形
    'session_id': 'sessionId',  # 担当のセッションの id の欄の名前 (担当の設定に足すときに確認するもの)
}


def _handoff():
    """本人のタブに開く引き渡しのスクリプトの書き方と合図 (どのレイヤーに置いてもよい値 handoff。usage・ok・marks)"""
    return dict(layers.value('handoff') or {})


def _all_words():
    """言葉: layer.json の words に、本人の画面の使い方から来た言葉 (どのレイヤーに置いてもよい値 runtime_words)・
    引き渡しのスクリプトの終わりの合図 (handoff_ok)・このアダプターが決める言葉を重ねる"""
    words = dict(_v().get('words') or {})
    words.update({k: v for k, v in (layers.value('runtime_words') or {}).items() if not k.startswith('_')})
    handoff = _handoff()
    if handoff.get('ok'):
        words['handoff_ok'] = handoff['ok']
    words.update(_OWN_WORDS)
    return words


def _commands():
    commands = dict(_v().get('commands') or {})
    handoff = _handoff()
    if handoff.get('usage'):
        commands['handoff'] = handoff['usage']
    return commands


def _patterns():
    """引き渡しのスクリプトの合図は、本人のタブに開いた跡 (スクリプトの名前・終わりの合図のどれか) に数える。本人のタブで確認した跡に数えるのは
    終わりの合図 (ok) だけ (スクリプトの名前を書いただけでは、開けたかが分からない)"""
    patterns = dict(_v().get('patterns') or {})
    handoff = _handoff()
    marks = '|'.join(re.escape(m) for m in handoff.get('marks') or ())
    for key, extra in (('handed_to_owner', marks), ('owner_view_checked', re.escape(handoff['ok']) if handoff.get('ok') else '')):
        if extra:
            patterns[key] = extra + ('|' + patterns[key] if patterns.get(key) else '')
    return patterns


def _chat_prefixes():
    """窓口とのやりとり (コアの coord_chat) で数えない文の頭・どこかに含めば数えない文・本人以外から届いた連絡の頭 (layer.json の chat_ignored・
    transcript_injected_anywhere・chat_other)"""
    v = _v()
    return {'ignored': tuple(v.get('chat_ignored') or ()), 'ignored_anywhere': _injected('transcript_injected_anywhere'),
            'other': tuple(v.get('chat_other') or ())}


# インターフェース runtime.py が定数の名前で読む値 (と、テストが見る言葉・コマンド・正規表現)。読まれた時に作る
_CONSTANTS = {
    'NAME': _name,
    'SESSION_ENV': lambda: _v().get('session_env') or '',
    # worktree は <区切りの文字列><リポジトリ>/<名前> に並ぶ (区切りの文字列は layer.json の worktrees_mark)
    'WORKTREE_PATH': lambda: r'([^\n\'"]*?' + re.escape(_v()['worktrees_mark']) + r'[^/]+/([^/\s\'"]+))' if _v().get('worktrees_mark') else '',
    'WORDS': _all_words,
    'COMMANDS': _commands,
    'PATTERNS': _patterns,
    'CHAT_PREFIXES': _chat_prefixes,
    # 本人の発言を集めるときに外す、Orca が入れる文の頭 (layer.json の not_owner_prefixes。injected_prefixes の外の分)
    'NOT_OWNER_PREFIXES': lambda: tuple(_v().get('not_owner_prefixes') or ()),
}


def __getattr__(name):
    if name in _CONSTANTS:
        return _CONSTANTS[name]()
    raise AttributeError(name)


def cli(cfg=None):
    cfg = cfg or {}
    return cfg.get('runtime_cli') or cfg.get('orca_cli') or os.environ.get(_v().get('cli_env') or '') or _cli_default()


def app(cfg=None):
    cfg = cfg or {}
    tool = layers.tool('orca-app', cfg or None)
    if cfg.get('runtime_app') or cfg.get('orca_app'):
        return cfg.get('runtime_app') or cfg.get('orca_app')
    if tool != 'orca-app':
        return tool
    import machine
    return machine.app_path(_name())


def cmd(key, **kw):
    """案内するコマンドの書き方。{handoff} は tools の handoff の場所で埋める (案内の文なので、家のフォルダの下なら ~ で書く)"""
    text = _commands().get(key)
    if text is None:
        return None
    if '{handoff}' in text and 'handoff' not in kw:
        tool, home = layers.tool('handoff'), os.path.expanduser('~')
        kw['handoff'] = '~' + tool[len(home):] if tool.startswith(home + os.sep) else tool
    for k, v in kw.items():
        text = text.replace('{' + k + '}', str(v))
    return text


def pattern(key):
    return _patterns().get(key)


def injected_prefixes(kind='injected_prefixes'):
    return _injected(kind) if kind in ('injected_prefixes', 'transcript_injected', 'transcript_injected_anywhere') else ()


def session_key(sid):
    """Orca のセッション ID は 2 つの形で現れる (環境変数は <エージェント>_1a2b3c4d_5e6f_…、一覧からコピーすると 1a2b3c4d-5e6f-…)。後者にそろえる"""
    s = re.sub(r'^[a-z_]+:', '', str(sid or '').strip().lower())  # inbox の送り手の形 (orca_session_id:<id>) も同じ id にそろえる
    return re.sub(r'^[a-z]+_(?=[0-9a-f]{8}_)', '', s).replace('_', '-')


def _run(argv, runner=None, timeout=60):
    """(終わりの値, 出力, エラー)。runner があればそれで流す"""
    if runner:
        return runner(argv)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, '', f'{_name()} が {timeout} 秒で返らなかった'
    return r.returncode, r.stdout or '', r.stderr or ''


def notify(run_id, subject, body, cfg=None, runner=None, timeout=60, kind='status'):
    """Orca の送りの成否は、終わりの値と --json の答えの ok で決める"""
    code, out, err = _run([cli(cfg), 'orchestration', 'send', '--to', run_handle(run_id), '--type', 'question' if kind == 'ask' else 'status',
                           '--subject', subject, '--body', body, '--json'], runner, timeout)
    try:
        ok = code == 0 and json.loads(out).get('ok') is True
    except (ValueError, AttributeError):
        ok = False
    return ok, out if ok else (err or out)


def reply(cfg, msg_id, body, sender=None, timeout=60):
    code, out, err = _run([cli(cfg), 'orchestration', 'reply', '--id', msg_id, '--body', body] + (['--from', sender] if sender else []), timeout=timeout)
    return code == 0, (out + err).strip()


# 窓口が答えずに応答を終えた・質問が読まれずに消えた・窓口が居ないとき、Orca が質問の返事として自動で送る文の頭
NOT_ANSWER_PREFIXES = ('Your coordinator stopped without answering your question', 'Your question was removed before your coordinator read it',
                       'No one coordinates Run ')


def _is_ask(message):
    """orchestration ask の質問か (payload に question がある)。send --type question の質問には無い"""
    payload = message.get('payload')
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return False
    return isinstance(payload, dict) and 'question' in payload


def auto_answers(cfg, message):
    """別の機械の担当が send --type question で送った質問だけ。同じ機械の担当には Orca の自動の文が届いた記録が無い。
    orchestration ask の質問は、1 回の reply で答え済みになって違う文の 2 回目を断り (answer_conflict)、ほかの送り方では自動の文が止まらない"""
    message = message if isinstance(message, dict) else {}
    return bool(message.get('from_handle')) and _remote(cfg, str(message['from_handle'])) and not _is_ask(message)


def hold_question(cfg, message, body, sender=None, timeout=60, runner=None):
    """質問に保留の文を reply で返す。Orca は reply が相手の機械に届いた後に答え済みと記録し、自動の文を出すのをやめる。後の reply も届く。
    記録の前に窓口の応答が終わると、自動の文も出る"""
    message = message if isinstance(message, dict) else {}
    if not message.get('id') or not auto_answers(cfg, message):
        return False, '別の機械の担当が送った質問でない'
    argv = [cli(cfg), 'orchestration', 'reply', '--id', str(message['id']), '--body', body]
    code, out, err = _run(argv + (['--from', sender] if sender else []) + ['--json'], runner, timeout)
    return _answer(code, out)[0], (out + err).strip()


def inbox(cli_path, limit, to=None, timeout=120, run=None):
    """orchestration inbox --json の答え {result: {messages: […]}}"""
    r = (run or subprocess.run)([cli_path or cli(), 'orchestration', 'inbox', '--json', '--full', '--limit', str(limit)] + (['--terminal', to] if to else []),
                                capture_output=True, text=True, timeout=timeout)
    return [normalize_message(m) for m in json.loads(r.stdout)['result']['messages']]


def run_current(runner=None, timeout=60):
    try:
        d = _json_result(runner or (lambda argv: _run(argv, timeout=timeout)), ['orchestration', 'run-current'])
        return (d.get('run') or {}).get('id')
    except Exception:  # noqa: BLE001  窓口の inbox を持たないセッションでは読めない
        return None


def worktree_ps(cfg, timeout=60):
    r = subprocess.run([cli(cfg), 'worktree', 'ps', '--json'], capture_output=True, text=True, timeout=timeout)
    return json.loads(r.stdout)


def inbox_peek(cfg, timeout=60):
    return subprocess.run([cli(cfg), 'orchestration', 'check', '--run', cfg['run_id'], '--peek', '--json'],
                          capture_output=True, text=True, timeout=timeout)


def worktree_call(cli_path, run, *args, timeout=30):
    try:
        r = run([cli_path or cli(), 'worktree', *args, '--json'], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout) if r.stdout.strip() else {'ok': False, 'error': (r.stderr or '')[-200:]}
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return {'ok': False, 'error': repr(e)[:200]}


def json_call(cfg, *args, timeout=60):
    r = subprocess.run([cli(cfg), *args, '--json'], capture_output=True, text=True, timeout=timeout)
    try:
        return json.loads(r.stdout)
    except Exception:  # noqa: BLE001
        return {'ok': False, 'error': (r.stderr or r.stdout)[-300:]}


def open_file_view(cfg, wt, path, timeout=60):
    r = subprocess.run([cli(cfg), 'file', 'open', path, '--worktree', f'path:{wt}', '--focus', '--json'], capture_output=True, text=True, timeout=timeout)
    try:
        ok = bool(json.loads(r.stdout).get('ok'))
    except Exception:  # noqa: BLE001
        ok = False
    return ok, None if ok else (r.stderr or r.stdout)[-300:]


def move_view_to_worktree(call, wt, sel):
    """本人の画面を wt の worktree へ移す (タブの切り替えだけでは移らない)。いつも worktree activate を打ち、続けて呼ぶ側がタブを切り替える。
    返す: 'activate' / 'activate-failed'。
    「今の worktree」(worktree show --worktree active) は呼んだプロセスの今いるフォルダを含む worktree で、本人の画面で前に出ている
    worktree ではない。本人の画面の前の worktree を読む命令は CLI に無いので、比べずに移す"""
    r = call('worktree', 'activate', '--worktree', sel)
    return 'activate' if r.get('ok') else 'activate-failed'


# 開いたタブの内容を読む (生きているか・どの画面か・ログイン画面か・Basic 認証で止まっていないか)
OPEN_PROBE_JS = ("JSON.stringify({href:location.href,title:document.title,pw:!!document.querySelector('input[type=password]'),"
                 "text:((document.body&&document.body.innerText)||'').slice(0,400)})")
FRONT_TRIES = 3  # worktree の切り替え (activate) は裏で進み、終わると前のタブに戻すことがあるので、前に出たかを読んで出し直す
FRONT_WAIT_S = 1.0
# 本人の画面で前に出ているタブの URL は、Orca のウィンドウの URL 欄 (画面の作りの combo box) で読む。tab current は Orca の内側の
# 「選んだタブ」で、画面がそのタブを出していないことがある (tab current は合っているのに、画面は前のタブのままのことがある)
SCREEN_URL_LABEL = '検索またはURLを入力'


def screen_url(cfg):
    """本人の画面で前に出ているブラウザのタブの URL。読めない (画面を読む許可が無い・ウィンドウが無い) なら None"""
    try:
        r = subprocess.run([cli(cfg), 'computer', 'get-app-state', '--app', _name(), '--no-screenshot', '--query', SCREEN_URL_LABEL,
                            '--max-elements', '20', '--json'], capture_output=True, text=True, timeout=30)
        tree = ((json.loads(r.stdout).get('result') or {}).get('snapshot') or {}).get('treeText') or ''
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    m = re.search(re.escape(SCREEN_URL_LABEL) + r', Value: (\S+)', tree)
    return m.group(1) if m else None


def same_page(a, b):
    return bool(a and b) and a.split('#', 1)[0].rstrip('/') == b.split('#', 1)[0].rstrip('/')


def probe_view(call, page, sel):
    """タブの内容 ({href, title, pw, text})。eval が届かない (tab list にだけ残った、内容の繋がっていないタブ) なら None"""
    d = call('eval', '--page', page, '--expression', OPEN_PROBE_JS, '--worktree', sel)
    if not d.get('ok'):
        return None
    try:
        return json.loads((d.get('result') or {}).get('result') or 'null')
    except (TypeError, ValueError):
        return None


def view_problems(st, key):
    """開いたタブの内容が正しい画面でない訳 (空なら正しい)。ログインの文言やエラーの文はプロジェクトごとに違うので、
    ここでは形だけを見る: 読めない・Basic 認証で止まった・パスワード欄があって開いた先と違うパスにいる (ログイン画面)"""
    if st is None:
        return ['タブの内容を読めない']
    out = []
    head = f"{st.get('title') or ''} {(st.get('text') or '')[:200]}"
    if re.search(r'\b401\b|Unauthorized', head):
        out.append('Basic 認証で止まっている (401)')
    want = urllib.parse.urlsplit(key).path.rstrip('/') if key.startswith('http') else ''
    got = urllib.parse.urlsplit(st.get('href') or '').path.rstrip('/')
    if st.get('pw') and want and got != want:
        out.append(f'ログイン画面のまま ({got or "/"})')
    return out


LOST_TAB = 'タブは閉じています。もう一度押すと開きます'  # 本人が見て閉じただけの回にも出るので、失敗と読まれない文にする
PRESSES = [0]  # 開くボタンの押下の通し番号。後から別の押下が来たら、前の押下は画面を取り合わない


def open_url_view(cfg, wt, path, direct, handoff=None, url=None, login_from=None):
    """本人の画面の wt の worktree に path を開いて前に出し、「正しい画面が、ログイン済みで、前に出ている」ことを読んでから ok を返す。
    url は今の案の開く先 (ローカルのファイルなら更新時刻を付けた file://)。login_from は、ログインの設定を読む worktree (タブを出す wt と違うとき)。
    - 同じ URL のタブでも、eval が届かない物 (tab list にだけ残り、画面に無いタブ) は閉じて当たりにしない。
    - ログインの要る開く先 (direct でない) は、押すたびに引き渡しのスクリプトを通す (タブの使い回し・Basic 認証の渡し直し・ログイン・
      エラーの画面と expect の確認はスクリプトが持つ)。path の「|opt=…」などの指定は URL ではないので、ここで goto・tab create に使わない。
    - ログインの要らない開く先は、生きているタブを今の案で開き直し、開き直せなければ作り直す。
    - worktree を移し (activate)、タブを --focus で前に出し、tab current がそのタブになるまで出し直す。最後にタブの内容を読む
    - 本人を確認の間待たせないよう、内容の確認の前に前へ出す (引き渡しのスクリプトも確認の前に前へ出すので、worktree はその前に移す)。
      内容が正しくないと分かったら、この押下で作ったタブを閉じて前のタブへ戻し、何が出なかったかを error で返す
    - 一度前に出した後にタブが無くなった (閉じられた) 回と、後から別の開くボタンが押された回は、そこで終える。前に出し直し続けると、
      見終えたページを「開かなかった」と返し、後の押下と画面を取り合う (timing の gone・newer に残す)
    - 直に開いた回 (direct) は、終わりにタブが無ければ、先に内容を読めていても ok にせず、lost (タブが無くなった) を付けて返す"""
    PRESSES[0] += 1
    press = PRESSES[0]
    timing, t0 = {}, time.time()  # 段階ごとの秒 (開くボタンの記録に残し、遅い段階を後から分ける)

    def lap(name, since):
        timing[name] = round(timing.get(name, 0) + time.time() - since, 1)

    def call(*args):
        return json_call(cfg, *args)

    def tabs():
        return call('tab', 'list', '--worktree', f'path:{wt}').get('result', {}).get('tabs', [])

    def sel_of(t):
        return f"id:{t['worktreeId']}" if t.get('worktreeId') else f'path:{wt}'

    def readable_same(ts):
        # 同じ URL のタブのうち、 worktree で選ばれているタブを先に、内容が読めるタブ (一覧にだけ残るタブは読めない)
        same = sorted((t for t in ts if key in (t.get('url') or '')), key=lambda t: not t.get('active'))
        return next((t for t in same if probe_view(call, t['browserPageId'], sel_of(t)) is not None), None)

    def lost_tab():
        """直に開いたタブが、もう一覧に無いか。一覧を読めないときは無いと決めない"""
        if handed:
            return False
        d = call('tab', 'list', '--worktree', f'path:{wt}')
        ts = (d.get('result') or {}).get('tabs')
        if not d.get('ok') or ts is None or any(t.get('browserPageId') == page or same_page(t.get('url'), href) for t in ts):
            return False
        return readable_same(ts) is None

    def run_handoff():
        """引き渡しのスクリプトを通す。通らなければ返す結果、通れば None"""
        t = time.time()
        try:
            r = subprocess.run([handoff or layers.tool('handoff'), '--worktree', wt, *(['--project-dir', login_from] if login_from else []), path], capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as e:
            return {'ok': False, 'error': f'引き渡しのスクリプトを動かせない ({type(e).__name__})', 'closed_empty': closed}
        if ok_mark not in r.stdout:
            lap('handoff', t)
            return {'ok': False, 'error': (r.stdout + r.stderr)[-400:], 'closed_empty': closed, 'timing': timing}
        return None
    key = path.split('|', 1)[0]  # 引き渡しの指定は URL に出ないので外して比べる
    plain = (url or (key if key.startswith('http') else 'file://' + key)).split('|', 1)[0]
    ok_mark = _all_words().get('handoff_ok')  # 引き渡しのスクリプトの終わりの合図 (レイヤーの値 handoff)。無ければスクリプトを使わず、タブを直に作る
    closed, live, prev = [], [], None
    for t in tabs():
        if t.get('active'):
            prev = t
        if key not in (t.get('url') or ''):
            continue
        if probe_view(call, t['browserPageId'], sel_of(t)) is None:
            call('tab', 'close', '--page', t['browserPageId'], '--worktree', sel_of(t))  # 閉じられなくても (not found) 当たりにしない
            closed.append(t['browserPageId'])
        else:
            live.append(t)
    reload_error = None
    handed = bool(ok_mark and not direct)
    made = not live  # この押下でタブを作るか (内容が正しくなければ閉じる)。前からあった同じ URL のタブは閉じない
    lap('before', t0)
    moved = None
    if handed:
        tm = time.time()
        moved = move_view_to_worktree(call, wt, f'path:{wt}')
        lap('move', tm)
    t1 = time.time()
    if handed:
        bad = run_handoff()
        if bad:
            return bad
        now = [t for t in tabs() if t['browserPageId'] not in closed]
        # 開いた先が別のパスへ移る (ログインの後の送信先など) と URL では見つからない。スクリプトは開いたタブを前に出して終わる。
        # 同じ URL のタブが複数あれば、スクリプトが前に出したタブを先に、内容が読めるタブを選ぶ (渡している間に一覧にだけ残るタブに
        # なった前のタブを選ぶと「前に出せない (browser_tab_not_found)」になる)
        hit = readable_same(now) or next((t for t in now if t.get('active')), None)
        how = 'handoff'
        if not hit:
            return {'ok': False, 'error': 'タブを作ったが見つからない', 'closed_empty': closed}
    else:
        hit, how = (live[0] if live else None), 'switch'
        if hit and url:
            # 前から開いていたタブは前の版のまま。開き直して今の版を出してから前に出す
            g = call('goto', '--page', hit['browserPageId'], '--url', plain, '--worktree', sel_of(hit))
            if g.get('ok'):
                how, hit = 'reload', dict(hit, url=plain)
            else:
                reload_error, hit = str(g.get('error')), None
        if not hit:
            page = (call('tab', 'create', '--worktree', f'path:{wt}', '--url', plain).get('result') or {}).get('browserPageId')
            if not page:
                return {'ok': False, 'error': 'タブを作れなかった' + (f' (前のタブも開き直せなかった: {reload_error})' if reload_error else ''), 'closed_empty': closed}
            hit, how = {'browserPageId': page, 'url': plain}, 'recreated' if reload_error or closed else 'direct'
            made = True
    lap('handoff' if handed else 'tab', t1)
    t2 = time.time()
    page, sel = hit['browserPageId'], sel_of(hit)
    moved = moved or move_view_to_worktree(call, wt, sel)
    st, href = None, hit.get('url')
    front, r, seen, refound, remade = False, {}, None, False, False
    ended = None  # 前に出した後に終えた訳 (gone: タブが閉じられた / newer: 後から別の押下が来た)
    for i in range(FRONT_TRIES):
        if i:
            if 'shown' in timing and PRESSES[0] != press:
                ended = 'newer'
                break
            time.sleep(FRONT_WAIT_S)
            if i > 1:
                move_view_to_worktree(call, wt, sel)  # worktree の切り替えが前のタブに戻したとき、もう一度移してから出す
        r = call('tab', 'switch', '--page', page, '--worktree', sel, '--focus')
        if not r.get('ok') and 'browser_tab_not_found' in str(r.get('error')):
            # worktree を前に移すと、タブが別の id で出し直されたり消えたりする (作ったばかりのタブでも、引き渡しの後のタブでも)。
            # 同じ URL の読めるタブを探し直し、無ければログインの要らない開く先だけ、移した後に 1 回作り直す
            again = readable_same(tabs())
            if not again and handed and 'shown' in timing:
                ended = 'gone'
                break
            if not again and handed and not remade:
                # まだ一度も前に出していないのに消えた。引き渡しをもう 1 回通して、開いたタブを使う
                remade = True
                bad = run_handoff()
                if bad:
                    return bad
                again = readable_same(tabs())
            if not again and not handed and not remade:
                remade = True
                p2 = (call('tab', 'create', '--worktree', f'path:{wt}', '--url', plain).get('result') or {}).get('browserPageId')
                again = {'browserPageId': p2, 'url': plain} if p2 else None
            if again:
                page, sel, refound = again['browserPageId'], sel_of(again), True
                r = call('tab', 'switch', '--page', page, '--worktree', sel, '--focus')
        if r.get('ok') and 'shown' not in timing:
            timing['shown'] = round(time.time() - t0, 1)  # 押してから最初に前へ出し終えるまで (引き渡しの回は、スクリプトの記録の shown の方が早い)
        cur = ((call('tab', 'current', '--worktree', sel).get('result') or {}).get('tab') or {})
        if r.get('ok') and cur.get('browserPageId') not in (None, page):
            # Orca の選んだタブが別なら、画面も出ていない。画面の URL 欄の読み取り (3〜5 秒) を省いて出し直す
            seen = None
            continue
        t3 = time.time()
        seen = screen_url(cfg)
        lap('screen', t3)
        # タブの URL は出すたびに読み直す。ループの前に 1 回だけ読むと、その後にページが自分で URL を変えた回 (閉じたパネルの指定を URL から外す等) に、
        # 正しいタブが前に出ていても画面の URL と食い違って外れ続ける (「タブが前に出ていない」と出るのに、画面には同じページが出ている)
        st = probe_view(call, page, sel) or st
        href = (st or {}).get('href') or href
        # 画面の URL 欄を読めたらそれで決める。読めなければ Orca の選んだタブで決める (その時は front_seen が None)
        front = bool(r.get('ok')) and (same_page(seen, href) if seen else cur.get('browserPageId') == page)
        if front:
            break
    lap('front', t2)
    if ended:
        # 引き渡しの回は内容をスクリプトが見ている。直に開いた回は、読めていた内容で決める
        timing[ended] = timing['total'] = round(time.time() - t0, 1)
        lost = lost_tab()
        problems = [LOST_TAB] if lost else view_problems(st, key) if st else []
        return {'ok': not problems, 'lost': lost, 'how': how, 'url': (st or {}).get('href') or hit.get('url'), 'error': ' / '.join(problems) or None,
                'moved': moved, 'sel': sel, 'reload_error': reload_error, 'closed_empty': closed, 'front': False, 'front_seen': seen,
                'title': (st or {}).get('title'), 'refound': refound, 'timing': timing}
    last = probe_view(call, page, sel)
    st = last or st
    timing['total'] = round(time.time() - t0, 1)
    if last is None and lost_tab():
        timing['gone'] = timing['total']
        return {'ok': False, 'lost': True, 'how': how, 'url': (st or {}).get('href') or hit.get('url'), 'error': LOST_TAB,
                'moved': moved, 'sel': sel, 'reload_error': reload_error, 'closed_empty': closed, 'front': False, 'front_seen': seen,
                'title': (st or {}).get('title'), 'refound': refound, 'timing': timing}
    problems = ([] if r.get('ok') else [f"前に出せない ({r.get('error')})"])
    if r.get('ok') and not front:
        problems.append('タブが前に出ていない' + (f' (画面に出ているのは {seen})' if seen else ''))
    wrong = view_problems(st, key)
    if wrong and made and call('tab', 'close', '--page', page, '--worktree', sel).get('ok'):
        wrong.append('前に出したタブは閉じた')
        if prev:
            call('tab', 'switch', '--page', prev['browserPageId'], '--worktree', sel_of(prev))
    problems += wrong
    return {'ok': not problems, 'how': how, 'url': (st or {}).get('href') or hit.get('url'), 'error': ' / '.join(problems) or None,
            'moved': moved, 'sel': sel, 'reload_error': reload_error, 'closed_empty': closed, 'front': front, 'front_seen': seen,
            'title': (st or {}).get('title'), 'refound': refound, 'timing': timing}


def _helper(name, file, cfg=None):
    """Orca の本体で動かす補助のスクリプトの場所。設定 (環境変数・config の tools・個人のレイヤー) で name を渡していればそれ、無ければこのアダプターの file"""
    p = layers.tool(name, cfg)
    return p if p != name else layers.path('runtime', file)


def accounts(run, agent_key):
    """Orca の本体が持つアカウントの使用量を読む (有料の API は使わない。refreshUsage は付けない)"""
    try:
        p = run([app(), _helper('session-rpc', 'orca_rpc.mjs'), 'accounts.list', json.dumps({'refreshUsage': False})], capture_output=True, text=True,
                env={**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}, timeout=60)
        snap = json.loads(p.stdout)
        active = snap[agent_key]['activeAccountId']
        rows = [{'id': a['id'], 'email': a['email']} for a in snap[agent_key]['accounts']]
        limits = {active: snap['rateLimits'].get(agent_key)}
        inactive_key = 'inactive' + agent_key[:1].upper() + agent_key[1:] + 'Accounts'
        for x in snap['rateLimits'].get(inactive_key) or []:
            limits[x['accountId']] = x.get('rateLimits')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
        return None, f'{_name()} からアカウントの使用量を読めない ({type(e).__name__})'
    for r in rows:
        weekly = (limits.get(r['id']) or {}).get('weekly') or {}
        pct = weekly.get('usedPercent')
        r.update(used_pct=pct if isinstance(pct, (int, float)) else None, resets_ms=weekly.get('resetsAt'),
                 error=None if isinstance(pct, (int, float)) else str((limits.get(r['id']) or {}).get('error') or '使用量が無い')[:120])
    return {'active': active, 'accounts': rows}, None


def session_handle(sid):
    """inbox の送り手の名前。別の機械の担当 (worker-start の受け取りの terminal。チャットの形は structworker_…、端末の形は term_…) は、その名前のまま届く"""
    if re.match(r'^(term|structworker)_', str(sid)):
        return str(sid)
    return (_v().get('session_handle_prefix') or 'session:') + sid


def _json_result(runner, args):
    """runner(argv) → (終わりの値, 標準出力, 標準エラー)。Orca の --json の答えの result を返す"""
    code, out, err = runner([cli(), *args, '--json'])
    if code != 0:
        raise RuntimeError(f'{cli()} {" ".join(args)}: {(err or out)[-200:]}')
    d = json.loads(out)
    return d.get('result', d) if isinstance(d, dict) else d


def worktrees(runner):
    """worktree ps の答えを一般の形にする。担当のセッションの state が working・blocked なら作業中。時刻はミリ秒で入っている"""
    d = _json_result(runner, ['worktree', 'ps'])
    ws = d.get('worktrees', d) if isinstance(d, dict) else d
    out = {}
    for w in ws or []:
        if not w.get('path'):
            continue
        agents = w.get('agents') or []
        stamps = [max(a.get('updatedAt') or 0, a.get('stateStartedAt') or 0) for a in agents]
        last = max(stamps) if stamps and max(stamps) else w.get('lastActivityAt')
        out[w['path'].rstrip('/')] = {'main': bool(w.get('isMainWorktree')),
                                      'busy': any(a.get('state') in ('working', 'blocked', 'waiting') for a in agents),
                                      'last_active_s': last / 1000 if last else None}
    return out


def browser_pages(runner):
    """全部の worktree のブラウザのタブ。loaded は Orca がいま読み込んでいる (か前に出ている) タブ"""
    d = _json_result(runner, ['tab', 'list', '--worktree', 'all'])
    return [{'url': t.get('url') or '', 'loaded': bool(t.get('loaded') or t.get('active'))} for t in (d.get('tabs') or [])]


# ---- 窓口のコマンド (coord.py) が使うもの ----

def _chat_send_tool(cfg):
    """セッションの会話へ送る Orca の本体で動かすスクリプト (chat-send の .mjs)。config の chat_send > tools の chat-send"""
    return os.path.expanduser((cfg or {}).get('chat_send') or _helper('chat-send', 'orca-chat-send.mjs', cfg))


def send_to_session(cfg, sid, body, queue=True, tmp_dir=None):
    """Orca の本体で chat-send を動かして送る。本文は一時ファイルで渡す (引数の長さの上限に当たらない)。
    queue なら --queue (queue-if-active: 作業中なら手が空いたときに届く)。120 秒で返らなければ終わりの値 124 (届かなかったと数える)"""
    r = _remote(cfg, sid)
    if r:
        # エージェントのコマンドの 1 行 (振り返りなど) は端末に打つ。メールで届けるとコマンドとして流れない
        return remote_type_command(cfg, r, body) if _is_command(body) else remote_send(cfg, r, body, queue=queue, tmp_dir=tmp_dir)
    import tempfile
    fd, body_file = tempfile.mkstemp(prefix='coord-send-', suffix='.txt', dir=tmp_dir)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(body)
    try:
        # 設定が欠けて構築ないときも一時ファイルを消す (構築する行を try の中に置く)
        argv = [app(cfg), _chat_send_tool(cfg), sid, '--file', body_file] + (['--queue'] if queue else [])
        r = subprocess.run(argv, capture_output=True, text=True, env={**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}, timeout=120)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess([], 124, '', 'チャットの送信が 120 秒で返らなかった')
    finally:
        os.unlink(body_file)
    return r.returncode, (r.stdout + r.stderr).strip()


# 宛先が自分で別の Run を持っている (ほかの担当を束ねている) と、窓口の Run を付けた送りは断られる。断りの文にその Run が書いてある
OTHER_RUN = re.compile(r'belongs to Run (run_[0-9A-Za-z_]+)')


def _answer(code, out):
    """--json の答え (ok か, error の code, error の文)"""
    try:
        d = json.loads(out)
        e = d.get('error') if isinstance(d.get('error'), dict) else {}
        return code == 0 and d.get('ok') is True, e.get('code'), str(e.get('message') or '')
    except (ValueError, AttributeError):
        return False, None, ''


def send_between_steps(cfg, sid, body, subject='', sender=None, tmp_dir=None):
    """orchestration send --type handoff で送る。Orca は、作業中の担当に実行中の tool call が終わった直後に渡す (chat-send --queue はターンの終わり)。
    status でなく handoff にするのは、送る間に手が空いた担当も起こすため (status は起こさない)。
    別の機械の担当は、ふつうの送りがもう orchestration send (dispatch 宛て) なので同じ送りを使う。成否は終わりの値と --json の答えの ok で決める"""
    r = _remote(cfg, sid)
    if r:
        return remote_send(cfg, r, body, tmp_dir=tmp_dir)
    import tempfile
    fd, body_file = tempfile.mkstemp(prefix='coord-send-', suffix='.txt', dir=tmp_dir)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(body)
    try:
        run_id = str((cfg or {}).get('run_id') or '')
        def send(run):
            return _run([cli(cfg), 'orchestration', 'send', '--to', session_handle(sid), '--type', 'handoff', '--subject', subject or '窓口からの連絡',
                         '--body-file', body_file] + (['--run', run] if run else []) + (['--from', sender] if sender else []) + ['--json'], timeout=120)
        code, out, err = send(run_id)
        ok, why, text = _answer(code, out)
        other = OTHER_RUN.search(text) if why == 'recipient_run_mismatch' else None
        if other and other.group(1) != run_id:  # 断られた送りは届いていないので、宛先の Run で 1 回だけ送り直す
            code, out, err = send(other.group(1))
            ok, _, _ = _answer(code, out)
    finally:
        os.unlink(body_file)
    return (0 if ok else (code or 1)), (out + err).strip()


def send_command(cfg, sid, command, timeout=30):
    """chat-send の --command <名前> を今すぐ動かす (コマンドの頭の / は外して渡す。作業中なら chat-send が送らずに失敗で返る)。
    timeout 秒で返らなければ終わりの値 124"""
    r = _remote(cfg, sid)
    if r:
        return remote_type_command(cfg, r, command)
    try:
        r = subprocess.run([app(cfg), _chat_send_tool(cfg), sid, '--command', str(command).lstrip('/')],
                           capture_output=True, text=True, env={**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f'コマンドの送信が {timeout} 秒で返らなかった'
    except OSError as e:
        return 1, str(e)
    return r.returncode, (r.stdout + r.stderr).strip()


def send_command_when_idle(cfg, sid, command, wait_s, log_file):
    """chat-send の --command <名前> --when-idle <秒> を裏で動かす (コマンドの頭の / は外して渡す)"""
    r = _remote(cfg, sid)
    if r:
        return False, _remote_refused(r, f'コマンド {command} を送れない')
    try:
        subprocess.Popen([app(cfg), _chat_send_tool(cfg), sid, '--command', str(command).lstrip('/'), '--when-idle', str(int(wait_s))],
                         stdout=log_file, stderr=subprocess.STDOUT, env={**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}, start_new_session=True)
    except OSError as e:
        return False, repr(e)[:200]
    return True, None


def send_command_then_file_when_idle(cfg, sid, command, wait_s, body_file, log_file, label='coord'):
    """chat-send の --command <名前> --when-idle <秒> を、手が空くまで (wait_s 秒まで) 呼んだ側で待って送る。届いたら、5 秒おいて --file <本文> を裏で送る。
    手が空かなかったとき (chat-send が「まだ作業中」で落ちる)・コマンドが断られたとき (裏の作業が動いているなど) は、本文を送らず (False, 理由) を返す"""
    r = _remote(cfg, sid)
    if r:
        return False, _remote_refused(r, f'コマンド {command} を送れない (会話を空にしていない)')
    env = {**os.environ, 'ELECTRON_RUN_AS_NODE': '1'}
    name = str(command).lstrip('/')

    def note(text):
        try:
            log_file.write(text)
        except TypeError:
            log_file.write(text.encode('utf-8'))
    try:
        r = subprocess.run([app(cfg), _chat_send_tool(cfg), sid, '--command', name, '--when-idle', str(int(wait_s))],
                           capture_output=True, text=True, env=env, timeout=int(wait_s) + 60)
    except subprocess.TimeoutExpired:
        note(f'== コマンド {name} が {int(wait_s) + 60} 秒で返らなかった\n')
        return False, f'{name} が {int(wait_s) + 60} 秒で返らなかった'
    except OSError as e:
        return False, repr(e)[:200]
    out = ((r.stdout or '') + (r.stderr or '')).strip()
    note(out + f'\n== コマンド {name} の終了コード {r.returncode}\n')
    if r.returncode != 0:
        return False, f'終了コード {r.returncode}: {out[-200:]}'
    script = 'sleep 5 && "$1" "$2" "$3" --file "$4"; echo "== 終わり $(date +%H:%M:%S) 終了コード $?"'
    try:
        subprocess.Popen(['/bin/sh', '-c', script, label, app(cfg), _chat_send_tool(cfg), sid, body_file], stdout=log_file, stderr=subprocess.STDOUT,
                         env=env, start_new_session=True)
    except OSError as e:
        return False, repr(e)[:200]
    return True, None


def input_send(cfg, target, text):
    r = subprocess.run([cli(cfg), 'terminal', 'send', '--terminal', target, '--text', text, '--enter', '--json'],
                       capture_output=True, text=True, timeout=60)
    return r.returncode, (r.stdout + r.stderr).strip()


def worktree_rows(cfg):
    """worktree ps の答えを一般の形にする。childWorktreeIds は「<repo>::<パス>」の形"""
    ws = worktree_ps(cfg)['result']
    ws = ws.get('worktrees', ws) if isinstance(ws, dict) else ws
    return [{'path': w.get('path', ''), 'branch': w.get('branch'), 'has_session': bool(w.get('agents')),
             'child_paths': [c.split('::')[-1] for c in w.get('childWorktreeIds') or []]} for w in ws]


def inbox_unread(cfg):
    r = inbox_peek(cfg)
    try:
        msgs = json.loads(r.stdout)['result']['messages']
    except (ValueError, KeyError, TypeError):
        return None, (r.stderr or r.stdout)[-200:]
    return [{'type': m.get('type'), 'from_handle': m.get('from_handle') or m.get('from', ''), 'subject': m.get('subject')} for m in msgs], None


# ---- シェルのコマンドの見分け (口 runtime.py の message_command など。窓口のフックが使う) ----
import shlex  # noqa: E402

_SEND = re.compile(r'\borca\s+orchestration\s+send\b')
_REPLY = re.compile(r'\borca\s+orchestration\s+reply\b')
_MSG_TYPE = re.compile(r'--type[=\s]+["\']?([\w-]+)')
_THREAD = re.compile(r'--thread-id\b')
_REPLY_ID = re.compile(r'--id[=\s]+["\']?(msg_[0-9a-f]+)')


def _option(words, name):
    for i, w in enumerate(words):
        if w == name and i + 1 < len(words):
            return words[i + 1]
        if w.startswith(name + '='):
            return w.split('=', 1)[1]
    return None


def _words(text):
    try:
        return shlex.split(text)
    except ValueError:
        return None


def message_command(command):
    """orca orchestration send / reply のコマンドを読む。本文の欄は、send は動詞の後ろ全部、reply は && ; | の手前までから読む"""
    command = command or ''
    send = _SEND.search(command)
    if not send and not _REPLY.search(command):
        return None
    verb = 'send' if send else 'reply'
    tail = (_SEND if send else _REPLY).split(command, 1)[1]
    if verb == 'reply':
        tail = tail.split('&&')[0].split(';')[0].split('|')[0]
    words = _words(tail)
    every = _words(command)
    every = command.split() if every is None else every
    m = _MSG_TYPE.search(command)
    rid = _option(words, '--id') if words is not None else None
    if not rid:
        m_id = _REPLY_ID.search(command)
        rid = m_id.group(1) if m_id else None
    return {'verb': verb, 'type': m.group(1) if m else None, 'thread': bool(_THREAD.search(command)), 'reply_id': rid,
            'to': _option(every, '--to') or '', 'parsed': words is not None,
            'subject': _option(words, '--subject') if words is not None else None,
            'body': _option(words, '--body') if words is not None else None,
            'body_file': _path_word(_option(words, '--body-file')) if words is not None else None}


def _path_word(word):
    """send は動詞の後ろ全部を読むので、「--body-file <道>; rm …」「<道>&& …」の道の語に区切りの記号が付く。
    道の後ろの ; & | を外す (付けたままだと、先にあるファイルを「まだ無い」と読んで送る時の検査が止める)"""
    return re.sub(r'[;&|]+$', '', word) if word else word


def run_handle(run_id):
    return f'run:{run_id}'


def inbox_message(message_id, deep=False):
    """受信箱の新しい 400 通から 1 通を引く。deep なら、無ければ 10,000 通まで広げて引き直す
    (担当が古いタスクの元の 1 通を読む coord-report task だけ。数 MB を読むので、送る前の検査からは使わない)"""
    for limit, timeout in (('400', 10), ('10000', 60))[:2 if deep else 1]:
        try:
            r = subprocess.run([cli(None), 'orchestration', 'inbox', '--limit', limit, '--full', '--json'], capture_output=True, text=True, timeout=timeout)
            messages = json.loads(r.stdout)['result']['messages']
        except Exception:  # noqa: BLE001  引けないときは None
            return None
        found = next((m for m in messages if m.get('id') == message_id), None)
        if found or len(messages) < int(limit):
            return found
    return None


def notice_from_self(message, own_session):
    """窓口の仕組み (監視・画面のサーバー) は、窓口のセッションを送り手にして窓口の Run へ通知を送る"""
    if not message or not own_session:
        return None
    if message.get('from_handle') != session_handle(own_session) or not str(message.get('to_handle') or '').startswith(run_handle('')):
        return None
    return message.get('subject') or ''


_LEADING_CD = re.compile(r'^\s*cd\s+("[^"]+"|\'[^\']+\'|\S+)\s*(?:&&|;)')


def _is_cli(word):
    return os.path.basename(word) == os.path.basename(_cli_default())


def launch_target(command, cwd):
    """orca agent launch と、エージェントを動かす orca terminal create。送る文の本文に書いただけのものは数えない (語の並びで見る)"""
    words = _words(command)
    words = command.split() if words is None else words
    runs = [words[i + 1:i + 3] for i, w in enumerate(words) if _is_cli(w)]
    agent_types = _agent_types()
    agent = re.compile(r'\b(?:' + '|'.join(map(re.escape, agent_types)) + r')\b') if agent_types else None
    if ['agent', 'launch'] not in runs and not (['terminal', 'create'] in runs and agent and agent.search(_option(words, '--command') or '')):
        return None
    selector = _option(words, '--worktree')
    if selector and selector not in ('active', 'current'):
        return selector
    m = _LEADING_CD.match(command)
    where = m.group(1).strip('"\'') if m else cwd
    return f'path:{os.path.expanduser(where or os.getcwd())}'


def _ps_worktrees(ps):
    d = (ps or {}).get('result', ps) if isinstance(ps, dict) else ps
    return d.get('worktrees', []) if isinstance(d, dict) else d or []


def worktree_name_of(selector, ps):
    """path:・id:・identity:・name:・branch: の選び方を、 worktree の名前にする。担当の worktree は元のリポジトリの中にあるので、いちばん深いものを選ぶ"""
    kind, _, value = selector.partition(':')
    hits = []
    for w in _ps_worktrees(ps):
        path = str(w.get('path') or '').rstrip('/')
        hit = {'path': lambda: os.path.realpath(value).rstrip('/') == os.path.realpath(path) or os.path.realpath(value).startswith(os.path.realpath(path) + '/'),
               'id': lambda: w.get('worktreeId') == value,
               'identity': lambda: (w.get('identity') or {}).get('key') == value,
               'name': lambda: value in (w.get('displayName'), os.path.basename(path)),
               'branch': lambda: str(w.get('branch') or '').removeprefix('refs/heads/') == value.removeprefix('refs/heads/')}.get(kind)
        if hit and hit():
            hits.append(path)
    if hits:
        return os.path.basename(max(hits, key=len))
    if kind == 'path':
        return os.path.basename(os.path.realpath(value).rstrip('/'))
    return None


def open_agent_sessions(ps, name):
    out = []
    for w in _ps_worktrees(ps):
        if os.path.basename(str(w.get('path') or '').rstrip('/')) != name:
            continue
        for a in w.get('agents') or []:
            if a.get('parentPaneKey') or a.get('agentType') not in _agent_types():
                continue
            sid = str(a.get('paneKey') or '').removeprefix('structured-agent-session-').split(':')[0]
            out.append({'title': a.get('conversationName') or sid, 'state': a.get('state'), 'started': a.get('stateStartedAt') or 0})
    return out


def creates_workspace(command):
    words = _words(command)
    words = command.split() if words is None else words
    return any(_is_cli(w) and words[i + 1:i + 3] == ['worktree', 'create'] for i, w in enumerate(words))


def new_workspace(command):
    words = _words(command)
    words = command.split() if words is None else words
    for i, w in enumerate(words):
        if not _is_cli(w):
            continue
        rest = words[i + 3:]
        if words[i + 1:i + 3] == ['orchestration', 'worker-start']:
            if _option(rest, '--worktree') not in ('new-child', 'new-top-level'):
                continue
            server = _option(rest, '--on') or _option(rest, '--environment')
        elif words[i + 1:i + 3] == ['worktree', 'create']:
            server = _option(rest, '--environment')
        else:
            continue
        if '--help' in rest:
            continue
        return {'name': _option(rest, '--name') or '', 'repo': _option(rest, '--repo') or '', 'elsewhere': server not in (None, '', 'local')}
    return None


def raw_worktree_note():
    return ('git worktree add は使わない。git で作った worktree は Orca がワークスペースとして本人の画面に出し、Orca の管理の外に残る。'
            'worktree が要るなら orca worktree create で作る (窓口から作る)。'
            '別のコミットを見るだけなら git show <ref>:<path> か git archive <ref> | tar -x -C <フォルダ> を使う')


def body_options():
    head = os.path.basename(_cli_default())
    return (((head, 'worktree', 'create'), '--prompt'), ((head, 'orchestration', 'send'), '--body'), ((head, 'orchestration', 'reply'), '--body'))


# ---- 担当の会話と状態 (ダッシュボードの監視が毎分読む) ----

def _node_env():
    """Orca の本体を node として動かす環境 (本体の .mjs のスクリプトを、Orca の中の RuntimeClient で動かす)。
    PATH は OS の既定 (os.defpath) だけにする"""
    return {'ELECTRON_RUN_AS_NODE': '1', 'PATH': os.defpath, 'HOME': os.environ['HOME']}


def read_chat_page(page):
    """agentSession.history の答え (items・actionablePromptIds・working) を、インターフェース runtime.chat_view の一般の形にする。
    選択肢のウィンドウは、itemId の終わり (%3A の後) が actionablePromptIds に入っているものだけ (答えを待っているウィンドウ)"""
    actionable = str(page.get('actionablePromptIds') or [])
    questions, messages = [], []

    import runtime
    injected = runtime.injected_prefixes()

    def text_of(b):
        return ''.join(x.get('text', '') for x in b.get('blocks', []) if isinstance(x, dict)) or b.get('text', '')
    for it in page.get('items') or []:
        b = it.get('body') or {}
        if b.get('kind') == 'question' and str(it.get('itemId', '')).split('%3A')[-1] in actionable:
            questions.append({'id': it['itemId'], 'headers': [q.get('header') or q['question'][:30] for q in b.get('questions', [])]})
        if b.get('kind') == 'message' and b.get('role') == 'user':
            u = text_of(b)
            if u:
                messages.append({'role': 'user', 'text': u, 'at_ms': it.get('observedAt'), 'sender': 'other' if u.startswith(injected) else 'owner'})
        if b.get('kind') in ('assistant-message', 'message') and b.get('role', 'assistant') == 'assistant':
            t = text_of(b)
            if t:
                messages.append({'role': 'assistant', 'text': t, 'at_ms': it.get('observedAt')})
    return {'working': bool(page.get('working')), 'questions': questions, 'messages': messages}


def chat_view(cfg, sid, limit=120):
    """Orca の本体で chat-tail.mjs (agentSession.history の tail) を動かし、会話の終わりを読む"""
    r = _remote(cfg, sid)
    if r:
        return remote_chat_view(cfg, r, limit)
    r = subprocess.run([app(cfg), layers.path('runtime', 'chat-tail.mjs'), sid, str(limit)],
                       capture_output=True, env=_node_env(), timeout=60)
    j = json.loads(r.stdout.decode())
    return read_chat_page(j.get('page') or j['result']['page'])


def session_states(cfg):
    """worktree ps の agents[] から、セッションごとの state・stateStartedAt・止まっているツールの呼び出し (toolName・toolInput) を取る。
    セッションの id は paneKey (structured-agent-session-<id>:…) から引く。別の機械の担当は remote_session_states で足す"""
    d = worktree_ps(cfg)
    d = d.get('result', d) if isinstance(d, dict) else d
    rows = d.get('worktrees', []) if isinstance(d, dict) else d or []
    out = {}
    for w in rows:
        for a in w.get('agents', []):
            sid = (a.get('paneKey') or '').removeprefix('structured-agent-session-').split(':')[0]
            out[sid] = {'state': a.get('state'), 'since_ms': a.get('stateStartedAt'), 'tool': a.get('toolName'),
                        'tool_input': json.dumps(a.get('toolInput'), ensure_ascii=False)[:300] if a.get('toolInput') else ''}
    out.update(remote_session_states(cfg))  # 別の機械の担当 (キーは端末の名前)
    return out


def waiting_prompt(cfg, sid, runner=None):
    """agent read の終わりの数件のうち、答えを待っている物 (pending が真) の文。別の機械の担当は --environment で読む"""
    r, chat, where = _remote(cfg, sid), session_key(sid), []
    if r:
        chat, where = _chat_id(_agent_of(remote_ps(cfg, r['host'], runner), r)), ['--environment', r['host']]
    if not chat:
        return ''
    code, out, _ = _run([cli(cfg), 'agent', 'read', f'orca_session_id:{chat}', '--limit', '5', *where, '--json'], runner, REMOTE_PS_TIMEOUT_S)
    entries = (json.loads(out).get('result') or {}).get('entries') if code == 0 else []
    return ' / '.join(str(e.get('text') or e.get('name') or '') for e in entries or [] if isinstance(e, dict) and e.get('pending'))


def cancel_question(cfg, sid):
    """Orca の本体でスクリプト chat-cancel-question を動かし、タブに出た選択肢のウィンドウに「その他」の欄の文で答えて閉じる。
    スクリプトの答え {answered: [{result: {ok}}]} のどれかが ok なら取り消せた"""
    r = _remote(cfg, sid)
    if r:
        return False, _remote_refused(r, '選択肢のウィンドウを取り消せない')
    argv = [app(cfg), _helper('chat-cancel-question', 'orca-chat-cancel-question.mjs', cfg), sid]
    text = layers.impl_value('CANCEL_QUESTION_TEXT')  # 取り消しの文 (どのレイヤーも置かなければスクリプトの既定の文)
    if text:
        argv += ['--text', cancel_text(text)]
    r = subprocess.run(argv, capture_output=True, timeout=60, env=_node_env())
    try:
        res = json.loads(r.stdout.decode())
    except ValueError:
        res = {'error': (r.stderr.decode() or r.stdout.decode())[-200:]}
    return cancel_result(res)


def cancel_text(text):
    """取り消しの文の {ask} を窓口へ質問を送るコマンドに、{ask_ui} をエージェントの選択肢のウィンドウの名前に置き換える"""
    import agent
    import runtime
    return text.replace('{ask_ui}', agent.ask_ui_tool()).replace('{ask}', runtime.cmd('ask'))


def cancel_result(res):
    """chat-cancel-question の答えを (取り消せたか, 説明の文) にする"""
    ok = any((x.get('result') or {}).get('ok') for x in (res.get('answered') or []) if isinstance(x, dict))
    return ok, str(res)[:200]


# ---- 開いているセッションと worktree の親 (coord_common が使う) ----

def open_session_keys(ps):
    """worktree ps の答えの agents の paneKey (structured-agent-session-<セッション>:<番号>) から、開いているセッションの集合"""
    d = (ps or {}).get('result', ps) if isinstance(ps, dict) else ps
    rows = d.get('worktrees') if isinstance(d, dict) else d
    if not isinstance(rows, list):
        return None
    return {session_key(str(a.get('paneKey') or '').removeprefix('structured-agent-session-').split(':')[0])
            for w in rows for a in (w.get('agents') or [])}


def read_open_session_keys(cli_path=None):
    """worktree ps --json を読み、開いているセッションの集合。Orca が答えなければ None。
    worktree を閉じた担当へも、送りのコマンドは「送れた」と返す (Orca は閉じたセッションの記録にも書き込める) ので、送る前にここで見る"""
    try:
        r = subprocess.run([cli_path or cli(), 'worktree', 'ps', '--json'], capture_output=True, text=True, timeout=30)
        return open_session_keys(json.loads(r.stdout)) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def worktree_parent(cli_path, run, wt):
    """worktree show の parentWorktreeId (<リポジトリ>::<パス>) のパスの側"""
    shown = worktree_call(cli_path, run, 'show', '--worktree', f'path:{wt}')
    w = shown.get('result') or {}
    w = w.get('worktree') or w
    if not shown.get('ok', True) or not w.get('path'):
        return {'found': False, 'parent': ''}
    parent = str(w.get('parentWorktreeId') or '')
    return {'found': True, 'parent': parent.split('::')[-1] if parent else ''}


def set_worktree_parent(cli_path, run, wt, parent):
    fixed = worktree_call(cli_path, run, 'set', '--worktree', f'path:{wt}', '--parent-worktree', f'path:{parent}')
    ok = fixed.get('ok', True) and not fixed.get('error')
    return ok, None if ok else str(fixed.get('error'))



def remove_worktree(cli_path, path, force=False, run=subprocess.run):
    """orca worktree rm。--run-hooks で orca.yaml の片付けのフック (Docker のスタックを止めるなど) を流し、
    --delete-branch でブランチを消す (Orca が入り済みと確認した時だけ)。--force は生成物を捨てる時だけ (呼ぶ側が判定する)"""
    args = ['rm', '--worktree', f'path:{path}', '--run-hooks', '--delete-branch'] + (['--force'] if force else [])
    r = worktree_call(cli_path, run, *args, timeout=300)
    ok = r.get('ok', True) and not r.get('error')
    return ok, None if ok else str(r.get('error'))[:300]

# ---- 届いた連絡・inbox のメッセージ・worktree の一覧の形 (インターフェースの delivered_message・normalize_message・
#      not_owner_prefixes・workspace_rows) ----
# Orca が担当の会話に届ける連絡は「──── From: <送り手> (<種類>) ────」「Subject: <件名>」「<本文>」「[Reply: <返事のコマンド>]」「────」の形
_SUBJECT_LINE = re.compile(r'^Subject:\s*(.*)$', re.M)


def delivered_message(text):
    m = _SUBJECT_LINE.search(text)
    if not m:
        return {'subject': None, 'body': text, 'text': text}
    body = text[m.end():].split('[Reply:')[0].split('────')[0].strip()
    return {'subject': m.group(1), 'body': body, 'text': _SUBJECT_LINE.sub('', text), 'is_reply': m.group(1).startswith('Re:')}


def normalize_message(message):
    """CLI の答えによって送った時刻が createdAt で来ることがある。created_at にそろえる。
    質問の行の question_status が answered なら answered を真にする (closed は、Orca が自動の文を出して閉じた物で、答えではない)"""
    if not isinstance(message, dict):
        return message
    more = {'created_at': message['createdAt']} if not message.get('created_at') and message.get('createdAt') else {}
    if 'answered' in (message.get('question_status'), message.get('questionStatus')):
        more['answered'] = True
    return {**message, **more} if more else message


def workspace_rows(ps):
    """worktree ps の答え。エージェントのタブは agents の中で、paneKey が structured-agent-session-<セッション>:<枠>、
    サブエージェントは parentPaneKey を持つ。状態に入った時刻はミリ秒"""
    out = []
    for w in _ps_worktrees(ps):
        path = str(w.get('path') or '')
        agents = []
        for a in w.get('agents') or []:
            if a.get('parentPaneKey') or a.get('agentType') not in _agent_types():
                continue
            sid = str(a.get('paneKey') or '').removeprefix('structured-agent-session-').split(':')[0]
            agents.append({'sid': sid, 'state': a.get('state'), 'since_s': (a.get('stateStartedAt') or 0) / 1000, 'title': a.get('conversationName') or ''})
        out.append({'name': os.path.basename(path.rstrip('/')), 'path': w.get('path'), 'branch': str(w.get('branch') or '').removeprefix('refs/heads/'),
                    'repo': w.get('repo'), 'id': w.get('worktreeInstanceId'), 'parent_id': w.get('parentWorktreeInstanceId'), 'agents': agents})
    return out


# ---- 複数アカウントの運用 (Orca はエージェントのアカウントを切り替えて使う) ----
# コアの監視 (sync_notices.notify_due) が登録の並び DUE_NOTICES から毎分呼び、統計 (coord_stats.update) が STATS_TILES から呼ぶ。
# アカウントの使用率の測り方は coord_accounts.py (インターフェース runtime.accounts で読む)。

def account_usage_due(config, notified, now_s, read=None, sessions_of=None):
    """アカウントごとの今日の使用率を記録し、1 日の目安 (coord_accounts.daily_limit_pct()) を超えたら (件名, 本文) を返す。
    統計の画面に出す今日の値も書く。実行環境から読めなければ鳴らさず、統計の画面に「使用率が取れない」と出す"""
    import time
    coord_accounts = layers.module('runtime', 'coord_accounts')
    import coord_common
    import coord_stats
    read = read or coord_accounts.read_accounts
    sessions_of = sessions_of or coord_accounts.top_sessions
    accounts, error = read()
    if accounts:
        coord_accounts.record(accounts, now_s)
    rows = coord_accounts.daily(accounts, coord_accounts.read_log(), now_s)
    coord_common.write_json_atomic(coord_accounts.ACCOUNT_NOW, {'at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), 'error': error,
                                                                'limit_pct': coord_accounts.daily_limit_pct(), 'accounts': rows})
    names = coord_stats.session_names(config)
    return coord_accounts.notification(rows, notified, now_s, lambda: sessions_of(names, now_s))


def active_account_id(run=None):
    """Orca の今のアカウントの id (= アカウントのフォルダの名前)。読めなければ None"""
    import subprocess
    import agent
    import runtime
    snap, _ = runtime.accounts(run or subprocess.run, agent.accounts_key())
    return snap['active'] if snap else None


def stale_account_children(children, active, processes):
    """Orca の今のアカウント active と違うアカウントで動いている子の [(子, pid, プロファイル)]。
    Orca がアカウントを切り替えても作業中の担当が再起動しれないと、古いアカウントのまま枠の上限で止まる。
    今のアカウントが分からなければ (active が None) 空"""
    if not active:
        return []
    child_of = {sid: name for name, sid in (children or {}).items()}
    return [(child_of[p['session']], p['pid'], p['profile']) for p in processes
            if p['session'] in child_of and p['profile'] != active]


def stale_account_notification(config, notified, active=None, processes=None):
    """アカウントの切り替えの後も古いアカウントのまま動いている子を窓口へ 1 回 (子と pid の組ごと) 通知する (件名, 本文)"""
    coord_accounts = layers.module('runtime', 'coord_accounts')
    active = active if active is not None else active_account_id()
    processes = processes if processes is not None else coord_accounts.agent_processes()
    stale = stale_account_children(config.get('children'), active, processes)
    seen = notified.setdefault('stale_account', {})
    fresh = [(c, pid, prof) for c, pid, prof in stale if seen.get(c) != pid]
    for c, pid, _ in fresh:
        seen[c] = pid
    for c in [c for c in seen if c not in {x[0] for x in stale}]:
        seen.pop(c)  # 起動し直した子は次に古くなったらまた通知する
    if not fresh:
        return None
    lines = [f'- {c} (pid {pid}) が {prof[:8]}… のアカウントで動いている。今のアカウントは {active[:8]}…' for c, pid, prof in fresh]
    return (f'STALE-ACCOUNT {len(fresh)} 人', '\n'.join(lines) + f'\nアカウントの切り替えの時に作業中で起動し直されなかった{layers.child_word()}。'
            f'前のアカウントが上限なら止まったままになる。{layers.child_word()}の作業の切れ目でプロセスを止め、今のアカウントで起動し直す')


def account_usage_notice(state, notified, now_s):
    """10 分ごと (coord_accounts.POLL_S) に使用率を測る。目安を超えたら監査役へ (receiver)"""
    coord_accounts = layers.module('runtime', 'coord_accounts')
    import coord_common
    if now_s - notified.get('account_poll_s', 0) < coord_accounts.POLL_S:
        return None
    notified['account_poll_s'] = now_s
    return account_usage_due(coord_common.read_json(coord_common.CONFIG, {}) or {}, notified, now_s)


account_usage_notice.receiver = 'auditor'


def stale_account_notice(state, notified, now_s):
    """使用率を測る回 (account_usage_notice と同じ 10 分ごと) に、古いアカウントのままの子を窓口へ"""
    coord_accounts = layers.module('runtime', 'coord_accounts')
    import coord_common
    if now_s - notified.get('stale_account_poll_s', 0) < coord_accounts.POLL_S:
        return None
    notified['stale_account_poll_s'] = now_s
    return stale_account_notification(coord_common.read_json(coord_common.CONFIG, {}) or {}, notified)


def hook_restart_notice(state, notified, now_s):
    """2 分ごと (hook_restart.POLL_S) に、 worktree の設定のチェックが起動より後に入った担当を切れ目で起動し直し、起動し直した担当を窓口へ"""
    import coord_common
    hr = layers.module('runtime', 'hook_restart')
    if hr is None or now_s - notified.get('hook_restart_poll_s', 0) < hr.POLL_S:
        return None
    notified['hook_restart_poll_s'] = now_s
    return hr.notification(coord_common.read_json(coord_common.CONFIG, {}) or {}, notified, now_s)


DUE_NOTICES = (account_usage_notice, stale_account_notice, hook_restart_notice)


def _window_note(row):
    """使用率の欄の注の「 (週 12%)」。今の記録は used_pct と window、前のバージョンの記録は weekly (週の使用率) を持つ。
    呼び名が記録に無ければエージェントの言葉 usage_window。使用率が無ければ注を付けない (None を画面に出さない)"""
    import agent
    pct = row.get('used_pct') if row.get('used_pct') is not None else row.get('weekly')
    if pct is None:
        return ''
    return f" ({row.get('window') or agent.word('usage_window', '枠')} {pct}%)"


def account_tile(config, now_s, now=None):
    """統計の欄: アカウントごとの今日 (0 時から) の使用率。目安 (1 日で 1 アカウントが使ってよい割合) は記録の limit_pct。
    一番多いアカウントを大きく、ほかと取れないアカウントを注に。取れなければ「取れない」"""
    coord_accounts = layers.module('runtime', 'coord_accounts')
    import coord_common
    a = now if now is not None else coord_common.read_json(coord_accounts.ACCOUNT_NOW, None)
    label = '今日の使用率 (アカウント)'
    limit = (a or {}).get('limit_pct') or 0
    short = lambda e: str(e or '').split('@')[0]  # noqa: E731
    if not a or a.get('error'):
        return {'cls': 'over', 'label': label, 'value': '取れない',
                'note': f"使用率が取れない: {a['error']}" if a and a.get('error') else '使用率が取れない (まだ測っていない)'}
    rows = a.get('accounts') or []
    ok, ng = [x for x in rows if x.get('today') is not None], [x for x in rows if x.get('today') is None]
    if not ok:
        return {'cls': 'over', 'label': label, 'value': '取れない',
                'note': '使用率が取れない: ' + ('・'.join(short(x.get('email')) for x in ng) or 'アカウントが無い')}
    top = ok[0]
    for x in ok[1:]:
        if x['today'] > top['today']:
            top = x
    note = ' ・ '.join([f"{short(x.get('email'))} {x['today']}%{_window_note(x)}" for x in ok]
                       + [f"{short(x.get('email'))} 取れない" for x in ng])
    return {'cls': 'over' if limit and top['today'] > limit else 'calm', 'label': f'今日の使用率 (目安 {limit}%)' if limit else '今日の使用率',
            'value': str(top['today']), 'unit': '%', 'note': f"{note} ・ {a.get('at')} 時点"}


STATS_TILES = (account_tile,)


# ---- エージェントのアカウントごとの設定の保存先 (インターフェース runtime.agent_profiles) ----
# Orca はエージェントのアカウントを切り替えられるように、アカウントごとにエージェントの設定の保存先 (その場所を渡す環境変数はエージェントのアダプターの値) を分ける

def agent_profiles(agent_key):
    """homes の {app_support} は Orca の設定の保存先 (インターフェース machine.app_support_dir)。PC のアダプターがフォルダを持たなければ、その homes を外す"""
    v = _v()
    p = (v.get('agent_profiles') or {}).get(agent_key)
    if not p:
        return None
    homes = list(p.get('homes') or ())
    if any('{app_support}' in h for h in homes):
        import machine
        root = machine.app_support_dir(v.get('app_support_name') or _name())
        homes = [h.replace('{app_support}', root) for h in homes if root or '{app_support}' not in h]
    return {'homes': homes, 'id_pattern': p.get('id_pattern')}


# アカウントの 2 つの通知は、監視の並びの中で、手の空かない改善の通知 (コアの improve_stall_notification) のすぐ後ろに送る (前の版と同じ順)
account_usage_notice.after = 'improve_stall_notification'
stale_account_notice.after = 'improve_stall_notification'


def delivered_text(sender, kind, subject, body, reply=None):
    """Orca が担当の会話に届ける連絡の形 (delivered_message が分ける形):
    「──── From: <送り手> (<種類>) ────」「Subject: <件名>」「<本文>」「[Reply: <返事のコマンド>]」「────」"""
    lines = [f'──── From: {sender}' + (f' ({kind})' if kind else '') + ' ────']
    if subject:
        lines.append(f'Subject: {subject}')
    lines.append(body)
    if reply:
        lines += [f'[Reply: {reply}]', '────']
    return '\n'.join(lines)


def send_line(kind, to=None, subject=None, body=None):
    """orca orchestration send の 1 行: <cmd(kind)> [--to <送り先>] [--subject <件名>] [--body <本文>] (値はシェルの引用で囲む)"""
    import shlex
    parts = [cmd(kind)] + [f'--{k} {shlex.quote(str(v))}' for k, v in (('to', to), ('subject', subject), ('body', body)) if v is not None]
    return ' '.join(parts)


def agent_conversation_id(cfg, sid):
    """Orca のセッション sid の履歴のチケットの id から、今使っているエージェントの会話の id を読む (session-provider-id.mjs)。読めなければ None"""
    if _remote(cfg, sid):
        return None
    try:
        r = subprocess.run([app(cfg), layers.path('runtime', 'session-provider-id.mjs'), sid], capture_output=True, text=True, timeout=60, env=_node_env())
        return json.loads(r.stdout.strip().splitlines()[-1]).get('provider')
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


# ---- ダッシュボードの画像を Orca のウィンドウいっぱいに出す (インターフェースの image_window・start_images・show_images・image_notes。orca_image.py) ----
_IMAGES = {}


def _images():
    if 'app' not in _IMAGES:
        _IMAGES['app'] = layers.module('runtime', 'orca_image').OrcaImage()
    return _IMAGES['app']


def image_window(user_agent):
    """Orca の中のタブ (Electron) で開いているときだけ出す。スマホなどほかの画面から押して Mac に出さない"""
    return ' Electron/' in str(user_agent or '')


def start_images():
    return _images().start()


def show_images(base, frames, at, item='', save_dir=''):
    return _images().show(base, frames, at, item, save_dir)


def image_notes():
    return _images().take_notes()


# ---- 別の機械 (ペアリングした Orca のサーバー) の担当 ----
# 窓口の設定 child_hosts の {担当: {'host': サーバーの名前 (--environment に渡す), 'dispatch': worker-start の dispatchId,
# 'session': 端末の名前 (term_…), 'path': サーバーの側の worktree のパス}}。children には端末の名前 (term_…) を置く。
# サーバーの側の Orca (orca serve) はチャット形式のセッションを持たず (agentSession.history が structured_agent_session_unsupported で断る)、
# 担当は端末で動くエージェントになる。サーバーで動かして分かったこと:
# - 送り: orchestration send --to dispatch:<id> --type handoff (Orca がサーバーへ中継する)。担当の返事は送り手が端末の名前 (term_…) で
#   窓口の inbox に届く (session_handle はそのまま返す)。--to <端末> --on で送ると、返事の送り手が「サーバーの上のエージェント」(名前なし) になり担当に引き当たらない
# - 1 行の「/」で始まるコマンド (振り返り・要約) は、メールではコマンドとして流れない (モデルから流せないスキルもある) ので、
#   手が空いているときだけ端末に打つ (terminal send --environment … --enter --wait-submit 15)
# - 状態・開いているか・最後の発言: サーバーの worktree ps (--environment) の agents の行 (address・state・stateStartedAt・toolName・lastAssistantMessage)
# - 窓口の下の担当か: サーバーの worktree の parent.selector (id:<Mac のリポジトリ>::<窓口の worktree>)。Mac の childWorktreeIds には入らない
# - 会話を空にして続けて入力を送るもの・選択肢のウィンドウの取り消しは断る
# - サーバーの Orca の設定 agentDefaultSurface が chat なら、担当はチャットの形 (受け取りの mode が structured) で立つ。担当の名前は受け取りの
#   terminal (structworker_…。担当の連絡の送り手)、会話の id は agents の行の orcaSessionId (worktree のパスで引く)。
#   コマンドは agent send --environment で会話の入力として入れ、会話の終わりは agent read で読む
REMOTE_PS_TTL_S = 15
REMOTE_PS_TIMEOUT_S = 20  # サーバーが眠っているとき、送りのたびに長く待たない
_REMOTE_PS = {}  # サーバー → (読んだ時刻, worktrees か None)


def remote_children(cfg):
    """窓口の設定から、別の機械の担当 {session_key(children の値): {'child', 'host', 'dispatch', 'terminal', 'path'}}。設定が dict でなければ空"""
    cfg = cfg if isinstance(cfg, dict) else {}
    kids = cfg.get('children') or {}
    out = {}
    for k, h in (cfg.get('child_hosts') or {}).items():
        if not isinstance(h, dict) or not h.get('host'):
            continue
        sid = str(kids.get(k) or h.get('session') or '')
        if sid:
            out[session_key(sid)] = {'child': k, 'host': str(h['host']), 'dispatch': str(h.get('dispatch') or ''), 'terminal': str(h.get('terminal') or sid),
                                     'path': str(h.get('path') or '').rstrip('/')}
    return out


def _remote(cfg, sid):
    return remote_children(cfg).get(session_key(sid))


def remote_ps(cfg, host, runner=None):
    """サーバー host の worktree ps の worktrees。読めなければ None。REMOTE_PS_TTL_S 秒は前の答えを使う (試しの runner を渡したときは使い回さない)"""
    hit = _REMOTE_PS.get(host)
    if runner is None and hit and time.time() - hit[0] < REMOTE_PS_TTL_S:
        return hit[1]
    code, out, _ = _run([cli(cfg), 'worktree', 'ps', '--environment', host, '--json'], runner, REMOTE_PS_TIMEOUT_S)
    rows = None
    if code == 0:
        try:
            rows = _ps_worktrees(json.loads(out))
        except (ValueError, AttributeError, TypeError):
            rows = None
    if runner is None:
        _REMOTE_PS[host] = (time.time(), rows)
    return rows


def _agent_of(rows, r):
    """担当の agents の行: address (端末の形) か paneKey のセッション (チャットの形) が担当の名前のもの、
    無ければ worktree のパスが同じ worktree の行"""
    key = session_key(r['terminal'])
    for w in rows or []:
        for a in w.get('agents') or []:
            pane = str(a.get('paneKey') or '').removeprefix('structured-agent-session-').split(':')[0]
            if key in (session_key(a.get('address')), session_key(pane)):
                return a
    for w in rows or []:
        if str(w.get('path') or '').rstrip('/') == r['path']:
            return next((a for a in w.get('agents') or [] if a.get('address')), None)
    return None


def _chat_id(agent):
    """チャットの形の担当の会話の id (agents の行の orcaSessionId か、paneKey の structured-agent-session-<id>)。端末の形なら None"""
    pane = str((agent or {}).get('paneKey') or '')
    if not pane.startswith('structured-agent-session-'):
        return None
    return (agent or {}).get('orcaSessionId') or pane.removeprefix('structured-agent-session-').split(':')[0]


def _remote_rows(cfg, runner=None):
    """[(別の機械の担当, その agents の行か None, サーバーが読めたか)]。サーバーごとに 1 回だけ読む"""
    got, out = {}, []
    for r in remote_children(cfg).values():
        if r['host'] not in got:
            got[r['host']] = remote_ps(cfg, r['host'], runner)
        rows = got[r['host']]
        out.append((r, _agent_of(rows, r) if rows is not None else None, rows is not None))
    return out


def remote_session_keys(cfg, runner=None):
    """別の機械の担当のうち、開いているものの集合 (session_key の形)。サーバーの worktree ps に担当の端末の行があれば開いている。
    サーバーが答えないときは、その担当も開いていると数える (送れるかが分からないので、呼ぶ側は送る。閉じたと数えると送りを預かってしまう)"""
    return {session_key(r['terminal']) for r, agent, read in _remote_rows(cfg, runner) if agent or not read}


def remote_session_states(cfg, runner=None):
    """別の機械の担当の状態 {端末の名前: {'state', 'since_ms', 'tool', 'tool_input'}}。サーバーが答えないときは state を None (分からない) で残す
    (無いと、監視が閉じた担当と読む)"""
    out = {}
    for r, agent, read in _remote_rows(cfg, runner):
        if not read:
            out[r['terminal']] = {'state': None, 'since_ms': None, 'tool': None, 'tool_input': ''}
        elif agent:
            out[r['terminal']] = {'state': agent.get('state'), 'since_ms': agent.get('stateStartedAt') or agent.get('updatedAt'), 'tool': agent.get('toolName'),
                                  'tool_input': json.dumps(agent.get('toolInput'), ensure_ascii=False)[:300] if agent.get('toolInput') else ''}
    return out


def remote_chat_view(cfg, r, limit=120, runner=None):
    """別の機械の担当の会話の終わり。インターフェース chat_view の一般の形。サーバーの agent list で会話の id を引けたら agent read で会話の記録を読み、
    引けなければ worktree ps の最後の発言 (lastAssistantMessage) だけ。選択肢のウィンドウは読めないので questions は空。
    agent read は文の時刻を返さないので at_ms は None (本人が担当の端末に直に書いた文は、時刻が無いので監視の「本人が直接書いた」の通知に乗らない)"""
    import runtime
    rows = remote_ps(cfg, r['host'], runner)
    if rows is None:
        raise RuntimeError(f"{r['host']} の worktree ps が答えない")
    agent = _agent_of(rows, r) or {}
    working = agent.get('state') in ('working', 'blocked', 'waiting')
    code, out, _ = _run([cli(cfg), 'agent', 'list', '--environment', r['host'], '--json'], runner, REMOTE_PS_TIMEOUT_S)
    sess = None
    if code == 0:
        try:
            listed = (json.loads(out).get('result') or {}).get('agents') or []
            hit = [a for a in listed if str(a.get('worktreeId') or '').split('::')[-1].rstrip('/') == r['path'] and a.get('orcaSessionId')]
            sess = max(hit, key=lambda a: a.get('updatedAt') or 0)['orcaSessionId'] if hit else None
        except (ValueError, AttributeError):
            sess = None
    sess = _chat_id(agent) or sess  # チャットの形の担当は、一覧の行の会話の id
    if sess:
        code, out, _ = _run([cli(cfg), 'agent', 'read', f'orca_session_id:{sess}', '--environment', r['host'],
                             '--limit', str(max(1, min(int(limit), 100))), '--json'], runner, 60)
        try:
            res = (json.loads(out).get('result') or {}) if code == 0 else None
        except (ValueError, AttributeError):
            res = None
        if res is not None:
            injected = runtime.injected_prefixes()
            messages = []
            for e in res.get('entries') or []:
                t = str(e.get('text') or '')
                if e.get('kind') != 'message' or not t:
                    continue
                if e.get('role') == 'user':
                    messages.append({'role': 'user', 'text': t, 'at_ms': None, 'sender': 'other' if t.startswith(injected) else 'owner'})
                elif e.get('role') == 'assistant':
                    messages.append({'role': 'assistant', 'text': t, 'at_ms': None})
            return {'working': working or res.get('state') == 'working', 'questions': [], 'messages': messages}
    text = agent.get('lastAssistantMessage') or ''
    return {'working': working, 'questions': [],
            'messages': [{'role': 'assistant', 'text': text, 'at_ms': agent.get('updatedAt') or agent.get('stateStartedAt')}] if text else []}


def current_dispatch(cfg, r, runner=None):
    """担当のいちばん新しい Dispatch の id (orchestration worker-list --on <サーバー> の新しい順で、端末の名前か worktree のパスが同じ最初の行)。
    担当が worker_done を送った後に Dispatch 宛てで送ると、Orca は続きの仕事として新しい Dispatch を作る (同じ担当の名前・worktree)。
    記録した最初の id のままだと後の送りがずれるので、送るたびに引く。読めなければ None (記録した id を使う)"""
    code, out, _ = _run([cli(cfg), 'orchestration', 'worker-list', '--on', r['host'], '--limit', '100', '--json'], runner, REMOTE_PS_TIMEOUT_S)
    if code != 0:
        return None
    try:
        rows = (json.loads(out).get('result') or {}).get('workers') or []
    except (ValueError, AttributeError):
        return None
    for w in rows:
        if w.get('dispatchId') and (w.get('terminal') == r['terminal'] or str(w.get('workspace') or '').split('::')[-1].rstrip('/') == r['path']):
            return w['dispatchId']
    return None


TO_RUN = re.compile(r'(\borchestration send) --to run:\S+')


def far_text(body):
    """別の機械の担当に渡す文。案内の送り方から窓口の Run の宛先を外す。向こうの Orca はこの Run を知らないので、書いてあるとおりに送ると
    run_not_found で届かない。担当が宛先を書かずに送れば、Orca が窓口へ届ける"""
    return TO_RUN.sub(r'\1', str(body))


def _hooks(name):
    """どのレイヤーのアダプターにもある登録の並び name の関数"""
    mods = [layers.impl(kind) for kind in layers.KINDS]
    return [fn for mod in mods if mod for fn in (getattr(mod, name, None) or ()) if callable(fn)]


def remote_send(cfg, r, body, queue=True, tmp_dir=None, runner=None):
    """別の機械の担当へ orchestration send --to dispatch:<id> --type handoff で送る (件名は本文の最初の行)。queue でなければ --interrupt。
    本文はファイルで渡す。(終わりの値, 出力の文)。成否は終わりの値と --json の答えの ok で決める"""
    import tempfile
    newest, body = current_dispatch(cfg, r, runner), far_text(body)
    # 相手の Orca につながらなくても、この送りは受け付けられて (accepted) この機械に残り、つながった後に届く。ほかの届け方は、ここで先に選ぶ
    firsts = _hooks('REMOTE_SEND_FIRST')
    reachable = bool(firsts) and (newest is not None or remote_ps(cfg, r['host'], runner) is not None)
    for fn in firsts:
        done = layers.guarded(fn, '別の機械への送りを先に受ける登録', None)(cfg, r, body, queue=queue, reachable=reachable)
        if done is not None:
            return done
    r = {**r, 'dispatch': newest or r.get('dispatch')}
    if not r.get('dispatch'):
        return 1, f"{r['child']} の Dispatch の id が config の child_hosts に無いので送れない"
    subject = next((ln.strip() for ln in body.splitlines() if ln.strip()), '')[:60] or f"{r['child']} へ"
    fd, body_file = tempfile.mkstemp(prefix='coord-send-', suffix='.txt', dir=tmp_dir)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(body)
    try:
        run_id = str((cfg or {}).get('run_id') or '') if isinstance(cfg, dict) else ''
        argv = ([cli(cfg), 'orchestration', 'send', '--to', f"dispatch:{r['dispatch']}", '--type', 'handoff', '--subject', subject, '--body-file', body_file]
                + (['--run', run_id] if run_id else []) + ([] if queue else ['--interrupt']) + ['--json'])
        code, out, err = _run(argv, runner, 120)
    finally:
        os.unlink(body_file)
    try:
        ok = code == 0 and json.loads(out).get('ok') is True
    except (ValueError, AttributeError):
        ok = False
    return (0 if ok else (code or 1)), (out + err).strip()


def hold_until_idle(cfg, sid):
    """別の機械の担当への送りは、担当が受けている依頼 (Dispatch) あての連絡になる。作業中に届いた連絡は会話へ渡っても未読のまま残り、
    担当が worker_done を送ると、Orca が`New messages`の題で続きの依頼を作る。担当は読む連絡が無いまま起き、止まった通知が窓口へ届く"""
    return bool(_remote(cfg, sid))


def queue_turn(cfg, sid, body, runner=None):
    """作業中の担当の次の番に積む (orca agent send --environment <サーバー>。作業中なら Orca が今の番の後ろに並べる)。
    別の機械のチャットの形の担当だけ。同じ機械の担当と端末の形の担当は (None, 理由) で、呼ぶ側がほかの送り方を使う"""
    r = _remote(cfg, sid)
    if not r:
        return None, '同じ機械の担当'
    rows = remote_ps(cfg, r['host'], runner)
    chat = _chat_id(_agent_of(rows, r))
    if not chat:
        return None, f"{r['host']} の一覧が読めない" if rows is None else 'チャットの形の担当でない'
    code, out, err = _run([cli(cfg), 'agent', 'send', '--id', f'orca_session_id:{chat}', '--text', far_text(body), '--environment', r['host'], '--json'], runner, 90)
    ok, _, why = _answer(code, out)
    return (0, out.strip()) if ok else (code or 1, why or (out + err).strip())


def remote_type_command(cfg, r, command, runner=None):
    """別の機械の担当の端末に、エージェントのコマンド (/… の 1 行) を打って Enter する (orca terminal send --environment … --wait-submit 15)。
    作業中 (working・blocked) は打たない (打つと今の作業の入力に混ざる)。(終わりの値, 出力の文)"""
    rows = remote_ps(cfg, r['host'], runner)
    if rows is None:
        return 1, f"{r['host']} の worktree ps が答えないので、{r['child']} が作業中かが分からず {command} を打たなかった"
    agent = _agent_of(rows, r)
    if not agent:
        return 1, f"{r['host']} に {r['child']} の端末 ({r['terminal']}) が無い"
    if agent and agent.get('state') in ('working', 'blocked', 'waiting'):
        return 1, f"{r['child']} は作業中なので {command} を打たなかった。手が空いてから流し直す"
    chat = _chat_id(agent)
    if chat:  # チャットの形の担当: 会話の入力として入れる (Mac の担当へ chat-send でコマンドを入れるのと同じ)
        argv = [cli(cfg), 'agent', 'send', f'orca_session_id:{chat}', str(command).strip(), '--environment', r['host'], '--json']
    else:
        argv = [cli(cfg), 'terminal', 'send', '--environment', r['host'], '--terminal', r['terminal'], '--text', str(command).strip(),
                '--enter', '--wait-submit', '15', '--json']
    code, out, err = _run(argv, runner, 90)
    return (0 if code == 0 else (code or 1)), (out + err).strip()


def _is_command(body):
    t = str(body).strip()
    return t.startswith('/') and '\n' not in t and ' ' not in t


def remote_worktrees(cfg, runner=None):
    """別の機械の worktree の一覧 [{host, path, parent, has_session}]。見るサーバーは config の child_hosts と、値 remote_hosts の orca_env。
    parent は親の worktree のパス (parent.selector の <リポジトリ>::<パス> の後ろ)。読めないサーバーは飛ばす"""
    hosts = {str((h or {}).get('host')) for h in ((cfg or {}).get('child_hosts') or {}).values() if isinstance(h, dict) and h.get('host')}
    hosts |= {str(v.get('orca_env')) for v in (layers.value('remote_hosts') or {}).values() if isinstance(v, dict) and v.get('orca_env')}
    out = []
    for host in sorted(hosts):
        for w in remote_ps(cfg, host, runner) or []:
            if not w.get('path') or w.get('isMainWorktree'):
                continue
            par = w.get('parent')
            sel = (par.get('selector') or par.get('path') or '') if isinstance(par, dict) else (w.get('parentWorktreeId') or par or '')
            out.append({'host': host, 'path': w['path'].rstrip('/'), 'parent': str(sel).split('::')[-1].rstrip('/'), 'has_session': bool(w.get('agents'))})
    return out


def _remote_refused(r, what):
    return f"{r['child']} は別の機械 ({r['host']}) の担当で、端末で動くので{what}"
