#!/usr/bin/env python3
"""Stop (窓口のセッションだけ): 本人の言葉に答えないまま・本人の「止める」なしに止めると書いたまま、応答を終えようとしたら差し戻す。

窓口が作業中に本人の言葉が割り込み、別の件を片付けて応答を終えると、その言葉はどこにも残らない。内容はコアの coord_turn_rules.owner_reply_gate
(本人の言葉ごとに、その後の窓口の本文が答えているかを LLM に見させる。本人の言葉が無ければ LLM を呼ばない。同じ言葉で差し戻すのは 2 回まで)。
フックが壊れても窓口は止めない。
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
        import coord_turn_rules
        import runtime
        reason = coord_turn_rules.owner_reply_gate(runtime.session_id(), data.get('transcript_path'), data.get('last_assistant_message'))
    except Exception:  # noqa: BLE001
        return 0
    if reason:
        _hook.block(reason)
    return 0


if __name__ == '__main__':
    sys.exit(main())
