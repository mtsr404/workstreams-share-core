"""チケットの本文の下に出す、変更 1 本ごとの足した行・消した行を、本体・テスト・スクリプトに分けて数える。
数え方はレイヤーの値 line_counts {base: 比べるブランチ, test・tool・skip: [テスト・スクリプト・数えないファイルの正規表現]}。無ければ数えない。
変更は、チケットの pr の欄の PR と、確認したこと (checked) の「聞くコミット: <40 桁> (<名前>)」の行 (PR がまだ無くてもよい) と、選択肢の commit (その選択肢の名前で数え、画面ではその選択肢の所に出す)。
聞くコミットの履歴に、ほかの開いている PR の先頭か、ほかのチケットが聞く PR のコミット (push の前) が入っていれば、先に入る PR と読んで、その分を引く (first に番号を残す)。
チケットの pr_lines {shown_at, heads, first, rows: {変更の名前: {main: [足した行, 消した行], test: [〃], tool: [〃]}}, main, test, tool} に残す。
主のリポジトリの PR だけを、窓口のフォルダのリポジトリの git で数える。coord_press の指紋には入れない (数が変わっても、答えはそのまま受け取る)"""
import os
import re
import subprocess
import time

import codehost
import coord_approved
import coord_common
import layers
from coord_common import STATE, file_lock, read_json, write_json_atomic

AGAIN_S = 600  # 数えられなかったチケットを、もう一度数えるまで
KINDS = ('main', 'test', 'tool')
ASKED = re.compile(r'(?:聞く|承認する)コミット\s*[:：][\s*]*([0-9a-f]{40})(?![0-9a-f])(?:\s*[(（]([^)）\n]*)[)）])?')
NO_PR = re.compile(r'[。、]?\s*PR は(?:まだ)?無い')


