"""エージェントのアダプター: Claude Code。インターフェース agent.py の関数を、Claude Code の CLI・会話の記録 (jsonl)・ツール名・フックの入出力で実装する"""
import calendar
import datetime
import glob
import json
import os
import re
import subprocess
import tempfile
import time

import layers
import machine
import runtime

# 値 (会話の記録の保存先・プロセスの見分け方・ツール名・モデル名) はこのアダプターの layer.json に置く。キーを知っているのはこのアダプターだけ。
# どの値も使う時に読む (読み込みの時に定数に取らない。試しや組み立てでレイヤーを替えても効くように)


def _v():
    return layers.values('agent')


def _profiles():
    """実行環境がアカウントごとに分けて置く設定の保存先 (インターフェース runtime.agent_profiles)。無ければ None"""
    key = _v().get('accounts_key')
    return runtime.agent_profiles(key) if key else None


def _transcript_roots():
    """会話の記録 (< worktree の名前を - でつないだもの>/<セッション>.jsonl) のフォルダの候補。
    実行環境がアカウントごとに設定の保存先を分けるときは、そのフォルダごとの projects も足す"""
    return tuple(_v().get('transcript_roots') or ()) + tuple(os.path.join(h, 'projects') for h in (_profiles() or {}).get('homes') or ())


def _process_commands():
    """claude のプロセスの見分け: コマンドの頭 (コマンド claude の場所の後に空白)。終わりは PROCESS_SUFFIX"""
    return (layers.tool('claude') + ' ',)


def _profile_pattern():
    """プロセスの環境変数からアカウントを引く形: 設定の保存先の環境変数 (config_dir_env) の値に、実行環境のアカウントの id の形 (id_pattern) があるもの"""
    profiles = _profiles() or {}
    env_key = _v().get('config_dir_env')
    if env_key and profiles.get('id_pattern'):
        return re.escape(env_key) + '=.*?' + profiles['id_pattern']
    return runtime.NEVER


# インターフェース agent.py (とフック・テスト) が定数の名前で読む値。読まれた時に layer.json から作る
_CONSTANTS = {
    'NAME': lambda: _v().get('name') or 'Claude Code',
    'ACCOUNTS_KEY': lambda: _v().get('accounts_key'),
    'TRANSCRIPT_ROOTS': lambda: _transcript_roots(),
    'PROCESS_SUFFIX': lambda: _v().get('process_suffix') or '\0',
    'ASK_UI_TOOL': lambda: _v().get('ask_ui_tool') or '',
    'SUBAGENT_TOOLS': lambda: tuple(_v().get('subagent_tools') or ()),
    'SUBAGENT_PROMPT_FIELD': lambda: _v().get('subagent_prompt_field') or '',
    'TASKS_DIR': lambda: _v().get('tasks_dir') or '',
    'OTHER_SESSION_PREFIXES': lambda: tuple(_v().get('other_session_prefixes') or ()),
    'MODELS': lambda: dict(_v().get('models') or {}),
    'SELF_WAKE_TOOLS': lambda: tuple(_v().get('self_wake_tools') or ()),
    'RECURRING_WAKE_TOOLS': lambda: tuple(_v().get('recurring_wake_tools') or ()),
    'CHAT_PREFIXES': lambda: _chat_prefixes(),
}


def __getattr__(name):
    if name in _CONSTANTS:
        return _CONSTANTS[name]()
    raise AttributeError(name)


SHELL_TOOL = 'Bash'
SUBAGENT_TOOL = 'Agent'
# Claude Code が利用者の行に入れる、本人の発言でない文の頭。下の 3 つの見分け (INJECTED_PREFIXES・CHAT_PREFIXES・NOT_OWNER_PREFIXES) はこの基から作る。
# 実行環境が入れる文 (利用枠の上限が戻った後の続きの依頼など) は実行環境のアダプターの injected_prefixes にある
_TAG, _INTERRUPTED, _STOP_HOOK, _CONTINUED, _CAVEAT = '<', '[Request interrupted', 'Stop hook', 'This session is being continued', 'Caveat:'
# 会話の頭の見分け (インターフェース agent.injected_prefixes): システムのラベル・割り込みの通知・フックの差し戻し・圧縮の後の続き。割り込みの通知は「[Request」までで広く見る
INJECTED_PREFIXES = (_TAG, '[Request', _STOP_HOOK, _CONTINUED)


def _claude_p(prompt, model, timeout, system):
    """claude -p で 1 回答えさせ、答えの JSON を返す。設定・MCP・ツールは読み込まない (材料だけで答えさせる)。
    空の worktree で動かし、 worktree の CLAUDE.md を読ませない (読ませると 1 回の入力がその分だけ大きくなる)"""
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run([layers.tool('claude'), '-p', '--model', model, '--output-format', 'json', '--setting-sources', '',
                            '--strict-mcp-config', '--tools', '', '--no-session-persistence', '--system-prompt', system],
                           input=prompt, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=subprocess_env())
    return json.loads(r.stdout)


def ask(prompt, model, timeout, system):
    """claude -p で 1 回答えさせ、文を返す。失敗 (ログイン切れなど) も result の文のまま返す (呼ぶ側が答えの形で見分ける)"""
    return _claude_p(prompt, model, timeout, system)['result']


