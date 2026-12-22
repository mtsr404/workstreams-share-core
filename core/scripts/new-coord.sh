#!/bin/bash
# 窓口のスクリプト (coord.py・ダッシュボード・担当の状態の自動取得) を新しい件のために用意し、実行環境に窓口の inbox (run_id で指す) を作ってダッシュボードを起動する。
# usage: new-coord.sh --dir <フォルダ> --title <ダッシュボードの見出し> --objective <取り組みの目的 1 行> [--owner-names 名前,名前] [--port N] [--worktree <窓口の worktree>] [--rebind]
#   --dir         例: <窓口の worktree>/.scratch/<件名>/coord (git に入れない場所)
#   --owner-names ダッシュボードに出さない本人の名前 (「あなた」に置き換える)。カンマ区切り
#   --port        省略時は 8790 から空いている番号
#   --worktree    省略時は今の git の最上位 (担当の worktree の突き合わせに使う)
#   --rebind      このセッションがもう別の窓口でも作る。実行環境が inbox をセッションに 1 つだけ結ぶなら、前の inbox が読めなくなる
#                 (止めるか・戻し方は実行環境のアダプターのシェルの runtime_rebind_refusal)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="" TITLE="" OBJ="" OWNERS="" PORT="" WT="" REBIND=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR="$2"; shift 2 ;; --title) TITLE="$2"; shift 2 ;; --objective) OBJ="$2"; shift 2 ;;
    --owner-names) OWNERS="$2"; shift 2 ;; --port) PORT="$2"; shift 2 ;; --worktree) WT="$2"; shift 2 ;; --rebind) REBIND=1; shift ;;
    *) echo "不明な引数: $1"; exit 2 ;;
  esac
done
[ -n "$DIR" ] && [ -n "$TITLE" ] && [ -n "$OBJ" ] || { sed -n 2,9p "$0"; exit 2; }
[ -e "$DIR/config.json" ] && { echo "$DIR/config.json がもうある。上書きしない"; exit 1; }
WT="${WT:-$(git rev-parse --show-toplevel)}"
. "$HERE/coord-template/layers.sh"  # レイヤーのシェル (python の場所・実行環境の受信箱の作り方)
PY="$(coord_python)"
RT_CLI="$( [ -n "$RUNTIME_CLI" ] && command -v "$RUNTIME_CLI" || true)"

if [ -z "$PORT" ]; then
  PORT=8790
  # ポートが使われているかは PC のインターフェース (machine.port_in_use) で見る
  while "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import machine; sys.exit(0 if machine.port_in_use(int(sys.argv[2])) else 1)' "$HERE/coord-template" "$PORT" 2>/dev/null; do PORT=$((PORT + 1)); done
fi

# このセッションが別の窓口の inbox を持っていて、作ると前のものが読めなくなるなら、実行環境のアダプターが理由を出す (出なければ作ってよい)
REFUSAL="$(runtime_rebind_refusal 2>/dev/null || true)"
if [ -n "$REFUSAL" ] && [ -z "$REBIND" ]; then
  echo "${REFUSAL}。別のセッションで流すか、承知の上なら --rebind"; exit 1
fi

mkdir -p "$DIR"
cp -R "$HERE/coord-template/." "$DIR/"
# 窓口に置いた .py の 1 行目 (#!) を、レイヤーが決めた python にする (書き直しは内容だけ。ファイルの権限は残る)
if [ -n "${COORD_PYTHON:-}" ] && [ -x "$COORD_PYTHON" ]; then
  for f in "$DIR"/*.py; do
    head -1 "$f" | grep -q '^#!' || continue
    { echo "#!$COORD_PYTHON"; tail -n +2 "$f"; } > "$f.tmp" && cat "$f.tmp" > "$f" && rm -f "$f.tmp"
  done
fi
chmod +x "$DIR/restart.sh" "$DIR/coord.py"

RUN_ID="$(runtime_run_create_id "$OBJ")"
[ -n "$RUN_ID" ] && [ "$RUN_ID" != None ] || { echo "窓口の受信箱を作れなかった"; exit 1; }

"$PY" "$HERE/new_coord_config.py" "$DIR" "$RUN_ID" "$PORT" "$TITLE" "$OWNERS" "$WT" "$RT_CLI" "$RUNTIME_APP"

# 窓口の登録簿 (<登録簿のフォルダ>/<run_id>.json。フォルダは layers.registry_dir)。担当のコマンド (coord-report など) とフックが、どの窓口の担当かを引く。
# ほかの窓口の coord-resources も、コンテナのどのまとまりがどの担当のものかを引く
"$HERE/coord-resources" register --coord-dir "$DIR" || echo "登録簿を書けなかった (ダッシュボードは起動する)。あとで coord.py resume が書き直す"
"$DIR/restart.sh" all
echo "NEW_COORD_OK dir=$DIR run=$RUN_ID url=http://localhost:$PORT/"
