"""layers.value_lists: 一覧の値を、全部の種類のレイヤーから KINDS の順につなぐ (value のように後のレイヤーが前を消さない)。
言い換えの表と本人が禁じた語は、個人のレイヤーとプロジェクトのレイヤーの両方に置けるようにこれで読む"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import layers  # noqa: E402

PERSONAL = [{'pattern': '甲語', 'why': '個人の理由'}]
PROJECT = [{'pattern': '乙語', 'why': 'プロジェクトの理由'}]


class ValueLists(unittest.TestCase):
    def test_lists_of_both_layers_are_joined_in_kind_order(self):
        with FakeLayers(personal={'layer.json': {'words_x': ['b']}}, project={'layer.json': {'words_x': ['a']}}):
            self.assertEqual(layers.value_lists('words_x'), ['a', 'b'])
            self.assertEqual(layers.value('words_x'), ['b'])  # value は後のレイヤーだけ

    def test_missing_and_non_list_values_are_skipped(self):
        with FakeLayers(personal={'layer.json': {'words_x': '文字'}}, project={'layer.json': {}}):
            self.assertEqual(layers.value_lists('words_x'), [])

    def test_banned_words_use_both_layers(self):
        with FakeLayers(personal={'layer.json': {'owner_banned_words': PERSONAL}}, project={'layer.json': {'owner_banned_words': PROJECT}}):
            import coord_child_checks
            found = [rx.pattern for rx, _ in coord_child_checks.banned_words()]
            self.assertEqual(sorted(found), ['乙語', '甲語'])
            rows = coord_child_checks.banned_word_errors({'title': '乙語で書いた題', 'why': '甲語で書いた本文'})
            self.assertEqual(len(rows), 2)


class ValueTexts(unittest.TestCase):
    def test_texts_of_both_layers_are_joined_in_kind_order(self):
        with FakeLayers(personal={'layer.json': {'words_t': '甲語・乙語'}}, project={'layer.json': {'words_t': '丙語\n'}}):
            self.assertEqual(layers.value_texts('words_t'), '丙語\n甲語・乙語\n')

    def test_missing_and_non_text_values_are_skipped(self):
        with FakeLayers(personal={'layer.json': {'words_t': ['a']}}, project={'layer.json': {}}):
            self.assertEqual(layers.value_texts('words_t'), '')

    def test_reading_prompt_gets_both_layers(self):
        # 個人のレイヤーの語の一覧が、プロジェクトのレイヤーの技術と連携先の一覧を消さない
        with FakeLayers(personal={'layer.json': {'owner_context_and_words': '本人の語: 甲語'}}, project={'layer.json': {'owner_context_and_words': '連携先: 乙製品'}}):
            import coord_item_checks
            import item_reader
            for text in (coord_item_checks.reading_prompt(), item_reader.owner_context()[1]):
                self.assertIn('甲語', text)
                self.assertIn('乙製品', text)


if __name__ == '__main__':
    unittest.main()
