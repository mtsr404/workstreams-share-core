"""一覧 (coord_checks) に、持ち主のフックとリポジトリのフックの行を出す (登録 CHECK_SOURCES)。

- どのフックがあるか: 設定 (持ち主の設定と、値 check_repo_ref の枝にあるリポジトリの設定) に登録された物。スキルのフックはコアが出すので除く
- 止めた回数: 会話の記録に残った「止めた文」を数える。記録にフックの名前は残らないことが多いので、フックのコードにある固有の文と照らして割り当てる
- 会話の記録は大きいので、増えた分だけを読む (state['hooks']['files'] に読み終えた場所)
"""
import ast
import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import tempfile

import coord_checks
import layers

MARKS = (b'"toolDenialKind"', b'"type":"hook_blocking_error"', b'"type":"hook_additional_context"')
CONTEXT_EVENTS = ('PreToolUse', 'PostToolUse')  # 毎回足す文 (発言のたび・会話の始め) は数えない
SCRIPT = re.compile(r'hooks/([\w-]+\.(?:py|sh))')
JP = re.compile(r'[ぁ-んァ-ヶ一-龥]{3}')
CAN_STOP = re.compile(r"""['"](?:deny|block)['"]|exit\(2\)|exit 2|return 2""")
PLACES = {'personal': ['個人の hook', '全部のセッションの操作'], 'repo': ['リポジトリの hook', 'リポジトリの中で AI が打つコマンドと書くファイル']}


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ''


def fragments(path, seen=None):
    """フックのコード (と、同じフォルダの _ で始まる部品) にある、止める文になりうる文字列を、文と差し込みの所で切った物"""
    seen = set() if seen is None else seen
    if path in seen:
        return set()
    seen.add(path)
    text, out, raw = _read(path), set(), set()
    if path.endswith('.py'):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return set()
        docs = {ast.get_docstring(n, clean=False) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))}
        raw = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value not in docs}
        for m in re.findall(r'^\s*(?:from|import) (_\w+)', text, re.M):
            out |= fragments(os.path.join(os.path.dirname(path), m + '.py'), seen) if m != '_hook' else set()
    else:
        raw = {ln for ln in text.split('\n') if not ln.lstrip().startswith('#')}
    for s in raw:
        for x in re.split(r'\n|。|"|\{[^}]*\}|%\w|\$\{?\w+\}?|\\n', s):
            x = x.strip()
            if len(x) >= 24 or (len(x) >= 9 and JP.search(x)):
                out.add(x)
    return out


def registered(settings):
    """設定に登録されたフック {ファイル: [きっかけの名前]}"""
    out = {}
    for event, groups in (settings.get('hooks') or {}).items():
        for g in groups:
            for h in g.get('hooks') or []:
                for f in SCRIPT.findall(h.get('command') or ''):
                    out.setdefault(f, [])
                    if event not in out[f]:
                        out[f].append(event)
    return out


def repo_copy(dest, repo, ref, run=subprocess.run):
    """リポジトリの ref の枝にあるフックと設定を dest に出す。出せたか"""
    a = run(['git', '-C', repo, 'archive', ref, '.claude/hooks', '.claude/settings.json'], capture_output=True, timeout=60)
    return a.returncode == 0 and run(['tar', 'x', '-C', dest], input=a.stdout, capture_output=True, timeout=60).returncode == 0


def first_commits(repo, ref, folder, run=subprocess.run):
    """フォルダのファイルが初めて入った {ファイル: (日, commit の題)}"""
    r = run(['git', '-C', repo, 'log', ref, '--reverse', '--diff-filter=A', '--name-only', '--date=short', '--format=@@%ad %s', '--', folder],
            capture_output=True, text=True, timeout=60)
    out, now = {}, ('', '')
    for ln in (r.stdout or '').splitlines():
        if ln.startswith('@@'):
            now = (ln[2:12], ln[13:])
        elif ln:
            out.setdefault(os.path.basename(ln), now)
    return out


def _born(path):
    """ローカルのファイルを作った日。残っている前のコピー <名前>.* と、コードに書いてある日 (M/D) のほうが古ければ、一番古い日"""
    days = []
    for p in [path] + glob.glob(glob.escape(path) + '.*'):
        try:
            st = os.stat(p)
            days.append(datetime.date.fromtimestamp(getattr(st, 'st_birthtime', st.st_mtime)).isoformat())
        except OSError:
            continue
    if not days:
        return ''
    first = min(days)
    year, month = int(first[:4]), int(first[5:7])
    # 作った月より 2 か月前までの日付だけを見る。作った月より後の月は、前の年に書いた物
    said = [f'{year - (int(a) > month)}-{int(a):02d}-{int(b):02d}' for a, b in re.findall(r'(?<![\d/])(1[0-2]|[1-9])/(\d{1,2})(?=[ 、の本(])', _read(path)[:4000]) if (month - int(a)) % 12 <= 2]
    return min([first] + said)


