#!/usr/bin/env python3
"""窓口どうしでコンテナのメモリを融通する。全部の窓口が共通で使う 1 本 (窓口ごとに写さない)。

  coord-resources register --coord-dir <窓口の coord>     (登録簿 <登録簿のフォルダ>/<run_id>.json を書く。フォルダは layers.registry_dir。new-coord.sh・coord.py resume が呼ぶ)
  coord-resources status [--json]                       (全部のまとまりを、止めてよいか・止めない理由つきで出す)
  coord-resources usage [--json]                        (コンテナの使用量だけ。sync_live.py が 60 秒ごとに呼ぶ)
  coord-resources unregister --run <run_id>              (窓口を閉じるとき。担当のまとまりは止められなくなる)
  coord-resources reclaim [--need GiB] [--apply] [--as-run RUN]
                                                        (止めてよいものを空きの大きい順に選ぶ。既定は dry-run。--apply には --need が要り、足りなければ何も止めない。
                                                         --apply のときだけまとまりを止め、ほかの窓口の担当なら持ち主の窓口の inbox に 1 通送る)

止めてよい: 窓口の担当で、動いていない時間が目安 (値 container_idle_after_s。既定 2 時間) 以上で、段階 (phase) が pr_waiting・human_waiting・done のどれか。
止めない: 作業中・本人の画面でそのまとまりのポートを開いている・元のリポジトリの worktree ・窓口自身・持ち主の窓口が分からない。
止めるのはまとまりの停止 (machine.container_cmd('stop_group')) だけ。データ (volume) は消さない。
コンテナの仕組みはこの PC のインターフェース (machine.py) から、 worktree と本人の画面の開く先と inbox は実行環境のインターフェース (runtime.py) から引く。
この PC がコンテナを使わなければ、使用量もまとまりも空を返す。
status --json の出力のキー (stacks・project) は、各窓口にコピーした coord_common が読むので変えない (動いている前のバージョンの窓口との互換)。
git を使う (register で worktree の根を git rev-parse で引く)。
"""
import argparse, json, os, subprocess, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'coord-template'))  # レイヤーのインターフェース (layers・runtime・machine) を読む
import layers  # noqa: E402
import machine  # noqa: E402
import runtime  # noqa: E402
from urllib.parse import urlparse

REGISTRY = None  # 登録簿のフォルダ。None なら使う時に layers.registry_dir() を読む (テストでフォルダを差すときに替える)
RECLAIM_LOG = 'reclaim.log'
IDLE_AFTER_S = 2 * 3600  # 既定。値 container_idle_after_s で替える (idle_after_s)
GIB = 1024 ** 3
WARN_RATIO = 0.85  # 既定。値 container_warn_ratio で替える (warn_ratio)
clock = time.time  # テストで差し替える

# 担当のカードの段階 (state.json の children[].phase)。coord.py child edit --field phase もこの一覧でチェックする
PHASES = {'working': '作業中', 'pr_waiting': 'PR 済み・マージ待ち', 'human_waiting': '本人の答え待ち', 'done': '完了'}
STOPPABLE_PHASES = ('pr_waiting', 'human_waiting', 'done')


def idle_after_s():
    """担当のまとまりを止めてよいと見る、動いていない時間 (秒)。レイヤーの値 container_idle_after_s で替える"""
    return layers.value('container_idle_after_s', IDLE_AFTER_S)


def warn_ratio():
    """コンテナのメモリの使用の割合の目安 (これ以上で通知する)。レイヤーの値 container_warn_ratio で替える"""
    return layers.value('container_warn_ratio', WARN_RATIO)


def hours_text(s):
    return f'{s / 3600:g} 時間'


# ---- 外のコマンド (テストでは差し替える) ----

def run(cmd, timeout=60):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, r.stdout, r.stderr


def call(cmd, timeout=60):
    """関数の既定の runner。呼ぶ時点の run を引く (テストで coord_resources.run を差し替えられるように)"""
    return run(cmd, timeout)


# ---- 登録簿 ----

def registry():
    """登録簿のフォルダ"""
    return REGISTRY or layers.registry_dir()


