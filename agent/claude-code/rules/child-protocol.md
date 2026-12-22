# エージェントの決まり (Claude Code): child-protocol.md

## 取り決め (依頼の本文の先頭に付ける)
取り決めの「(レイヤーの決まり)」を、渡すときに次の同じ番号の行で埋める。
- 3. コードレビューは code-review スキル
- 9. 場所を移すコマンド: cd を含む複合コマンドは許可の確認で止まることがあるので使わない
- 22. CI の監視は Monitor に <スキルのフォルダ>/scripts/coord-ci-watch <PR 番号> を渡す

取り決めの「(エージェントの手順)」は README の名前で埋める: 1 の選択肢 UI は AskUserQuestion (README の「選択肢のウィンドウ」)

## 実行が理由なしに取り消されたら、割り込みかを先に見る
- 取り消しの文は「The user doesn't want to take this action right now」。割り込みの表示は「Request interrupted」
- 見分けは会話の記録 (jsonl) の `toolDenialKind`。`cancelled`・`interrupted` は割り込みで、本人の拒否ではない

## 本人の手間を減らす
- 判定のページ (judge-page) は `nohup` で動かす。セッションの裏の実行 (Bash の run_in_background) は時間で切れることがある

## 本人の答え待ちの要約
- 監視が送る要約のコマンドは `/compact`。要約の後に取り決めの保存先・カード・開いたチケットを数行戻すのは `coord-after-compact.py` (SessionStart の compact)
