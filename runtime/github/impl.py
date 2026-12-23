"""コードホストのアダプター: GitHub、問い合わせは gh の CLI。答えはインターフェースの一般の形 (codehost.py) に読み替える。

コアのインターフェース codehost.py が読む。このファイルを消すと、コアの PR の機能は空 (None) を返す。
"""
import datetime
import json
import re
import subprocess
import time
import urllib.parse

# pr_merged・pr_open・pr_closed: 文に出す PR の状態 (gh の state の書き方のまま。前の版の文「#<番号> (MERGED <ブランチ> …)」と同じにする)
WORDS = {'code_host': 'GitHub', 'read_failed': 'gh が読めなかった', 'pr_merged': 'MERGED', 'pr_open': 'OPEN', 'pr_closed': 'CLOSED'}

_SUB = {'pr_list': ['pr', 'list'], 'pr_view': ['pr', 'view'], 'pr_checks': ['pr', 'checks'],
        'run_list': ['run', 'list'], 'run_view': ['run', 'view']}
_FLAG = {'fields': '--json'}

# 一般の欄の名前 → gh の --json の欄の名前
PR_FIELDS = {'number': 'number', 'state': 'state', 'merged_at': 'mergedAt', 'base': 'baseRefName', 'head': 'headRefName',
             'head_sha': 'headRefOid', 'title': 'title', 'body': 'body', 'author': 'author', 'created_at': 'createdAt', 'updated_at': 'updatedAt', 'draft': 'isDraft', 'conflict': 'mergeable', 'files': 'files'}
# event: ワークフローの回を再開させた出来事 (push・pull_request・schedule など)。PR の回をブランチの健康の判定から外すのに使う
RUN_FIELDS = {'workflow': 'workflowName', 'status': 'status', 'conclusion': 'conclusion', 'created_at': 'createdAt', 'url': 'url',
              'head_sha': 'headSha', 'head_branch': 'headBranch', 'event': 'event', 'jobs': 'jobs'}
CHECK_FIELDS = {'name': 'name', 'result': 'bucket'}
_KIND_FIELDS = {'pr_list': PR_FIELDS, 'pr_view': PR_FIELDS, 'run_list': RUN_FIELDS, 'run_view': RUN_FIELDS, 'pr_checks': CHECK_FIELDS}
_ROW_FIELDS = {'pr': PR_FIELDS, 'run': RUN_FIELDS, 'check': CHECK_FIELDS}


def _fields(kind, value):
    names = _KIND_FIELDS.get(kind) or {}
    return ','.join(names.get(f.strip(), f.strip()) for f in str(value).split(',') if f.strip())


def normalize(kind, row):
    """gh の答えの 1 行を一般の形にする。PR の state は小文字 (OPEN → open)、author は login"""
    out = {}
    for generic, gh in (_ROW_FIELDS.get(kind) or {}).items():
        if gh in row:
            out[generic] = row[gh]
    if kind == 'pr':
        if 'conflict' in out:
            out['conflict'] = out['conflict'] == 'CONFLICTING'
        if isinstance(out.get('state'), str):
            out['state'] = out['state'].lower()
        if isinstance(out.get('author'), dict):
            out['author'] = out['author'].get('login') or ''
        if isinstance(out.get('files'), list):
            out['files'] = [f.get('path') if isinstance(f, dict) else f for f in out['files']]
    return out


def cmd(kind, *args, **opts):
    """gh の argv。opts はキーの順に --<キー> <値> にする (fields は一般の欄の名前を gh の欄の名前にして --json)。値が None のキーは付けない"""
    if kind == 'default_branch':
        return ['gh', 'repo', 'view', '--json', 'defaultBranchRef', '--jq', '.defaultBranchRef.name']
    argv = ['gh'] + _SUB[kind] + [str(a) for a in args]
    for k, v in opts.items():
        if v is None:
            continue
        argv += [_FLAG.get(k, '--' + k.replace('_', '-')), _fields(kind, v) if k == 'fields' else str(v)]
    return argv


