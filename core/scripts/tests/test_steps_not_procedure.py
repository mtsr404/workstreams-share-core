"""手順の欄に、手順でなく要件や推定の一覧が入っていたら注意を出す (止めはしない)。畳んだ手順の中に要件が埋もれて、本人の目に入らなくなるのを防ぐ"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class StepsNotProcedure(unittest.TestCase):
    def test_coded_findings_are_warned(self):
        steps = [{'title': f'R{i} 条件', 'detail': '読み'} for i in range(1, 6)]
        self.assertTrue(cc.steps_not_procedure_warnings({'steps': steps}))

    def test_owner_quotes_are_warned(self):
        steps = [{'title': '凡例は左に置く', 'detail': '本人 02「色は三つまで」/ 読み: 足りる'}] * 4
        self.assertTrue(cc.steps_not_procedure_warnings({'steps': steps}))

    def test_real_procedure_passes(self):
        steps = [{'title': 'ターミナルで流す', 'detail': 'p'}, {'title': '保存を押す', 'detail': 'q'}, {'title': '閉じるを押す', 'detail': 'r'}, {'title': '一覧に戻る', 'detail': 's'}]
        self.assertEqual(cc.steps_not_procedure_warnings({'steps': steps}), [])

    def test_short_list_passes(self):
        self.assertEqual(cc.steps_not_procedure_warnings({'steps': [{'title': 'R1 y', 'detail': ''}, {'title': 'R2 y', 'detail': ''}]}), [])


if __name__ == '__main__':
    unittest.main()