def hook_names():
    """このレイヤーのフックの設定 (hooks/settings-hooks.json) に並んだスクリプトの名前 (拡張子なし)。設定が読めなければ空"""
    here = os.path.dirname(os.path.abspath(__file__))
    text = ''
    # 組み立てたフォルダでは、アダプターは scripts/coord-template/layers/agent に、フックは <スキル>/layers/agent/hooks に入る
    for path in (os.path.join(here, 'hooks', 'settings-hooks.json'), os.path.join(layers.skill_dir(), 'layers', 'agent', 'hooks', 'settings-hooks.json')):
        try:
            with open(path, encoding='utf-8') as f:
                text = f.read()
            break
        except OSError:
            continue
    return sorted({m for m in re.findall(r'([\w.-]+)\.py', text) if not m.startswith('_')})


def ask_usage(prompt, model, timeout, system):
    """ask と同じ答えの文と、使用量 {usage: claude -p の usage, cost: total_cost_usd}"""
    r = _claude_p(prompt, model, timeout, system)
    return r['result'], {'usage': r.get('usage'), 'cost': r.get('total_cost_usd')}


def model_of(tier):
    return _CONSTANTS['MODELS']().get(tier)


def processes(run, session_env):
    """PC のプロセスの一覧 (インターフェース machine.process_commands) から claude のプロセスを選び、
    その環境変数 (インターフェース machine.process_environ) からアカウントのフォルダとセッションを引く"""
    profile_of = re.compile(_profile_pattern())
    session_of = re.compile(re.escape(session_env) + r'=(\S+)')
    out = []
    for pid, command in machine.process_commands(run):
        if not command.startswith(_process_commands()) and not command.endswith(_CONSTANTS['PROCESS_SUFFIX']()):
            continue
        env = machine.process_environ(run, pid)
        if not env:
            continue
        profile, session = profile_of.search(env), session_of.search(env)
        if profile and session:
            out.append({'pid': pid, 'profile': profile.group(1), 'session': session.group(1)})
    return out


# ---- 会話の記録 (jsonl) ----

def transcript_paths(worktree_name):
    """worktree の名前のセッションの記録を全部、古い順に返す。
    窓口は別のセッション (別の記録) で続くことがあり、アカウントごとのフォルダに同じセッションのコピーが残ることもある。
    同じセッション (同じファイル名) のコピーは、いちばん大きいものだけを読む"""
    found = {}
    for root in _transcript_roots():
        for path in glob.glob(os.path.join(os.path.expanduser(root), f'*-{worktree_name}', '*.jsonl')):
            real = os.path.realpath(path)
            name = os.path.basename(real)
            size = os.path.getsize(real)
            if name not in found or size > found[name][1]:
                found[name] = (real, size, os.path.getmtime(real))
    return [p for p, _, _ in sorted(found.values(), key=lambda x: x[2])]


def local_time(timestamp):
    try:
        utc = timestamp.endswith('Z')
        dt = datetime.datetime.fromisoformat(timestamp[:-1] if utc else timestamp)
        if utc:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        return timestamp


def _user_text(content):
    if isinstance(content, str):
        return content
    return ' '.join(b.get('text', '') for b in content or [] if isinstance(b, dict) and b.get('type') == 'text')


_TIMESTAMP = re.compile(rb'"timestamp":\s*"([^"]+)"')
_WANTED = re.compile(rb'"type":\s*"(user|assistant)"|"queued_command"')
_WANTED_OWNER = re.compile(rb'"type":\s*"user"|"queued_command"')


def _entries(row):
    """記録の 1 行を一般の出来事 [(種類, 本文)] にする"""
    if row.get('isSidechain') or row.get('isMeta') or row.get('isCompactSummary'):
        return []
    content = (row.get('message') or {}).get('content')
    if row.get('type') == 'user':
        return [('user', _user_text(content))]
    # 作業の途中に届いた発言・連絡は、会話の行でなく添付 (queued_command) に入る
    attachment = row.get('attachment') or {}
    if row.get('type') == 'attachment' and attachment.get('type') == 'queued_command':
        return [('queued', _user_text(attachment.get('prompt')))]
    if row.get('type') != 'assistant':
        return []
    out = []
    for block in content if isinstance(content, list) else []:
        if block.get('type') == 'text' and block.get('text', '').strip():
            out.append(('text', block['text']))
        elif block.get('type') == 'tool_use' and block.get('name') == SHELL_TOOL:
            out.append(('command', (block.get('input') or {}).get('command', '')))
        elif block.get('type') == 'tool_use' and block.get('name') == SUBAGENT_TOOL:
            out.append(('subagent', json.dumps(block.get('input', {}), ensure_ascii=False)))
    return out


def transcript_events(path, since='', owner_only=False):
    """記録を頭から全部読み、(時刻, 行の id, 種類, 本文) を出す。since より前の行と関わらない種類の行は json を解かずに飛ばす"""
    wanted = _WANTED_OWNER if owner_only else _WANTED  # 本人の発言だけなら assistant の行を解かない
    with open(path, 'rb') as f:
        for line in f:
            if not wanted.search(line):
                continue
            m = _TIMESTAMP.search(line)
            if since and m and local_time(m.group(1).decode()) < since:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            at = local_time(row.get('timestamp', ''))
            if at < since:
                continue
            for kind, text in _entries(row):
                yield at, row.get('uuid'), kind, text


