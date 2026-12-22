#!/usr/bin/env python3
"""実行環境のアダプター Orca: 担当の worktree の設定に足された、書くときのチェック (フック) を担当のセッションに効かせる。

エージェントが worktree の設定ファイル (値 agent_settings_file。 worktree の中の相対の道) のフックをプロセスの起動時に読むとき、
担当が基のブランチを取り込んで設定が書き換わっても、今動いているプロセスには効かない。監視が 2 分ごとに、設定にチェックを示す文字列
(値 hook_restart_mark) があり・設定がプロセスの起動より後に書き換わった担当を探し、待機 (作業の切れ目) なら、切り離したプロセスで
止めてから連絡 (値 hook_restart_text) を送り、Orca に会話を引き継いだまま起動し直させる。その文字列か設定ファイルの値が無ければ何もしない。
使い捨ての監視では切れ目を拾えず、プロセスの無い担当は最初の洗い出しから漏れるので、監視が全員を見続ける。

登録: impl.py の DUE_NOTICES (hook_restart_notice)。切り離したプロセスのエントリーポイントはこのファイル (main)。結果は dashboard/hook-restart.jsonl
"""
import json
import os
import subprocess
import sys
import time

if __name__ == '__main__':  # 切り離したプロセス: 窓口のフォルダ (このファイルは <窓口>/layers/runtime/ にある) のコアのモジュールを読む
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import layers  # noqa: E402
import machine  # noqa: E402
import runtime  # noqa: E402

POLL_S = 120
PENDING_S = 600  # 起動し直しを始めてからこの間は同じ担当を見直さない
LOG_NAME = 'hook-restart.jsonl'
DEFAULT_TEXT = ('窓口の監視からです。 worktree の設定ファイルが変わったので、このセッションを起動し直しました。'
                '書くときのチェックがこれから効きます。今の作業を確認して続けてください。')


def norm(sid):
    return runtime.session_key(sid)


def hook_mark():
    """設定の中の、起動し直しが要るチェックを示す文字列 (値 hook_restart_mark)。無ければ None (何もしない)"""
    return layers.value('hook_restart_mark') or None


def settings_path(worktree):
    rel = layers.value('agent_settings_file')
    return os.path.join(worktree, rel) if worktree and rel else None


def has_hook(path):
    mark = hook_mark()
    if not mark:
        return False
    try:
        with open(path, encoding='utf-8') as f:
            return mark in f.read()
    except OSError:
        return False


def started_at(pid, run=subprocess.run):
    """プロセスの起動の時刻 (秒。インターフェース machine.process_started_s)"""
    return machine.process_started_s(pid, run)


def agent_places(config=None):
    """{セッション id (そろえた形): (worktree, Orca の状態)}"""
    out = {}
    for w in runtime.workspace_rows(runtime.worktree_ps(config)):
        for a in w.get('agents') or []:
            out[norm(a.get('sid'))] = (w.get('path'), a.get('state'))
    return out


def due(children, processes, places, started, mtime=os.path.getmtime, hook=has_hook, done=None, now_s=None):
    """起動し直す担当 [(担当, セッション id, pid, 設定の書き換えの時刻)]。待機中 (Orca の状態が working でない) だけ"""
    done = done if done is not None else {}
    now_s = now_s or time.time()
    procs = {norm(p['session']): p for p in processes}
    out = []
    for child, sid in sorted((children or {}).items()):
        p = procs.get(norm(sid))
        path, state = places.get(norm(sid), (None, None))
        st = settings_path(path)
        if not p or not st or not hook(st) or state == 'working':
            continue
        try:
            m = mtime(st)
        except OSError:
            continue
        t = started(p['pid'])
        if t is None or t >= m:
            continue
        seen = done.get(child) or {}
        if seen.get('mtime') == m and (seen.get('result') == 'restarted' or now_s - seen.get('at', 0) < PENDING_S):
            continue
        out.append((child, sid, p['pid'], m))
    return out


def _orca_impl():
    return layers.impl('runtime')


def working(sid, run=subprocess.run, cfg=None):
    orca = _orca_impl()
    env = dict(os.environ, ELECTRON_RUN_AS_NODE='1')
    r = run([orca.app(cfg), orca._chat_send_tool(cfg), sid, '--fence-only'], capture_output=True, text=True, env=env, timeout=60)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]).get('working')
    except (ValueError, IndexError):
        return None


def restart(sid, pid, run=subprocess.run, sleep=time.sleep, kill=os.kill, cfg=None):
    """待機が 5 秒あけて 2 回続けば止めて連絡を送る。'restarted' か 'busy' か 'gone'"""
    if working(sid, run, cfg) is not False:
        return 'busy'
    sleep(5)
    if working(sid, run, cfg) is not False:
        return 'busy'
    try:
        kill(int(pid), 15)
    except ProcessLookupError:
        return 'gone'
    sleep(8)
    orca = _orca_impl()
    env = dict(os.environ, ELECTRON_RUN_AS_NODE='1')
    run([orca.app(cfg), orca._chat_send_tool(cfg), sid, '--queue', '--text', str(layers.value('hook_restart_text') or DEFAULT_TEXT)],
        capture_output=True, text=True, env=env, timeout=60)
    return 'restarted'


def notification(config, notified, now_s, processes=None, places=None, started=None, spawn=None, log=None):
    """設定 (チェックのフック) がプロセスの起動より後に書き換わった担当を、切れ目で起動し直す。
    起動し直しは切り離したプロセスがして、結果を dashboard/hook-restart.jsonl に書く。起動し直した担当があれば窓口へ (件名, 本文)"""
    coord_accounts = layers.module('runtime', 'coord_accounts')
    import coord_common
    log = log or os.path.join(coord_common.DASH, LOG_NAME)
    done = notified.setdefault('hook_restart', {})
    told_at = notified.get('hook_restart_told_at', '')
    restarted = []
    for row in coord_common.read_jsonl(log):
        cur = done.get(row.get('child')) or {}
        if cur.get('mtime') == row.get('mtime'):
            cur.update(result=row.get('result'))
            done[row['child']] = cur
        if row.get('result') == 'restarted' and row.get('at', '') > told_at:
            restarted.append(row)
    if restarted:
        notified['hook_restart_told_at'] = max(r['at'] for r in restarted)
    processes = processes if processes is not None else coord_accounts.agent_processes()
    places = places if places is not None else agent_places(config)
    for child, sid, pid, m in due(config.get('children'), processes, places, started or started_at, done=done, now_s=now_s):
        done[child] = {'mtime': m, 'at': now_s, 'result': 'pending'}
        (spawn or (lambda args: subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)))(
            [sys.executable, os.path.abspath(__file__), child, sid, str(pid), str(m), log])
    if not restarted:
        return None
    return (f'HOOK-RESTART {len(restarted)} 人', '\n'.join(f"- {r['child']} (pid {r['pid']}) を {r['at'][11:16]} に起動し直した" for r in restarted)
            + f"\n worktree の設定の書くときのチェック{layers.note('hook_restart_check')} が、プロセスの起動より後に入った担当。"
            '切れ目で止めて連絡を送り、Orca が会話を引き継いで起動し直した' + layers.note('hook_restart_notification'))


def main(argv):
    """切り離したプロセスのエントリーポイント: hook_restart.py <担当> <セッション id> <pid> <設定の時刻> <記録のファイル>"""
    child, sid, pid, m, log = argv[:5]
    import coord_common
    result = restart(sid, pid, cfg=coord_common.load_config() or {})
    with open(log, 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': child, 'pid': pid, 'mtime': float(m), 'result': result}, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main(sys.argv[1:])
