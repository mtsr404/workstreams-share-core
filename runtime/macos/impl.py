"""PC のアダプター: macOS (launchd・Docker Desktop・Google Chrome・Finder) のやり方。
コアは machine.py を通してだけ呼ぶ。このアダプターを消すと、コアは常駐の仕組みとコンテナの無い一般の形で動く"""
import re
import subprocess

# 画面と文に出す仕組みの呼び名 (インターフェース machine.word。キーは machine.py の word の docstring)
WORDS = {'machine': 'Mac', 'container': 'Docker', 'container_app': 'Docker Desktop', 'browser': 'Chrome',
         'file_manager': 'Finder', 'service_manager': 'launchd',
         # 常駐の仕組みが PC の起動の後に再開させるときの言い方 (coord_common の再起動の後の文。launchd はログインで再開させる。後ろに空白)
         'service_boot_when': 'ログインで ',
         # 重いプロセスを見るコマンド (通知の文に書く)
         'process_list': 'ps -axo pcpu,etime,command',
         # キー・パスワードを入れておく仕組みの呼び名 (coord_item_checks.secret_errors の文に出す)
         'secret_store': 'キーチェーン',
         # PC の空きが無くなったときに起きること (sync_live の DISK-LOW の文)。Docker Desktop はコンテナを VM の上で動かす
         'disk_full': 'Docker の VM が止まり、コンテナを使う作業が全部止まります',
         # 一緒に再開させ一緒に止めるコンテナのまとまり。Docker Compose ではスタック
         'container_group': 'スタック',
         # コンテナが応答しないときの通知の名前。件名は DOCKER-DOWN、PC 全体の通知の記録のキーは docker_seen など。
         # 記録 (pc_state の coord-host-notified.json) は同じ PC の窓口どうしで共有するので、前の版の窓口と同じキーにして同じ通知を 2 度送らない
         'container_alert': 'docker',
         # 夜の整理でコンテナを止める段階の呼び名
         'container_tidy': 'Docker'}