def recent_context(path, until=None, max_items=12, item_chars=600, total_chars=4000, tail_bytes=4_000_000, with_time=False):
    """会話の記録の末尾から、直前の発言を古い順に [(種類, 本文)] で出す。種類: text (AI の本文)・thinking (考え)・
    command (流したコマンド)・result (ツールの結果)・user (人か仕組みが入れた文)。1 つは item_chars、合計は total_chars まで。
    until (記録の行の時刻の文字列) を渡すと、その時刻より前だけを見る (過去の操作を測り直すとき)。
    with_time なら [(種類, 本文, 記録の行の時刻)]。読めなければ []"""
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            raw = f.read()
    except OSError:
        return []
    items = []
    for line in raw.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('isSidechain') or row.get('isMeta') or row.get('isCompactSummary'):
            continue
        if until and str(row.get('timestamp') or '') >= until:
            break
        content = (row.get('message') or {}).get('content')
        at = str(row.get('timestamp') or '')
        if row.get('type') == 'user':
            if isinstance(content, str):
                items.append(('user', content, at))
                continue
            for b in content if isinstance(content, list) else []:
                if b.get('type') == 'tool_result':
                    c = b.get('content')
                    text = c if isinstance(c, str) else ' '.join(x.get('text', '') for x in c or [] if isinstance(x, dict))
                    items.append(('result', text, at))
                elif b.get('type') == 'text':
                    items.append(('user', b.get('text', ''), at))
        elif row.get('type') == 'assistant':
            for b in content if isinstance(content, list) else []:
                if b.get('type') == 'text':
                    items.append(('text', b.get('text', ''), at))
                elif b.get('type') == 'thinking':
                    items.append(('thinking', b.get('thinking', ''), at))
                elif b.get('type') == 'tool_use' and b.get('name') == SHELL_TOOL:
                    items.append(('command', (b.get('input') or {}).get('command', ''), at))
    out, used = [], 0
    for kind, text, at in reversed([(k, ' '.join(str(t).split()), a) for k, t, a in items if str(t).strip()]):
        piece = text[:item_chars]
        if len(out) >= max_items or used + len(piece) > total_chars:
            break
        out.append((kind, piece, at) if with_time else (kind, piece))
        used += len(piece)
    return list(reversed(out))


def first_user_text(path):
    """記録の最初の利用者の発言 (時刻, 本文)。無ければ None"""
    with open(path, 'rb') as f:
        for line in f:
            if not _WANTED_OWNER.search(line):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get('type') == 'user' and not row.get('isMeta') and not row.get('isSidechain'):
                text = _user_text((row.get('message') or {}).get('content')).strip()
                if text and not text.startswith('<'):
                    return local_time(row.get('timestamp', '')), text
    return None


# ---- 窓口のコマンド (coord.py) が使うもの ----
RESTART_COMMAND = '/clear'  # 会話を始め直す。始めのフック (SessionStart の clear) が窓口の要約を読ませる
COMPACT_COMMAND = '/compact'  # 会話を要約にして続ける。始めのフック (SessionStart の compact) が取り決めのフォルダとカードを数行戻す
# 差し戻しの分け役などに頼むときの言い方 (コアの coord_checkpoints・coord_rejections が使う)
SUBAGENT_WORDS = {'how': '経緯を知らない新しいサブエージェント (Agent。fork でない)', 'id': 'agentId',
                  'record_how': 'Agent の prompt に頼む文だけを入れて (前置き・ファイル渡しをしない) 経緯を知らないサブエージェントに依頼、返ってきた agentId を記録に残す',
                  'read_all': 'Read で全部読む'}


# ---- ツールの取り消し (インターフェース agent.py の last_tool_denial・tool_denial_text) ----
# Claude Code はツールの呼び出しを取り消すと、記録の行に toolDenialKind を書く。cancelled・interrupted は実行の最中に
# 別の入力が届いた割り込みで、利用者が断ったのではない。取り消しの文は「The user doesn't want to take this action right now」
TOOL_DENIAL_TEXT = r"doesn.t want to take this action"
INTERRUPT_DENIALS = ('cancelled', 'interrupted')


def last_tool_denial(path, max_bytes=3_000_000):
    """記録の末尾 max_bytes から、最後に取り消されたツールの {'kind', 'at', 'interrupt'}"""
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            lines = f.read().decode('utf-8', 'ignore').splitlines()
    except (OSError, TypeError):
        return None
    for line in reversed(lines):
        if '"toolDenialKind"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('toolDenialKind'):
            return {'kind': row['toolDenialKind'], 'at': row.get('timestamp'), 'interrupt': row['toolDenialKind'] in INTERRUPT_DENIALS}
    return None


# 画面と文に出す言葉 (インターフェース agent.word)
WORDS = {
    # 統計の画面に添える、トークンの数え方の説明
    'stats_token_note': 'トークンは応答ごとにキャッシュから読み込んだコンテキスト (cache read) の合計で、費用はほぼこれで決まります。',
    # アカウントの利用枠の期間 (実行環境のアダプターの通知の文)。Claude のアカウントの枠は週ごとに戻る
    'usage_window': '週',
    # 下位のエージェントの呼び名 (coord_send_guard の文に出す)
    'subagent': 'サブエージェント',
    # 全文を読む言い方 (coord_turn_rules が会話の始め直しの文に出す)
    'read_whole': ' Read で全文を読む',
    # フックの呼び名。コアが「始めの hook が要約を戻す」のように案内の文に並べる
    'hook': 'hook',
}


