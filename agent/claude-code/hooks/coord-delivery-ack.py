#!/usr/bin/env python3
"""UserPromptSubmit: 窓口から届いた連絡の受け取りを、担当の LLM の手を使わずに受付の記録へ返す。

届いた文の末尾に「[受け取りの番号 ev-900001 / <窓口のフォルダ>]」が付いているときだけ記録する (前のバージョンとの互換。前のバージョンの受け方 (events) で
窓口が付けていた文字列で、今の窓口のスクリプトは付けない。無ければ何もしない)。
付いていれば、同じ番号が 2 度届いたら 2 度目は処理しないよう、取り消された連絡なら従わないよう伝える (コアの coord_turn_rules.ack_context)。
失敗してもセッションを止めない。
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
        text = coord_turn_rules.ack_context(data.get('prompt') or '', runtime.session_id())
    except Exception:  # noqa: BLE001
        return 0
    if text:
        _hook.add_context('UserPromptSubmit', text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
