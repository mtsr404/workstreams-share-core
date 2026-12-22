"""コミット・push の許しは、本人の答えを添えた文でだけ担当へ送る (どの組み立てでも効く)"""
import os
import sys
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
import coord_item_checks as ic  # noqa: E402
from fakes import FakeLayers  # noqa: E402


class CommitPermit(unittest.TestCase):
    def test_permission_without_the_owners_answer_is_refused(self):
        with FakeLayers():
            for text in ('棚の表を直したら commit してもよい', '終わればコミットして構わない', 'push の許可を出す', 'You may commit and push when done'):
                self.assertTrue(ic.relay_text_errors(text, False), text)

    def test_with_the_owners_answer_or_no_permission_passes(self):
        with FakeLayers():
            self.assertEqual(ic.relay_text_errors('棚の表を直したら commit してもよい', True), [])
            for text in ('コミットも push もしない', 'まだコミットしていない変更を数える', 'Do not push'):
                self.assertEqual(ic.relay_text_errors(text, False), [], text)

    def test_the_kinds_of_answers_come_from_a_value(self):
        with FakeLayers(project={'layer.json': {'commit_permit_answers': '棚卸し'}}):
            self.assertIn('棚卸し', ic.relay_text_errors('push してよい', False)[0])


if __name__ == '__main__':
    unittest.main()