# ---- 記録の増えた分を数える ----

def stops(line):
    """会話の記録の 1 行から (uuid, 時刻, 扱い, 止めた文, フックのコマンド)。フックの止め・足した文でなければ None"""
    try:
        d = json.loads(line)
    except ValueError:
        return None
    a = d.get('attachment') or {}
    if a.get('type') == 'hook_blocking_error':
        b = a.get('blockingError') or {}
        return d.get('uuid'), d.get('timestamp') or '', 'block', b.get('blockingError') or '', b.get('command') or ''
    if a.get('type') == 'hook_additional_context':
        return (d.get('uuid'), d.get('timestamp') or '', 'warn', ''.join(map(str, a.get('content') or [])), '') if a.get('hookEvent') in CONTEXT_EVENTS else None
    if d.get('toolDenialKind'):
        for b in (d.get('message') or {}).get('content') or []:
            if isinstance(b, dict) and b.get('type') == 'tool_result':
                c = b.get('content')
                text = c if isinstance(c, str) else ''.join(x.get('text', '') for x in c or [] if isinstance(x, dict))
                if 'hook error' in text:
                    return d.get('uuid'), d.get('timestamp') or '', 'block', text, ''
    return None


def local_day(stamp):
    try:
        return datetime.datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone().date().isoformat()
    except ValueError:
        return ''


class Finder:
    """止めた文から、どのフックの文かを決める。codes は {鍵: 文の断片の集まり}。同じ強さで 2 つに当たれば決めない"""

    def __init__(self, codes, project_mark='CLAUDE_PROJECT_DIR'):
        self.codes, self.project_mark, self.cache = codes, project_mark, {}

    def __call__(self, text, command=''):
        head = command or text[:300]
        m = SCRIPT.search(head) if command or self.project_mark in head else None
        if m:
            return ('repo/' if self.project_mark in head else 'personal/') + m.group(1)
        sign = re.sub(r'\d+', '', text[:220])
        if sign not in self.cache:
            got = sorted(((sum(len(x) for x in s if x in text), k) for k, s in self.codes.items()), reverse=True)[:2]
            self.cache[sign] = got[0][1] if got and got[0][0] and (len(got) == 1 or got[0][0] > got[1][0]) else ''
        return self.cache[sign]


def scan(state, roots, since, find):
    """会話の記録の増えた分を読み、日ごとの数を state に足す。state: files {道: 読み終えた場所}・days {日: {鍵: [止めた, 注意]}}・seen {日: [uuid の頭]}"""
    files, days, seen = state.setdefault('files', {}), state.setdefault('days', {}), state.setdefault('seen', {})
    known = {u for us in seen.values() for u in us}
    oldest = datetime.datetime.fromisoformat(since).timestamp()
    real, alive = set(), set()
    for root in roots:
        real.add(os.path.realpath(os.path.expanduser(root)))
    for root in sorted(real):
        for path in glob.iglob(os.path.join(glob.escape(root), '**', '*.jsonl'), recursive=True):
            try:
                st = os.stat(path)
            except OSError:
                continue
            key = hashlib.sha1(path.encode()).hexdigest()[:16]
            if st.st_mtime < oldest:
                continue
            alive.add(key)
            at = files.get(key, 0)
            if at > st.st_size:  # 書き直されて縮んだ
                at = 0
            if at == st.st_size:
                continue
            with open(path, 'rb') as f:
                f.seek(at)
                for line in f:
                    if not line.endswith(b'\n'):
                        break
                    at += len(line)
                    if not any(m in line for m in MARKS):
                        continue
                    got = stops(line)
                    if not got:
                        continue
                    uid, stamp, act, text, command = got
                    day, short = local_day(stamp), str(uid)[:13]
                    if not day or day < since or short in known:  # 会話を引き継ぐと、同じ行が写される
                        continue
                    known.add(short)
                    seen.setdefault(day, []).append(short)
                    k = find(text, command)
                    if k:
                        days.setdefault(day, {}).setdefault(k, [0, 0])[act != 'block'] += 1
            files[key] = at
    for table in (days, seen):
        for d in [d for d in table if d < since]:
            del table[d]
    for k in [k for k in files if k not in alive]:
        del files[k]