def _query(kind, *args, run=None, timeout=30, cwd=None, any_code=False, text=False, **opts):
    """kind の問い合わせの答え (JSON を読んだもの。text なら前後の空白を外した文)。読めなければ None。
    any_code: 終わりの値が 0 でなくても出力を読む (gh pr checks はチェックが終わっていないと 0 以外で終わる)"""
    kw = {'capture_output': True, 'text': True, 'timeout': timeout, **({'cwd': cwd} if cwd else {})}
    try:
        r = (run or subprocess.run)(cmd(kind, *args, **opts), **kw)
        if r.returncode != 0 and not any_code:
            return None
        return ((r.stdout or '').strip() or None) if text else json.loads(r.stdout or 'null')
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _rows(kind, rows):
    return [normalize(kind, x) if isinstance(x, dict) else x for x in rows] if isinstance(rows, list) else None


def pr_list(**kw):
    return _rows('pr', _query('pr_list', **kw))


def pr_view(number, **kw):
    p = _query('pr_view', number, **kw)
    return normalize('pr', p) if isinstance(p, dict) else None


def pr_checks(number, **kw):
    return _rows('check', _query('pr_checks', number, any_code=True, **kw))


def run_list(**kw):
    return _rows('run', _query('run_list', **kw))


def run_view(run_id, **kw):
    r = _query('run_view', run_id, **kw)
    return normalize('run', r) if isinstance(r, dict) else None


def default_branch(path, **kw):
    return _query('default_branch', cwd=path, text=True, **kw)


