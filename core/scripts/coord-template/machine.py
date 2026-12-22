"""この PC へのインターフェース: 常駐の仕組み・PC の起動時刻・ブラウザで開く・ファイルを見せる・コンテナ。

コアは PC の仕組み (OS の常駐の仕組み・コンテナの仕組み・ブラウザ・ファイルの一覧の画面) を直接呼ばず、ここを通す。
PC ごとのやり方は PC のアダプター (layers/machine/impl.py) が持つ。アダプターが無ければ一般の形で動く
(常駐の仕組みとコンテナは無いものとして扱い、URL は既定のブラウザで開く)。

アダプターの形 (どれも省ける。省いたものは下の既定になる):
- 定数: WORDS (呼び名。キーは word の docstring)・OS_SCHEMES・ABS_PATH_ROOTS・KIND_ALIASES・LEGACY (前のバージョンとの互換)
- 関数: service_pid・service_last_exit・boot_time_s・open_url・reveal・open_file・container_cmd・container_ps_rows・container_stats_rows・
  listen_pids・process_cwd・app_path・copy_to_clipboard・pdf_to_png・screenshot・process_commands・process_environ・process_ages・process_started_s・launched_by_service・app_support_dir・release_free_memory・schedule_daily・unschedule_daily
  (このファイルの同じ名前の関数の形。何を渡し何が返るかは各関数の docstring)
- シェルのアダプター (layers/machine/*.sh。restart.sh が読む): service_launch・service_unlaunch・service_forget・SERVICE_FORGET_NOTE
"""
import layers

# 画面と文に出す仕組みの呼び名の既定。アダプターの WORDS で PC の仕組みの名前に変わる (キーは word の docstring)
WORDS = {'machine': 'PC', 'container': 'コンテナ', 'container_app': 'コンテナの仕組み', 'browser': 'ブラウザ',
         'file_manager': 'ファイルの一覧', 'service_manager': '常駐の仕組み', 'phone': 'スマホ',
         'secret_store': '秘密の保存先', 'process_list': 'プロセスの一覧',
         'disk_full': 'ファイルの書き込みが止まり、全部の worktree が止まります',
         'container_group': 'まとまり', 'container_alert': 'container', 'container_tidy': 'コンテナの整理',
         'service_boot_when': ''}


def _pc():
    return layers.impl('machine')


def _call(name, *args, default=None, **kw):
    pc = _pc()
    fn = getattr(pc, name, None) if pc else None
    return fn(*args, **kw) if fn else default


def word(key):
    """画面と文に出す仕組みの呼び名。アダプターの WORDS に無ければ一般の呼び名。key:
    machine・container・container_app (コンテナの仕組みの本体)・browser・file_manager・service_manager・phone・
    secret_store (キー・パスワードを入れておく PC の仕組み)・process_list (重いプロセスを見る手段。通知の文に書く)・
    disk_full (PC の空きが無くなったときに起きること。通知の文に書く)・
    container_group (一緒に起動し一緒に止めるコンテナのまとまり。夜の整理の結果の文)・
    container_alert (コンテナが応答しないときの通知の名前。件名 <大文字>-DOWN と、PC 全体の通知の記録のキーの頭)・
    container_tidy (夜の整理でコンテナを止める段階の呼び名。担当への依頼の文)・
    service_boot_when (PC の起動の後に常駐の仕組みがサーバーを立ち上げるきっかけ。再起動の通知の文で service_manager の前に置く。既定は空)
    レイヤーの値 machine_words ({key: 言い方}) があればそれが勝つ (製品の開発の環境で起きることなど、PC のアダプターが知らない言い方)"""
    over = layers.value('machine_words') or {}
    if over.get(key):
        return over[key]
    pc = _pc()
    return (getattr(pc, 'WORDS', {}) or {}).get(key) or WORDS.get(key, key)


# --- 常駐の仕組み (restart.sh が載せたサーバーと監視) ---

def service_pid(cfg, name):
    """常駐の仕組みに載せた <name> の今の pid。載っていない・読めない・仕組みが無ければ None"""
    return _call('service_pid', cfg, name)


def service_last_exit(cfg, name):
    """常駐の仕組みが覚えている <name> の終わりの値。読めなければ None"""
    return _call('service_last_exit', cfg, name)


def boot_time_s(run=None):
    """PC が起動した時刻 (秒)。読めなければ None"""
    return _call('boot_time_s', run) if run else _call('boot_time_s')


# --- 開く・見せる ---

def open_url(url, profile=None):
    """URL をブラウザで開く (アダプターがあれば本人がログインしているブラウザのプロフィールで)。(できたか, 失敗の文)"""
    pc = _pc()
    if pc and hasattr(pc, 'open_url'):
        return pc.open_url(url, profile)
    import webbrowser
    try:
        return bool(webbrowser.open(url)), ''
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def reveal(path):
    """ファイルを選んだ状態でファイルの一覧の画面に出す。(できたか, 失敗の文)"""
    return _call('reveal', path, default=(False, 'この PC ではファイルの一覧の画面に出せない'))


