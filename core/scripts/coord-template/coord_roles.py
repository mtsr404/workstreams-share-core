"""このセッションが窓口の何か (窓口・担当・監査役) を、窓口の登録簿から引く。

窓口は動き出すと登録簿 (layers.registry_dir() の <run_id>.json) に 1 件を書く: coord_dir (窓口のフォルダ)・coordinator_session (窓口のセッション)・
coordinator_worktree (窓口の worktree)、登録の時の担当の記録 children (coord_resources が書く)。担当は窓口のフォルダの config.json の children
(名前 → セッション) に、監査役は config の auditor に載る。in_coordination・child_of は config の children を読む。child_role (選択肢のウィンドウを
止めるフックが使う) だけは登録簿の記録の children を読む (前のバージョンと同じ。登録の後に足した担当は、登録し直すまで child_role からは見えない)。
セッションの id は実行環境が別の書き方で出すことがあるので、比べる前に runtime.session_key でそろえる。
エージェントのフック (窓口の決まりを機械で確認するアダプター) は、ここを通して自分の役を知る。読めない登録は飛ばす。
"""
import glob
import json
import os
import re

import layers
import runtime


def script_fixers(config):
    """窓口のスクリプトを直す担当の名前 (config の script_fixers。前のバージョンの名前 tool_children も読む。README の「前のバージョンとの互換」)"""
    config = config or {}
    return set(config.get('script_fixers') or []) | set(config.get('tool_children') or [])


def registry_paths(pattern=None):
    """登録簿の全部の件のパス。run id の頭を仮定せずフォルダの *.json を全部見る (layers.registry_files)。
    pattern か環境変数 COORD_REGISTRY_GLOB の glob があればそれ (試験で試しの登録簿を差すとき)"""
    pattern = pattern or os.environ.get('COORD_REGISTRY_GLOB')
    return sorted(glob.glob(pattern)) if pattern else layers.registry_files()


def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return default


def key(sid):
    return runtime.session_key(sid) if sid else ''


def entries(paths=None):
    """登録簿の件を (道, 内容) で。壊れた件は飛ばす"""
    for path in registry_paths() if paths is None else paths:
        entry = read_json(path, None)
        if isinstance(entry, dict):
            yield path, entry


def config_of(coord_dir):
    return read_json(os.path.join(coord_dir or '', 'config.json'), None)


def _inside(cwd, worktree):
    return bool(cwd and worktree) and (os.path.realpath(cwd) + os.sep).startswith(os.path.realpath(worktree) + os.sep)


def is_coordinator(session, paths=None):
    """session が、どこかの窓口のセッションか"""
    me = key(session)
    return bool(me) and any(key(entry.get('coordinator_session')) == me for _, entry in entries(paths))


def coord_dir_of(session, paths=None):
    """session が窓口なら、その窓口のフォルダ。ほかは None"""
    me = key(session)
    if not me:
        return None
    for _, entry in entries(paths):
        if key(entry.get('coordinator_session')) == me:
            return entry.get('coord_dir')
    return None


def coord_dir_for(session, cwd, paths=None):
    """session が窓口なら、その窓口のフォルダ。セッションの id が無いときは、cwd を含む窓口の worktree で引く。窓口でなければ None"""
    me = key(session)
    for _, entry in entries(paths):
        coord_dir = entry.get('coord_dir')
        if not coord_dir:
            continue
        if me and key(entry.get('coordinator_session')) == me:
            return coord_dir
        if not me and _inside(cwd or '.', entry.get('coordinator_worktree')):
            return coord_dir
    return None


def _children(entry):
    cfg = config_of(entry.get('coord_dir') or entry.get('dir'))
    return (cfg or {}).get('children') or {}


def in_coordination(session, cwd, paths=None):
    """窓口の worktree の中か、どこかの窓口の担当のセッションなら True (窓口と担当には、本人へ問う決まりが窓口の一覧を通る形になる)"""
    me = key(session)
    for _, entry in entries(paths):
        if _inside(cwd, entry.get('coordinator_worktree')):
            return True
        if me and any(key(v) == me for v in _children(entry).values()):
            return True
    return False


def in_coord(session, paths=None):
    """窓口・担当・監査役のどれかなら True"""
    me = key(session)
    if not me:
        return False
    for _, entry in entries(paths):
        if key(entry.get('coordinator_session')) == me:
            return True
        if any(key(v) == me for v in _children(entry).values()):
            return True
    return False


