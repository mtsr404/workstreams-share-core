# レイヤーのシェルを読むインターフェース (シェル用)。. で読むと、組み立てたフォルダの layers/<種類>/*.sh を種類の順に読む。
# どの種類も無くてよい。無ければ下の既定のまま動く。
#
# レイヤーのシェルが決められるもの (どれも省ける):
#   COORD_PYTHON              この PC で使う python (無ければ python3)
#   RUNTIME_CLI・RUNTIME_APP  実行環境の CLI と本体の場所 (既定は空)
#   runtime_run_create_id <目的>  窓口の inbox を作り、その id (run_id) を出す (既定: 実行環境が無いので、この PC だけの id local-<時刻> を出す)
#   runtime_rebind_refusal    このセッションで新しい窓口を作ると前の窓口の inbox が読めなくなるなら、その理由と戻し方を 1 行で出す (new-coord.sh が止める。既定: 何も出さない)
#   service_launch・service_unlaunch・service_forget  常駐の仕組みへの載せ方 (restart.sh。既定は nohup)
#   SERVICE_FORGET_NOTE       restart.sh off が消す起動の設定の呼び名
#   COORD_LAYER_SERVICES      レイヤーが足す常駐 (空白区切りの <名前>:<スクリプト>:<用意ができたことを示すファイル>:<引数>。パスは窓口のフォルダから)
#   codehost_checks_watch・codehost_checks  PR のチェックを待つ・出す (coord-ci-watch)
# レイヤーのフォルダは layers.py と同じ (環境変数 COORD_LAYERS_DIR が先。試験で試しのレイヤーを差すとき)
COORD_LAYERS_SH_DIR="${COORD_LAYERS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/layers}"
RUNTIME_CLI=""
RUNTIME_APP=""
COORD_LAYER_SERVICES=""
runtime_rebind_refusal() { :; }
runtime_run_create_id() { echo "local-$(date +%Y%m%d%H%M%S)"; }
for _kind in runtime machine codehost agent project personal; do
  for _f in "$COORD_LAYERS_SH_DIR/$_kind"/*.sh; do
    # shellcheck source=/dev/null
    [ -f "$_f" ] && . "$_f"
  done
done
unset _kind _f
# この PC で使う python を出す (レイヤーの COORD_PYTHON が動かなければ python3)
coord_python() { if [ -n "${COORD_PYTHON:-}" ] && [ -x "$COORD_PYTHON" ]; then echo "$COORD_PYTHON"; else echo python3; fi; }