def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def write_json_atomic(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def register(coord_dir, runner=call):
    """窓口の config.json から登録簿を書く。coordinator_worktree が無い古い config は coord のフォルダの git の最上位で補う"""
    coord_dir = os.path.abspath(coord_dir)
    cfg = read_json(os.path.join(coord_dir, 'config.json'), None)
    if not cfg or not cfg.get('run_id'):
        raise SystemExit(f'{coord_dir}/config.json が無いか run_id が無い')
    wt = cfg.get('coordinator_worktree')
    if not wt:
        code, out, _ = runner(['git', '-C', coord_dir, 'rev-parse', '--show-toplevel'])
        wt = out.strip() if code == 0 else ''
    path = os.path.join(registry(), f"{cfg['run_id']}.json")
    # 登録するのは窓口のセッション (new-coord.sh・coord.py resume)。会話を縮めた後に始め直したセッションが、この値で自分が窓口かを見分ける
    session = runtime.session_id()
    if not session or session in cfg.get('children', {}).values():
        session = (read_json(path, None) or {}).get('coordinator_session')
    entry = {'run_id': cfg['run_id'], 'title': cfg.get('title', ''), 'coord_dir': coord_dir,
             'coordinator_worktree': wt, 'coordinator_session': session, 'port': cfg.get('port'), 'children': cfg.get('children', {}),
             'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')}
    os.makedirs(registry(), exist_ok=True)
    write_json_atomic(path, entry)
    return path


def load_registry():
    out = []
    if not os.path.isdir(registry()):
        return out
    for f in sorted(os.listdir(registry())):
        if not f.endswith('.json'):
            continue
        e = read_json(os.path.join(registry(), f), None)
        if not e or not e.get('run_id'):
            continue
        # 担当の一覧は登録した時のコピーでなく、今の config.json から読む (担当を足した後に register し忘れても漏れない)。
        # config.json が無い (窓口の worktree を消した) 窓口は除く。その担当のまとまりは「持ち主の窓口が分からない」になり止めない
        cfg = read_json(os.path.join(e.get('coord_dir') or '', 'config.json'), None)
        if not cfg:
            continue
        e = dict(e, children=cfg.get('children', {}), title=cfg.get('title') or e.get('title', ''))
        out.append(e)
    return out


def unregister(run_id):
    """窓口を閉じるときに登録簿から外す。外した窓口の担当のまとまりは「持ち主の窓口が分からない」になり、止められなくなる"""
    path = os.path.join(registry(), f'{run_id}.json')
    if not os.path.exists(path):
        return False
    os.remove(path)
    return True


# ---- 事実の取得 ----

def _cmd_name(cmd):
    return ' '.join(cmd[:2])


def container_stacks(runner=call):
    """動いているコンテナのまとまり (いっしょに起動し止めるもの。machine.word('container_group')) ごとの {working_dir, mem_bytes, ports, containers}。まとまりのラベルの無いコンテナは除く。
    この PC にコンテナの仕組みが無ければ ({}, 0)"""
    ps = machine.container_cmd('ps')
    if not ps:
        return {}, 0
    code, out, err = runner(ps)
    if code != 0:
        raise RuntimeError(f'{_cmd_name(ps)}: {err[-200:]}')
    stacks, by_name = {}, {}
    for row in machine.container_ps_rows(out):  # 出力の形は PC のアダプターが読む
        proj, wd = row['group'], row['working_dir']
        if not proj:
            continue
        s = stacks.setdefault(proj, {'project': proj, 'working_dir': wd, 'mem_bytes': 0, 'ports': set(), 'containers': 0})
        s['working_dir'] = s['working_dir'] or wd
        s['containers'] += 1
        s['ports'].update(row['ports'])
        by_name[row['name']] = proj
    stats = machine.container_cmd('stats')
    code, out, err = runner(stats)
    if code != 0:
        raise RuntimeError(f'{_cmd_name(stats)}: {err[-200:]}')
    all_bytes = 0
    for name, b in machine.container_stats_rows(out):
        all_bytes += b
        proj = by_name.get(name)
        if proj:
            stacks[proj]['mem_bytes'] += b
    return stacks, all_bytes


def container_mem_total(runner=call):
    """コンテナの仕組みが使えるメモリ (バイト)。コンテナの仕組みが無ければ 0"""
    cmd = machine.container_cmd('mem_total')
    if not cmd:
        return 0
    code, out, err = runner(cmd)
    if code != 0:
        raise RuntimeError(f'{_cmd_name(cmd)}: {err[-200:]}')
    return int(out.strip())


def runtime_worktrees(runner=call):
    """worktree の {パス: {main, busy, last_active_s}} (実行環境のインターフェース)"""
    return runtime.worktrees(runner)


def browser_pages(runner=call):
    """本人の画面で開いている先 [{url, loaded}] (実行環境のインターフェース)"""
    return runtime.browser_pages(runner)




