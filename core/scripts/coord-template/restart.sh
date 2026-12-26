#!/bin/bash
# ダッシュボードの server.py と sync_live.py (と、レイヤーが足す常駐 COORD_LAYER_SERVICES) を止めて再起動する。usage: restart.sh [all|server|sync|<常駐の名前>|off]
# off は窓口を閉じるとき: 止めて、常駐の仕組みに残した起動の設定も消す
# pkill -f は使わない (同じ文字列を含む別のシェルまで止める)。pidfile か、ポートで待ち受けている pid だけを止める。
# ポート・プロセスの作業ディレクトリは PC のインターフェース (machine.py) で読む (アダプターが無ければ pidfile だけで止める)
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
DASH="$HERE/dashboard"
WHICH="${1:-all}"
. "$HERE/layers.sh"  # レイヤーのシェル (python の場所・実行環境・常駐の仕組み)
PY0="$(coord_python)"
# セッションの id が入る環境変数の名前はインターフェース runtime.session_env の 1 か所で決める (実行環境のアダプターの SESSION_ENV。シェルの側で持たない)
RUNTIME_SESSION_ENV="$("$PY0" -c "import sys; sys.path.insert(0, sys.argv[1]); import runtime; print(runtime.session_env())" "$HERE")"
export RUNTIME_SESSION_ENV
# config の port。0 か無ければ OS が空きのポートを選び、server.py が待ち受けた番号を dashboard/server.port に書く (試しの窓口が使う)
PORT="$("$PY0" -c "import json;print(json.load(open('$HERE/config.json')).get('port') or 0)")"
# 今待ち受けている番号: config の port。0 なら server.port の番号 (無ければ空)
live_port() { if [ "$PORT" != 0 ]; then echo "$PORT"; else cat "$DASH/server.port" 2>/dev/null; fi; }
# python のエントリーポイントのシェルスクリプトを挟まず、実体の python を直接起動する
PY="$("$PY0" -c 'import sys; print(sys.executable)')"
# server と sync_live が実行環境に送る通知は、起動したシェルのセッションを送り主にする。窓口でないセッション
# (監査役の担当など) から起動すると、窓口への通知の返事がそのセッションに届く (窓口の答えの通知が監査役から出る)。
# 登録簿の窓口のセッションに揃えてから起動する
RUN_ID="$("$PY0" -c "import json;print(json.load(open('$HERE/config.json'))['run_id'])")"
COORD_SESSION="$("$PY0" -c "import json,sys;sys.path.insert(0,'$HERE');import layers;print((json.load(open(layers.registry_path('$RUN_ID'))).get('coordinator_session') or ''))" 2>/dev/null)"
if [ -n "$COORD_SESSION" ]; then
  export "$RUNTIME_SESSION_ENV=$COORD_SESSION"
else
  echo "警告: 登録簿に窓口のセッションが無い。このシェルのセッション (${!RUNTIME_SESSION_ENV:-なし}) が通知の送り主になる" >&2
fi

# pid が想定のスクリプトを動かしている python であるときだけ止める (pid の使い回しで別のプロセスを殺さない)
stop_pid() { # <pid> <script>
  local pid="$1" script="$2" cmd
  cmd="$(ps -o command= -p "$pid" 2>/dev/null)" || return 0
  case "$cmd" in
    *python*" $script"*|*python*"/$script"*) ;;
    *) echo "pid $pid は $script ではない ($cmd)。止めない"; return 0 ;;
  esac
  kill "$pid" 2>/dev/null
  for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || { echo "止めた: $script (pid $pid)"; return 0; }; sleep 0.25; done
  kill -9 "$pid" 2>/dev/null; echo "強制終了: $script (pid $pid)"
}


# 常駐の仕組みへの載せ方は PC のアダプターのシェルが持つ (service_launch・service_unlaunch・service_forget。layers.sh で読んだ)。
# アダプターが無ければ nohup で起動する (落ちても常駐の仕組みが再起動しないので、監視 sync_live.py と server.py が互いを再起動する)
if ! type service_launch >/dev/null 2>&1; then
  service_launch() { # <name> <cwd> <log> <script> [args...]。起動した pid を出す
    local cwd="$2" log="$3"; shift 3
    # & は nohup だけに付ける (cd && nohup … & だと、裏の子シェルが呼び出し元の標準エラーを握ったまま残り、呼び出し元が終わらない)
    ( cd "$cwd" || exit 1; nohup "$PY" "$@" >>"$log" 2>&1 </dev/null & echo $! )
  }
  service_unlaunch() { true; }
  service_forget() { true; }
