#!/usr/bin/env python3
"""PreToolUse・PostToolUse (Bash): 担当と窓口がシェルで打つコマンドを、流す前に確認する (確認することはコアの coord_send_guard の頭に書いた)。

PreToolUse: 止める理由があれば止める (流す前に数えない)。PostToolUse: 流れ終えて失敗しなかったコマンドだけを、
窓口への区切りの通知の 30 分に 1 通の数に入れ、記録だけの流れと窓口の直の返しを残す (流す前に数えると、ほかのフックに止められて届かなかった 1 通も数える)。
確認できなければ止めない。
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
        import coord_send_guard
        import runtime
        session, command = runtime.session_id(), (data.get('tool_input') or {}).get('command', '')
        event = data.get('hook_event_name')
        if event == 'PostToolUse':
            if _hook.ran_ok(data.get('tool_response')):
                coord_send_guard.after_run(command, session, cwd=data.get('cwd'))
            return 0
        if event != 'PreToolUse':
            return 0
        reason = coord_send_guard.before_run(command, session, data.get('cwd'), data.get('transcript_path'))
    except Exception:  # noqa: BLE001  フックが壊れても担当の作業は止めない
        return 0
    if reason:
        _hook.deny(reason)
    return 0


if __name__ == '__main__':
    sys.exit(main())
