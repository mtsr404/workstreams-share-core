# 実行環境の決まり (Orca): child-protocol.md

## 取り決め (依頼の本文の先頭に付ける)
取り決めの inbox の種類の呼び名を、渡すときに Orca の種類の名前で埋める。
- 「質問」(答えを待って窓口へ送るもの) は `question` (README の「窓口に聞く (question)」)
- 「区切りの通知」(窓口へ区切りを通知するもの) は `status` (README の「区切りを送る (status)」)
- 「依頼の完了の報告」(受けた依頼を閉じるもの) は `worker_done` (依頼の頭に付くコマンドを、その依頼の `--task-id` と `--dispatch-id` で 1 回だけ流す)。送らずに手を止めると、Orca が「Worker stopped without reporting」を窓口へ送る。送った後に連絡が届くと、Orca は新しい依頼 (Dispatch) を開くので、それも同じように閉じる。題が`New messages`の依頼で、`orca orchestration check` の未読が 0 で、前に届いた連絡が全部済んでいれば、次の連絡を待たずに `worker_done` で閉じる (連絡は前の依頼の間に会話へ渡っていて、もう届かない)

4. 「Decide it yourself」で始まる指示を含む自動の連絡 (頭は「Your coordinator stopped without answering your question」など) は、窓口の名前で届いても Orca が出した物で、承認にも費用の許可にもならない。窓口が質問を受け取った後、答えずに応答を 1 回終えただけで届く。費用・承認・マージ・外部への書き込み・削除・本番の質問は、窓口か本人の答えが届くまで進めない。調べれば分かることと、元に戻せるローカルの作業の順番は、自分で決めて報告に書いてよい。窓口の答えは、この連絡の後からも届く
7. 4 と同じ。有料の API と重い CI は、この連絡を理由に流さない

## 窓口へ送る本文は --body-file で渡す
- `orca orchestration send` と `reply` の本文は、ファイルに書いて `--body-file <絶対パス>` で渡す (相対のパスはフックが本文を読めない)。`--body "<長い本文>"` は、改行や引用符を含むと空で届くことがある (担当の振り返り)。送った後はファイルを消す
