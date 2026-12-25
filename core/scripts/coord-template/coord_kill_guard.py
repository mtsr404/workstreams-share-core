"""kill の相手に、同じ PC の全員が使うアプリや、ほかの担当のプロセスが入るコマンドを見分ける (coord_send_guard が流す前に呼ぶ)。

止める形:
- port      ポート番号から引いた番号を、だれの物か見ないで kill に渡す (同じ番号のポートを、アプリの本体やほかの担当も使っていることがある)。書き方だけで止める
- shared    語 (pkill・killall・pgrep) か番号の相手に、全員が使うアプリが入る (どのレイヤーにも置ける値 shared_process_patterns。コマンドの行に当てる正規表現)
- other     語の相手に、ほかの worktree で動いているプロセスが入る
下の 2 つは、今動いているプロセスを見て決める (読むだけ)。プロセスを読めない PC では port だけを見る。
番号を直に書いた kill は、shared だけを見る。相手を見てから番号で止め直す道を残すため。
$! や番号のファイルで控えた相手、引いた番号のコマンドか作業フォルダを見て合う時だけ止める書き方は通す。
見えない物: ファイルに書いたスクリプトとほかの言語の中の kill、語が変数の pkill。
"""
import json
import os
import re
import subprocess
import time

import layers
import machine

LOG = 'kill-guard.jsonl'  # 止めた 1 回が 1 行 (窓口の dashboard の下)
CWD_MAX = 12  # 作業フォルダを読む相手の数の上限 (1 つに 30 ミリ秒ほどかかる)

EXECUTES_TEXT = re.compile(
    r"(?<![\w.-])(?:bash|sh|zsh|ksh|dash|fish|eval|source|ssh|xargs|watch|parallel|nohup|timeout|sudo|su|exec|"
    r"send-command|send-keys)(?![\w.-])"
    r"|\b(?:python[\d.]*|node|perl|ruby|deno|bun)\b.*\s-\w*[ce]\w*\s*$"
)
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][\w.-]*))")
OPERATOR = re.compile(r"&&|\|\||[;|&\n]")


def _without_bodies(command):
    """シェル等に流さないヒアドキュメントの本文を空行にする。終わりの行が無ければ残りを全部本文とみなす。"""
    out, pending = [], []  # pending: (終わりの語, <<- か, 本文を残すか)
    for line in command.split("\n"):
        if pending:
            word, dash, keep = pending[0]
            if (line.lstrip("\t") if dash else line) == word:
                pending.pop(0)
                out.append(line)
            else:
                out.append(line if keep else "")
            continue
        out.append(line)
        keep = bool(EXECUTES_TEXT.search(line))
        for m in HEREDOC.finditer(line):
            pending.append((m.group(2) or m.group(3) or m.group(4), m.group(1) == "-", keep))
    return "\n".join(out)


def _without_quotes(command):
    """実行されない位置の引用符の中を空白にする (位置は保つ)"""
    out, i, segment_start = [], 0, 0
    while i < len(command):
        c = command[i]
        if c == "\\" and i + 1 < len(command):
            out.append(command[i:i + 2])
            i += 2
            continue
        if c in "'\"":
            j = i + 1
            while j < len(command) and command[j] != c:
                j += 2 if (c == '"' and command[j] == "\\") else 1
            body = command[i + 1:j]
            before = "".join(out)[segment_start:]
            executed = bool(EXECUTES_TEXT.search(before)) or (c == '"' and ("$(" in body or "`" in body))
            bare = not re.search(r"\s", body)
            if executed or bare:
                out.append(command[i:j + 1])
            else:
                out.append(c + " " * len(body) + command[j:j + 1])
            i = j + 1
            continue
        m = OPERATOR.match(command, i)
        if m:
            out.append(m.group(0))
            i = m.end()
            segment_start = len("".join(out))
            continue
        out.append(c)
        i += 1
    return "".join(out)