def page_ports(pages):
    """localhost を指す開く先のポートごとの {all, loaded} の枚数。loaded は実行環境がいま読み込んでいる開く先"""
    out = {}
    for t in pages:
        try:
            u = urlparse(t.get('url') or '')
        except ValueError:
            continue
        if u.hostname not in ('localhost', '127.0.0.1') or not u.port:
            continue
        c = out.setdefault(u.port, {'all': 0, 'loaded': 0})
        c['all'] += 1
        if t.get('loaded'):
            c['loaded'] += 1
    return out


# ---- 判定 ----

def idle_seconds(wt, now):
    """worktree の担当が最後に動いてからの秒数。作業中なら 0。分からなければ None"""
    if (wt or {}).get('busy'):
        return 0
    last = (wt or {}).get('last_active_s')
    if not last:
        return None
    return max(0, now - last)


def classify(stacks, registry, worktrees, pages, now, count_unloaded_pages=True):
    """まとまりごとに持ち主・段階・止めない理由を付ける。reasons が空のものが止めてよい"""
    tp = page_ports(pages)
    by_child, by_coord_wt = {}, {}
    for e in registry:
        if e.get('coordinator_worktree'):
            by_coord_wt[e['coordinator_worktree'].rstrip('/')] = e
        cards = {c.get('key'): c for c in read_json(os.path.join(e['coord_dir'], 'dashboard', 'state.json'), {}).get('children', [])}
        for key in e.get('children', {}):
            by_child.setdefault(key, []).append((e, cards.get(key)))
    rows = []
    for s in stacks.values():
        wd = (s['working_dir'] or '').rstrip('/')
        wt = worktrees.get(wd)
        row = {'project': s['project'], 'worktree': wd, 'mem_bytes': s['mem_bytes'], 'ports': sorted(s['ports']),
               'owner_run': None, 'owner_title': None, 'child': None, 'phase': None,
               'stage': None, 'idle_s': None, 'reasons': []}
        key = os.path.basename(wd)
        owners = by_child.get(key, [])
        if wt and wt.get('main'):
            row['reasons'].append('元のリポジトリ')
        elif wd in by_coord_wt:
            e = by_coord_wt[wd]
            row.update(owner_run=e['run_id'], owner_title=e.get('title'))
            row['reasons'].append('窓口自身')
        elif len(owners) != 1:
            row['reasons'].append('持ち主の窓口が分からない' if not owners else '持ち主の窓口が複数ある')
        else:
            e, card = owners[0]
            row.update(owner_run=e['run_id'], owner_title=e.get('title'), child=key, stage=(card or {}).get('stage'))
            # 段階は phase だけで見る (stage の文字からは推さない。分からなければ止めない)
            phase = (card or {}).get('phase') if (card or {}).get('phase') in PHASES else None
            row['phase'] = phase
            idle = idle_seconds(wt, now)
            row['idle_s'] = idle
            if idle == 0:
                row['reasons'].append('作業中')
            elif idle is None:
                row['reasons'].append('最後に動いた時刻が分からない')
            elif idle < idle_after_s():
                row['reasons'].append(f'動いて {int(idle // 60)} 分 ({hours_text(idle_after_s())}未満)')
            if phase is None:
                row['reasons'].append('段階が分からない' if card else f'{layers.child_word()}のカードが無い')
            elif phase not in STOPPABLE_PHASES:
                row['reasons'].append(f'段階が{PHASES[phase]}')
        open_views = sum(tp.get(p, {}).get('all' if count_unloaded_pages else 'loaded', 0) for p in s['ports'])
        row['views_all'] = sum(tp.get(p, {}).get('all', 0) for p in s['ports'])
        row['views_loaded'] = sum(tp.get(p, {}).get('loaded', 0) for p in s['ports'])
        if open_views:
            row['reasons'].append(f'{runtime.word("view")}で開いている ({open_views} 枚)')
        rows.append(row)
    rows.sort(key=lambda r: -r['mem_bytes'])
    return rows


def pick(rows, need_bytes=None):
    """止めてよいものを空きの大きい順に、合計が need を超えるまで選ぶ。need が None なら全部 (表示用)"""
    cands = [r for r in rows if not r['reasons']]
    if need_bytes is None:
        return cands
    out, total = [], 0
    for r in cands:
        if total >= need_bytes:
            break
        out.append(r); total += r['mem_bytes']
    return out


