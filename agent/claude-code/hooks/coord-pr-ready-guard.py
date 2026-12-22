#!/usr/bin/env python3
"""PreToolUse (Bash): PR を ready にするコマンドの前に、プロジェクトが ready の前に済ませると決めた手順の抜けを止める。

ready にすると重い CI が流れる。手順を飛ばして ready にすると、CI がローカルで済んだチェックまで流し直したり、CI で初めて落ちて直す往復になる。
内容はコアの coord_turn_rules.pr_ready_refusal (何を確認するかはレイヤーの登録 PR_READY_CHECKS)。読めないときは止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def main():
    try:
        data = json.load(sys.stdin)
        if data.get('tool_name') != _hook.SHELL_TOOL or not _hook.setup():
            return 0
        command = (data.get('tool_input') or {}).get('command', '')
        import codehost  # Bash のたびに流れるので、ready のコマンドでなければ重いコアを読まずに終える
        if (codehost.pr_command(command) or ('',))[0] != 'ready':
            return 0
        import coord_turn_rules
        reason = coord_turn_rules.pr_ready_refusal(command, data.get('cwd') or os.getcwd())
    except Exception:  # noqa: BLE001  フックの失敗で ready を止めない
        return 0
    if reason:
        _hook.deny(reason)
    return 0


if __name__ == '__main__':
    sys.exit(main())