def git(cwd, *args, ok=(0,), run=subprocess.run):
    try:
        r = run(['git', '-C', cwd, '-c', 'core.quotepath=off', *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode in ok else None


def count(stat, rule):
    """git diff --numstat の文を {main: [足した行, 消した行], test: [〃]} にする"""
    out = {k: [0, 0] for k in KINDS}
    for add, gone, path in (x.split('\t', 2) for x in stat.splitlines() if x.count('\t') >= 2):
        path = re.sub(r'\{.*? => (.*?)\}', r'\1', path).split(' => ')[-1].replace('//', '/')  # 名前を変えたファイルは、後の名前で見る
        if add == '-' or any(re.search(p, path) for p in rule.get('skip') or ()):
            continue
        row = out[next((k for k in ('test', 'tool') if any(re.search(p, path) for p in rule.get(k) or ())), 'main')]
        row[0] += int(add)
        row[1] += int(gone)
    return out


def numbers(item):
    """主のリポジトリの PR の番号"""
    refs = [coord_common.pr_repo_num(r) for r in coord_common.pr_field_refs(item.get('pr'))]
    return [n for repo, n in refs if repo == coord_common.pr_repos().get('')]


def asked(item):
    """確認したことに書いた、聞くコミットの名前 {コミット: 名前}"""
    return {sha: NO_PR.sub('', name).strip() for sha, name in ASKED.findall(str(item.get('checked') or ''))}


def told(item):
    """チケットが見せているコミット {変更: コミット}。変更は PR の番号か、PR の無いコミットの名前"""
    prs, got = numbers(item), {**((item.get('pr_head') or {}).get('heads') or {}), **(item.get('pr_commits') or {})}
    out = {n: got[n] for n in prs if coord_approved.FULL.fullmatch(str(got.get(n) or ''))}
    for sha, name in reversed(asked(item).items()):
        # PR のあるチケットの、名前の無い行と PR の番号を書いた行は、その PR のコミットの話。push の前なら、コードホストの先頭より新しい (何行もあれば上の行)
        of = [n for n in prs if not name or re.search(rf'(?<!\d){n}(?!\d)', name)]
        if len(of) == 1:
            out[of[0]] = sha
        elif not of and sha not in out.values():
            out[name or sha[:9]] = sha
    return {**{o['label']: o['commit'] for o in item.get('options') or [] if isinstance(o, dict) and o.get('label') and coord_approved.FULL.fullmatch(str(o.get('commit') or ''))},
            **{n: sha for n, sha in out.items() if sha not in {o.get('commit') for o in item.get('options') or [] if isinstance(o, dict)}}}


def open_heads():
    """主のリポジトリの開いている PR の先頭 {コミット: 番号}。読めなければ None"""
    rows = codehost.pr_list(repo=coord_common.pr_repos().get(''), state='open', limit=300, fields='number,head_sha')
    return None if rows is None else {r['head_sha']: str(r['number']) for r in rows if r.get('head_sha')}


def measure(cwd, heads, rule, names=None, others=None):
    """pr_lines の rows・main・test。元のブランチへ順にマージしたとき、PR ごとに変わる行 (重ねた PR は下の PR から先に入れ、同じ行を 2 回数えない)。
    枝分かれした所との差 (A...B) は使わない。元のブランチを何度も取り込んだ PR では、もう入っている行まで数える。
    数えられない PR が 1 つでもあれば空 (足りない合計を出さない)。もう入った PR は並べない。
    others は、ほかの PR の {コミット: 番号}。heads の履歴に入っている物は先に入る PR なので、先にマージして、その行を数えない"""
    now, rows = rule['base'], {}
    for n, sha in heads.items():
        if git(cwd, 'cat-file', '-e', sha + '^{commit}') is None:
            git(cwd, 'fetch', '--quiet', 'origin', sha)
    new = {n: git(cwd, 'rev-list', f'{now}..{sha}') for n, sha in heads.items()}
    if None in new.values():
        return {}
    inside = {c for x in new.values() for c in x.split()} - set(heads.values())
    size = {sha: len((git(cwd, 'rev-list', f'{now}..{sha}') or '').split()) for sha in {*heads.values(), *(c for c in others or {} if c in inside)}}
    first = {others[c]: c for c in sorted(others or {}, key=lambda c: size.get(c, 0)) if c in inside}  # 同じ PR なら新しい方だけ
    mine, heads = list(heads), {**first, **heads}
    left = {n: size[c] for n, c in heads.items()}
    for n in sorted((n for n in heads if left[n]), key=left.get):
        tree = (git(cwd, 'merge-tree', '--write-tree', now, heads[n], ok=(0, 1)) or '').split('\n')[0]  # 1 は衝突あり。木はできている
        then = tree and git(cwd, '-c', 'user.name=x', '-c', 'user.email=x', 'commit-tree', tree, '-p', now, '-p', heads[n], '-m', 'x')
        stat = git(cwd, 'diff', '--numstat', now, then) if then else None
        if stat is None:
            return {}
        rows[n], now = count(stat, rule), then
    rows = {n: rows[n] for n in mine if n in rows}
    return {'first': sorted(first), 'rows': {(names or {}).get(heads[n]) or (codehost.pr_mark() + n if n.isdigit() else n): rows[n] for n in rows}, **{k: [sum(r[k][i] for r in rows.values()) for i in (0, 1)] for k in KINDS}}


def record(path=None, head=coord_approved.read_head, opened=open_heads):
    """一覧のチケットに行数を書く (出した直後と、監視が 1 分ごと)。見せているコミットが変わったチケットだけ数え直す。書いたチケットの id"""
    path, rule, now = path or STATE, layers.value('line_counts'), time.strftime('%Y-%m-%d %H:%M:%S')
    if not rule:
        return []
    cwd, got, others = os.path.dirname(os.path.abspath(path)), {}, {}
    state = read_json(path, {}) or {}
    for t in state.get('todo') or []:
        if not isinstance(t, dict) or not (numbers(t) or told(t)):
            continue
        kept, heads, shown = t.get('pr_lines') or {}, told(t), coord_approved.shown_at(t)
        old = kept.get('heads') or {}
        if kept.get('shown_at') == shown and {**old, **heads} == old and (
                (kept.get('rows') and 'first' in kept) or time.time() - time.mktime(time.strptime(kept['at'], '%Y-%m-%d %H:%M:%S')) < AGAIN_S):
            continue
        if not got:
            git(cwd, 'fetch', '--quiet', 'origin', '+refs/heads/{0}:refs/remotes/origin/{0}'.format(rule['base'].removeprefix('origin/')))
            others = opened()
            if others is not None:
                others.update({sha: n for x in [*(state.get(coord_common.TODO_WAITING) or []), *state['todo']] if isinstance(x, dict) for n, sha in told(x).items() if n in numbers(x)})
        heads = {**{n: heads.get(n) or head(n) for n in ([] if any(o.get('commit') for o in t.get('options') or [] if isinstance(o, dict)) else numbers(t))}, **heads}
        names = {**asked(t), **{o['commit']: o['label'] for o in t.get('options') or [] if isinstance(o, dict) and o.get('commit') and o.get('label')}}
        own = {*numbers(t), *re.findall(r'\d+', ' '.join(names.values()) if not numbers(t) else '')}
        # 開いている PR を読めなかった回は数えない (ほかの PR の行まで足した数を出さない)
        got[t.get('id')] = {'shown_at': shown, 'at': now, 'heads': heads, **(measure(cwd, heads, rule, names, {sha: n for sha, n in others.items() if n not in own}) if all(heads.values()) and others is not None else {})}
    if got:
        with file_lock(path):
            state = read_json(path, {})
            for t in state.get('todo') or []:
                if isinstance(t, dict) and t.get('id') in got:
                    t['pr_lines'] = got[t['id']]
            write_json_atomic(path, state)
    return list(got)