USAGE_CACHE = 'usage-cache.json'
USAGE_CACHE_TTL_S = 50


def usage(runner=call, now=None):
    """コンテナのメモリの使用量 (全部のコンテナの合計 / コンテナの仕組みが使えるメモリ)。窓口ごとの sync_live.py が毎分呼ぶので、50 秒は登録簿の横のコピーを返す"""
    now = now if now is not None else clock()
    path = os.path.join(registry(), USAGE_CACHE)
    cached = read_json(path, None)
    if cached and now - cached.get('at', 0) < USAGE_CACHE_TTL_S:
        return cached
    _, used = container_stacks(runner)
    total = container_mem_total(runner)
    d = {'at': now, 'checked_at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)), 'used_bytes': used,
         'total_bytes': total, 'ratio': used / total if total else 0, 'warn_ratio': warn_ratio()}
    os.makedirs(registry(), exist_ok=True)
    write_json_atomic(path, d)
    return d


def collect(runner=call, now=None, count_unloaded_pages=True):
    now = now if now is not None else clock()
    stacks, used = container_stacks(runner)
    rows = classify(stacks, load_registry(), runtime_worktrees(runner), browser_pages(runner), now, count_unloaded_pages)
    total = container_mem_total(runner)
    return {'checked_at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)), 'total_bytes': total, 'used_bytes': used,
            'ratio': used / total if total else 0, 'stacks': rows}


# ---- 止める・通知する ----

def stop_message(row, by_title):
    gib = row['mem_bytes'] / GIB
    name = machine.word('container')
    stop = ' '.join(machine.container_cmd('stop_group', row['project']) or ['止めた'])
    start = ' '.join(machine.container_cmd('start_group', row['project']) or [machine.word('container_group') + 'を再起動する'])
    # レイヤーがまとまりを起動する手順を持っていれば、それを先に案内する (レイヤーの値 stack_up_command)
    restart = '、または '.join(x for x in (layers.value('stack_up_command'), start) if x)
    return (f"窓口「{by_title}」が、あなたの{layers.child_word()} {row['child']} の {name} {machine.word('container_group')} {row['project']} を止めた ({stop}、データは消していない)。\n"
            f"なぜ: {name} のメモリが足りず、決まりに合ったため ({layers.child_word()}が {int(row['idle_s'] // 3600)} 時間以上動いておらず、段階が{PHASES[row['phase']]})。空いたのは約 {gib:.1f} GiB。\n"
            f"戻し方: {layers.child_word()}の worktree ({row['worktree']}) で {restart}。\n"
            f"受けた窓口は、{layers.child_word()}のカードに止めたことを書く (coord.py child edit {row['child']} --field note)。")


