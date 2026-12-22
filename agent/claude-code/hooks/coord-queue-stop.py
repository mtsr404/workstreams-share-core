#!/usr/bin/env python3
"""Stop: 窓口・担当・監査役が応答を終えようとしたとき、続けるべき件があれば差し戻す。

窓口: キュー (config の coord_queue が live) に件が残っていれば、次の 1 件を渡す (本人の話は列より先)。
担当: 待ち先の無い止まり方 (答えを待つ質問を出していない・カードが終わっていない・ほかに待つ相手が無い) なら続けさせる。
監査役: 期限の来た点検・担当へ渡していない本人の発言・次に直す候補があれば続けさせる。本人への長い報告を会話に書いて終えるなら一覧のチケットにさせる。
どの役でも: 止められたと書いて終えるのを、レイヤーの決まりで差し戻す。同じ件で 2 度続けて止めたら 3 度目は止めない。
内容はコアの coord_turn_rules.stop_turn。言い方はレイヤーの値 stop_words で置き換える (_hook.reword)。窓口の何でもないセッションでは何もしない。失敗しても止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def main():
    try:
        payload = json.load(sys.stdin)
        if not _hook.setup():
            return 0
        import coord_turn_rules
        import runtime
        reason = coord_turn_rules.stop_turn(runtime.session_id(), payload.get('last_assistant_message'), payload.get('transcript_path'))
    except Exception:  # noqa: BLE001
        return 0
    if reason:
        _hook.block(_hook.reword(reason, 'stop_words'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
