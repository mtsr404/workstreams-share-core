# エージェントの決まり (Claude Code): tooling.md

## フォルダ
- セッションの中だけの 1 回だけの予約は CronCreate (点検の予定 scheduled_checks に写る)

## 順番待ちのキューと再起動
- 再起動で送る会話を消すコマンドは `/clear`
- 窓口が応答を終えるたびに列の先頭を渡すフックは coord-queue-stop.py (Stop)。始め直し・圧縮の後に要約と窓口の決まりの要点を戻すフックは coord-after-compact.py (SessionStart の compact・clear・startup)

## そのほかのスクリプト
- CI の監視 (coord-ci-watch) は Monitor に渡す

## 本人の言葉を渡す補足の確認
- 本人の言葉を渡す補足の確認 (config の note_check) は opus で流す

## 作業の記録の保存先と閉じ方・放置
- 止まっているタスクの仕分け (coord_stalled.py) は opus で流す

## 足した監視・通知・記録 (どれも止めない)
- 窓口のセッションで、届いた文と送るコマンドに出るチケットの最新の答えを文脈に足すフックは coord-answers-context.py

## チケットに使ったモデルと、答え待ちの担当の要約
- チケットの上のモデルのラベルは、 worktree の会話の記録 (本体の `<sessionId>.jsonl` と `<sessionId>/subagents/*.jsonl`) の assistant の行の `message.model` を数える。欄の例「Opus 5.5 / 下請け Sonnet 5.5 (12 本)」(画面の頭は本体の「Opus 5.5」と、本体と違う下請けの名前だけ)
- 答え待ちの担当へ送る要約のコマンドは `/compact`。文脈の大きさは、記録の最後の本体の応答 (isSidechain でない assistant の行) の usage の `input_tokens`・`cache_read_input_tokens`・`cache_creation_input_tokens` の和。 worktree を共有する担当の記録は `<sessionId>.jsonl`