# ---- 行にする ----

def _rows(place, folder, reg, days, since, born, state, where, subjects):
    out = []
    added, counting = state.setdefault('added', {}), state.setdefault('counting', {})
    for f, events in reg.items():
        text = _read(os.path.join(folder, f))
        if not text:
            continue
        if f.endswith('.py'):
            try:
                doc = ast.get_docstring(ast.parse(text)) or ''
            except SyntaxError:
                doc = ''
        else:
            head = []
            for ln in text.split('\n')[1:40]:
                if not ln.startswith('#') or not ln.strip('# '):
                    break
                head.append(ln.lstrip('# ').strip())
            doc = '\n'.join(head)
        doc = re.sub(r'^(?:(?:Pre|Post)\w+|Stop\w*|Session\w+|User\w+|[・、 ]|hook\b|\([^()]*\))+\s*[:：]\s*', '', doc)
        key = f'{place}/{f}'
        hit = {d: v[key] for d, v in days.items() if key in v}
        block, warn = sum(v[0] for v in hit.values()), sum(v[1] for v in hit.values())
        can = block > 0 or bool(CAN_STOP.search(text))
        added.setdefault(key, born(f) or '')
        counting.setdefault(key, since)
        out.append({'place': place, 'sub': '・'.join(events), 'name': f, 'what': re.sub(r'\s*(?:の )?hook(?:\s*\([^()]*\))?$', '', coord_checks.sentence(re.sub(r'\s*(?:PreToolUse|PostToolUse)\b[^。\n]*?(?:の )?hook(?:\s*\([^()]*\))?', '', doc))),
                    'act': 'block' if can else 'warn' if warn else 'notice', 'state': 'old', 'until': '', 'added': added[key], 'by': coord_checks.who(doc + '\n' + text[:3000]),
                    'block': block, 'warn': warn, 'last': max(hit, default=''), 'counted': can or warn > 0, 'since': counting[key], 'runs': None, 'where': f'{where}/{f}',
                    'subject': subjects.get(f, ('', ''))[1]})
    return out


def hook_check_rows(state, since, today, roots=None, home=None, repo=None, run=subprocess.run):
    """登録 CHECK_SOURCES の関数。state は一覧の続きの記録 (coord_checks)"""
    import agent
    home = home or os.path.expanduser('~/.claude')
    own = set(agent.hook_names())
    mine = {f: ev for f, ev in registered(coord_checks.read_json(os.path.join(home, 'settings.json'), {})).items() if f.rsplit('.', 1)[0] not in own}
    folder = os.path.join(home, 'hooks')
    codes = {f'personal/{f}': fragments(os.path.join(folder, f)) for f in mine}
    skill = set()  # スキルのフックが止めた文は、コアが数える。ここでは、ほかのフックの文と取り違えないためにだけ使う
    for p in glob.glob(os.path.join(os.path.dirname(os.path.abspath(coord_checks.__file__)), '**', '*.py'), recursive=True):
        skill |= fragments(p) if f'{os.sep}tests{os.sep}' not in p else set()
    codes['skill/core'] = skill
    if repo is None:
        from coord_common import load_config
        repo = ((load_config() or {}).get('coordinator_worktree') or '').rstrip('/')
    ref = layers.value('check_repo_ref')
    with tempfile.TemporaryDirectory() as d:
        theirs, theirs_dir, firsts = {}, os.path.join(d, '.claude', 'hooks'), {}
        if repo and ref and repo_copy(d, repo, ref, run):
            theirs = registered(coord_checks.read_json(os.path.join(d, '.claude', 'settings.json'), {}))
            codes.update({f'repo/{f}': fragments(os.path.join(theirs_dir, f)) for f in theirs})
            firsts = first_commits(repo, ref, '.claude/hooks', run)
        mem = state.setdefault('hooks', {})
        if roots is None:
            roots = layers.impl('agent').TRANSCRIPT_ROOTS
        scan(mem, roots, since, Finder(codes))
        rows = _rows('personal', folder, mine, mem['days'], since, lambda f: _born(os.path.join(folder, f)), state, '~/.claude/hooks', {})
        rows += _rows('repo', theirs_dir, theirs, mem['days'], since, lambda f: firsts.get(f, ('', ''))[0], state, '.claude/hooks', firsts)
    return {'places': {k: v for k, v in PLACES.items() if k == 'personal' or theirs}, 'rows': rows}