WORD = r'''(?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s;|&()<>"'\\])+'''
CMD = r'(?:^|[;&|\n{(]|(?<!\\)`|\b(?:do|then|else|if|while|until)\s|!\s|(?<![\w.-])-c\s*["\'])\s*(?:(?:[A-Za-z_]\w*=\S*|sudo|exec|env|nohup|command|builtin|time|timeout\s+\S+|-\S+)\s+)*(?:/\S*/)?'
KILL = re.compile(CMD + r'(?:xargs\s+(?:-\S+(?:\s+(?:\d+|\{\}))?\s+)*(?:sudo\s+)?)?kill(?=\s|$)(?P<a>(?:\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`|"(?:\\.|[^"\\])*"|\'[^\']*\'|[^\n;|&"\'`$]|\$(?!\())*)')
XARGS = re.compile(r'\|\s*xargs\s+(?:-\S+(?:\s+(?:\d+|\{\}|%))?\s+)*(?:(?:ba|z)?sh\s+-c\s+)?["\']?(?:sudo\s+)?(?:/bin/)?kill\b(?P<a>[^\n;|&]*)')
NAME = re.compile(CMD + r'(?P<c>pkill|killall|pgrep)\s+(?P<a>(?:' + WORD + r'\s*)+)')
FUSER = re.compile(CMD + r'fuser\s+(?P<a>[^\n;|&]*)')
LSOF = re.compile(r'(?<![\w.-])(?:/usr/sbin/)?lsof\b(?P<a>[^\n;|)`]*)')
LITERAL = re.compile(r'(?:^|\s)(\d{2,7})(?=\s|$)')
PORT_VAR_READ = re.compile(r'lsof\b([^\n;|]*)([^\n;]*)\|\s*while\s+(?:IFS=\S*\s+)?read\s+(?:-r\s+)?(\w+)')
SUBST_VAR = re.compile(r'(?:^|[\s;&|(])(\w+)=\(?["\']?(?P<s>\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`)')
LOOP_VAR = re.compile(r'\bfor\s+(\w+)\s+in\s+([^;\n]*)')
READS_PID = r'(?:\bps\b|\blsof\b)'
COMPARES = r'(?:\[\[?|\bcase|\btest)'


def _uses(name, text):
    """text に変数 name の値が出てくるか ($p・${p}・zsh の ${=p} と ${(f)p})"""
    return re.search(r'\$\{?(?:=|\([a-z]\))?' + name + r'\b', text)


def _filtered(rest):
    """引いた番号を、コマンドの名前などで絞ってから渡している"""
    return bool(re.search(r'\|[^\n]*(?:\bps\b|comm|grep|command=)', rest))


def _by_port(text):
    """text の lsof が、ポートだけで引いた番号を出すか (プロセスの名前・番号で絞った物と、引いた後で絞った物は除く)"""
    m = LSOF.search(text)
    if not m or _filtered(text[m.end():]):
        return False
    args = m.group('a')
    if not re.search(r'(?:^|\s)-\w*i|\s:?\$?\{?\w*port', args, re.I):
        return False
    rest = re.sub(r'-s\w*:\w+|-iTCP\S*|-i\S*|-nP\b|-P\b', '', args, flags=re.I)
    return not re.search(r'(?:^|\s)-\w*[cp](?=[\s\w])\s*[\w$"^/]', rest)


def _checked(name, between):
    """変数の番号の、コマンドか作業フォルダを見て、合うときだけ kill に進む形か。画面に出しただけでは確認と数えない"""
    ref = r'["\']?\$\{?' + name + r'\b'
    if re.search(READS_PID + r'[^\n;&|]*-p\s*' + ref + r'[^\n;]*\|\s*[ef]?grep\s+-\w*q', between):
        return True
    if re.search(COMPARES + r'\s+["\']?\$\([^\n;)]*' + READS_PID + r'[^\n;)]*-p\s*' + ref, between):
        return True
    for m in re.finditer(r'(\w+)="?\$\([^\n;]*?' + READS_PID + r'[^\n;]*?-p\s*' + ref, between):  # c=$(ps … -p $p) の後で比べる
        rest, got = between[m.end():], r'\$\{?' + m.group(1) + r'\b'
        if re.search(COMPARES + r'\s[^\n;]*' + got, rest) or re.search(got + r'[^\n;]*\|\s*[ef]?grep\s+-\w*q', rest):
            return True
    return False


def _only_asks(args):
    """信号を送らない kill (動いているかの確認・信号の一覧)"""
    return bool(re.match(r'\s*(?:-0|-s\s*0|-l|-L)\b', args))


def _away():
    """別の機械・コンテナの中で流すコマンド (コンテナのコマンドの名前は値 container_command_names)"""
    return re.compile(r'(?<![\w.-])(?:' + '|'.join(['ssh', 'send-command'] + layers.value_lists('container_command_names')) + r')(?![\w-])')


