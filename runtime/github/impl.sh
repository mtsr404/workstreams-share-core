# コードホストのアダプター (シェル用): GitHub。PR のチェックは gh で待つ。scripts/coord-ci-watch が読む
# codehost_checks_watch <PR 番号> [引数]: 落ちた時点か全部終わった時点で終わる。終わりの値はコマンドのまま
codehost_checks_watch() { local pr="$1"; shift; gh pr checks "$pr" --watch --fail-fast "$@"; }
# codehost_checks <PR 番号> [引数]: 今のチェックの結果を出す
codehost_checks() { local pr="$1"; shift; gh pr checks "$pr" "$@"; }
