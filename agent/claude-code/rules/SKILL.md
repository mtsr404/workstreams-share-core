# エージェントの決まり (Claude Code): SKILL.md

## 6. 担当を閉じる
- Claude Code のスラッシュコマンドは文の頭にあるときだけコマンドとして読まれる。そのため `coord.py child retro <名前>` は、振り返りのコマンド (レイヤーの値 `retro_command`) に頭書きを付けずにそのまま送る