# ---- 使用量 (インターフェースの usage_turns・subagent_first_prompt) ----
# 記録は大きくなるので、直近のウィンドウの分だけを末尾から USAGE_CHUNK ずつ読む
USAGE_CHUNK = 1 << 20


def _project_dirs(name):
    found = {}
    for root in _transcript_roots():
        for path in glob.glob(os.path.join(os.path.expanduser(root), f'*-{name}')):
            found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def _tail_rows(path, since_iso, only=None, keep=lambda row: row):
    """記録の末尾から、timestamp が since_iso (UTC の ISO) 以降の行を読む。only (バイト列) があれば、それを含む行だけを解く。
    残すのは keep(行) だけ (大きな記録を丸ごとメモリに置かない)"""
    rows = []
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        rest = b''
        while end > 0:
            start = max(0, end - USAGE_CHUNK)
            f.seek(start)
            block = f.read(end - start) + rest
            lines = block.split(b'\n')
            rest = lines.pop(0) if start > 0 else b''
            older = False
            for line in reversed(lines):
                if only and only not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                at = str(row.get('timestamp') or '')
                if at and at < since_iso:
                    older = True
                    continue
                rows.append(keep(row))
            if older:
                break
            end = start
    rows.reverse()
    return rows


def _usage_row(row):
    message = row.get('message') if isinstance(row.get('message'), dict) else {}
    return row.get('type'), message.get('id'), row.get('timestamp') or None, message.get('usage') or {}


def usage_turns(name, since_s):
    """<フォルダ>/*-<名前>/*.jsonl (本体) と */subagents/*.jsonl (サブエージェント) の assistant の行。同じ message id は記録ごとに 1 回"""
    since_iso = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(since_s))
    for folder in _project_dirs(name):
        for path in glob.glob(os.path.join(folder, '*.jsonl')) + glob.glob(os.path.join(folder, '*', 'subagents', '*.jsonl')):
            try:
                if os.path.getmtime(path) < since_s:
                    continue
                rows = _tail_rows(path, since_iso, b'assistant', _usage_row)
            except OSError:
                continue
            seen = set()
            for kind, mid, at, usage in rows:
                if kind != 'assistant' or not mid or mid in seen:
                    continue
                seen.add(mid)
                read = usage.get('cache_read_input_tokens') or 0
                yield {'sub': '/subagents/' in path, 'source': path, 'at': at, 'read': read,
                       'context': read + (usage.get('input_tokens') or 0) + (usage.get('cache_creation_input_tokens') or 0),
                       'output': usage.get('output_tokens') or 0}


def subagent_first_prompt(path, limit=60):
    """サブエージェントの記録の最初の依頼文の頭"""
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                row = json.loads(line)
                if row.get('type') != 'user':
                    continue
                content = (row.get('message') or {}).get('content')
                text = content if isinstance(content, str) else ' '.join(c.get('text', '') for c in content or [] if isinstance(c, dict))
                return ' '.join(text.split())[:limit]
    except (OSError, ValueError):
        pass
    return ''


# ---- 窓口とのやりとり (インターフェースの chat_items・chat_prefixes) ----
# 数えない文: 基の頭 (システムのラベル・割り込みの通知・フックの差し戻し・圧縮の後の続き) に、ローカルのコマンドの注意書きを足す。
# 本人以外から届いた連絡: ほかのセッションからの連絡と、届いたかの通知と、Claude Code が入れるシステムの通知 ([SYSTEM NOTIFICATION …])
def _chat_prefixes():
    return {'ignored': (_TAG, _INTERRUPTED, _STOP_HOOK, _CONTINUED, _CAVEAT),
            'other': ('[Cross-session',) + _CONSTANTS['OTHER_SESSION_PREFIXES']() + ('[SYSTEM',)}


def _chat_text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(b.get('text', '') for b in content or [] if isinstance(b, dict) and b.get('type') == 'text')


def _chat_time(timestamp):
    try:
        sec = calendar.timegm(time.strptime(str(timestamp)[:19], '%Y-%m-%dT%H:%M:%S'))
    except ValueError:
        return ''
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(sec))


def chat_items(line):
    if not _WANTED.search(line):
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict) or row.get('isSidechain') or row.get('isMeta') or row.get('isCompactSummary'):
        return None
    at = _chat_time(row.get('timestamp'))
    content = (row.get('message') or {}).get('content')
    if row.get('type') == 'user':
        return at, [('user', _chat_text(content).strip())]
    attachment = row.get('attachment') or {}
    if row.get('type') == 'attachment' and attachment.get('type') == 'queued_command':
        # 作業の途中に届いた発言は添付 (queued_command) に入る
        return at, [('queued', _chat_text(attachment.get('prompt')).strip())]
    # Claude Code が差し込む行 (model が <synthetic>) は窓口の本文ではない。続けて届いた 1 通目に「No response requested.」が入る
    if row.get('type') == 'assistant' and (row.get('message') or {}).get('model') == '<synthetic>':
        return None
    if row.get('type') == 'assistant' and isinstance(content, list):
        texts = [b.get('text', '').strip() for b in content if isinstance(b, dict) and b.get('type') == 'text' and b.get('text', '').strip()]
        return (at, [('reply', texts[-1])]) if texts else None
    return None