fi
launch() { # <name> <cwd> <log> <script> [args...]
  # restart.sh が起動したことを示すファイル (launch-intent-<名前>)。起動したプロセスが消す。このファイルの無い起動は落ちたのを常駐の仕組みが再起動したもの (と、ログインの後の起動)。窓口へ PROC-CRASHED が出る (coord_common.note_boot)
  local name="$1"
  date +%s >"$DASH/launch-intent-$name"
  service_launch "$@"
}
unlaunch() { service_unlaunch "$1"; }
machine_py() { # <python の式> [引数...]。PC のインターフェース machine を読んで式の値を 1 行ずつ出す (sys.argv[1:] が引数)
  "$PY0" -c "import sys; sys.path.insert(0, '$HERE'); import machine; print('\n'.join(str(x) for x in ($1)))" "${@:2}" 2>/dev/null
}
forget() { service_forget "$1"; }

stop_server() {
  unlaunch server; sleep 0.5
  local pids port; port="$(live_port)"
  pids="$( { cat "$DASH/server.pid" 2>/dev/null; echo; [ -n "$port" ] && machine_py 'machine.listen_pids(int(sys.argv[1]))' "$port"; } | sort -u | grep -E '^[0-9]+$')"
  for p in $pids; do stop_pid "$p" server.py; done
  rm -f "$DASH/server.pid" "$DASH/server.port"
}

stop_sync() {
  unlaunch sync; sleep 0.5
  local pids p
  pids="$(cat "$DASH/sync_live.pid" 2>/dev/null | grep -E '^[0-9]+$')"
  if [ -z "$pids" ]; then
    # 前の版の窓口との互換 (前の版は pidfile を書かずに起動した): 作業ディレクトリがこのフォルダで python sync_live.py を動かしている pid だけ
    pids="$(machine_py '[p for p, c in machine.process_commands(__import__("subprocess").run) if len(c.split()) == 2 and "python" in c.split()[0] and c.split()[1].split("/")[-1] == "sync_live.py" and machine.process_cwd(p) == sys.argv[1]]' "$HERE")"
  fi
  for p in $pids; do stop_pid "$p" sync_live.py; done
  rm -f "$DASH/sync_live.pid"
}

start_server() {
  # サブシェル ( ... & ) で起動すると、そのサブシェルが python を待ったまま残り、呼び出し元のパイプを握り続ける
  # (呼び出し元の coord.py resume が終わらない)。cd してこのシェルから直接起動し、標準入出力は全部ファイルへ向ける
  cd "$DASH" || return 1
  rm -f "$DASH/server.port"  # port が 0 のとき、前の起動の番号を読まない
  launch server "$DASH" "$DASH/server.log" server.py "$PORT" >"$DASH/server.pid"; cd "$HERE" || return 1
  local port
  for _ in $(seq 1 40); do
    port="$(live_port)"
    [ -n "$port" ] || { code=000; sleep 0.25; continue; }  # port が 0 なら、server.py が番号を書くまで待つ
    # 応答の番号は Python の標準のライブラリで読む (curl を要るものにしない)。つながらなければ 000
    code="$("$PY0" -c "import sys, urllib.request as u
try: print(u.urlopen('http://127.0.0.1:$port/api/state', timeout=2).status)
except Exception as e: print(getattr(e, 'code', '000'))" 2>/dev/null)"
    [ "$code" = 200 ] && { echo "起動した: server.py (pid $(cat "$DASH/server.pid"), /api/state 200$([ "$PORT" = 0 ] && echo "、port $port"))"; return 0; }
    sleep 0.25
  done
  echo "server.py が 10 秒で 200 を返さない ($code)。$DASH/server.log を見る"; return 1
}

# 動いている server.py に、同じプロセスのまま新しいコードで始め直させる。待ち受けを閉じないので、間に押した物が断られない。
# できなければ (動いていない・入れ替われない前の版・新しいコードが読み込めない) 失敗を返す
swap_server() {
  local pid cmd before now
  pid="$(cat "$DASH/server.pid" 2>/dev/null)"
  before="$(swap_ready "$pid")"
  [ -n "$pid" ] && [ -n "$before" ] || return 1
  cmd="$(ps -o command= -p "$pid" 2>/dev/null)"
  case "$cmd" in *python*" server.py"*|*python*"/server.py"*) ;; *) return 1 ;; esac
  ( cd "$DASH" && "$PY" server.py --check ) >"$DASH/server-check.log" 2>&1 || { echo "新しい server.py が読み込めない。$DASH/server-check.log を見る"; return 2; }
  "$PY0" -c 'import json,os,sys; n=sys.argv[3]; json.dump({"py": sys.argv[2], "env": {n: os.environ.get(n, "")}}, open(sys.argv[1], "w"))' "$DASH/server-swap.json" "$PY" "$RUNTIME_SESSION_ENV" || return 1
  # 次のログインで立ち上がる設定も、今の値に書き直す (アダプターが持てば)
  type service_update >/dev/null 2>&1 && service_update server "$DASH" "$DASH/server.log" server.py "$PORT"
  date +%s >"$DASH/launch-intent-server"
  kill -USR2 "$pid" 2>/dev/null || return 1
  for _ in $(seq 1 160); do  # 通知を終えるまで 15 秒、受け取った要求を終えるまで 4 秒、始め直し
    now="$(swap_ready "$pid")"
    [ -n "$now" ] && [ "$now" != "$before" ] && { echo "入れ替えた: server.py (pid $pid のまま)"; return 0; }
    kill -0 "$pid" 2>/dev/null || return 1
    sleep 0.25
  done
  return 1
}
swap_ready() { # <pid> → そのサーバーの用意ができた時刻 (入れ替われる版だけが書く)
  "$PY0" -c 'import json,sys; r=json.load(open(sys.argv[1])); print(r["at"] if str(r["pid"]) == sys.argv[2] else "")' "$DASH/server.swap" "$1" 2>/dev/null
}
renew_server() {
  local rc=0
  swap_server || rc=$?
  [ $rc = 0 ] && return 0
  [ $rc = 2 ] && return 1  # 新しいコードが壊れている。前の版を動かしたままにする
  stop_server; start_server
}