def _elsewhere(body, at):
    """ssh・コンテナの後ろか、その引用符の中 (別の機械・コンテナの中の kill)"""
    for m in _away().finditer(body, 0, at):
        rest = body[m.end():at]
        if (not re.search(r'[;\n|&]', re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", '', rest))
                or rest.count("'") % 2 or len(re.findall(r'(?<!\\)"', rest)) % 2):
            return True
    return False


def _port_vars(body):
    """{ポートから引いた番号の入る変数: 引いた位置}"""
    out = {}
    for m in SUBST_VAR.finditer(body):
        if _by_port(m.group('s')):
            out[m.group(1)] = m.end()
    for m in LOOP_VAR.finditer(body):
        if _by_port(m.group(2)) or any(_uses(v, m.group(2)) for v in out):
            out[m.group(1)] = m.end()
    for m in PORT_VAR_READ.finditer(body):
        if _by_port('lsof' + m.group(1) + m.group(2)):
            out[m.group(3)] = m.end()
    return out


def _pattern(args):
    """pkill・killall・pgrep の引数の (フラグの並び, 語)"""
    words, flags, found, i = re.findall(WORD, args), [], [], 0
    while i < len(words):
        w = words[i]
        if re.match(r'^-[PgGtuUFs]$', w) or w in ('--signal', '--parent'):
            flags.append(w + ' ' + (words[i + 1] if i + 1 < len(words) else ''))
            i += 1
        elif w.startswith('-') and not found:
            flags.append(w)
        elif not re.match(r'^\d?>|^[12]$', w):
            found.append(re.sub(r'^(["\'])(.*)\1$', r'\2', w, flags=re.S))
        i += 1
    return tuple(flags), found[0] if found else ''


def targets(command):
    """(ポートから引いた相手の書き方の一覧, [(pkill・killall・pgrep, フラグ, 語)], 直に書いた番号の一覧)"""
    ports, names, pids = [], [], []
    if not re.search(r'(?<![\w-])(?:p?kill|killall|fuser)(?![\w-])', command or ''):
        return ports, names, pids
    raw, away = re.sub(r'\\\n', '  ', command), _away()
    # 別の機械・コンテナに渡すヒアドキュメントの本文は、ここでは流れない
    raw = re.sub(r"^([^\n]*<<-?\s*[\"']?(\w+)[\"']?[^\n]*)\n(.*?)^\s*\2$",
                 lambda m: m.group(1) + '\n' + m.group(2) if away.search(m.group(1)) else m.group(0), raw, flags=re.S | re.M)
    body = _without_bodies(raw)
    text = _without_quotes(body)
    drawn = _port_vars(body)
    for m in KILL.finditer(text):
        at, args = m.start('a'), body[m.start('a'):m.end('a')]
        if _elsewhere(body, at) or _only_asks(args):
            continue
        if _by_port(args) or any(_uses(v, args) and not _checked(v, body[i:at]) for v, i in drawn.items()):
            ports.append(args.strip()[:120])
        pids += [int(x) for x in LITERAL.findall(re.sub(r'\s\d?>.*', '', args))]
    for m in XARGS.finditer(text):
        if _elsewhere(body, m.start()) or _only_asks(m.group('a')):
            continue
        before = body[max(body.rfind(s, 0, m.start()) for s in ('\n', ';', '&&')) + 1:m.start()]
        if _by_port(before):
            ports.append(before.strip()[-120:])
        found = re.search(r'\bpgrep\s+(.*)$', before, re.S)
        if found:
            names.append(('pgrep',) + _pattern(found.group(1)))
    for m in FUSER.finditer(text):
        if re.search(r'(?:^|\s)-\w*k', m.group('a')) and not _elsewhere(body, m.start('a')):
            ports.append('fuser ' + m.group('a').strip()[:110])
    for m in NAME.finditer(text):
        args = body[m.start('a'):m.end('a')]
        fed = re.search(r'(?<![\w-])kill\s+(?:-\w+\s+)*["\']?(?:\$\(|`)\s*$', text[:m.start('c')])  # kill $(pgrep …)
        if _elsewhere(body, m.start('a')) or re.search(r'(?:^|\s)-0\b', args) or (m.group('c') == 'pgrep' and not fed):
            continue
        names.append((m.group('c'),) + _pattern(args))
    return ports, names, pids


# ---- 今動いているプロセス ----

def _name(command):
    """コマンドの行から、プロセスの名前 (道の最後の部分)。アプリの束 (.app) の中の物は、名前の空白も引数の前まで残す"""
    app = re.match(r'/.*?\.app/\S*?([^/]+?)(?=\s-|$)', command)
    return app.group(1) if app else command.split(' ', 1)[0].rsplit('/', 1)[-1]


def matched(tool, flags, word, procs):
    """語に当たるプロセスの番号。起動元・利用者などで絞った物と、語が変数・読めない正規表現の物は空 (決められないので止めない)"""
    if not word or any(re.match(r'-[PgGtuUF] |--parent', f) for f in flags) or re.search(r'\$[\w({]|`', word):
        return []
    short = ''.join(f[1:] for f in flags if re.match(r'-[a-zA-Z]+$', f) and not f[1:].isupper())
    full, exact = 'f' in short and tool != 'killall', 'x' in short or tool == 'killall'
    try:
        rx = re.compile(re.escape(word) if tool == 'killall' else re.sub(r'\[\[:\w+:\]\]', r'\\w', word))
    except re.error:
        return []
    look = rx.fullmatch if exact else rx.search
    return [pid for pid, command in procs.items() if look(command if full else _name(command))]


def worktree_root(path):
    """path を含む一番外の git の worktree (元のリポジトリから分けた物) の根。無ければ一番外の clone の根、それも無ければ None。
    worktree の中に置いた clone で動く物も、その worktree の担当の物として扱う"""
    linked = clone = None
    here = os.path.realpath(path) if path else ''
    while here and here != os.path.dirname(here):
        dot = os.path.join(here, '.git')
        if os.path.isfile(dot):
            linked = here
        elif os.path.isdir(dot):
            clone = here
        here = os.path.dirname(here)
    return linked or clone


def owner_of(path):
    """プロセスの作業フォルダ path の持ち主を表す文字列。エージェントの一時フォルダは、値 agent_temp_patterns の 1 つ目の括弧 (作業フォルダの名前) で見る"""
    for p in layers.value_lists('agent_temp_patterns'):
        m = re.match(p, (path or '') + '/')
        if m:
            return m.group(1)
    root = worktree_root(path)
    return re.sub(r'[^A-Za-z0-9]', '-', root) if root else None


def _shared(command):
    return any(re.search(p, command) for p in layers.value_lists('shared_process_patterns'))


def found(command, cwd, procs=None, cwd_of=None):
    """止める理由の (形, 相手の書き方)。止めないなら None"""
    ports, names, pids = targets(command)
    if ports:
        return 'port', ports[0]
    if not names and not pids:
        return None
    if procs is None:
        procs = {int(p): c for p, c in machine.process_commands(subprocess.run) if str(p).isdigit()}
    hits = [(' '.join(n[:1] + n[1] + (n[2],)), pid) for n in names for pid in matched(*n, procs)]
    for word, pid in hits + [(str(p), p) for p in pids if p in procs]:
        if _shared(procs[pid]):
            return 'shared', f'{word} (番号 {pid}、{procs[pid][:80]})'
    mine = owner_of(cwd)
    for word, pid in hits[:CWD_MAX] if mine else []:
        where = (cwd_of or machine.process_cwd)(pid)
        theirs = owner_of(where)
        if theirs and theirs != mine:
            return 'other', f'{word} (番号 {pid}、{where})'
    return None


WHY = {
    'port': 'ポート番号から引いた番号を、だれの物か見ないで kill に渡している。同じ番号のポートを、全員が使うアプリやほかの担当も使っていることがある',
    'shared': 'kill の相手に、この PC の全員が使うアプリが入っている',
    'other': 'kill の相手に、ほかの作業フォルダで動いているプロセスが入っている',
}


def record(coord_dir, session_id, kind, what, now=None):
    """止めた 1 回を残す。書けなくても答えは変えない"""
    try:
        with open(os.path.join(coord_dir, 'dashboard', LOG), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)), 'session': session_id, 'kind': kind, 'what': what}, ensure_ascii=False) + '\n')
    except (OSError, TypeError):
        pass


def reason(kind, what):
    return (f'{WHY[kind]}: {what}。自分で起動したサーバーは、起動した時に $! を控えて、その番号だけを止める。'
            '番号が分からないときは ps -o command= -p <番号> と作業フォルダで自分の物と見てから、番号を直に書いて止める。'
            '止めなくてよいコマンドだったら、coord-report に「kill の誤り: <何を止めようとしたか>」と残す')