# ---- サブエージェントの会話 (インターフェースの subagent_transcript) ----
_AGENT_ID = re.compile(r'^[0-9a-zA-Z_-]{6,64}$')


def _subagent_path(agent_id):
    """<フォルダ>/<プロジェクト>/<セッション>/subagents/agent-<id>.jsonl。無ければ None"""
    if not agent_id or not _AGENT_ID.match(agent_id):
        return None
    for root in _transcript_roots():
        root = os.path.expanduser(os.path.expandvars(root))
        if '$' in root:
            continue
        hits = sorted(glob.glob(os.path.join(root, '*', '*', 'subagents', f'agent-{agent_id}.jsonl')))
        if hits:
            return hits[0]
    return None


def _epoch(timestamp):
    s = str(timestamp)
    try:
        if s.endswith('Z'):  # UTC を表す Z は、時差 0 の時刻として読む
            return datetime.datetime.fromisoformat(s[:-1]).replace(tzinfo=datetime.timezone.utc).timestamp()
        return datetime.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def subagent_transcript(agent_id):
    path = _subagent_path(agent_id)
    if not path:
        return None
    first = last = started = None
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = d.get('message') or {}
            if d.get('type') == 'user' and first is None and m.get('role') == 'user':
                first, started = _chat_text(m.get('content')), _epoch(d.get('timestamp'))
            elif d.get('type') == 'assistant' and _chat_text(m.get('content')).strip():
                last = _chat_text(m.get('content'))
    try:
        with open(path[:-len('.jsonl')] + '.meta.json', encoding='utf-8') as f:
            meta = json.load(f) or {}
    except (OSError, ValueError):
        meta = {}
    return {'path': path, 'first': first or '', 'last': last or '', 'started': started, 'agent_type': meta.get('agentType')}


# ==== 一覧のチケットに掛けるチェックのうち、このエージェントの振る舞いから来たもの ====
# ツールの実行が「The user doesn't want to take this action right now」で取り消されたのを、本人が止めたかと本人に聞くチケットを止める。
# この文は、本人が止めたときだけでなく、実行の最中に窓口からの連絡が届いて割り込んだときにも出る (本人は止めていない)。
# コアの coord_item_checks が PUBLISH_ERRORS を流す
STOP_ORIGIN_MARK = '取り消しの出どころを本人に聞いている'
STOP_ORIGIN = re.compile(r'(止められ|取り消され|止まっ)[^。\n]{0,40}(理由[^。\n]{0,10}(無|分から)|分からず|分からない)|止めたの(が|は)(あなた|本人)')


def stop_origin_errors(item):
    """取り消された実行を、本人が止めたのかと聞いている (連絡が届いた割り込みのことが多い)"""
    text = ' '.join(str((item or {}).get(k) or '') for k in ('title', 'decide', 'why', 'why_owner'))
    m = STOP_ORIGIN.search(text)
    if not m:
        return []
    return [f'{STOP_ORIGIN_MARK}: 「{m.group(0)}」。理由の文なしに実行が取り消されたのは、実行の最中に窓口からの連絡が届いた割り込みのことが多い。'
            '担当の会話記録で、取り消しのすぐ後に届いた連絡があるかを見て、割り込みなら同じ実行をやり直す。本人に止めたかを聞かない' + layers.note('stop_origin_errors')]


PUBLISH_ERRORS = ('stop_origin_errors',)
CHECK_MARKS = ((STOP_ORIGIN_MARK, 'stop-origin'),)
EDIT_RULES = {'stop_origin_errors': (('title', 'decide', 'why', 'why_owner'),) * 2}


# ---- 会話の記録の 1 行・記録のファイル・バックグラウンドの作業 (インターフェースの transcript_row・transcript_files・side_work_files・not_owner_prefixes・shell_command) ----
# ツールの結果の文が「裏に回った」と告げるもの。サブエージェント (Agent) は既定で裏で動き、SendMessage で動かし直したときは Resuming、
# Bash は run_in_background か時間切れで裏に回る。呼び出しの引数でなく結果の文で見る
BACKGROUND_STARTED = re.compile(r'Async agent launched|Resuming agent|running in background|moved to the background')
# バックグラウンドの作業の終わりの通知 (<task-notification>) は本文・queued_command・queue-operation のどれでも届くので、行の文字で拾う
TOOL_USE_ID = re.compile(r'<tool-use-id>([^<]+)</tool-use-id>')
# 利用者の行に入るが本人の言葉でない文 (本人の発言を集めるときに外す): 基の頭のうちシステムのラベル・割り込みの通知・圧縮の後の続きと、
# ローカルのコマンドの注意書き・スキルの読み込み・続けての依頼・システムの通知。フックの差し戻しはここでは外さない (CHAT_PREFIXES と違う所。前の版と同じ)
NOT_OWNER_PREFIXES = (_TAG, _INTERRUPTED, _CAVEAT, _CONTINUED, 'Base directory for this skill', 'Continue the conversation', '[SYSTEM NOTIFICATION')

