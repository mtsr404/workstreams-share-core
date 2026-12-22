#!/usr/bin/env python3
"""PreToolUse (Bash): 窓口が、窓口の仕組み (監視・画面のサーバー) が窓口自身に送った自動の通知に返すのを止める。

自動の通知は窓口のセッションを送り手にして窓口の inbox へ送られる。それに返すと、返事は窓口自身の inbox に戻り、窓口はもう 1 回再開させられる。
通知を片付けたら、返さずに次の作業へ進む。内容はコアの coord_send_guard.self_reply_reason。読めないときは止めない。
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
        reason = coord_send_guard.self_reply_reason((data.get('tool_input') or {}).get('command', ''), runtime.session_id())
    except Exception:  # noqa: BLE001  フックの失敗で送信を止めない
        return 0
    if reason:
        _hook.deny(coord_send_guard.NOT_RUN_NOTE + reason)
    return 0


if __name__ == '__main__':
    sys.exit(main())
