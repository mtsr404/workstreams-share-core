#!/usr/bin/env python3
"""PreToolUse (下位のエージェントに作業を渡すツール): 担当が渡す作業を、分けた作業 (step) として記録してから渡させる。

依頼の文に「step: <id>」の行が要り、id はその担当の開いた作業 (coord-report step add で足す)。開いた作業が残るタスクは中央が閉じないので、
分けた細部が済まないまま終わった扱いにならない。内容はコアの coord_turn_rules.subagent_step_reason。ツールの名前はレイヤーの値 subagent_tools。
窓口・監査役・ほかのセッションと、動かす開いたタスクが無い担当 (分ける先が無い) と、中央に届かないときは通す。失敗しても止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def decide(event, session_id, registry_paths=None, lookup=None):
    """止める理由 (無ければ None)"""
    import coord_turn_rules
    kw = {} if lookup is None else {'lookup': lookup}
    return coord_turn_rules.subagent_step_reason(session_id, (event or {}).get('tool_name'), (event or {}).get('tool_input'), registry_paths, **kw)


def main():
    try:
        event = json.load(sys.stdin)
        if not _hook.setup():
            return 0
        import runtime
        reason = decide(event, runtime.session_id())
    except Exception:  # noqa: BLE001
        return 0
    if reason:
        _hook.deny(reason)
    return 0


if __name__ == '__main__':
    sys.exit(main())
