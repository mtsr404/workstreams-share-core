#!/bin/bash
# 動いている窓口のスクリプトを、スキルのテンプレートの版に揃える。既定は差を出すだけ。state.json・answers.json・config.json の内容は変えない (--apply では config.json に child_reports と、無ければ ledger_sections・skill_dir を足す)。
# coord のフォルダの .coord-keep に書いたファイル (1 行 1 パス) は変えない。その窓口だけの機能を足した画面など。
# usage: update-coord.sh <coord のフォルダ> [--apply]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="${1:-}"; APPLY="${2:-}"
[ -f "$DIR/config.json" ] || { sed -n 2,4p "$0"; exit 2; }
# テンプレートにあるファイルを全部揃える。名前を並べて書くと、新しく足したファイルが写らず、窓口のスクリプトが読み込みで止まる
# 画面の js (dashboard/*.js) もコピーする。無いと画面が描けない
FILES="$(cd "$HERE/coord-template" && { ls *.py *.mjs *.sh dashboard/server.py dashboard/*.html dashboard/*.js 2>/dev/null || true; [ ! -d layers ] || find layers -type f; } | tr '\n' ' ')"
# 窓口に置く .py の 1 行目 (#!) は、レイヤーが決めた python にする (レイヤーのシェルの COORD_PYTHON)。比べるときは 1 行目を除く
. "$HERE/coord-template/layers.sh"
PY="$(coord_python)"
shebang_of() { [ -n "${COORD_PYTHON:-}" ] && [ -x "$COORD_PYTHON" ] && echo "#!$COORD_PYTHON" || echo "#!/usr/bin/env python3"; }
place() { # <テンプレートのファイル> <置き先>。コピーしてから内容だけを書き直す (権限はテンプレートのまま残る)
  cp -p "$1" "$2"
  if [ "${1%.py}" != "$1" ] && head -1 "$1" | grep -q '^#!'; then { shebang_of; tail -n +2 "$1"; } > "$2"; fi
}
same() { # <テンプレートのファイル> <置き先>
  if [ "${1%.py}" != "$1" ] && head -1 "$1" | grep -q '^#!'; then [ -f "$2" ] && cmp -s <(tail -n +2 "$1") <(tail -n +2 "$2")
  else cmp -s "$1" "$2"; fi
}
CHANGED=""
for f in $FILES; do
  grep -qxF "$f" "$DIR/.coord-keep" 2>/dev/null && continue
  same "$HERE/coord-template/$f" "$DIR/$f" || CHANGED="$CHANGED $f"
done
# テンプレートから無くなった .py・.mjs (レイヤーのアダプターへ移したものなど)。古いコピーが残ると、古い呼び出しのまま動きうる。
# 窓口だけで足したものは .coord-keep に書いておけば残す。--apply で記録へ移す
GONE=""
for f in $(cd "$DIR" && ls *.py *.mjs 2>/dev/null); do
  [ -e "$HERE/coord-template/$f" ] && continue
  grep -qxF "$f" "$DIR/.coord-keep" 2>/dev/null && continue
  GONE="$GONE $f"
done
[ -n "$CHANGED$GONE" ] || { echo "テンプレートと同じ"; exit 0; }
if [ "$APPLY" != "--apply" ]; then
  for f in $GONE; do echo "== $f (テンプレートに無い。--apply の後の restart.sh all で控えへ移す。残すなら .coord-keep に書く)"; done
  for f in $CHANGED; do echo "== $f (この窓口にだけある行: $(diff "$DIR/$f" "$HERE/coord-template/$f" | grep -c '^<' || true))"; done
  echo "差を diff で見て、この窓口だけの変更が無ければ --apply を付ける"
  exit 0
fi
BACKUP="$DIR/.before-update-$(date +%Y%m%d-%H%M%S)"
for f in $CHANGED; do
  mkdir -p "$BACKUP/$(dirname "$f")"
  [ -e "$DIR/$f" ] && cp -p "$DIR/$f" "$BACKUP/$f"
  mkdir -p "$DIR/$(dirname "$f")"
  place "$HERE/coord-template/$f" "$DIR/.update.tmp"
  mv "$DIR/.update.tmp" "$DIR/$f"
done
# 動いている古いプロセスが呼んでいる間は消さない。restart.sh all が止めた後に記録へ移す (.coord-gone に書いておく)
if [ -n "$GONE" ]; then mkdir -p "$BACKUP"; { echo "$BACKUP"; for f in $GONE; do echo "$f"; done; } > "$DIR/.coord-gone"; fi
CHANGED="$CHANGED$GONE"
cp -p "$DIR/config.json" "$BACKUP/config.json"
"$PY" "$HERE/update_coord_config.py" "$DIR/config.json" "$(dirname "$HERE")"
echo "揃えた:$CHANGED (控え: $BACKUP)。./restart.sh all で反映する"
# 画面 (dashboard/index.html) を替えたら、サンプルの一覧を撮って基準の画像と比べ、変わっていれば前後を並べた 1 枚を付けて窓口へ通知する。
# 止めない。撮るのに 1〜2 分かかるので裏で流す。記録は dashboard/visual-check.log
# (画面の崩れ、たとえば一覧のカードがつながった変化に、気づく所を作る)
case " $CHANGED " in
  *" dashboard/index.html "*)
    if [ -z "${COORD_VISUAL_SKIP:-}" ] && [ -f "$DIR/coord_visual.py" ]; then
      nohup "$PY" "$DIR/coord_visual.py" check "$DIR/dashboard/index.html" --notify >> "$DIR/dashboard/visual-check.log" 2>&1 &
      echo "画面が替わったので、見た目を基準と比べている (裏で 1〜2 分。差があれば窓口へ VISUAL-CHANGED、記録は dashboard/visual-check.log)"
    fi ;;
esac
