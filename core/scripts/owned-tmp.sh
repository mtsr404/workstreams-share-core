# 一時フォルダを作って OWNED_TMP に入れる (source して owned_tmp を呼ぶ)。消すのは呼んだ側の trap。
# 強制終了では trap が動かないので、作る前に、作ったプロセスがもう居ない物を消す。名前と決まりは coord-template/own_tmp.py と同じ
# (.keep を置いたフォルダは、落ちた回の記録として 2 日残す)
owned_tmp() {
  local top="${TMPDIR:-/tmp}" d pid
  top="${top%/}"
  for d in "$top"/ws-tmp-*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    pid="${d##*/ws-tmp-}"; pid="${pid%%-*}"
    case "$pid" in ''|*[!0-9]*) continue ;; esac
    if ps -p "$pid" >/dev/null 2>&1; then continue; fi
    if [ -e "$d/.keep" ] && [ -z "$(find "$d/.keep" -mtime +1)" ]; then continue; fi
    rm -rf "$d"
  done
  OWNED_TMP="$(mktemp -d "$top/ws-tmp-$$-XXXXXX")"
}
