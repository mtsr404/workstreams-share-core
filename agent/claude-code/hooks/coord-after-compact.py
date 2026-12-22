#!/usr/bin/env python3
"""SessionStart (matcher compact|clear|startup): 窓口のセッションの会話が圧縮・始め直しされた直後に、窓口の決まりの要点・要約の正本・製品の言葉を戻す。

圧縮で会話に戻るのは呼び出したスキルの SKILL.md の先頭までで、決まりの本文 (references) は戻らない。何を戻すかはコアの
coord_turn_rules.session_start_context。起点 source (compact|clear|startup) は、エージェントのインターフェース agent.session_start_kind で
コアの一般の種類 (summarized|cleared|started) に読み替えて渡す。実行環境によっては /clear の後が startup で始まる
(コアが、要約が直前に書かれた started を始め直しとみなす)。stdout に出した文が会話に足される (上限 CONTEXT_LIMIT)。
担当には、圧縮の後に取り決めのフォルダとカード・開いたチケットの数行を戻す。どちらでもないセッションでは何も出さない。失敗してもセッションを止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def main():
    try:
        try:
            source = json.load(sys.stdin).get('source')
        except ValueError:
            source = None
        if not _hook.setup():
            return 0
        import agent
        import coord_turn_rules
        import runtime
        text = coord_turn_rules.session_start_context(runtime.session_id(), agent.session_start_kind(source), limit=_hook.CONTEXT_LIMIT)
        if text:
            print(coord_turn_rules.scrub(text))
    except Exception:  # noqa: BLE001  戻せなくてもセッションは止めない
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
