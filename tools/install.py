#!/usr/bin/env python3
"""スキルを受け取った人が、共有のリポジトリの clone からスキルを入れ、毎日新しいバージョンにそろえるスクリプト。

  python3 tools/install.py init --personal <個人のレイヤーのフォルダ> [--project <プロジェクトのレイヤーの clone>]
  python3 tools/install.py update [--apply] [--no-tests] [-j <並べる数>]
  python3 tools/install.py schedule [--at HH:MM]      毎日 update --apply を流すよう PC の常駐の仕組みに載せる (既定 08:30)
  python3 tools/install.py unschedule
  python3 tools/install.py rollback                    1 つ前に入れたバージョンへ戻す
  python3 tools/install.py status

init は設定 (<設定のフォルダ>/install.json) を書く。このスクリプトのあるリポジトリ (共通部分の clone) と、渡したプロジェクトのレイヤーの clone・
個人のレイヤーのフォルダを覚える。個人のレイヤーのフォルダが無いか空なら、サンプル (examples/personal) をコピーする。
設定のフォルダは環境変数 WORKSTREAMS_INSTALL_HOME (既定 ~/.workstreams-install)。

update は既定で、することを並べるだけ。--apply で次を流す。どこかで落ちたら、そこで止まり、今入っているバージョンはそのまま残る:
  1. clone を取り直す (git pull --ff-only)。ローカルで変えた clone は取り直さずに止まる
  2. バージョン (clone の commit と個人のレイヤーの内容) が、今入っているバージョンと同じなら何もしない (UPDATE_SAME)
  3. 新しいフォルダ (<設定のフォルダ>/builds/<時刻>) に組み立て (tools/assemble.py。アダプターは個人のレイヤーの adapters)、
     中央の記録の依存を入れ (npm ci)、組み立てたフォルダのコピーでテスト (**/tests/test_*.py) を流す
  4. スキルの場所 (個人のレイヤーの skill_dir) のリンクを新しいフォルダへ付け替える。その場所に本物のフォルダがあれば上書きせずに止まる。
     前のバージョンは 2 つまで残し、rollback で戻せる
  5. フックを登録する (エージェントのアダプターの install_hooks。設定に無いものだけを足し、書く前の設定は記録する)
  6. 窓口の登録簿 (個人のレイヤーの registry_dir) に登録された窓口ごとに、窓口のスクリプトを新しいバージョンにそろえ (update-coord.sh --apply)、
     中央の記録のコードの場所を config.json に書き、起動し直す
終わりの行: UPDATE_SAME・UPDATE_DRY_RUN・UPDATE_APPLIED・UPDATE_BUSY (ほかの update が流れている)・UPDATE_FAILED <理由>。
UPDATE_APPLIED の後に窓口の更新で落ちた物があれば WARN の行を出し、終わりの値 1。

試しだけが使う環境変数: WORKSTREAMS_INSTALL_NO_RESTART=1 (窓口を起動し直さない)
"""
import argparse
import concurrent.futures
import fcntl
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

PUBLIC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(PUBLIC, 'examples', 'personal')
LABEL = 'local.workstreams.update'
KEEP = 2  # 今の版のほかに残す前の版の数


def home():
    return os.path.abspath(os.path.expanduser(os.environ.get('WORKSTREAMS_INSTALL_HOME') or '~/.workstreams-install'))


def read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1) + '\n')
    os.replace(tmp, path)


def config():
    cfg = read_json(os.path.join(home(), 'install.json'), None)
    if not cfg:
        sys.exit(f'設定が無い: {os.path.join(home(), "install.json")} (先に tools/install.py init を流す)')
    return cfg


def state():
    return read_json(os.path.join(home(), 'state.json'), {})


def personal_values(cfg):
    return read_json(os.path.join(cfg['personal'], 'layer.json'), {})


def skill_dir(cfg):
    v = personal_values(cfg).get('skill_dir')
    if not v:
        raise Failed(f'個人のレイヤーの layer.json に skill_dir (スキルを置く場所) が無い: {cfg["personal"]}')
    return os.path.abspath(os.path.expanduser(v))


def registry_dir(cfg):
    return os.path.expanduser(os.environ.get('COORD_REGISTRY_DIR') or personal_values(cfg).get('registry_dir') or '~/.workstreams-registry')


def node_bin(cfg):
    n = os.path.expanduser((personal_values(cfg).get('tools') or {}).get('node') or 'node')
    return shutil.which(n) or n


class Failed(Exception):
    pass


