"""統計のページ (dashboard/stats.html) の数を集めて dashboard/stats.json に積む。sync_live が 10 分ごとに呼ぶ。
積むもの: 時間ごとの、窓口に届いた通知の数 (送り手の種類ごと) と、窓口・担当のセッションの使用量 (本体と、本体が呼んだ下位のエージェント)。
直近 1 時間のセッションごとの表 (使用量の監視 TOKEN-DUE と同じ測り方) も置く。STATS_KEEP_DAYS より古い時間は消す"""
import os
import sys
import time

import layers
import runtime

import coord_tokens
import coord_common
import coord_roles

STATS_FILE = 'stats.json'
STATS_POLL_S = 600
STATS_KEEP_DAYS = 14
# 送り手の種類 (記録のキー。画面の呼び名と色は stats.html): 本人の答え・担当の質問・担当の区切りの通知・監査役・
# config の script_fixers (窓口のスクリプトを直す担当。ほかの担当と分ける)・自動の通知。画面の並びもこの順
SENDER_KINDS = ('owner_answer', 'child_ask', 'child_status', 'auditor', 'tool_child', 'auto')


def sender_kind(message, children_by_handle, auditor, script_fixers):
    """窓口の inbox に届いた通知の送り手の種類"""
    child = children_by_handle.get(message.get('from_handle'))
    if str(message.get('subject') or '').startswith('ANSWER '):
        return 'owner_answer'
    if child is None:
        return 'auto'
    if child == auditor:
        return 'auditor'
    if child in script_fixers:
        return 'tool_child'
    return 'child_ask' if message.get('type') == 'question' else 'child_status'


def inbox_by_hour(config, run=None):
    """窓口の inbox に届いた通知を、時間ごと・送り手の種類ごとに数える {「YYYY-MM-DD HH」: {種類: 数}}。読めなければ None"""
    messages, _ = coord_common.inbox_messages(config, 5000, run=run)
    if messages is None:  # inbox が読めなくても統計の残りは積む
        return None
    by_handle = coord_common.child_handles(config)
    tools = coord_roles.script_fixers(config)
    out = {}
    for m in messages:
        if m.get('to_handle') != runtime.run_handle(config.get('run_id')) or not m.get('created_at'):
            continue
        key = coord_tokens.hour_key(m['created_at'])
        kind = sender_kind(m, by_handle, config.get('auditor'), tools)
        out.setdefault(key, {}).setdefault(kind, 0)
        out[key][kind] += 1
    return out


def session_names(config):
    root = config.get('coordinator_worktree')
    return list(dict.fromkeys(([os.path.basename(root.rstrip('/'))] if root else []) + list(config.get('children') or {})))


def layer_tiles(config, now_s):
    """レイヤーのアダプターが足す統計の欄 (登録の並び STATS_TILES) の [{cls, label, value, unit, note}]。
    どの関数も (config, now_s) → その形の dict か None。cls は 'over' (目安を超えた)・'calm' (落ち着いている)・'' のどれか。
    1 つが落ちてもほかの欄は出す"""
    out = []
    for kind in layers.KINDS:
        impl = layers.impl(kind)
        for fn in (getattr(impl, 'STATS_TILES', None) or ()) if impl else ():
            try:
                tile = fn(config, now_s)
            except Exception as e:  # noqa: BLE001
                print(f"注意: 統計の欄 {getattr(fn, '__name__', fn)} が失敗した ({e!r})", file=sys.stderr, flush=True)
                continue
            if tile:
                out.append({k: tile.get(k, '') for k in ('cls', 'label', 'value', 'unit', 'note')})
    return out


def update(stats, config, now_s, by_hour=coord_tokens.usage_by_hour, usage_of=coord_tokens.usage_of, inbox=inbox_by_hour):
    """stats.json の内容を今の数で直して返す。初回は STATS_KEEP_DAYS 日前から、2 回目からは前の時間の頭から測り直す"""
    hours = stats.setdefault('hours', {})
    last = stats.get('measured_at_s') if stats.get('tokens_backfilled') else None
    first_day = time.mktime(time.strptime(time.strftime('%Y-%m-%d 00', time.localtime(now_s - (STATS_KEEP_DAYS - 1) * 86400)), '%Y-%m-%d %H'))
    since = first_day if not last else min(last, now_s) - 3600
    since = time.mktime(time.strptime(time.strftime('%Y-%m-%d %H', time.localtime(since)), '%Y-%m-%d %H'))
    names = session_names(config)
    for name in names:
        try:
            measured = by_hour(name, since, now_s)
        except Exception:  # noqa: BLE001  1 つの記録が読めなくても残りは積む
            continue
        for key, values in measured.items():
            hours.setdefault(key, {}).setdefault('tokens', {})[name] = values
    counts = inbox(config)
    if counts is not None:
        for key, values in counts.items():
            hours.setdefault(key, {})['inbox'] = values
    cutoff = time.strftime('%Y-%m-%d %H', time.localtime(now_s - STATS_KEEP_DAYS * 86400))
    for key in [k for k in hours if k < cutoff]:
        hours.pop(key)
    sessions = []
    for name in names:
        try:
            u = usage_of(name, now_s)
        except Exception:  # noqa: BLE001
            continue
        if u['turns'] or u['read']:
            sessions.append({'name': name, **u})
    stats['sessions'] = sorted(sessions, key=lambda x: -x['read'])
    stats['limits'] = {**coord_tokens.defaults(), **(config.get('token_due') or {})}
    # 窓口が担当へ渡した本人の言葉と、窓口の補足の字数 (日ごと)。監査役が見る
    stats['note_lengths'] = coord_common.note_lengths_by_day()
    # レイヤーのアダプターが足す統計の欄 (今日の画面に出す)
    stats['tiles'] = layer_tiles(config, now_s)
    stats['kinds'] = list(SENDER_KINDS)
    root = config.get('coordinator_worktree')
    stats['coordinator'] = os.path.basename(root.rstrip('/')) if root else None
    stats['measured_at_s'] = now_s
    stats['tokens_backfilled'] = True
    stats['updated_at'] = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s))
    return stats
