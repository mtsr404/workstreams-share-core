#!/usr/bin/env python3
"""今のセッションが窓口か担当なら終了コード 0、それ以外は 1。

スキルの外のフック (持ち主が自分の settings.json に足したもの) が、今のセッションが窓口か担当かで振る舞いを変えるときに呼ぶ
(例: 窓口と担当は本人への質問を一覧に出す決まりなので、本人に直に問う促しを出さない)。
窓口の worktree の中か、どこかの窓口の担当のセッションかを、コアの coord_roles.in_coordination で見る。判定できないときは 1 (窓口でも担当でもない扱い)。
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # noqa: E402
import _hook  # noqa: E402


def main():
    try:
        if not _hook.setup():
            return 1
        import coord_roles
        import runtime
        session = runtime.session_id()
        return 0 if session and coord_roles.in_coordination(session, os.getcwd()) else 1
    except Exception:  # noqa: BLE001
        return 1


if __name__ == '__main__':
    sys.exit(main())
