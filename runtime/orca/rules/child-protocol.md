# 実行環境の決まり (Orca): child-protocol.md

## 取り決め (依頼の本文の先頭に付ける)
取り決めの inbox の種類の呼び名を、渡すときに Orca の種類の名前で埋める。
- 「質問」(答えを待って窓口へ送るもの) は `question` (README の「窓口に聞く (question)」)
- 「区切りの通知」(窓口へ区切りを通知するもの) は `status` (README の「区切りを送る (status)」)

## 窓口へ送る本文は --body-file で渡す
- `orca orchestration send` と `reply` の本文は、ファイルに書いて `--body-file <絶対パス>` で渡す (相対のパスはフックが本文を読めない)。`--body "<長い本文>"` は、改行や引用符を含むと空で届くことがある (担当の振り返り)。送った後はファイルを消す
