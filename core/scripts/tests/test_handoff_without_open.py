"""チケットが「本人の画面に開いた」と書くのに開くボタン (open) を持たないとき、注意が出ることを確認する (止めはしない)。
本人が一覧から開けるのは開くボタンだけなので、書いただけのチケットは本人に届かない"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# 試しの実行環境: 引き渡しが済んだ合図の形を pattern('handed_to_owner') で返す
FAKE_RUNTIME = '''
def pattern(key):
    return 'GIVEN-OVER-MARK' if key == 'handed_to_owner' else None
'''


class HandoffWithoutOpen(unittest.TestCase):
    def test_screen_claim_only_is_warned(self):
        # アダプターが合図の形を持たないときは、一般の言い方で見分ける
        with FakeLayers():
            self.assertTrue(cc.handoff_without_open_warnings({'checked': '見本 3 枚を本人の画面に出した。GIVEN-OVER-MARK', 'open': None}))

    def test_with_open_passes(self):
        self.assertEqual(cc.handoff_without_open_warnings({'checked': '本人の画面に出した', 'open': [{'kind': 'url', 'path': '/board'}]}), [])

    def test_no_screen_claim_passes(self):
        self.assertEqual(cc.handoff_without_open_warnings({'checked': '単体の確認が全部通った', 'open': None}), [])

    def test_runtime_handoff_mark_alone_is_warned(self):
        # 合図だけを書いたチケットも、アダプターが合図の形を返すなら注意の対象になる
        with FakeLayers(runtime={'impl': FAKE_RUNTIME}):
            self.assertTrue(cc.handoff_without_open_warnings({'checked': '出した。GIVEN-OVER-MARK', 'open': None}))
            self.assertEqual(cc.handoff_without_open_warnings({'checked': 'GIVEN-OVER-MARK', 'open': [{'kind': 'url', 'path': '/board'}]}), [])
            # アダプターが形を返すときは、その形だけで見分ける
            self.assertEqual(cc.handoff_without_open_warnings({'checked': '本人の画面に出した', 'open': None}), [])
        with FakeLayers():
            self.assertEqual(cc.handoff_without_open_warnings({'checked': '出した。GIVEN-OVER-MARK', 'open': None}), [])


if __name__ == '__main__':
    unittest.main()
