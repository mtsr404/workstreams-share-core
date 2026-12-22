"""差し戻しのボタンの理由に、持ち主が決めた読み方 (値 reject_guides) があれば、担当へ渡すコメントの文に添える (coord_common.reject_guide)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402

GUIDES = {'reject_guides': {'話が見えない': '題を、画面で何が変わるかから書き直す'}}
ITEM = {'id': 'legend-1', 'title': '凡例の位置', 'decide': '凡例を右上に置くか', 'status': 'open'}


class RejectGuide(unittest.TestCase):
    def test_guide_is_added_for_a_known_reason(self):
        with FakeLayers(personal={'values.d/dashboard.json': GUIDES}):
            text = cc.auto_relay_comment_text(ITEM, {'question_id': 'legend-1', 'choices': [], 'note': '差し戻し: 話が見えない\n凡例って何'}, decisions=[])
            self.assertIn('差し戻しの理由の読み方', text)
            self.assertIn('題を、画面で何が変わるかから書き直す', text)
            self.assertIn('> 差し戻し: 話が見えない', text)  # 本人の原文はそのまま

    def test_no_guide_for_other_reasons_or_plain_comments(self):
        with FakeLayers(personal={'values.d/dashboard.json': GUIDES}):
            for note in ('差し戻し: 色が変', '話が見えない', '右上でいい'):
                self.assertEqual(cc.reject_guide(note), '', note)
                self.assertNotIn('差し戻しの理由の読み方', cc.auto_relay_comment_text(ITEM, {'question_id': 'legend-1', 'choices': [], 'note': note}, decisions=[]))
        with FakeLayers():
            self.assertEqual(cc.reject_guide('差し戻し: 話が見えない'), '')


if __name__ == '__main__':
    unittest.main()
