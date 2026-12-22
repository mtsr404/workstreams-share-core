#!/usr/bin/env python3
"""UserPromptSubmit: 窓口・担当・監査役のセッションに本人の文が届いたとき、レイヤーの決まり (何を止める指示と読むか) が添える文を足す。

内容はコアの coord_turn_rules.interrupt_note (決まりの本体はレイヤーの登録 INTERRUPT_NOTES。どの種類のレイヤーも足せる)。
止まった後で差し戻すのは coord-queue-stop.py (Stop)。こちらは止まる前に効く。確認できなければ何も足さない。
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
        extra = coord_turn_rules.interrupt_note(data.get('prompt'), runtime.session_id())
    except Exception:  # noqa: BLE001
        return 0
    if extra:
        _hook.add_context('UserPromptSubmit', extra)
    return 0


if __name__ == '__main__':
    sys.exit(main())
