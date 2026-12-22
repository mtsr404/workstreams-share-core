"""窓口と担当のセッションの直近の使用量 (トークン) を測る。統計の画面と使用量の監視が使う。
本体と、本体が呼んだ下位のエージェントを分け、同じ応答は 1 回数える。会話の記録の読み方 (どの行が応答で、どの欄がトークンか) は
エージェントのアダプター (agent.usage_turns) が持つ。読めない記録は飛ばす"""
import calendar
import time

import agent

# 閾値の既定。read_per_hour (1 時間に読んだトークン)・avg_context (応答ごとの文脈の平均)・subagent_read (下位のエージェントが読んだトークン) は
# モデルの文脈の大きさで決まるので、エージェントのアダプターの値 (agent.usage_limits)。config.json の token_due で上書きできる
GENERIC_DEFAULTS = {'renotify_s': 3 * 3600}


def defaults():
    """閾値の既定 (一般の値に、エージェントのアダプターの値を重ねる)"""
    return {**GENERIC_DEFAULTS, **agent.usage_limits()}


def turns(name, since_s):
    """worktree の名前のセッションの、since_s より後の応答 (agent.usage_turns の {sub, source, at, read, context})"""
    return agent.usage_turns(name, since_s)


def first_prompt(source, limit=60):
    """下位のエージェントの最初の依頼文の頭"""
    return agent.subagent_first_prompt(source, limit)


def usage_of(name, now_s, window_s=3600):
    """worktree の名前の直近 window_s の使用量。{read, turns, avg_context, subagents: [(read, 依頼文の頭)]}"""
    main, subs = {'turns': 0, 'read': 0, 'context': 0}, {}
    for t in turns(name, now_s - window_s):
        read, context = t['read'], t['context']
        if t['sub']:
            subs[t['source']] = subs.get(t['source'], 0) + read
            continue
        main['turns'] += 1
        main['read'] += read
        main['context'] += context
    subagents = sorted(((r, p) for p, r in subs.items() if r), reverse=True)
    return {'read': main['read'] + sum(r for r, _ in subagents), 'main_read': main['read'], 'turns': main['turns'],
            'avg_context': main['context'] // max(1, main['turns']), 'subagents': [(r, first_prompt(p)) for r, p in subagents[:3]]}


def hour_key(timestamp):
    """応答の時刻 (UTC の ISO) を、ローカルの「YYYY-MM-DD HH」にする"""
    return time.strftime('%Y-%m-%d %H', time.localtime(calendar.timegm(time.strptime(timestamp[:19], '%Y-%m-%dT%H:%M:%S'))))


def usage_by_hour(name, since_s, now_s):
    """worktree の名前の、since_s からの使用量を時間ごとに {「YYYY-MM-DD HH」: {read, sub_read, turns, context}}。
    統計の画面 (stats.html) の時間ごとの棒と日ごとの表に使う"""
    hours = {}
    for t in turns(name, since_s):
        if not t.get('at'):
            continue
        read, context = t['read'], t['context']
        bucket = hours.setdefault(hour_key(t['at']), {'read': 0, 'sub_read': 0, 'turns': 0, 'context': 0})
        if t['sub']:
            bucket['sub_read'] += read
            continue
        bucket['read'] += read
        bucket['turns'] += 1
        bucket['context'] += context
    return hours