def check_node(cfg):
    """中央の記録を動かす node が、core/central/package.json の engines (例 >=24) を満たすか。
    満たさないまま組み立てると、npm ci は通っても中央の記録を起動するテストがほとんど落ち、理由が分からない (古い node は .ts を読めない)"""
    want = read_json(os.path.join(cfg['public'], 'core', 'central', 'package.json'), {}).get('engines', {}).get('node', '')
    m = re.match(r'>=\s*(\d+)', want)
    if not m:
        return
    node = node_bin(cfg)
    try:
        out = subprocess.run([node, '--version'], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f'node を動かせない ({node}): {e}。個人のレイヤーの layer.json の tools.node に Node.js {m.group(1)} 以上の場所を書く')
    got = re.match(r'v?(\d+)', out)
    if not got or int(got.group(1)) < int(m.group(1)):
        raise Failed(f'node が古い ({node} は {out or "バージョンを出さない"}。中央の記録は Node.js {m.group(1)} 以上が要る)。'
                     f'個人のレイヤーの layer.json の tools.node に Node.js {m.group(1)} 以上の場所を書く')


def git(src, *args, check=True):
    r = subprocess.run(['git', '-C', src, *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise Failed(f'git {" ".join(args)} ({src}): {(r.stderr or r.stdout).strip()[:300]}')
    return r.stdout.strip()


def sources(cfg):
    return [(k, cfg[k]) for k in ('public', 'project') if cfg.get(k)]


def check_clone(src):
    """src が git の clone の根か。持ち主の worktree (大きなリポジトリの中の 1 フォルダ) で流して、その git を取り直さないため"""
    top = git(src, 'rev-parse', '--show-toplevel', check=False)
    if not top or os.path.realpath(top) != os.path.realpath(src):
        raise Failed(f'{src} は共有のリポジトリの clone の根ではない (git の根: {top or "無い"})。clone したフォルダの tools/install.py を流す')


def pull(src, apply):
    """取り直す。apply が偽なら取ってくるだけで、進む commit の数を返す"""
    check_clone(src)
    if git(src, 'status', '--porcelain'):
        raise Failed(f'{src} にローカルの変更がある。取り直すと混ざるので止まる (変更を消すか commit してから流す)')
    if not git(src, 'rev-parse', '--abbrev-ref', '@{u}', check=False):
        return 0  # 上流の無い clone (試し・手で置いたもの) は取り直さない
    git(src, 'fetch', '-q')
    behind = int(git(src, 'rev-list', '--count', 'HEAD..@{u}') or 0)
    if apply and behind:
        git(src, 'merge', '--ff-only', '-q', '@{u}')
    return behind


def fingerprint(cfg):
    h = hashlib.sha1()
    for k, src in sources(cfg):
        h.update(f'{k}={git(src, "rev-parse", "HEAD")}\n'.encode())
    for d, dirs, files in os.walk(cfg['personal']):
        dirs[:] = sorted(x for x in dirs if x not in ('.git', '__pycache__'))
        for f in sorted(files):
            p = os.path.join(d, f)
            h.update(os.path.relpath(p, cfg['personal']).encode())
            with open(p, 'rb') as fh:
                h.update(hashlib.sha1(fh.read()).digest())
    return h.hexdigest()


def assemble(cfg, out):
    cmd = [sys.executable, os.path.join(cfg['public'], 'tools', 'assemble.py'), '--out', out, '--personal', cfg['personal']]
    if cfg.get('project'):
        cmd += ['--project', cfg['project']]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise Failed(f'組み立てが落ちた: {(r.stderr or r.stdout).strip()[-500:]}')


def deps(cfg, out):
    node = node_bin(cfg)
    npm = os.path.join(os.path.dirname(node), 'npm') if os.path.isabs(node) else 'npm'
    if not os.path.exists(npm):
        npm = shutil.which('npm') or 'npm'
    env = {**os.environ, 'PATH': os.path.dirname(node) + os.pathsep + os.environ.get('PATH', '')} if os.path.isabs(node) else None
    try:
        r = subprocess.run([npm, 'ci', '--no-audit', '--no-fund'], cwd=os.path.join(out, 'central'), capture_output=True, text=True, env=env, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Failed(f'中央の記録の依存を入れられない (npm ci): {e}')
    if r.returncode != 0:
        raise Failed(f'中央の記録の依存を入れられない (npm ci): {(r.stderr or r.stdout).strip()[-500:]}')


def run_tests(cfg, out, jobs, log):
    """組み立てたフォルダのコピーでテストを流す (テストがフォルダに残す物を、入れるフォルダに残さない)。落ちたファイルの数を返す"""
    tmp = tempfile.mkdtemp(prefix=f'ws-tmp-{os.getpid()}-')  # 強制終了で残っても、次のテストが消す名前 (own_tmp.py)
    try:
        root = os.path.join(tmp, 'skill')
        shutil.copytree(out, root, symlinks=True)
        files = sorted(glob.glob(os.path.join(root, '**', 'tests', 'test_*.py'), recursive=True))
        env = {**os.environ, 'TMPDIR': tmp, 'COORD_REGISTRY_DIR': tempfile.mkdtemp(dir=tmp), 'COORD_TRIALS_DIR': tempfile.mkdtemp(dir=tmp),
               'COORD_TOOL_NODE': node_bin(cfg), 'PYTHONDONTWRITEBYTECODE': '1'}

        def one(f):
            try:
                r = subprocess.run([sys.executable, f], cwd=os.path.dirname(f), env=env, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
                return f, r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                return f, 1, '600 秒で終わらない'

        bad = 0
        with concurrent.futures.ThreadPoolExecutor(max(1, jobs)) as ex, open(log, 'w', encoding='utf-8') as lf:
            for f, rc, text in ex.map(one, files):
                if rc != 0:
                    bad += 1
                    lf.write(f'== 落ちた: {os.path.relpath(f, root)}\n{text[-4000:]}\n')
            lf.write(f'{len(files)} ファイル / 落ちた {bad}\n')
        return len(files), bad
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def port(build, module, fn, *args):
    """組み立てたフォルダのインターフェース (scripts/coord-template/<module>.py) の関数を別のプロセスで呼び、返り値 (JSON) を返す"""
    code = ('import json, sys; sys.path.insert(0, sys.argv[1]); m = __import__(sys.argv[2]); '
            'print(json.dumps(getattr(m, sys.argv[3])(*json.loads(sys.argv[4])), ensure_ascii=False))')
    r = subprocess.run([sys.executable, '-c', code, os.path.join(build, 'scripts', 'coord-template'), module, fn, json.dumps(list(args))],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise Failed(f'{module}.{fn} が落ちた: {r.stderr.strip()[-500:]}')
    return json.loads(r.stdout.strip().splitlines()[-1])


def relink(link, target):
    if os.path.lexists(link) and not os.path.islink(link):
        raise Failed(f'スキルの場所 {link} に本物のフォルダかファイルがある。上書きしないので、退けてから流す')
    os.makedirs(os.path.dirname(link), exist_ok=True)
    tmp = f'{link}.tmp-{os.getpid()}'
    if os.path.lexists(tmp):
        os.remove(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, link)


def update_coords(cfg, skill):
    """登録簿の窓口ごとにスクリプトをそろえて起動し直す。落ちた窓口の文の並びを返す"""
    warns = []
    for reg in sorted(glob.glob(os.path.join(registry_dir(cfg), '*.json'))):
        entry = read_json(reg, {})
        d = entry.get('coord_dir') if isinstance(entry, dict) else None
        conf = os.path.join(d or '', 'config.json')
        if not d or not os.path.isfile(conf):
            continue  # coord_dir の無いファイル (使用量のコピーなど) と、config の無い窓口は飛ばす
        r = subprocess.run([os.path.join(skill, 'scripts', 'update-coord.sh'), d, '--apply'], capture_output=True, text=True)
        if r.returncode != 0:
            warns.append(f'窓口のスクリプトをそろえられない {d}: {(r.stderr or r.stdout).strip()[-300:]}')
            continue
        c = read_json(conf, {})
        if c.get('ledger_central_root') != os.path.join(skill, 'central'):
            c['ledger_central_root'] = os.path.join(skill, 'central')
            write_json(conf, c)
        if os.environ.get('WORKSTREAMS_INSTALL_NO_RESTART') == '1':
            print(f'  窓口をそろえた (試しなので起動し直さない): {d}')
            continue
        r = subprocess.run(['./restart.sh', 'all'], cwd=d, capture_output=True, text=True)
        if r.returncode != 0:
            warns.append(f'窓口を起動し直せない {d}: {(r.stderr or r.stdout).strip()[-300:]}')
        else:
            print(f'  窓口をそろえて起動し直した: {d}')
    return warns


def install_hooks(build, skill, apply):
    res = port(build, 'agent', 'install_hooks', os.path.join(skill, 'layers', 'agent', 'hooks'), apply)
    if res is None:
        print('  エージェントのアダプターがフックを持たない (登録しない)')
        return
    for r in res:
        print(f"  {r['settings']}: " + ('足すフックは無い' if not r['added'] else f"{'足した' if apply else '足す'} {len(r['added'])} 件" +
                                         (f" (前の設定の記録 {r['backup']})" if r.get('backup') else '')))


def prune(st):
    keep = {st.get('current')} | set(st.get('previous') or [])
    for d in glob.glob(os.path.join(home(), 'builds', '*')):
        if d not in keep:
            shutil.rmtree(d, ignore_errors=True)


def platform():
    return os.environ.get('WORKSTREAMS_INSTALL_PLATFORM') or sys.platform  # 試しだけが OS を替える


def fit_example_to_platform(layer_path):
    """サンプルの PC のアダプターは Mac 用 (macos)。Mac 以外 (Linux・WSL2) では外す。
    外しても窓口は nohup で起動し、毎日の更新は schedule が crontab に足す 1 行を出す"""
    if platform() == 'darwin':
        return
    layer = read_json(layer_path, {})
    if (layer.get('adapters') or {}).pop('machine', None):
        write_json(layer_path, layer)
        print(f'この PC ({platform()}) 用の PC のアダプターは無いので、サンプルから machine (Mac 用) を外した。'
              '窓口は nohup で起動し、毎日の更新は schedule が crontab に足す 1 行を出す')


def cmd_init(a):
    personal = os.path.abspath(os.path.expanduser(a.personal))
    project = os.path.abspath(os.path.expanduser(a.project)) if a.project else None
    try:
        check_clone(PUBLIC)
        if project:
            check_clone(project)
    except Failed as e:
        sys.exit(str(e))
    if not os.path.isdir(personal) or not os.listdir(personal):
        shutil.copytree(EXAMPLE, personal, dirs_exist_ok=True)
        print(f'個人のレイヤーにサンプルをコピーした: {personal} (layer.json を自分の値に直す。キーの意味は README.md)')
        fit_example_to_platform(os.path.join(personal, 'layer.json'))
    write_json(os.path.join(home(), 'install.json'), {'public': PUBLIC, 'project': project, 'personal': personal})
    print(f'設定を書いた: {os.path.join(home(), "install.json")}')
    print('次: python3 tools/install.py update で並べ、--apply で入れる。毎日そろえるなら python3 tools/install.py schedule')


def cmd_update(a):
    os.makedirs(home(), exist_ok=True)
    lock = open(os.path.join(home(), 'update.lock'), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print('UPDATE_BUSY (ほかの update が流れている)')
        return 0
    cfg, st = config(), state()
    stamp = time.strftime('%Y%m%d-%H%M%S')
    build = None
    try:
        print(f'== 1. clone を取り直す ({"取り直す" if a.apply else "進む数を見るだけ"})')
        behind = 0
        for k, src in sources(cfg):
            n = pull(src, a.apply)
            behind += n
            print(f'  {k}: {src} ({n} commit 進む)' if n else f'  {k}: {src} (新しい commit は無い)')
        skill = skill_dir(cfg)
        fp = fingerprint(cfg)
        print('== 2. 今入っているバージョンと比べる')
        linked = os.path.realpath(skill) if os.path.islink(skill) else None
        if not behind and fp == st.get('fingerprint') and linked and linked == os.path.realpath(st.get('current') or ''):
            print(f'  同じバージョン ({st["current"]})')
            print('UPDATE_SAME')
            return 0
        print(f'  新しいバージョンにする (今: {st.get("current") or "入っていない"})')
        if os.path.lexists(skill) and not os.path.islink(skill):
            raise Failed(f'スキルの場所 {skill} に本物のフォルダかファイルがある。上書きしないので、退けてから流す')
        check_node(cfg)
        if not a.apply:
            print(f'  (しない) 組み立て → 依存 → テスト → {skill} のリンクを付け替え → フックの登録 → 窓口をそろえる')
            print('UPDATE_DRY_RUN (何も変えていない。--apply で入れる)')
            return 0
        build = os.path.join(home(), 'builds', stamp)
        print(f'== 3. 組み立てる: {build}')
        assemble(cfg, build)
        print('  依存を入れる (npm ci)')
        deps(cfg, build)
        if a.no_tests:
            print('  テストを飛ばした (--no-tests)')
        else:
            log = os.path.join(home(), 'last-test.log')
            n, bad = run_tests(cfg, build, a.jobs, log)
            if bad:
                raise Failed(f'テストが {n} ファイルのうち {bad} ファイル落ちた (記録 {log})。入れ替えない')
            print(f'  テストが通った ({n} ファイル)')
        print(f'== 4. スキルの場所のリンクを付け替える: {skill}')
        relink(skill, build)
        prev = [p for p in [st.get('current'), *(st.get('previous') or [])] if p and os.path.isdir(p) and p != build][:KEEP]
        st = {'current': build, 'fingerprint': fp, 'previous': prev, 'at': stamp}
        write_json(os.path.join(home(), 'state.json'), st)
        build = None  # ここから先で落ちても、組み立てたフォルダは消さない (もう入っている)
        print('== 5. フックの登録')
        install_hooks(st['current'], skill, True)
        print('== 6. 窓口をそろえる')
        warns = update_coords(cfg, skill)
        prune(st)
        for w in warns:
            print(f'WARN {w}')
        print(f'UPDATE_APPLIED {st["current"]}')
        return 1 if warns else 0
    except Failed as e:
        if build:
            shutil.rmtree(build, ignore_errors=True)
        print(f'UPDATE_FAILED {e}')
        return 1


def cmd_rollback(a):
    cfg, st = config(), state()
    prev = [p for p in st.get('previous') or [] if os.path.isdir(p)]
    if not prev:
        sys.exit('戻す前のバージョンが無い')
    try:
        skill = skill_dir(cfg)
        relink(skill, prev[0])
        st = {'current': prev[0], 'fingerprint': 'rollback', 'previous': [st['current'], *prev[1:]], 'at': time.strftime('%Y%m%d-%H%M%S')}
        write_json(os.path.join(home(), 'state.json'), st)
        warns = update_coords(cfg, skill)
    except Failed as e:
        print(f'ROLLBACK_FAILED {e}')
        return 1
    for w in warns:
        print(f'WARN {w}')
    print(f'ROLLBACK_OK {prev[0]} (次の update --apply で最新に戻る)')
    return 1 if warns else 0


def daily_script(argv):
    """crontab の行が呼ぶスクリプトを書いて場所を返す。cron は短い PATH で動くので、今の PATH を書いておく
    (書かないと、node などを自分のフォルダに入れた人の毎日の更新が「node を動かせない」で止まる)"""
    path = os.path.join(home(), 'daily.sh')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(f'#!/bin/sh\n# tools/install.py schedule が書いた。node などの場所を変えたら schedule を流し直す\nexport PATH={shlex.quote(os.environ.get("PATH", ""))}\nexec {" ".join(shlex.quote(x) for x in argv)}\n')
    return path


def cmd_schedule(a):
    cfg, st = config(), state()
    if not st.get('current'):
        sys.exit('まだ入っていない。先に tools/install.py update --apply を流す')
    hh, mm = (int(x) for x in a.at.split(':'))
    argv = [sys.executable, os.path.abspath(__file__), 'update', '--apply']
    log = os.path.join(home(), 'update.log')
    try:
        where = port(st['current'], 'machine', 'schedule_daily', LABEL, argv, hh, mm, log)
    except Failed as e:
        sys.exit(str(e))
    if where:
        print(f'毎日 {hh:02d}:{mm:02d} に update --apply を流すよう載せた ({where}。記録 {log})')
    else:
        line = f'{mm} {hh} * * * sh {shlex.quote(daily_script(argv))} >> {shlex.quote(log)} 2>&1'
        print(f'この PC のアダプターは毎日の実行を持たない。crontab -e で次の 1 行を足す:\n{line}')
    _ = cfg
    return 0


def cmd_unschedule(a):
    st = state()
    if not st.get('current'):
        sys.exit('まだ入っていない')
    print('外した' if port(st['current'], 'machine', 'unschedule_daily', LABEL) else '載っていなかった')
    return 0


def cmd_status(a):
    cfg, st = config(), state()
    print(json.dumps({'config': cfg, 'state': st}, ensure_ascii=False, indent=1))
    if st.get('current'):
        for f in [os.path.join(st['current'], 'SOURCE'), *sorted(glob.glob(os.path.join(st['current'], 'layers', '*', 'SOURCE')))]:
            if os.path.isfile(f):
                print(open(f, encoding='utf-8').read().strip().replace('\n', '  '))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('init')
    p.add_argument('--personal', required=True)
    p.add_argument('--project')
    p = sub.add_parser('update')
    p.add_argument('--apply', action='store_true')
    p.add_argument('--no-tests', action='store_true')
    p.add_argument('-j', '--jobs', type=int, default=4)
    p = sub.add_parser('schedule')
    p.add_argument('--at', default='08:30')
    for name in ('unschedule', 'rollback', 'status'):
        sub.add_parser(name)
    a = ap.parse_args(argv)
    return {'init': cmd_init, 'update': cmd_update, 'schedule': cmd_schedule, 'unschedule': cmd_unschedule,
            'rollback': cmd_rollback, 'status': cmd_status}[a.cmd](a) or 0


if __name__ == '__main__':
    sys.exit(main())