# /compact・/model のように Claude Code だけが処理するコマンドと、その出力の行。type は user で isMeta が付かないが、発言ではない。
# スキルのコマンドは <command-message> から始まり、エージェントが応答するので含めない
LOCAL_COMMAND = re.compile(r'\s*(?:<command-name>.*</command-args>|<local-command-(stdout|stderr|caveat)>.*</local-command-\1>)\s*', re.S)


def _row_time(timestamp):
    try:
        return calendar.timegm(time.strptime(str(timestamp)[:19], '%Y-%m-%dT%H:%M:%S'))
    except ValueError:
        return 0


def _block(b):
    kind = b.get('type')
    if kind == 'text':
        return {'type': 'text', 'text': str(b.get('text') or '')}
    if kind == 'tool_use':
        inp = b.get('input') if isinstance(b.get('input'), dict) else {}
        return {'type': 'call', 'id': b.get('id'), 'name': b.get('name'), 'input': inp, 'command': str(inp.get('command') or ''),
                'self_wake': b.get('name') in _CONSTANTS['SELF_WAKE_TOOLS']() and not inp.get('stop')}
    if kind == 'tool_result':
        content = str(b.get('content'))
        return {'type': 'result', 'call_id': b.get('tool_use_id'), 'content': content, 'background': bool(BACKGROUND_STARTED.search(content[:600]))}
    return {'type': 'other'}


def transcript_row(line):
    """jsonl の 1 行。type が user・assistant の行は message.content を内容にし、ほかの行 (添付・要約など) は時刻だけを持つ"""
    finished = TOOL_USE_ID.findall(line)
    try:
        row = json.loads(line)
    except ValueError:
        row = None
    if not isinstance(row, dict):
        return {'id': None, 'at': 0, 'role': None, 'side': False, 'meta': False, 'summary': False, 'blocks': [], 'finished': finished} if finished else None
    role = row.get('type') if row.get('type') in ('user', 'assistant') else None
    blocks = []
    if role:
        content = (row.get('message') or {}).get('content')
        if isinstance(content, list):
            blocks = [_block(b) for b in content if isinstance(b, dict)]
        else:
            blocks = [{'type': 'text', 'text': content if isinstance(content, str) else ''}]
    local_command = role == 'user' and bool(blocks) and all(b['type'] == 'text' and LOCAL_COMMAND.fullmatch(b['text']) for b in blocks)
    return {'id': row.get('uuid'), 'at': _row_time(row.get('timestamp')) if row.get('timestamp') else 0, 'role': role,
            'side': bool(row.get('isSidechain')), 'meta': bool(row.get('isMeta')) or local_command, 'summary': bool(row.get('isCompactSummary')),
            'blocks': blocks, 'finished': finished, 'queued': _queued_text(row.get('attachment'))}


def _queued_text(attachment):
    """作業中に届き、ツールの合間に会話へ入った文 (添付 queued_command)。無ければ空"""
    if not isinstance(attachment, dict) or attachment.get('type') != 'queued_command':
        return ''
    prompt = attachment.get('prompt')
    return prompt if isinstance(prompt, str) else ''.join(str(b.get('text') or '') for b in prompt or [] if isinstance(b, dict))


def transcript_files(worktree_name, roots=None):
    """<フォルダ>/< worktree のパスを - でつないだもの>/<セッション>.jsonl。 worktree のパスの最後が worktree_name のもの"""
    out = []
    for root in roots or _transcript_roots():
        out += glob.glob(os.path.join(os.path.expanduser(root), f'*-{worktree_name}', '*.jsonl'))
    return out


def tasks_dir(transcript_path):
    """裏の処理 (run_in_background の Bash・Monitor) の出力を書くフォルダ。layer.json の tasks_dir の形 ({tmp}/claude-{uid}/{project}/{session}/tasks)"""
    session = os.path.splitext(os.path.basename(transcript_path))[0]
    project = os.path.basename(os.path.dirname(transcript_path))
    # Claude Code は一時のフォルダ (CLAUDE_CODE_TMPDIR、無ければ /tmp) の下に書く。記録のパスと比べられるよう、リンクを解いた本当の場所にする
    tmp = os.path.realpath(os.environ.get('CLAUDE_CODE_TMPDIR') or '/tmp')
    return (_CONSTANTS['TASKS_DIR']() or '{tmp}/claude-{uid}/{project}/{session}/tasks').format(tmp=tmp, uid=os.getuid(), project=project, session=session)


def side_work_files(transcript_path):
    """サブエージェントの記録 (<セッション>/subagents/*.jsonl) と、裏の処理の出力 (tasks/*)"""
    base = os.path.splitext(transcript_path)[0]
    return [('サブエージェントが動いている', glob.glob(os.path.join(base, 'subagents', '*.jsonl'))),
            ('裏の処理 (tasks) の出力が書かれている', glob.glob(os.path.join(tasks_dir(transcript_path), '*')))]


def shell_command(tool, inp):
    """Bash の command"""
    return str((inp or {}).get('command') or '') if tool == SHELL_TOOL else None


# 止めた理由の名前の呼び名 (coord.py todo publish-blocks に出す。コアの coord_todo_cmd.reason_labels が足す)
REASON_LABELS = {'stop-origin': '取り消しの出どころを本人に聞いた'}