def branch_commits(path, branch, limit=300, run=None, timeout=30):
    """GitHub のリモート (origin) のブランチ branch の最近のコミット (マージを除く) [{sha, day, subject}]。ローカルの git のコピー (fetch 済み) を読む。読めなければ None"""
    run = run or subprocess.run
    try:
        r = run(['git', '-C', path, 'log', f'origin/{branch}', '-n', str(limit), '--no-merges', '--format=%h%x09%ad%x09%s', '--date=short'],
                capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = []
    for line in (r.stdout or '').splitlines():
        h, _, rest = line.partition('\t')
        day, _, subject = rest.partition('\t')
        out.append({'sha': h, 'day': day, 'subject': subject})
    return out


# ready の直前の push を数える幅 (秒)・ready の後の回を待つ長さ (秒)・見直す間 (秒)。push の直後に ready にした PR で、
# GitHub は draft のときの内容で回を 1 つだけ作ることがある (その回は ready の少し後に立つので、ready の時刻だけでは外せない)
READY_RACE_S = 60
READY_WAIT_S = 300
READY_POLL_S = 20


def _api(path, jq, run, timeout=30, paginate=False):
    """gh api の答えの行 (jq を当てた文)。読めなければ None"""
    argv = ['gh', 'api', path] + (['--paginate'] if paginate else []) + ['--jq', jq]
    try:
        r = run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return [x for x in (r.stdout or '').splitlines() if x.strip()] if r.returncode == 0 else None


def ci_cost(owner, year, month, run=None, timeout=30):
    """組織の GitHub Actions の、その月の日ごとの額 (割引の後の netAmount。ドル)。読めなければ None"""
    rows = _api(f'/organizations/{owner}/settings/billing/usage?year={year}&month={month}',
                '"ok", (.usageItems[]? | select((.product | ascii_downcase) == "actions") | "\\(.date[:10]) \\(.netAmount)")', run or subprocess.run, timeout)
    if not rows:  # 額の無い月も「ok」の 1 行は出る
        return None
    days = {}
    for day, amount in (r.split() for r in rows[1:]):
        days[day] = days.get(day, 0) + float(amount)
    return days


def ci_budget(owner, run=None, timeout=30):
    """組織の GitHub Actions の月の上限 (ドル)。読めない・上限が無ければ None"""
    rows = _api(f'/organizations/{owner}/settings/billing/budgets',
                '.budgets[]? | select(.budget_product_sku == "actions" and .budget_scope == "organization") | .budget_amount', run or subprocess.run, timeout)
    return float(rows[0]) if rows else None


def _epoch(iso):
    try:
        return datetime.datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def ready_gate(number, run=None, sleep=time.sleep, now=time.time, wait_s=None, poll_s=None):
    """ready for review にした後の CI の回が立っているか。立っていれば (または確認できなければ) None、立たなければ止める理由の文。
    最後の ready の直前 (READY_RACE_S 秒以内) にその head を push していれば、push の回は draft のときの内容で流れるので、
    ready で流れる 2 つ目の回 (同じワークフローの回が push の後に 2 つ) を待つ。直前に push していなければ、ready の後の回が 1 つあればよい。
    READY_WAIT_S 秒待っても立たなければ、draft に戻して ready にし直すよう言う (そうしないと draft のときの赤い回を失敗と読む)"""
    run = run or subprocess.run
    pr = pr_view(number, run=run, fields='draft,head_sha,head')
    if not pr or pr.get('draft') or not pr.get('head_sha'):
        return None
    ready = _api(f'repos/{{owner}}/{{repo}}/issues/{number}/timeline?per_page=100',
                 '[.[] | select(.event == "ready_for_review") | .created_at] | last // empty', run, paginate=True)
    ready_at = _epoch(ready[-1]) if ready else None
    if ready_at is None:
        return None
    sha = pr['head_sha']
    ref = urllib.parse.quote('refs/heads/' + str(pr.get('head') or ''), safe='')
    pushed = _api(f'repos/{{owner}}/{{repo}}/activity?ref={ref}&activity_type=push&per_page=30',
                  f'[.[] | select(.after == "{sha}") | .timestamp] | first // empty', run)
    push_at = _epoch(pushed[0]) if pushed else None
    race = push_at is not None and 0 <= ready_at - push_at <= READY_RACE_S
    since = push_at if race else ready_at
    deadline = now() + (READY_WAIT_S if wait_s is None else wait_s)
    while True:
        rows = _api(f'repos/{{owner}}/{{repo}}/actions/runs?head_sha={sha}&event=pull_request&per_page=100',
                    '.workflow_runs[] | [.name, .created_at] | @tsv', run)
        if rows is None:
            return None
        counts = {}
        for row in rows:
            name, _, created = row.partition('\t')
            t = _epoch(created)
            if t is not None and t >= since:
                counts[name] = counts.get(name, 0) + 1
        if any(n >= (2 if race else 1) for n in counts.values()):
            return None
        if now() >= deadline:
            break
        sleep(READY_POLL_S if poll_s is None else poll_s)
    minutes = round((READY_WAIT_S if wait_s is None else wait_s) / 60)
    why = (f'ready の {int(ready_at - push_at)} 秒前に push したので、GitHub は draft のときの内容の回しか作っていない' if race
           else 'ready の後の回が無い')
    return (f'READY RUN MISSING: PR #{number} は {why} ({minutes} 分待っても ready の後の CI の回が立たない)。'
            f'このまま見ると draft のときの赤い回を失敗と読む。draft に戻して ready にし直してから監視直す: gh pr ready {number} --undo && gh pr ready {number}')


def repo_of_remote(url):
    m = re.search(r'github\.com[:/]([^/]+/[^/.]+?)(\.git)?$', str(url or ''))
    return m.group(1) if m else None


def pr_url(repo, number):
    return f'https://github.com/{repo}/pull/{number}'


PR_URL = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/pull/\d+')


def pr_command(command):
    """gh pr create|ready|merge なら (動き, 番号か None)。draft に戻す gh pr ready --undo は下書きを外す操作でないので数えない
    (同じコマンドの後ろに ready があれば、そちらを返す)"""
    for m in re.finditer(r'\bgh pr (create|ready|merge)\b([^;&|\n]*)', str(command or '')):
        act, rest = m.group(1), m.group(2)
        if act == 'ready' and re.search(r'(?<![\w-])--undo\b', rest):
            continue
        n = re.search(r'(?:^|\s)(\d+)(?=\s|$)', rest) if act != 'create' else None
        return (act, n.group(1) if n else None)
    return None


# コードホストへ文を書くコマンド (インターフェース codehost.py の posts_text)。二重引用符の中のバッククォートのチェックなどに使う
TEXT_COMMAND = re.compile(r'\bgh\s+(pr|issue)\s+(create|edit|comment)\b')


# ワークフローの回の番号 (インターフェース codehost.py の run_id_pattern)。回の URL (/actions/runs/<番号>) の番号と、文に書いた 11 桁以上の数
# (GitHub Actions の回の番号は 11 桁を超える。PR・課題の番号や時刻の数と分けるため、URL の外では短い数を拾わない)
RUN_ID = re.compile(r'(?:(?<=/actions/runs/)|(?<![\w/])(?=\d{11}))(\d+)(?!\d)')


# 文の中の PR の番号の書き方 (インターフェース codehost.py の pr_ref_pattern)。GitHub では「#123」も PR (と課題) の番号
PR_REF = r'(?:PR\s*)?#(\d{2,6})'
