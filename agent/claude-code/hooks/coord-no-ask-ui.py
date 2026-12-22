#!/usr/bin/env python3
"""PreToolUse (選択肢のウィンドウのツール): 窓口・担当・監査役の会話に選択肢のウィンドウを出させない。本人に決めてほしいことは一覧のチケットにする。

窓口の会話にウィンドウを出すと窓口がそこで止まり、担当の連絡も本人の答えも捌けなくなる。担当と監査役は、本人がその会話で
「選択肢で聞いて」と言ったときだけ使える。内容はコアの coord_turn_rules.ask_ui_reason。言い方はレイヤーの値 ask_ui_words で置き換える (_hook.reword)。窓口の何か分からなければ通す。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def decide(event, session_id, registry_paths=None):
    """止める理由 (無ければ None)"""
    import agent
    import coord_turn_rules
    if (event or {}).get('tool_name') != agent.ask_ui_tool():
        return None
    return coord_turn_rules.ask_ui_reason(session_id, (event or {}).get('cwd'), (event or {}).get('transcript_path'), registry_paths)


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
        _hook.deny(_hook.reword(reason, 'ask_ui_words'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
