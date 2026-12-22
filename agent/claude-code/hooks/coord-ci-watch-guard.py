#!/usr/bin/env python3
"""PreToolUse (裏の監視のツール): プロジェクトの CI 待ちのスクリプトを直に監視に渡したら、coord-ci-watch を通す形に書き換えて流す。
coord-ci-watch を名前だけで渡したら、絶対パスに書き換える (PATH に無く、command not found で落ちていた)。

coord-ci-watch は、通った回の行 (レイヤーの値 ci_watch_quiet) を出さず、落ちたとき・終わったときだけ出す。直に渡すと行ごとに担当が起き、
文脈の全部を読み直していた。止めずに書き換えるので往復は増えない。内容はコアの coord_turn_rules.ci_watch_rewrite。失敗しても止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def decide(event):
    """書き換えた tool_input (無ければ None)"""
    import coord_turn_rules
    tool_input = (event or {}).get('tool_input') or {}
    new = coord_turn_rules.ci_watch_rewrite(tool_input.get('command'))
    return {**tool_input, 'command': new} if new else None


def main():
    try:
        event = json.load(sys.stdin)
        if not _hook.setup():
            return 0
        updated = decide(event)
    except Exception:  # noqa: BLE001
        return 0
    if updated:
        _hook.emit({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow', 'updatedInput': updated,
                                           'permissionDecisionReason': 'CI 待ちを絶対パスの coord-ci-watch で流す形にした (PATH に無い・通った回の行で起こさない)'}})
    return 0


if __name__ == '__main__':
    sys.exit(main())
