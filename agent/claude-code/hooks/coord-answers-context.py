#!/usr/bin/env python3
"""UserPromptSubmit・PreToolUse (Bash): 窓口が本人の答えの有無を口にしそうな所で、そのチケットの answers.json の最新を見せる。

- UserPromptSubmit: 届いた文 (本人・担当) が答えの話で、チケットの id が出てくるとき
- PreToolUse: 担当や本人へ文を送るコマンドの文が答えの話で、チケットの id が出てくるとき。送るのは止めない
  (permissionDecision を書かない。食い違えば窓口が続けて訂正を送れるよう、結果と一緒に今の答えが見える)
窓口のセッションだけで動く。内容はコアの coord_turn_rules.answers_context。失敗してもセッションを止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def main():
    try:
        data = json.load(sys.stdin)
        if not _hook.setup():
            return 0
        import coord_roles
        import coord_send_guard
        import coord_turn_rules
        import runtime
        event = data.get('hook_event_name') or ''
        if event == 'PreToolUse':
            if data.get('tool_name') != _hook.SHELL_TOOL:
                return 0
            text = (data.get('tool_input') or {}).get('command') or ''
            if not coord_send_guard.sends_to_people(text):
                return 0
        elif event == 'UserPromptSubmit':
            text = data.get('prompt') or ''
        else:
            return 0
        coord_dir = coord_roles.coord_dir_for(runtime.session_id(), data.get('cwd') or os.getcwd())
        extra = coord_turn_rules.answers_context(text, coord_dir)
    except Exception:  # noqa: BLE001  見せられなくても窓口の作業は止めない
        return 0
    if extra:
        _hook.add_context(event, extra)
    return 0


if __name__ == '__main__':
    sys.exit(main())
