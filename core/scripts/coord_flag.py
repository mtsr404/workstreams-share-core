#!/usr/bin/env python3
"""前のバージョンの窓口との互換のエントリーポイント。前のバージョンの窓口は、担当に「窓口に頼むことが要る連絡は coord-flag で積む」と案内していた。
今のバージョンはその連絡を区切りの通知で受けるので、動いている前のバージョンの窓口の担当がこれを打ったら、今の送り方を案内して止める。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'coord-template'))  # 実行環境のインターフェースを読む
import runtime  # noqa: E402


def main(argv=None):
    print(f'coord-flag は使わない。窓口に頼むことが要る連絡は区切りの通知 ({runtime.cmd("status")}) で送る (本文に「窓口に頼むこと: …」の行)。'
          '手の要らない途中経過は coord-report', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