def _launchctl_list(cfg, name):
    try:
        r = subprocess.run(['launchctl', 'list', f"local.coord.{(cfg or {}).get('run_id')}.{name}"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout or '' if r.returncode == 0 else None


def service_pid(cfg, name):
    """restart.sh が launchd に載せた local.coord.<run_id>.<name> の今の pid"""
    m = re.search(r'"PID"\s*=\s*(\d+);', _launchctl_list(cfg, name) or '')
    return int(m.group(1)) if m else None


def service_last_exit(cfg, name):
    """launchctl list の LastExitStatus"""
    m = re.search(r'"LastExitStatus"\s*=\s*(-?\d+);', _launchctl_list(cfg, name) or '')
    return int(m.group(1)) if m else None


def boot_time_s(run=subprocess.run):
    """Mac が起動した時刻 (sysctl kern.boottime)"""
    try:
        r = run(['sysctl', '-n', 'kern.boottime'], capture_output=True, text=True, timeout=10)
        m = re.search(r'sec\s*=\s*(\d+)', r.stdout or '')
        return int(m.group(1)) if m else None
    except (OSError, subprocess.SubprocessError):
        return None


def open_url(url, profile=None):
    """本人がログインしている Chrome のプロフィールで開く。Chrome が閉じていても立ち上げる"""
    r = subprocess.run(['open', '-na', 'Google Chrome', '--args', f'--profile-directory={profile or "Default"}', url],
                       capture_output=True, text=True, timeout=30)
    return r.returncode == 0, r.stderr[-300:]


def reveal(path):
    """Finder でファイルを選んだ状態で開く"""
    r = subprocess.run(['open', '-R', path], capture_output=True, text=True, timeout=15)
    return r.returncode == 0, r.stderr[-300:]


KIND_ALIASES = {'chrome': 'browser'}  # 前のチケットの開く先の種類 (Chrome で開く) は、一般の browser と同じ

OS_SCHEMES = ('x-apple.systempreferences:',)


def open_file(path):
    """macOS の open で既定のアプリ (PDF はプレビュー・システム設定の URL は設定の画面) で開く"""
    r = subprocess.run(['open', path], capture_output=True, text=True, timeout=30)
    return r.returncode == 0, r.stderr[-300:]


def container_cmd(kind, *args):
    return {
        'status': lambda: ['docker', 'version', '--format', '{{.Server.Version}}'],
        # 動いているコンテナを 1 行ずつ「名前\tスタック (compose project)\tスタックの worktree \t公開ポート」で
        'ps': lambda: ['docker', 'ps', '--format',
                       '{{.Names}}\t{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}\t{{.Ports}}'],
        'stats': lambda: ['docker', 'stats', '--no-stream', '--format', '{{.Name}}\t{{.MemUsage}}'],
        'mem_total': lambda: ['docker', 'info', '--format', '{{.MemTotal}}'],
        'stop_group': lambda: ['docker', 'compose', '-p', args[0], 'stop'],
        'start_group': lambda: ['docker', 'compose', '-p', args[0], 'start'],
        'disk': lambda: ['docker', 'system', 'df'],
    }[kind]()


SCREENSHOT_BROWSER = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'


def listen_pids(port):
    """lsof で TCP の port を LISTEN しているプロセス"""
    try:
        r = subprocess.run(['lsof', '-tiTCP:%d' % int(port), '-sTCP:LISTEN'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return r.stdout.split()


def copy_to_clipboard(data):
    """macOS の pbcopy でクリップボードに入れる"""
    try:
        r = subprocess.run(['pbcopy'], input=data, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return False, repr(e)[:200]
    return r.returncode == 0, (r.stderr or b'').decode(errors='replace')[-300:]



POPPLER_DIRS = ('/opt/homebrew/bin', '/usr/local/bin')  # Homebrew の場所 (常駐のサーバーの PATH に無いことがある)
PDF_MAX_PAGES = 200


def _poppler(name):
    """poppler の pdfinfo・pdftoppm の場所。入っていなければ None (macOS の標準には無い。入っていれば全ページを絵にする)"""
    import os
    import shutil
    return shutil.which(name) or next((p for p in (os.path.join(d, name) for d in POPPLER_DIRS) if os.access(p, os.X_OK)), None)


def pdf_pages(path):
    """絵にできるページの数。poppler があれば全ページ (上限 PDF_MAX_PAGES)、無ければ sips で絵にできる 1 枚目だけ"""
    info = _poppler('pdfinfo') if _poppler('pdftoppm') else None
    if not info:
        return 1
    try:
        r = subprocess.run([info, path], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r'^Pages:\s+(\d+)', r.stdout, re.M)
    return min(int(m.group(1)), PDF_MAX_PAGES) if m else 0


def pdf_to_png(path, out, width, page=1):
    """PDF の page 枚目を幅 width の PNG にする。poppler の pdftoppm があればそれで、無ければ sips (1 枚目だけ)"""
    import os
    import shutil
    import tempfile
    tool = _poppler('pdftoppm')
    try:
        if tool:
            d = tempfile.mkdtemp()
            try:
                r = subprocess.run([tool, '-f', str(page), '-l', str(page), '-png', '-singlefile', '-scale-to-x', str(width), '-scale-to-y', '-1',
                                    path, os.path.join(d, 'page')], capture_output=True, timeout=60)
                if r.returncode != 0 or not os.path.isfile(os.path.join(d, 'page.png')):
                    return False
                shutil.move(os.path.join(d, 'page.png'), out)
                return True
            finally:
                shutil.rmtree(d, ignore_errors=True)
        if page != 1:
            return False
        r = subprocess.run(['sips', '-s', 'format', 'png', '--resampleWidth', str(width), path, '--out', out], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and os.path.isfile(out)


# 文の中の絶対パスと見なす根の直下のフォルダ (インターフェース machine.py の abs_path_roots)。macOS の家は /Users、一時のフォルダは /private・/tmp・/var
ABS_PATH_ROOTS = ('Users', 'private', 'tmp', 'var')


SCREENSHOT_WAIT_MS = 4000  # 読み込みの後、ページの仮の時計をこれだけ進めてから撮る (取りに行く通信が残る間は時計を止める)


def screenshot(url, out, width, height, profile_dir, timeout=90):
    """Google Chrome の headless で撮る (コアの coord_visual の見た目の比較)。
    Chrome の --screenshot と --window-size は、headless でも画面の幅を 500 より狭くできない (幅 390 で撮ると幅 500 で描いた左の 390 が残り、右が切れる)。
    そのため Chrome を --remote-debugging-pipe で立て、DevTools の命令で画面の幅と高さを上書き (Emulation.setDeviceMetricsOverride) してから撮る"""
    import base64
    import json
    import os
    import select
    import time
    to_r, to_w = os.pipe()      # こちら → Chrome (Chrome の fd 3)
    from_r, from_w = os.pipe()  # Chrome → こちら (Chrome の fd 4)

    def fds():
        os.dup2(to_r, 3)
        os.dup2(from_w, 4)
    try:
        p = subprocess.Popen([SCREENSHOT_BROWSER, '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--remote-debugging-pipe',
                              # 本物のキーチェーンを読ませない (読むと、許可を求めるウィンドウが持ち主の画面に出ることがある)
                              '--use-mock-keychain', '--password-store=basic',
                              f'--user-data-dir={profile_dir}', f'--window-size={width},{height}', '--force-device-scale-factor=1', 'about:blank'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             pass_fds=(3, 4, to_r, from_w), preexec_fn=fds)
    except OSError:
        for fd in (to_r, to_w, from_r, from_w):
            os.close(fd)
        return False
    os.close(to_r)
    os.close(from_w)
    deadline, buf, seq = time.time() + timeout, b'', [0]

    def recv():
        nonlocal buf
        while b'\0' not in buf:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError('Chrome が答えない')
            if select.select([from_r], [], [], min(left, 1))[0]:
                chunk = os.read(from_r, 1 << 20)
                if not chunk:
                    raise EOFError('Chrome が閉じた')
                buf += chunk
        msg, buf = buf.split(b'\0', 1)
        return json.loads(msg)

    def call(method, params=None, session=None):
        seq[0] += 1
        msg = {'id': seq[0], 'method': method, 'params': params or {}}
        if session:
            msg['sessionId'] = session
        os.write(to_w, json.dumps(msg).encode() + b'\0')
        while True:
            x = recv()
            if x.get('id') == seq[0]:
                if 'error' in x:
                    raise RuntimeError(f"{method}: {x['error']}")
                return x.get('result') or {}

    def wait_event(name):
        while recv().get('method') != name:
            pass
    try:
        page = next(t for t in call('Target.getTargets')['targetInfos'] if t.get('type') == 'page')
        s = call('Target.attachToTarget', {'targetId': page['targetId'], 'flatten': True})['sessionId']
        call('Emulation.setDeviceMetricsOverride', {'width': int(width), 'height': int(height), 'deviceScaleFactor': 1, 'mobile': False}, s)
        call('Page.enable', None, s)
        call('Page.navigate', {'url': url}, s)
        wait_event('Page.loadEventFired')
        call('Emulation.setVirtualTimePolicy', {'policy': 'pauseIfNetworkFetchesPending', 'budget': SCREENSHOT_WAIT_MS}, s)
        wait_event('Emulation.virtualTimeBudgetExpired')
        data = base64.b64decode(call('Page.captureScreenshot', {'format': 'png'}, s)['data'])
        with open(out, 'wb') as f:
            f.write(data)
        call('Browser.close')
    except (OSError, ValueError, KeyError, StopIteration, RuntimeError, TimeoutError, EOFError):
        pass
    finally:
        for fd in (to_w, from_r):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    return os.path.isfile(out)


def process_commands(run=subprocess.run):
    """ps -axo pid=,command= の行を [(pid, コマンドの行)] にする"""
    try:
        lines = run(['ps', '-axo', 'pid=,command='], capture_output=True, text=True, timeout=30).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in lines:
        pid, _, command = line.strip().partition(' ')
        if pid:
            out.append((pid, command.strip()))
    return out


def process_environ(run, pid):
    """ps eww (BSD の ps の、環境変数を付けて全部出す形) でプロセスのコマンドの行と環境変数を読む"""
    try:
        return run(['ps', 'eww', '-o', 'command=', '-p', str(pid)], capture_output=True, text=True, timeout=30).stdout or ''
    except (OSError, subprocess.SubprocessError):
        return ''



# ---- Docker の出力の読み方 (インターフェース machine.container_ps_rows・container_stats_rows) ----
_SIZE_UNITS = {'B': 1, 'KB': 1000, 'KIB': 1024, 'MB': 1000 ** 2, 'MIB': 1024 ** 2, 'GB': 1000 ** 3, 'GIB': 1024 ** 3, 'TB': 1000 ** 4, 'TIB': 1024 ** 4}


def parse_size(s):
    """docker stats の大きさ (例 1.5GiB・512MiB・20kB) をバイトに。読めなければ 0"""
    m = re.match(r'\s*([\d.]+)\s*([A-Za-z]+)', s or '')
    if not m:
        return 0
    return int(float(m.group(1)) * _SIZE_UNITS.get(m.group(2).upper(), 1))


def container_ps_rows(out):
    """docker ps の「名前\tcompose project\t worktree \tPorts」(Ports は 0.0.0.0:8080->80/tcp, …) をインターフェースの一般の形に"""
    rows = []
    for line in str(out or '').splitlines():
        parts = line.split('\t')
        if len(parts) < 4:
            continue
        rows.append({'name': parts[0], 'group': parts[1], 'working_dir': parts[2], 'ports': [int(p) for p in re.findall(r':(\d+)->', parts[3])]})
    return rows


def container_stats_rows(out):
    """docker stats の「名前\t使用量 / 上限」を [(名前, 使用量のバイト数)] に"""
    rows = []
    for line in str(out or '').splitlines():
        name, _, usage = line.partition('\t')
        rows.append((name, parse_size(usage.split('/')[0])))
    return rows


def app_path(name):
    """アプリのバンドル /Applications/<名前>.app の中の実行ファイル"""
    return f'/Applications/{name}.app/Contents/MacOS/{name}'


def app_support_dir(name):
    """アプリの設定とデータのフォルダ ~/Library/Application Support/<名前>"""
    return f'~/Library/Application Support/{name}'


def process_cwd(pid):
    """lsof でプロセス pid の作業ディレクトリを読む。読めなければ None"""
    try:
        r = subprocess.run(['lsof', '-a', '-p', str(int(pid)), '-d', 'cwd', '-Fn'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return next((line[1:] for line in r.stdout.splitlines() if line.startswith('n')), None)


def _etime_s(text):
    """ps の経過時間 [[日-]時:]分:秒 を秒にする"""
    days, _, rest = text.rpartition('-')
    secs = 0
    for n in [int(x) for x in rest.split(':') if x.isdigit()]:
        secs = secs * 60 + n
    return secs + int(days or 0) * 86400


def process_ages(run=subprocess.run):
    """ps -axo etime=,command= の行を [(動いている秒, コマンドの行)] にする (インターフェース machine.process_ages)"""
    try:
        r = run(['ps', '-axo', 'etime=,command='], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in r.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2:
            out.append((_etime_s(parts[0]), parts[1]))
    return out


def process_started_s(pid, run=subprocess.run):
    """ps -o lstart= の起動の時刻を秒にする (インターフェース machine.process_started_s)。読めなければ None"""
    import time
    try:
        st = run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True, timeout=20).stdout.strip()
        return time.mktime(time.strptime(st, '%a %b %d %H:%M:%S %Y')) if st else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def release_free_memory():
    """メモリの割り当ての仕組み (libmalloc) が使い終わった後もローカルに溜める空きの塊を、OS へ返す (malloc_zone_pressure_relief)。
    返さないと、毎分大きなファイルを読み直す常駐の処理が、OS がメモリの逼迫を通知するまで (見えた範囲で約 30 分) 空きの塊を
    溜め続け、その分がスワップに出る (窓口の監視と画面で、生きているデータの何倍もの量まで)"""
    import ctypes
    lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    lib.malloc_zone_pressure_relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.malloc_zone_pressure_relief.restype = ctypes.c_size_t
    return lib.malloc_zone_pressure_relief(None, 0)


def _agents_plist(label):
    import os
    return os.path.join(os.path.expanduser('~/Library/LaunchAgents'), f'{label}.plist')


def schedule_daily(label, argv, hour, minute, log, run=subprocess.run):
    """launchd の StartCalendarInterval で毎日 hour:minute に流す (眠っていて過ぎた分は、起きた後に launchd が 1 回流す)。
    ~/Library/LaunchAgents/<label>.plist に書き、前のものを外してから載せる。PATH と HOME は今のものを渡す"""
    import os
    import plistlib
    path = _agents_plist(label)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        plistlib.dump({'Label': label, 'ProgramArguments': list(argv),
                       'StartCalendarInterval': {'Hour': int(hour), 'Minute': int(minute)},
                       'EnvironmentVariables': {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': os.path.expanduser('~')},
                       'StandardOutPath': log, 'StandardErrorPath': log, 'RunAtLoad': False}, f)
    gui = f'gui/{os.getuid()}'
    run(['launchctl', 'bootout', f'{gui}/{label}'], capture_output=True)
    r = run(['launchctl', 'bootstrap', gui, path], capture_output=True)
    if r.returncode != 0:
        r = run(['launchctl', 'load', '-w', path], capture_output=True)
    return path if r.returncode == 0 else None


def unschedule_daily(label, run=subprocess.run):
    """launchd から外し、plist を消す。plist が無ければ False"""
    import os
    path = _agents_plist(label)
    run(['launchctl', 'bootout', f'gui/{os.getuid()}/{label}'], capture_output=True)
    if not os.path.exists(path):
        return False
    os.remove(path)
    return True