start_sync() {
  cd "$HERE" || return 1
  launch sync "$HERE" "$DASH/sync_live.log" sync_live.py >"$DASH/sync_live.pid"
  sleep 1
  if kill -0 "$(cat "$DASH/sync_live.pid")" 2>/dev/null; then echo "起動した: sync_live.py (pid $(cat "$DASH/sync_live.pid"))"
  else echo "sync_live.py がすぐ落ちた。$DASH/sync_live.log を見る"; return 1; fi
}

# レイヤーが足す常駐 (COORD_LAYER_SERVICES の <名前>:<スクリプト>:<用意ができたことを示すファイル>:<引数>)。
# スクリプトと用意のファイルがある窓口だけで起動する。無ければ何も起動しない (コアだけの窓口は server と sync だけで動く)
layer_service() { # <名前> → 「スクリプト 用意のファイル 引数」を出す。無ければ失敗
  local e n rest
  for e in $COORD_LAYER_SERVICES; do
    n="${e%%:*}"; rest="${e#*:}"
    [ "$n" = "$1" ] && { echo "$rest" | tr ':' ' '; return 0; }
  done
  return 1
}
layer_service_names() { local e; for e in $COORD_LAYER_SERVICES; do echo "${e%%:*}"; done; }

stop_layer_service() { # <名前>
  local name="$1" spec script p
  spec="$(layer_service "$name")" || return 0
  script="$(echo "$spec" | awk '{print $1}')"
  unlaunch "$name"; sleep 0.5
  p="$(cat "$DASH/$name.pid" 2>/dev/null | grep -E '^[0-9]+$')"
  [ -n "$p" ] && stop_pid "$p" "$(basename "$script")"
  rm -f "$DASH/$name.pid"
}

start_layer_service() { # <名前>
  local name="$1" spec script ready args
  spec="$(layer_service "$name")" || return 0
  read -r script ready args < <(printf '%s\n' "$spec")  # <<< は bash 3.2 で /tmp に一時ファイルを作り、書ける所を限った囲いで落ちる
  [ -f "$HERE/$script" ] && [ -f "$HERE/$ready" ] || return 0
  cd "$HERE" || return 1
  # shellcheck disable=SC2086
  launch "$name" "$HERE" "$DASH/$name.log" "$script" $args >"$DASH/$name.pid"
  sleep 1
  if kill -0 "$(cat "$DASH/$name.pid")" 2>/dev/null; then echo "起動した: $name ($script, pid $(cat "$DASH/$name.pid"))"
  else echo "$name がすぐ落ちた。$DASH/$name.log を見る"; return 1; fi
}

stop_layer_services() { local n; for n in $(layer_service_names); do stop_layer_service "$n"; done; }
start_layer_services() { local n rc=0; for n in $(layer_service_names); do start_layer_service "$n" || rc=1; done; return $rc; }

# update-coord.sh がテンプレートから無くなったファイルを .coord-gone に書く。全部を止めた後に記録へ移す
# (止める前に移すと、動いている古いプロセスが呼んで失敗する)
retire_gone() {
  [ -f "$HERE/.coord-gone" ] || return 0
  local backup; backup="$(head -1 "$HERE/.coord-gone")"; mkdir -p "$backup"
  tail -n +2 "$HERE/.coord-gone" | while read -r f; do [ -n "$f" ] && [ -e "$HERE/$f" ] && mv "$HERE/$f" "$backup/$f"; done
  rm -f "$HERE/.coord-gone"
}

rc=0
case "$WHICH" in
  all) stop_sync; stop_layer_services; renew_server || rc=1; retire_gone; start_sync || rc=1; start_layer_services || rc=1 ;;
  server) renew_server || rc=1 ;;
  sync) stop_sync; start_sync || rc=1 ;;
  off) stop_server; stop_sync; stop_layer_services; for n in server sync $(layer_service_names); do forget "$n"; done; echo "止めて、${SERVICE_FORGET_NOTE:-起動の設定}も消した" ;;
  *)
    if layer_service "$WHICH" >/dev/null; then stop_layer_service "$WHICH"; start_layer_service "$WHICH" || rc=1
    else echo "usage: restart.sh [all|server|sync|$(layer_service_names | tr '\n' '|')off]"; exit 2; fi ;;
esac
exit $rc
