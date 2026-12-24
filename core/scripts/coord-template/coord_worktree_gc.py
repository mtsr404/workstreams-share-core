"""閉じた担当の worktree の片付け。

閉じた担当のカードは記録 (children_archived) に移っても、 git worktree は実行環境に残り続けていた。
resume は「閉じた担当の worktree が残っている」を要対応にせず、片付ける流れが無かったので、 worktree が数十に積もった。

ここは「消してよいか」の判定と、消す呼び出しだけを持つ。呼ぶのは child archive の最後・coord.py worktree gc・夜の整理。
- 消してよい: git status に何も無い / 出ているのが生成物 (レイヤーの値 worktree_generated の形) だけ
- 消さない: 追跡しているファイルの書き換え・生成物でない追跡外のファイルがある (理由を返す。窓口が見て決める)
- 消さない: 今の commit がどのブランチ・タグにも無い (ブランチを外して commit した物。消すと、どこからもたどれなくなる)
- 消さない: ほかの所でその worktree の作業が続いている (レイヤーの登録 WORKTREE_IN_USE。別の機械へ送ったテストの結果待ちなど)
- ブランチの上のコミットは消えない: 実行環境のアダプターは、ブランチが入り済みの時だけブランチを消す
git を使う (git はコアの前提)。消すのは実行環境のアダプター remove_worktree。
"""
import fnmatch
import subprocess

import layers
import runtime

GENERATED = ('.playwright-mcp', '.playwright-mcp/*', '.qa', '.qa/*', 'test-results', 'test-results/*',
             'playwright-report', 'playwright-report/*', '*.log')


def generated_patterns():
    """生成物の形 (fnmatch。リポジトリの一番上からの相対の道)。レイヤーの値 worktree_generated (並び) で足す"""
    return GENERATED + tuple(layers.value('worktree_generated') or ())


def is_generated(rel):
    rel = rel.rstrip('/')
    return any(fnmatch.fnmatch(rel, p) for p in generated_patterns())


def status_entries(path, run=subprocess.run):
    """[(状態の 2 字, 道)]。読めなければ None"""
    try:
        r = run(['git', '-C', path, 'status', '--porcelain=v1', '-z', '--untracked-files=normal'],
                capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out, parts = [], r.stdout.split('\0')
    i = 0
    while i < len(parts):
        p = parts[i]
        i += 1
        if len(p) < 4:
            continue
        code, rel = p[:2], p[3:]
        if code[0] in 'RC':  # 名前の変更は、次の欄が元の名前
            i += 1
        out.append((code, rel))
    return out


def loose_commit(path, run=subprocess.run):
    """今の commit が、どの参照 (ブランチ・リモートのブランチ・タグ) からもたどれないときの理由。たどれれば空"""
    try:
        r = run(['git', '-C', path, 'log', '-1', '--format=%h', 'HEAD', '--not', '--branches', '--remotes', '--tags'],
                capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return '今の commit がどのブランチにあるかを読めない'
    if r.returncode != 0:
        return '今の commit がどのブランチにあるかを読めない'
    return f'今の commit {r.stdout.strip()} が、どのブランチにも無い' if r.stdout.strip() else ''


def in_use(path):
    """ほかの所でこの worktree の作業が続いている理由 (レイヤーの登録 WORKTREE_IN_USE)。無ければ空。登録が落ちたときも消さない"""
    import coord_common
    why = ''
    for fn in coord_common._layer_hooks('WORKTREE_IN_USE'):
        try:
            got = fn(path)
        except (Exception, SystemExit) as e:  # noqa: BLE001
            got = f'使っている所が無いかを見られない ({repr(e)[:120]})'
        why = why or str(got or '')
    return why


def check(path, run=subprocess.run):
    """{'ok': 消してよいか, 'force': 生成物を捨てるために強く消すか, 'reason': 消さない理由, 'generated': [道]}"""
    entries = status_entries(path, run)
    if entries is None:
        return {'ok': False, 'force': False, 'reason': 'git status が読めない (worktree が壊れているか、もう無い)', 'generated': []}
    gen = [rel for code, rel in entries if code == '??' and is_generated(rel)]
    other = [f'{code.strip()} {rel}' for code, rel in entries if not (code == '??' and is_generated(rel))]
    if other:
        more = f' ほか {len(other) - 5} 件' if len(other) > 5 else ''
        return {'ok': False, 'force': False, 'reason': '書き換えが残っている: ' + ', '.join(other[:5]) + more, 'generated': gen}
    why = loose_commit(path, run) or in_use(path)
    if why:
        return {'ok': False, 'force': False, 'reason': why, 'generated': gen}
    return {'ok': True, 'force': bool(gen), 'reason': '', 'generated': gen}


def remove(cfg, path, run=subprocess.run, remover=None):
    """判定して消す。(消したか, 文)。remover(cfg, path, force) は試しが差し替える (既定は実行環境のアダプター)"""
    c = check(path, run)
    if not c['ok']:
        return False, c['reason']
    ok, err = (remover or runtime.remove_worktree)(cfg, path, c['force'])
    if not ok:
        return False, f'{runtime.name()} が消さなかった: {err}'
    return True, ('生成物 ' + ', '.join(c['generated'][:3]) + ' ごと消した') if c['generated'] else '消した'


def child_paths(rows, coordinator_path):
    """窓口の下に結び付いた worktree {名前 (フォルダの名前): 道}。窓口そのものは入れない"""
    me = next((w for w in rows or [] if w.get('path') == coordinator_path), None) if coordinator_path else None
    out = {}
    for p in (me or {}).get('child_paths') or []:
        p = str(p).rstrip('/')
        if p and p != coordinator_path:
            out[p.split('/')[-1]] = p
    return out


def candidates(rows, coordinator_path, cards, tools=()):
    """窓口の下の worktree のうち、カードが無くセッションも無い物 [(名前, 道)]。
    rows: 実行環境の worktree の一覧 [{path, has_session, child_paths}]。cards: 今のカードの名前の集合"""
    open_paths = {str(w.get('path') or '').rstrip('/') for w in rows or [] if w.get('has_session')}
    return [(name, p) for name, p in child_paths(rows, coordinator_path).items()
            if name not in cards and name not in tools and p not in open_paths]