def append_log(entry):
    os.makedirs(registry(), exist_ok=True)
    with open(os.path.join(registry(), RECLAIM_LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps(entry, ensure_ascii=False) + '\n')


def current_run(runner=call):
    """この窓口の inbox の id (実行環境のインターフェース)。読めなければ None"""
    try:
        return runtime.run_current(None if runner is call else runner)
    except Exception:  # noqa: BLE001
        return None


def apply_stop(rows, as_run, runner=call):
    titles = {e['run_id']: e.get('title') or e['run_id'] for e in load_registry()}
    by_title = titles.get(as_run) or as_run or '(不明な窓口)'
    results = []
    for r in rows:
        code, out, err = runner(machine.container_cmd('stop_group', r['project']), timeout=180)
        ok = code == 0
        notified = None
        if ok and r['owner_run'] and r['owner_run'] != as_run:
            notified = runtime.notify(r['owner_run'], f"RECLAIMED {r['child']}", stop_message(r, by_title), runner=runner)[0]
        append_log({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'by_run': as_run, 'project': r['project'], 'worktree': r['worktree'],
                    'owner_run': r['owner_run'], 'child': r['child'], 'mem_gib': round(r['mem_bytes'] / GIB, 2),
                    'phase': r['phase'], 'idle_h': round((r['idle_s'] or 0) / 3600, 1),
                    'stopped': ok, 'error': None if ok else (err or out)[-200:], 'notified_owner': notified})
        results.append((r, ok, notified))
    return results


# ---- 表示 ----

def fmt_gib(b):
    return f'{b / GIB:.1f}'


def print_table(d, picked=None):
    print(f"{machine.word('container')} のメモリ: {fmt_gib(d['used_bytes'])} / {fmt_gib(d['total_bytes'])} GiB ({d['ratio']:.0%})"
          + (f'  ← {warn_ratio():.0%} を超えている' if d['ratio'] >= warn_ratio() else '') + f"  ({d['checked_at']})")
    picked_ids = {r['project'] for r in (picked or [])}
    for r in d['stacks']:
        mark = '★止める' if r['project'] in picked_ids else ('止めてよい' if not r['reasons'] else '止めない')
        coord = r['owner_title'] or r['owner_run'] or '-'
        owner = f"{coord}/{r['child']}" if r['child'] else coord
        phase = PHASES.get(r['phase'], '?') if r['child'] else ''
        idle = f"{r['idle_s'] / 3600:.1f}h" if r['idle_s'] else ('作業中' if r['idle_s'] == 0 else '-')
        print(f"  {mark:6} {fmt_gib(r['mem_bytes']):>5}GiB  {r['project']:38} {owner[:40]:40} {phase:18} {idle:6} {' / '.join(r['reasons'])}")
    by_view = [r for r in d['stacks'] if any(x.startswith(runtime.word('view')) for x in r['reasons'])]
    only_view = [r for r in by_view if len(r['reasons']) == 1]
    only_view_loaded = [r for r in only_view if r['views_loaded'] == 0]
    place = runtime.word('handed_place')  # 本人に見せる画面を開いた先の呼び名
    print(f"{place}が理由で止めない: {len(by_view)} 本 ({place}だけが理由: {len(only_view)} 本、そのうち読み込み済みの{place}が無いもの: {len(only_view_loaded)} 本)")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    x = sub.add_parser('register'); x.add_argument('--coord-dir', required=True)
    x = sub.add_parser('unregister'); x.add_argument('--run', required=True)
    x = sub.add_parser('status'); x.add_argument('--json', action='store_true')
    x = sub.add_parser('usage'); x.add_argument('--json', action='store_true')
    x = sub.add_parser('reclaim'); x.add_argument('--need', type=float, help='空けたい GiB'); x.add_argument('--apply', action='store_true')
    x.add_argument('--as-run', help=f'止める側の窓口の inbox (省略時は {runtime.cmd("run_current")})')
    a = p.parse_args(argv)
    if a.cmd == 'reclaim' and a.need is not None and a.need <= 0:
        p.error('--need は 0 より大きい GiB')
    if a.cmd == 'reclaim' and a.apply and a.need is None:
        p.error('--apply には --need が要る (要る分だけ止める。決まりに合うもの全部をまとめて止めない)')

    if a.cmd == 'register':
        print(f'登録簿を書いた: {register(a.coord_dir)}')
        return 0
    if a.cmd == 'unregister':
        print('登録簿から外した' if unregister(a.run) else f'{a.run} は登録簿に無い')
        return 0
    if a.cmd == 'usage':
        d = usage()
        print(json.dumps(d) if a.json else f"{fmt_gib(d['used_bytes'])} / {fmt_gib(d['total_bytes'])} GiB ({d['ratio']:.0%})")
        return 0
    d = collect()
    if a.cmd == 'status':
        if a.json:
            print(json.dumps(d, ensure_ascii=False, indent=1))
        else:
            print_table(d)
        return 0
    need_bytes = max(1, int(a.need * GIB)) if a.need is not None else None
    picked = pick(d['stacks'], need_bytes)
    print_table(d, picked)
    got = sum(r['mem_bytes'] for r in picked)
    enough = need_bytes is None or got >= need_bytes
    print(f"選んだもの: {len(picked)} 本、約 {fmt_gib(got)} GiB" + (f" (要る {a.need} GiB に {'足りる' if enough else '足りない'})" if need_bytes else ''))
    if not a.apply:
        print('dry-run (何も止めていない)。止めるのは --apply')
        return 0
    if not enough:
        # 足りないまま一部だけ止めても解決しない。止めずに、表の「止めない」理由を添えて本人に伝える (coordinator-rules)
        print('決まりに合うものだけでは足りないので、何も止めない。表の「止めない」理由を添えて本人に伝える')
        return 3
    as_run = a.as_run or current_run()
    for r, ok, notified in apply_stop(picked, as_run):
        print(f"  {'止めた' if ok else '失敗'}: {r['project']}" + (f" / 持ち主に通知した: {notified}" if notified is not None else '')
              + (' ← 届かなかった。持ち主の窓口が終わっていれば coord-resources unregister --run ' + r['owner_run'] if notified is False else ''))
    print(f'記録: {os.path.join(registry(), RECLAIM_LOG)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