def open_file(path):
    """ファイル (や OS の設定の画面の URL) を、その PC の既定のアプリで開く。(できたか, 失敗の文)"""
    return _call('open_file', path, default=(False, 'この PC では既定のアプリで開けない'))


def kind_of(o):
    """チケットの開く先 (open) の種類。前のバージョンとの互換: アダプターの KIND_ALIASES が、前のバージョンのチケットに残る名前を一般の名前に読み替える"""
    k = str((o or {}).get('kind') or '')
    return (getattr(_pc(), 'KIND_ALIASES', {}) or {}).get(k, k)


def kind_aliases(kind):
    """一般の種類 kind に読み替える古い名前の一覧 (画面に渡す)"""
    return [a for a, b in (getattr(_pc(), 'KIND_ALIASES', {}) or {}).items() if b == kind]


def os_schemes():
    """OS の設定の画面などを指す URL の頭。open_file で開く"""
    pc = _pc()
    return tuple(getattr(pc, 'OS_SCHEMES', ()) or ())


# --- コンテナ ---

def has_containers():
    """この PC がコンテナを使うか (アダプターが container_cmd を持つか)"""
    pc = _pc()
    return bool(pc and getattr(pc, 'container_cmd', None))


def container_cmd(kind, *args):
    """コンテナの仕組みのコマンド (argv)。kind: status (サーバーの応答)・ps (動いているコンテナ。出力は container_ps_rows が読む)・
    stats (コンテナごとのメモリの使用量。出力は container_stats_rows が読む)・mem_total (使えるメモリのバイト数)・
    stop_group・start_group (一緒に止める・起動するまとまり。args[0] はまとまりの名前)・disk。仕組みが無ければ None"""
    return _call('container_cmd', kind, *args)


def container_status(timeout):
    """コンテナの仕組みのサーバーの応答。'ok' / 'timeout' / 'down' / 'none' (この PC はコンテナを使わない)"""
    import subprocess
    cmd = container_cmd('status')
    if not cmd:
        return 'none'
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 'timeout'
    except OSError:
        return 'down'
    return 'ok' if r.returncode == 0 else 'down'


def listen_pids(port):
    """この PC で TCP の port を待ち受けているプロセスの pid の一覧 (文字列)。読めなければ・アダプターが無ければ空"""
    return list(_call('listen_pids', port, default=[]) or [])


def port_in_use(port):
    """TCP の port をこの PC で誰かが待ち受けているか。アダプターの listen_pids があればそれで見る。
    無ければローカル (127.0.0.1) でその port を開けるかを試す (開けなければ使われている)"""
    pc = _pc()
    if pc and getattr(pc, 'listen_pids', None):
        return bool(listen_pids(port))
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(('127.0.0.1', int(port)))
        except OSError:
            return True
    return False


def process_cwd(pid):
    """プロセス pid の今の作業ディレクトリ。読めない・アダプターが無ければ None"""
    return _call('process_cwd', pid)


def copy_to_clipboard(data):
    """bytes を PC のクリップボードに入れる。(できたか, 失敗の文)。アダプターが無ければ (False, 理由)"""
    return tuple(_call('copy_to_clipboard', data, default=(False, f"この {word('machine')} ではクリップボードに入れられない")))


def pdf_to_png(path, out, width, page=1):
    """PDF の page 枚目 (1 から) を幅 width の PNG にして out に書く。できたら True。アダプターが無ければ False (PDF の縮小の絵は作らない)。
    1 枚目はページの指定を渡さない (1 枚目しか絵にできないアダプターも、引数 3 つのまま使える)"""
    if page == 1:
        return bool(_call('pdf_to_png', path, out, width, default=False))
    return bool(_call('pdf_to_png', path, out, width, page, default=False))


def pdf_pages(path):
    """PDF のうち、アダプターが絵にできるページの数 (チケットの中で全ページを並べて見せる)。アダプターに無ければ、1 枚目を絵にできるなら 1、できなければ 0"""
    pc = _pc()
    if pc and getattr(pc, 'pdf_pages', None):
        return int(pc.pdf_pages(path) or 0)
    return 1 if pc and getattr(pc, 'pdf_to_png', None) else 0


def abs_path_roots():
    """文の中の絶対パスと見なす、根の直下のフォルダの名前の tuple (例 ('home', 'tmp', 'var'))。
    チケットの文に出るファイルを探すときに使う。アダプターの ABS_PATH_ROOTS が無ければ一般の ('home', 'tmp', 'var')"""
    pc = _pc()
    return tuple(getattr(pc, 'ABS_PATH_ROOTS', None) or ('home', 'tmp', 'var'))


def can_screenshot():
    """この PC で画面を撮れるか (headless のブラウザがあるか)"""
    pc = _pc()
    return bool(pc and getattr(pc, 'screenshot', None))


# --- プロセス ---

def process_commands(run):
    """この PC で動いているプロセスの [(pid の文字列, コマンドの行)]。run は subprocess.run の形。読めない・アダプターが無ければ空"""
    return list(_call('process_commands', run, default=[]) or [])


