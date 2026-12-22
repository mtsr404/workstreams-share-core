"""確認したことに通っていない所が残るのに、今出す選択肢を並べたチケットへ注意を返す (止めはしない)。通っていない所を残したまま出すと、すぐ後に直しのチケットが別に出るため"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class ShipWithFailedCheck(unittest.TestCase):
    def test_failed_check_with_ship_now_is_warned(self):
        self.assertTrue(cc.ship_with_failed_check_warnings({'checked': '棚の数えの確認は上の段階の場面を除いて通った', 'options': [{'label': '今出す'}]}))

    def test_all_passed_passes(self):
        self.assertEqual(cc.ship_with_failed_check_warnings({'checked': '段階の数えの 12 場面がどれも通った', 'options': [{'label': '今入れる'}]}), [])

    def test_failed_check_without_ship_option_passes(self):
        self.assertEqual(cc.ship_with_failed_check_warnings({'checked': '下の段階の 2 場面が落ちた', 'options': [{'label': '落ちた段階を先に直す'}]}), [])


if __name__ == '__main__':
    unittest.main()
