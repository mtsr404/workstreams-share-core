# PC のアダプター (シェル用): macOS の常駐の仕組み launchd に、restart.sh の server・sync (とレイヤーが足す常駐) を載せる。
# restart.sh が読み、service_launch・service_unlaunch・service_forget を使う。このアダプターが無ければ restart.sh は nohup で再開させる。
#
# nohup で再開させると実行環境の入れ直し・セッションの終わりで SIGTERM を受けて落ち、気づくまでダッシュボードが止まる。
# launchd に載せて常駐させる。launchctl submit で載せた仕事は launchd のメモリにだけあり、Mac の再起動で消える
# (再起動の後、窓口が再開させるまで server・sync とも止まる)。~/Library/LaunchAgents に plist を書き、
# RunAtLoad (ログインで起動) と KeepAlive (落ちたら再起動する) を付けて bootstrap する。止めるときは bootout (plist は残す)。
# run を終えたら restart.sh off で止めて plist を消す
# 使う値 (restart.sh が決める): RUN_ID・PY・RUNTIME_SESSION_ENV
SERVICE_FORGET_NOTE='ログインで立ち上げる設定 (~/Library/LaunchAgents の plist)'
AGENTS_DIR="${COORD_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
GUI="gui/$(id -u)"
MACOS_IMPL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"  # impl.d/ の道の元 (読み込まれた後の関数の中では BASH_SOURCE が替わる)
label_of() { echo "local.coord.$RUN_ID.$1"; }
plist_of() { echo "$AGENTS_DIR/$(label_of "$1").plist"; }
write_plist() { # <name> <cwd> <log> <script> [args...]
  local name="$1" cwd="$2" log="$3"; shift 3
  mkdir -p "$AGENTS_DIR"
  "$PY" "$MACOS_IMPL_DIR/impl.d/write_plist.py" "$(plist_of "$name")" "$(label_of "$name")" "$cwd" "$log" "$PY" "$RUNTIME_SESSION_ENV=${!RUNTIME_SESSION_ENV:-}" "$PATH" "$HOME" "$@"
}
service_launch() { # <name> <cwd> <log> <script> [args...]。再開させた pid を出す
  local name="$1"
  local label; label="$(label_of "$name")"
  launchctl bootout "$GUI/$label" 2>/dev/null; launchctl remove "$label" 2>/dev/null; sleep 0.5  # submit で載せた前の形も外す
  write_plist "$@"
  launchctl bootstrap "$GUI" "$(plist_of "$name")" 2>/dev/null || launchctl load -w "$(plist_of "$name")" 2>/dev/null
  local pid=""
  for _ in $(seq 1 20); do
    pid="$(launchctl list "$label" 2>/dev/null | awk -F'= ' '/"PID"/{gsub(/;/,"",$2);print $2}')"
    [ -n "$pid" ] && break; sleep 0.25
  done
  echo "$pid"
}
service_update() { write_plist "$@"; }  # 動いている物には触らず、次に立ち上がる時の設定だけを書く
service_unlaunch() { local label; label="$(label_of "$1")"; launchctl bootout "$GUI/$label" 2>/dev/null; launchctl remove "$label" 2>/dev/null; true; }
service_forget() { service_unlaunch "$1"; rm -f "$(plist_of "$1")"; }
