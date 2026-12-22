#!/usr/bin/env python3
"""PreToolUse (Bash): 窓口・担当のセッションの会話の記録の場所を、窓口のフォルダに記録する (coord_op_guard.remember)。
タスク・要求・決定・一覧のチケットを閉じる・済みにする・取り下げる・待たせる・担当を閉じる操作の判定は、操作のコマンドのエントリーポイント
(coord.py・coord-decision) が、この記録から会話の記録を引いて行う。ループの変数やスクリプトの中から流した操作は、ここからは見えないため。
止めない。失敗しても何もしない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def record(event, session_id, paths=None):
    """記録したら True"""
    if (event or {}).get('tool_name') != 'Bash' or not (event or {}).get('transcript_path'):
        return False
    import coord_roles
    coord_dir = coord_roles.coord_dir_of(session_id, paths)
    if not coord_dir:
        found = coord_roles.child_of(session_id, paths)
        coord_dir = found[0] if found else None
    if not coord_dir:
        return False
    import coord_op_guard
    return coord_op_guard.remember(coord_dir, session_id, event['transcript_path'])


def main():
    try:
        event = json.load(sys.stdin)
        if not _hook.setup():
            return 0
        import runtime
        record(event, runtime.session_id())
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
