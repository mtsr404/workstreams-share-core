# 実行環境のアダプター (シェル用): Orca。コアの layers.sh が読む。値は layer.json と揃える
RUNTIME_CLI="${ORCA_CLI_COMMAND:-orca}"
RUNTIME_APP="${COORD_TOOL_ORCA_APP:-}"   # 本体の場所 (環境変数 COORD_TOOL_ORCA_APP。空なら窓口の .py が PC のアダプターの既定のフォルダを使う)
RUNTIME_SESSION_ENV="ORCA_AGENT_SESSION_ID"   # 担当・窓口のセッションの id が入る環境変数
runtime_run_current() { "$RUNTIME_CLI" orchestration run-current --json; }
runtime_run_create() { "$RUNTIME_CLI" orchestration run-create --objective "$1" --json; }
# このセッションが窓口の Run の id (無ければ何も出さない)
runtime_run_current_id() {
  runtime_run_current 2>/dev/null | "${PY:-python3}" -c 'import json,sys
try: print((json.load(sys.stdin).get("result") or {}).get("run", {}).get("id") or "")
except Exception: print("")'
}
# Run を作り、その id を出す
runtime_run_create_id() {
  runtime_run_create "$1" | "${PY:-python3}" -c 'import json,sys; d=json.load(sys.stdin); r=d.get("result",d); print(r.get("runId") or r.get("run",{}).get("id") or r.get("id"))'
}
# このセッションがもう Run (Orca の inbox の単位) の窓口なら、新しい Run を作ると run-create がセッションの Run を付け替え、前の Run の inbox が読めなくなる。
# そのときの理由を 1 行で出す (コアの new-coord.sh が --rebind の無いときに止め、別のセッションで流すか --rebind を付けるよう続ける)
runtime_rebind_refusal() {
  local cur; cur="$(runtime_run_current_id 2>/dev/null || true)"
  [ -n "$cur" ] && echo "このセッションはもう Run $cur の窓口。新しい Run を作るとそちらの受信箱が読めなくなる"
  return 0
}