def worktree_name(cwd, entry=None):
    """worktree のパス cwd から、担当の worktree の名前。分からなければ None。
    実行環境が worktree のパスの形 (インターフェース runtime.worktree_path_pattern) を決めていれば、その名前。決めていなければコアの既定の置き方: 担当の worktree を並べるフォルダ (レイヤーの値 child_worktree_parent。
    無ければ登録簿の entry の窓口の worktree の隣) の直下のフォルダの名前"""
    cwd = str(cwd or '')
    pattern = runtime.worktree_path_pattern()
    if pattern:
        m = re.search(pattern, cwd)
        return m.group(2) if m else None
    coord_wt = str((entry or {}).get('coordinator_worktree') or '').rstrip('/')
    parent = os.path.expanduser(str(layers.value('child_worktree_parent') or '')).rstrip('/') or (os.path.dirname(coord_wt) if coord_wt else '')
    if not parent or not cwd.startswith(parent + '/'):
        return None
    return cwd[len(parent) + 1:].split('/', 1)[0] or None


def child_role(session, paths=None, cwd=None):
    """担当 (登録簿の記録の children) のセッションなら True、監査役なら 'auditor'、どちらでもなければ False。
    セッションの id で引けないとき (無い・形が違う) は、 worktree の名前 (worktree_name) で引く"""
    me = key(session)
    if not me and not cwd:
        return False
    for _, entry in entries(paths):
        wt = worktree_name(cwd, entry)
        children = entry.get('children') or {}
        name = next((n for n, sid in children.items() if me and key(sid) == me), None)
        if name is None and wt in children:
            name = wt
        if name is None:
            continue
        auditor = (config_of(entry.get('coord_dir')) or {}).get('auditor')
        auditor_key = auditor.get('child') if isinstance(auditor, dict) else auditor
        return 'auditor' if name == auditor_key else True
    return False


def child_of(session, paths=None):
    """session が担当である窓口の (フォルダ, 担当の名前)。監査役は外す"""
    me = key(session)
    if not me:
        return None
    for _, entry in entries(paths):
        coord_dir = entry.get('coord_dir')
        config = config_of(coord_dir)
        if not isinstance(config, dict):
            continue
        for name, sid in (config.get('children') or {}).items():
            if key(sid) == me:
                return None if name == config.get('auditor') else (coord_dir, name)
    return None


def auditor_of(session, paths=None):
    """session が監査役 (config の auditor) である窓口の (フォルダ, 監査役の名前)"""
    me = key(session)
    if not me:
        return None
    for _, entry in entries(paths):
        coord_dir = entry.get('coord_dir')
        config = config_of(coord_dir)
        if not isinstance(config, dict):
            continue
        name = config.get('auditor')
        if name and key((config.get('children') or {}).get(name)) == me:
            return coord_dir, name
    return None


def coordinator_session(config):
    """config (窓口の config.json) の窓口のセッション (登録簿の coordinator_session)。読めなければ None"""
    return (read_json(layers.registry_path(config.get('run_id')), {}) or {}).get('coordinator_session')


def coordinator_children(paths=None):
    """どこかの窓口の担当の名前 → その窓口のフォルダ"""
    out = {}
    for _, entry in entries(paths):
        coord_dir = entry.get('coord_dir')
        for name in (config_of(coord_dir) or {}).get('children') or {}:
            out.setdefault(name, coord_dir)
    return out


def coordinator_worktrees(paths=None):
    """窓口の worktree の名前 → 窓口のフォルダ。今の窓口 (登録簿) と、取り込んで解体する窓口 (config の archived_coords)"""
    out = {}
    for _, entry in entries(paths):
        coord_dir = entry.get('coord_dir')
        cfg = config_of(coord_dir)
        if not isinstance(cfg, dict):
            continue
        for d, c in [(coord_dir, cfg)] + [(x, None) for x in cfg.get('archived_coords') or []]:
            if c is None:
                c = config_of(d) or {}  # worktree を消した後でも、同じ名前で再起動することがある
            # 前の版との互換: 前の版の窓口の config には coordinator_worktree が無い。窓口のフォルダは worktree の作業メモの保存先 .scratch の下なので、その上を worktree とみなす
            wt = c.get('coordinator_worktree') or (entry.get('coordinator_worktree') if c is cfg else None) or str(d).split('/.scratch/')[0]
            if wt:
                out.setdefault(os.path.basename(str(wt).rstrip('/')), d)
    return out


def dashboard_targets(paths=None):
    """窓口ごとの (画面のポート, 動いている画面のサーバー・監視の pid の集まり, 窓口のセッション)"""
    out = []
    for _, entry in entries(paths):
        pids = set()
        for name in ('server.pid', 'sync_live.pid'):
            try:
                with open(os.path.join(entry.get('coord_dir') or '', 'dashboard', name), encoding='utf-8') as f:
                    pids.add(f.read().strip())
            except OSError:
                pass
        out.append((str(entry.get('port') or ''), {p for p in pids if p.isdigit()}, entry.get('coordinator_session')))
    return out