# 使用量の閾値の既定 (インターフェース agent.usage_limits。統計の画面が超えた値を目立たせる)。Claude のモデルの文脈の大きさに合わせた値
USAGE_LIMITS = {'read_per_hour': 200_000_000, 'avg_context': 500_000, 'subagent_read': 200_000_000}


# 会話の始まりのフック (SessionStart) の起点 source を、コアの一般の種類にする (コアの coord_turn_rules.session_start_context が読む)
SESSION_START_KINDS = {'compact': 'summarized', 'clear': 'cleared', 'startup': 'started'}


def session_start_kind(source):
    return SESSION_START_KINDS.get(source, source)


# 常駐の仕組み (監視) から claude -p を呼ぶときの環境 (インターフェース agent.subprocess_env)。監視の環境には設定の保存先の環境変数 (config_dir_env) が
# 無く、既定のフォルダのログインが切れていると claude -p が毎回落ちる。実行環境がアカウントごとに設定の保存先を分けるとき (インターフェース runtime.agent_profiles)、
# 実行環境が今使っているアカウント (インターフェース runtime.accounts の active) のフォルダを入れる。切り替えはしない。読めなければ元の環境のまま
def subprocess_env(env=None, active=None):
    env = dict(os.environ if env is None else env)
    key, homes = _v().get('config_dir_env'), (_profiles() or {}).get('homes') or ()
    if not key or env.get(key) or not homes:
        return env
    try:
        if active is None:
            snap, _ = runtime.accounts(subprocess.run, _CONSTANTS['ACCOUNTS_KEY']())
            active = (snap or {}).get('active')
        home = os.path.expanduser(homes[0].replace('*', str(active))) if active else ''
        if home and os.path.isdir(home):
            env[key] = home
    except Exception:  # noqa: BLE001  読めなければ今の環境のまま (呼んだ側の結果で落ちたと分かる)
        pass
    return env


# ---- チケットを作るのに使ったモデル (インターフェース agent.model_counts・model_label・lite_models。コアの coord_models が読む) ----
# 会話の記録 (本体の <セッション>.jsonl と <セッション>/subagents/*.jsonl) の assistant の行の message.model を数える
_MODEL_CHUNK = 1 << 20
_MODEL_NAME = re.compile(r'claude-(opus|sonnet|haiku|fable)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?', re.I)


def model_label(model):
    """claude-<種類>-<バージョン> の形を「<種類> <バージョン>」(例 Opus 5.5) にする。形の分からない名前はそのまま"""
    m = _MODEL_NAME.search(str(model or ''))
    if not m:
        return str(model or '')
    return f"{m.group(1).capitalize()} {m.group(2)}{'.' + m.group(3) if m.group(3) else ''}"


def lite_models():
    """軽いモデルの呼び名に当たる正規表現 (layer.json の lite_models)"""
    return str(_v().get('lite_models') or '')


def _utc_s(stamp):
    """記録の timestamp (UTC の ISO) を秒に。読めなければ None"""
    try:
        return calendar.timegm(time.strptime(str(stamp)[:19], '%Y-%m-%dT%H:%M:%S'))
    except ValueError:
        return None


def _encoded(path):
    """Claude Code が会話の記録の保存先の名前にする形 (英数字以外を - にする)"""
    return re.sub(r'[^A-Za-z0-9]', '-', path)


def _transcript_folders(worktree_path, roots=None):
    """worktree の会話の記録の保存先。アカウントごとのフォルダは同じ実体を指すので 1 つにする"""
    found = {}
    name = _encoded(worktree_path.rstrip('/'))
    for root in roots or _transcript_roots():
        for path in glob.glob(os.path.join(os.path.expandvars(os.path.expanduser(root)), name)):
            found.setdefault(os.path.realpath(path), path)
    return list(found.values())


def _rows_between(path, since_s, until_s):
    """記録の末尾から読み、timestamp が since_s から until_s の間の assistant の行を返す (古い行に当たったら読むのをやめる)"""
    since_iso = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(since_s))
    rows = []
    with open(path, 'rb') as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        rest = b''
        while end > 0:
            start = max(0, end - _MODEL_CHUNK)
            f.seek(start)
            lines = (f.read(end - start) + rest).split(b'\n')
            rest = lines.pop(0) if start > 0 else b''
            older = False
            for line in lines:
                if b'"assistant"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                at = str(row.get('timestamp') or '')
                if at and at < since_iso:
                    older = True
                    continue
                t = _utc_s(at)
                if row.get('type') == 'assistant' and t is not None and t <= until_s:
                    rows.append(row)
            if older:
                break
            end = start
    return rows


