"""仕事の無い担当に、窓口が毎回気づくための数え (担当の数が増えすぎるのを、窓口が自分で気づけるようにする。自動で閉じる仕組みは作らない)。

- 常駐の監視 (sync_live) が 1 分ごとに refresh を流し、担当の数・実行環境で開いているエージェントの数・仕事の無い担当を
  dashboard/idle-children.json に書く。判定は coord_common.close_candidates (resume の閉じる候補と同じ)。
  開いた PR の head と担当のブランチは、コードホストと実行環境に 5 分に 1 回だけ聞いて記録に持つ。
- 窓口のフック (coord-idle-children、UserPromptSubmit) が記録を読み、仕事の無い担当が 1 人でもいれば notice の文を窓口の文脈に出す。
  閉じるまで毎回出す。止めない。出した回は dashboard/idle-children-notices.jsonl に残り、close_times で出てから消えるまでの時間を測る。
フックから呼ぶ関数 (notice・record・read_rows・close_times) は coord_common を読まない (重い。フックは 5 秒で切れる)。
"""
import json
import os
import time

SNAPSHOT = 'idle-children.json'
NOTICES = 'idle-children-notices.jsonl'
FACTS_EVERY_S = 300   # 開いた PR・ブランチ・エージェントの数を聞き直す間
STALE_S = 30 * 60     # 記録がこれより古ければ、数えた時刻を文に添える


def _dash(dash=None):
    if dash:
        return dash
    import coord_common
    return coord_common.DASH


def _read(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def open_pr_heads(run=None):
    """プロジェクトのリポジトリ (レイヤーの値 repos) の開いた PR の head のブランチの集合。どのリポジトリも読めなければ None"""
    import codehost
    import coord_common
    heads, ok = set(), False
    for repo in coord_common.pr_repos().values():
        rows = codehost.pr_list(repo=repo, state='open', limit=300, fields='head', **({'run': run} if run else {}))
        if rows is None:
            continue
        ok = True
        heads |= {str(p['head']) for p in rows if isinstance(p, dict) and p.get('head')}
    return heads if ok else None


def runtime_facts(cfg):
    """(担当 → ブランチ, 実行環境で開いているエージェントのセッションの数)。読めなければ ({}, None)"""
    import runtime
    try:
        ps = runtime.worktree_ps(cfg)
        rows = runtime.workspace_rows(ps) if ps is not None else []
    except Exception:  # noqa: BLE001  実行環境が答えなくても数えは続ける
        return {}, None
    branches = {r['name']: r.get('branch') or '' for r in rows if r.get('name')}
    return branches, (sum(len(r.get('agents') or []) for r in rows) if ps is not None else None)


def refresh(live_children, now_s=None, dash=None, state=None, cfg=None, heads_fn=open_pr_heads, facts_fn=runtime_facts):
    """記録を書き直して返す。live_children は sync_live の担当の状態 (config の children の分)"""
    import coord_common
    now_s = now_s or time.time()
    dash = _dash(dash)
    path = os.path.join(dash, SNAPSHOT)
    prev = _read(path, {})
    if now_s - float(prev.get('facts_at') or 0) >= FACTS_EVERY_S:
        if cfg is None:
            try:
                cfg = coord_common.load_config()
            except (OSError, ValueError):
                cfg = {}
        branches, agents = facts_fn(cfg)
        heads = heads_fn()
        mine = {b.removeprefix('refs/heads/') for b in branches.values() if b}
        facts = {'facts_at': now_s, 'branches': branches, 'agents': agents,
                 'open_heads': None if heads is None else sorted(mine & heads)}
    else:
        facts = {k: prev.get(k) for k in ('facts_at', 'branches', 'agents', 'open_heads')}
    state = state if state is not None else coord_common.read_json(os.path.join(dash, 'state.json'), {})
    heads = facts.get('open_heads')
    idle = coord_common.close_candidates(state, live_children or {}, now_s, open_heads=None if heads is None else set(heads), branches=facts.get('branches') or {})
    snap = {'at': now_s, 'children': len(live_children or {}), 'idle': idle, **facts}
    coord_common.write_json_atomic(path, snap)
    return snap


def read_snapshot(dash=None):
    return _read(os.path.join(_dash(dash), SNAPSHOT), {})


def pr_facts(dash=None):
    """(開いた PR の head の集合か None, 担当 → ブランチ)。close_candidates の引数に渡す"""
    s = read_snapshot(dash)
    heads = s.get('open_heads')
    return (None if heads is None else set(heads)), (s.get('branches') or {})


def notice(snap, now_s=None, word='担当'):
    """窓口の文脈に出す文。仕事の無い担当がいなければ None"""
    idle = list((snap or {}).get('idle') or [])
    if not idle:
        return None
    now_s = now_s or time.time()
    agents = snap.get('agents')
    head = f"{word}が {snap.get('children', '?')} 人" + (f" (開いているエージェントのセッション {agents})" if agents is not None else '')
    lines = [f"{head}。仕事の無い{word} {len(idle)} 人 (開いたタスク 0・本人の答え待ちのチケット 0・開いた PR 0): {', '.join(idle)}。",
             'coord.py audit で閉じてよいかを見て閉じる。閉じるまで、窓口に文が届くたびにこの通知を出す (止めない)。']
    notes = []
    if snap.get('open_heads') is None:
        notes.append('開いた PR は読めなかったので見ていない')
    if now_s - float(snap.get('at') or 0) > STALE_S:
        notes.append(f"数えたのは {time.strftime('%m/%d %H:%M', time.localtime(float(snap.get('at') or 0)))}")
    if notes:
        lines.append('(' + '・'.join(notes) + ')')
    return '\n'.join(lines)


def _last_row(path):
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 8192))
            tail = f.read().decode('utf-8', errors='replace').strip().splitlines()
        return json.loads(tail[-1]) if tail else None
    except (OSError, ValueError, IndexError):
        return None