def process_environ(run, pid):
    """プロセス pid のコマンドの行と環境変数を 1 つの文にしたもの (「名前=値」が空白で並ぶ)。読めない・アダプターが無ければ空の文"""
    return str(_call('process_environ', run, pid, default='') or '')


def screenshot(url, out, width, height, profile_dir):
    """url のページを幅 width・高さ height の画面で撮り、PNG を out に書く。profile_dir はブラウザの使い捨ての設定の保存先。
    撮れたら True。撮れない・アダプターが無ければ False"""
    return bool(_call('screenshot', url, out, width, height, profile_dir, default=False))


def container_ps_rows(out):
    """container_cmd('ps') の出力 out を [{name, group, working_dir, ports}] にする (group は一緒に止める・起動するまとまりの名前、
    ports は公開ポートの番号の list)。アダプターの container_ps_rows が仕組みの出力の形を読む。
    無ければ一般の形「名前\tまとまり\t worktree \tポートの番号 (カンマ区切り)」の 1 行ずつ"""
    fn = getattr(_pc(), 'container_ps_rows', None)
    if fn:
        return list(fn(out))
    rows = []
    for line in str(out or '').splitlines():
        parts = line.split('\t')
        if len(parts) < 4:
            continue
        rows.append({'name': parts[0], 'group': parts[1], 'working_dir': parts[2],
                     'ports': [int(p) for p in parts[3].replace(' ', '').split(',') if p.isdigit()]})
    return rows


def container_stats_rows(out):
    """container_cmd('stats') の出力 out を [(コンテナの名前, 使っているメモリのバイト数)] にする。
    アダプターの container_stats_rows が仕組みの出力の形を読む。無ければ一般の形「名前\tバイト数」の 1 行ずつ"""
    fn = getattr(_pc(), 'container_stats_rows', None)
    if fn:
        return list(fn(out))
    rows = []
    for line in str(out or '').splitlines():
        name, _, size = line.partition('\t')
        rows.append((name, int(size) if size.strip().isdigit() else 0))
    return rows


def app_path(name):
    """名前 name のアプリの実行ファイルの、この PC での既定の場所 (実行環境のアダプターが、設定に本体の場所が無いときの既定に使う)。
    アダプターが無ければ空"""
    return _call('app_path', name, default='') or ''


def launched_by_service():
    """このプロセスを常駐の仕組みが起動したか。PC のアダプターは、常駐に載せたプロセスに環境変数 COORD_SERVICE_LABEL (載せた名前) を渡す
    アダプターに関数 launched_by_service があればそれに従う"""
    import os
    fn = getattr(_pc(), 'launched_by_service', None)
    if fn:
        return bool(fn())
    return bool(os.environ.get('COORD_SERVICE_LABEL'))


def process_ages(run=None):
    """この PC で動いているプロセスの [(動いている秒, コマンドの行)]。run は subprocess.run の形 (None なら subprocess.run)。
    読めない・アダプターが無ければ空 (coord_wake が担当の worktree で動くテスト・録画などを見分ける)"""
    import subprocess
    return list(_call('process_ages', run or subprocess.run, default=[]) or [])


def process_started_s(pid, run=None):
    """プロセス pid の起動の時刻 (秒)。run は subprocess.run の形 (None なら subprocess.run)。読めない・アダプターが無ければ None"""
    import subprocess
    return _call('process_started_s', pid, run or subprocess.run, default=None)


def app_support_dir(name):
    """名前 name のアプリが設定とデータを置く、この PC での既定のフォルダ (~ を含んでよい)。実行環境のアダプターが、アプリの中の
    フォルダ (例 アカウントごとの設定) を作るときの根に使う。アダプターが無ければ空"""
    return _call('app_support_dir', name, default='') or ''


def release_free_memory():
    """このプロセスが使い終わってローカルに溜めている空きのメモリを、PC へ返す。常駐して大きなファイルを読み直し続ける処理
    (監視・画面) が、1 周ごとに呼ぶ。アダプターが無い・返せない PC では何もしない。落ちても呼んだ側を止めない"""
    try:
        _call('release_free_memory')
    except Exception:  # noqa: BLE001
        pass


# --- 毎日決まった時刻に流すコマンド (tools/install.py の schedule が使う) ---

def schedule_daily(label, argv, hour, minute, log):
    """コマンド argv (並び) を毎日 hour:minute に流すよう、この PC の常駐の仕組みに載せる。PC が眠っていて時刻を過ぎたら、起きた後に 1 回流す
    (できる仕組みなら)。label は載せる仕事の名前、log は出力を書くファイル。同じ label で載せ直すと前のものを置き換える。
    載せた所 (設定のファイル) を返す。アダプターが無い・できない仕組みなら None (呼んだ側が手で載せる方法を出す)"""
    return _call('schedule_daily', label, list(argv), int(hour), int(minute), log, default=None)


def unschedule_daily(label):
    """schedule_daily で載せた label の仕事を外す。外したら True、無い・アダプターが無ければ False"""
    return bool(_call('unschedule_daily', label, default=False))