def model_counts(worktree_path, since_s, until_s, session=None, roots=None):
    """({本体のモデル: 応答の数}, {下請けのモデル: 本数})。同じ message id は 1 回。<synthetic> は数えない。
    session (Claude の sessionId) を渡すと、その会話と下請けだけを見る"""
    main, sub = {}, {}
    pick = session or '*'
    for folder in _transcript_folders(worktree_path, roots):
        paths = [(p, False) for p in glob.glob(os.path.join(folder, f'{pick}.jsonl'))] + \
                [(p, True) for p in glob.glob(os.path.join(folder, pick, 'subagents', '*.jsonl'))]
        for path, is_sub in paths:
            try:
                if os.path.getmtime(path) < since_s:
                    continue
                rows = _rows_between(path, since_s, until_s)
            except OSError:
                continue
            seen, here = set(), {}
            for row in rows:
                message = row.get('message') or {}
                model, mid = message.get('model'), message.get('id')
                if not model or model.startswith('<') or mid in seen:
                    continue
                seen.add(mid)
                here[model] = here.get(model, 0) + 1
            if not here:
                continue
            if is_sub:
                top = max(here.items(), key=lambda kv: kv[1])[0]  # 1 本の下請けは 1 つのモデルで数える
                sub[top] = sub.get(top, 0) + 1
            else:
                for model, n in here.items():
                    main[model] = main.get(model, 0) + n
    return main, sub


# ---- 会話の文脈の大きさと、共有の worktree の会話の記録 (インターフェース agent.context_size・session_transcripts。コアの coord_compact が読む) ----
_CONTEXT_TAIL_BYTES = 8 * 1024 * 1024


def context_size(path, tail_bytes=_CONTEXT_TAIL_BYTES):
    """会話の記録の最後の本体の応答の文脈の大きさ (入力 + コピーの読み + コピーの書き)。読めなければ 0。
    会話を要約にした後にまだ応答が無ければ 0 (要約の前の大きさを返すと、小さくなった会話にもう一度要約を送る)"""
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.path.getsize(path) - tail_bytes))
            lines = f.read().decode('utf-8', 'replace').splitlines()
    except (OSError, TypeError):
        return 0
    for line in reversed(lines):
        if '"usage"' not in line and '"isCompactSummary"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get('isCompactSummary') and not row.get('isSidechain'):
            return 0
        if row.get('type') != 'assistant' or row.get('isSidechain'):
            continue
        u = (row.get('message') or {}).get('usage') or {}
        total = (u.get('input_tokens') or 0) + (u.get('cache_read_input_tokens') or 0) + (u.get('cache_creation_input_tokens') or 0)
        if total:
            return total
    return 0


def session_transcripts(worktree_path, session, roots=None):
    """worktree の会話の記録の保存先から、Claude の sessionId が session の記録 (<sessionId>.jsonl)"""
    return [p for folder in _transcript_folders(worktree_path, roots) for p in glob.glob(os.path.join(folder, f'{session}.jsonl'))]


def _hook_settings_files():
    """フックを登録する設定のファイル: 持ち主の設定 (~/<agent_settings_file>) と、実行環境がアカウントごとに分けた設定の保存先の settings.json (あるものだけ)"""
    rel = _v().get('agent_settings_file') or '.claude/settings.json'
    files = [os.path.join(os.path.expanduser('~'), rel)]
    for h in (_profiles() or {}).get('homes') or ():
        files += sorted(os.path.join(d, os.path.basename(rel)) for d in glob.glob(os.path.expanduser(h)) if os.path.isdir(d))
    return list(dict.fromkeys(files))


def install_hooks(hooks_dir, apply=True, settings_files=None):
    """フックのフォルダ hooks_dir の登録 (settings-hooks.json) のうち、設定に無いもの (フックのファイルの名前で見る) を足す。
    登録の python は python3、フックのフォルダは hooks_dir の絶対パスにする。書く前の設定は <設定>.before-workstreams-<時刻> に記録する"""
    reg = json.load(open(os.path.join(hooks_dir, 'settings-hooks.json'), encoding='utf-8'))['hooks']
    hd = os.path.abspath(hooks_dir)
    out = []
    for path in settings_files or _hook_settings_files():
        cfg = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
        have = cfg.setdefault('hooks', {})
        added = []
        for event, groups in reg.items():
            text = json.dumps(have.get(event) or [], ensure_ascii=False)  # 同じフックを別の場面にも登録するので、場面ごとに見る
            for g in groups:
                missing = [h for h in g['hooks']
                           if not re.search('/' + re.escape(re.search(r'([\w.-]+\.py)', h['command']).group(1)) + r'(?![\w.-])', text)]
                if not missing:
                    continue
                g = json.loads(json.dumps({**g, 'hooks': missing}).replace('${WORKSTREAMS_PYTHON:-python3}', 'python3').replace('$WORKSTREAMS_HOOKS', hd))
                have.setdefault(event, []).append(g)
                files = ' '.join(re.search(r'([\w.-]+\.py)', h['command']).group(1) for h in missing)
                added.append(f"{event} {g.get('matcher', '')} {files}".replace('  ', ' '))
        backup = None
        if apply and added:
            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
            if os.path.exists(path):
                backup = f"{path}.before-workstreams-{time.strftime('%Y%m%d-%H%M%S')}"
                with open(path, 'rb') as src, open(backup, 'wb') as dst:
                    dst.write(src.read())
            tmp = path + '.tmp-workstreams'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n')
            os.replace(tmp, path)
        out.append({'settings': path, 'added': added, 'backup': backup})
    return out


# ---- 入っている全部のチェックのページ (登録 CHECK_SOURCES。coord_checks が 1 日 1 回呼ぶ) ----

def hook_checks(state, since, today):
    return layers.module('agent', 'hook_checks').hook_check_rows(state, since, today)


CHECK_SOURCES = (hook_checks,)
