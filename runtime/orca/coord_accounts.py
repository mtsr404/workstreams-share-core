"""エージェントのアカウントごとの、今日 (ローカルの 0 時から) 使った割合を測り、本人の目安を超えたら監査役へ鳴らす (TOKEN-DUE)。

セッションの使用量 (トークン) で鳴らすと回数が多く、アカウントの枠に対して使いすぎたかが分からない。そこでアカウントの利用枠で見る。
使用率は実行環境が持っている値を読む (runtime.accounts。有料の API は使わない)。
エージェントのアカウントの利用枠は、決まった期間 (例: 週) ごとに戻る枠で、使用率はその枠の何 % を使ったか (runtime.accounts の used_pct)。
今日使った割合は、枠の使用率が 0 時からどれだけ増えたか。枠の区切り (resets_ms) を越えたら、越えた後の値をそのまま足す。
枠の期間の呼び名はエージェントのアダプターの言葉 (usage_window)。目安はレイヤーの値 account_daily_limit_pct で、無ければ鳴らさない"""
import json
import os
import subprocess
import time

import agent
import coord_tokens
import layers
import runtime
from coord_common import DASH, read_jsonl

ACCOUNT_LOG = os.path.join(DASH, 'account-usage.jsonl')  # 10 分ごとのアカウントの枠の使用率
ACCOUNT_NOW = os.path.join(DASH, 'account-usage-now.json')  # 今日の値。実行環境のアダプターが統計の欄 (登録 STATS_TILES) に出す
POLL_S = 600
KEEP_S = 3 * 86400
TOP_SESSIONS = 3


def daily_limit_pct():
    """本人の目安 (レイヤーの値 account_daily_limit_pct。1 日で 1 アカウントの枠の何 % まで)。無ければ None (鳴らさない)"""
    return layers.value('account_daily_limit_pct')


def read_accounts(run=subprocess.run):
    """[{email, used_pct, resets_ms, error}] と、全体が読めなかった理由。used_pct が None のアカウントは使用率が取れない"""
    snap, err = runtime.accounts(run, agent.accounts_key())
    if err:
        return [], err
    return [{k: a[k] for k in ('email', 'used_pct', 'resets_ms', 'error')} for a in snap['accounts']], None


def agent_processes(run=subprocess.run):
    """動いているエージェントの [{pid, profile, session}] (agent.processes)"""
    return agent.processes(run, runtime.session_env())


def record(accounts, now_s, path=None):
    """読めたアカウントの枠の使用率を 1 行足す。3 日より古い行は書き直しで落とす"""
    path = path or ACCOUNT_LOG
    row = {'t': int(now_s), 'a': {a['email']: {'w': a['used_pct'], 'r': a['resets_ms']} for a in accounts if a['used_pct'] is not None}}
    rows = [r for r in read_log(path) if now_s - r['t'] <= KEEP_S] + [row]
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.writelines(json.dumps(r) + '\n' for r in rows)
    os.replace(tmp, path)


def read_log(path=None):
    rows = [r for r in read_jsonl(path or ACCOUNT_LOG) if isinstance(r.get('t'), (int, float)) and isinstance(r.get('a'), dict)]
    return sorted(rows, key=lambda r: r['t'])


def midnight(now_s):
    return time.mktime(time.strptime(time.strftime('%Y-%m-%d', time.localtime(now_s)), '%Y-%m-%d'))


def used_today(rows, email, now_s):
    """そのアカウントが今日使った割合 (%)。0 時より前の最後の値から数える。0 時より前の値が無ければ今日の最初の値から。値が無ければ None"""
    start = midnight(now_s)
    points = [(r['t'], r['a'][email]) for r in rows if email in r['a'] and r['t'] <= now_s]
    before = [p for p in points if p[0] < start]
    today = [p for p in points if p[0] >= start]
    if not today:
        return None
    prev = before[-1][1] if before else today[0][1]
    total = 0
    for _, cur in today:
        if cur.get('r') != prev.get('r') and (cur.get('w') or 0) < (prev.get('w') or 0):
            total += cur.get('w') or 0  # 枠の区切りを越えた: 越えた後に使った分
        else:
            total += max(0, (cur.get('w') or 0) - (prev.get('w') or 0))
        prev = cur
    return total


def daily(accounts, rows, now_s):
    """統計の画面と鳴らす判定に使う今日の値 [{email, today, used_pct, window, error}] (window は枠の期間の呼び名)"""
    return [{'email': a['email'], 'today': used_today(rows, a['email'], now_s) if a['used_pct'] is not None else None,
             'used_pct': a['used_pct'], 'window': agent.word('usage_window', '枠'), 'error': a['error']} for a in accounts]


def top_sessions(names, now_s, usage_of=coord_tokens.usage_of, limit=TOP_SESSIONS):
    """今日 (0 時から) 多く読んだセッションの上位。応答数と平均の文脈つき"""
    rows = []
    window = now_s - midnight(now_s)
    for name in names:
        try:
            u = usage_of(name, now_s, window)
        except Exception:  # noqa: BLE001  1 つの記録が読めなくても残りで出す
            continue
        if u.get('turns'):
            rows.append((u.get('read') or 0, name, u))
    return [(name, u) for _, name, u in sorted(rows, key=lambda x: (-x[0], x[1]))[:limit]]


def notification(today_rows, notified, now_s, sessions):
    """今日の割合が目安を超えたアカウントを 1 通にまとめる (件名, 本文)。同じアカウントは 1 日 1 回。取れないアカウントでは鳴らさない。
    sessions は、鳴るときだけ呼ぶ (今日の記録を読むのは重い)。目安 (daily_limit_pct) が無ければ鳴らさない"""
    limit = daily_limit_pct()
    if limit is None:
        return None
    day = time.strftime('%Y-%m-%d', time.localtime(now_s))
    sent = notified.setdefault('account_due', {})
    over = [r for r in today_rows if r['today'] is not None and r['today'] > limit and sent.get(r['email']) != day]
    if not over:
        return None
    for r in over:
        sent[r['email']] = day
    window = agent.word('usage_window', '枠')
    lines = [f"{r['email']}: 今日 {r['today']:g}% 使った ({window}は今 {r['used_pct']:g}%)" for r in over]
    top = sessions()
    lines += ['今日多く使ったセッション:'] + [
        f"  {name}: {u['turns']:,} 応答・平均の文脈 {round((u.get('avg_context') or 0) / 10000):,} 万" for name, u in top] if top else []
    return (f'TOKEN-DUE {len(over)} アカウント',
            '\n'.join(lines) + f'\n本人の目安 (1 日で 1 アカウントの {limit}% まで) を超えた。'
            '多いセッションの作業 (画像や記録を何度も読む・inbox の割り込み) を見直させる')
