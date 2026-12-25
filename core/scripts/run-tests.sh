#!/bin/bash
# 窓口のスクリプトの試しを、本物のホームの記録 (登録簿・PC 全体の記録など) を書き換えずに流す。
# HOME を一時フォルダに替え、読むだけのフォルダ (レイヤーの値 test_home_links: ホームからの道の並び) は本物へのリンクで見せる。
# コピーの試しが本物のホームの記録を書き換えると、動いている窓口の振る舞いが変わる。
# usage: scripts/run-tests.sh [unittest の引数...]
set -euo pipefail
REAL_HOME="$HOME"
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/owned-tmp.sh"; owned_tmp; TMP_HOME="$OWNED_TMP"
trap 'rm -rf "$TMP_HOME"' EXIT
links="$(cd "$HERE/coord-template" && python3 -c 'import layers; print("\n".join(str(x) for x in layers.value("test_home_links", []) or []))')"
while IFS= read -r rel; do
  [ -n "$rel" ] && [ -e "$REAL_HOME/$rel" ] || continue
  mkdir -p "$TMP_HOME/$(dirname "$rel")"
  ln -s "$REAL_HOME/$rel" "$TMP_HOME/$rel"
done < <(printf '%s\n' "$links")
cd "$HERE"
HOME="$TMP_HOME" python3 -m unittest discover -s tests "$@"
