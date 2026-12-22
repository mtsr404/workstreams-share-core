#!/usr/bin/env python3
"""UserPromptSubmit: 窓口に文が届くたびに、仕事の無い担当 (開いたタスク 0・本人の答え待ちのチケット 0・開いた PR 0) がいれば、
担当の数と名前を窓口の文脈に出す。閉じるまで毎回出す。止めない (担当の数が増えすぎるのに窓口が自分で気づくため。自動で閉じる仕組みは作らない)。

数えるのは常駐の監視 (sync_live) で、このフックは窓口のフォルダの dashboard/idle-children.json を読むだけ。出した回は
dashboard/idle-children-notices.jsonl に残す (出てから閉じるまでの時間を coord.py resume が出す)。
窓口のセッションだけで動く。内容はコアの coord_idle_children。失敗してもセッションを止めない。
"""
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def main():
    try:
        data = json.load(sys.stdin)
        if data.get('hook_event_name') != 'UserPromptSubmit' or not _hook.setup():
            return 0
        import coord_idle_children
        import coord_roles
        import layers
        import runtime
        coord_dir = coord_roles.coord_dir_for(runtime.session_id(), data.get('cwd') or os.getcwd())
        if not coord_dir:
            return 0
        dash = os.path.join(coord_dir, 'dashboard')
        snap = coord_idle_children.read_snapshot(dash)
        text = coord_idle_children.notice(snap, word=layers.child_word())
        coord_idle_children.record(snap, bool(text), dash=dash)
    except Exception:  # noqa: BLE001  数えられなくても窓口の作業は止めない
        return 0
    if text:
        _hook.add_context('UserPromptSubmit', text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