def record(snap, shown, now_s=None, dash=None):
    """フックの 1 回を残す。出した回は毎回、出さなかった回は前の行が出した回のときだけ (消えた時刻が分かれば足りる)"""
    path = os.path.join(_dash(dash), NOTICES)
    idle = list((snap or {}).get('idle') or [])
    if not shown:
        last = _last_row(path)
        if not last or not last.get('idle'):
            return False
    row = {'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s or time.time())), 'children': (snap or {}).get('children'),
           'agents': (snap or {}).get('agents'), 'idle': idle if shown else []}
    with open(path, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    return True


def read_rows(dash=None):
    out = []
    try:
        with open(os.path.join(_dash(dash), NOTICES), encoding='utf-8') as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _ts(at):
    try:
        return time.mktime(time.strptime(str(at)[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return None


def close_times(rows):
    """担当ごとに、最初に出た時刻・消えた時刻 (まだ出ていれば None)・出した回数。同じ担当が消えてまた出たら別の組にする。
    [{'child', 'first', 'gone', 'shown', 'minutes'}]"""
    open_, out = {}, []
    for r in rows:
        at, idle = r.get('at'), set(r.get('idle') or [])
        for name in idle:
            cur = open_.setdefault(name, {'child': name, 'first': at, 'gone': None, 'shown': 0})
            cur['shown'] += 1
        for name in [n for n in open_ if n not in idle]:
            cur = open_.pop(name)
            cur['gone'] = at
            out.append(cur)
    out += list(open_.values())
    for c in out:
        a, b = _ts(c['first']), _ts(c['gone']) if c['gone'] else None
        c['minutes'] = round((b - a) / 60) if a is not None and b is not None else None
    return out


def summary(rows):
    """出した回数と、閉じるまでの時間の 1 行 (resume に出す)"""
    times = close_times(rows)
    shown = sum(1 for r in rows if r.get('idle'))
    done = sorted(c['minutes'] for c in times if c['minutes'] is not None)
    left = [c['child'] for c in times if c['gone'] is None]
    if not shown:
        return None
    mid = done[len(done) // 2] if done else None
    return (f'仕事の無い担当の通知: 出した回 {shown}・消えた {len(done)} 人' + (f' (出てから消えるまで 中央値 {mid} 分)' if mid is not None else '')
            + (f"・出たまま {len(left)} 人 ({', '.join(left)})" if left else ''))
