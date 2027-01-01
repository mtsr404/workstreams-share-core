"""レイヤーの値で替わる語と欄の名前: 担当と窓口の呼び名 (layers.role_word と値 role_words)・見出しの印 (layers.heading_mark と値 heading_mark)・
前の版の欄の名前の読み替え (layers.renamed_fields と値 old_field_names)。
コアの既定は一般の語 (担当・窓口・##) で、レイヤーが値を置いたときだけ替わることを、試しのレイヤーで確認する"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_item_checks as ic  # noqa: E402
import layers  # noqa: E402


def put(root, kind, values):
    os.makedirs(os.path.join(root, kind, 'values.d'), exist_ok=True)
    with open(os.path.join(root, kind, 'values.d', 'words.json'), 'w', encoding='utf-8') as f:
        json.dump(values, f, ensure_ascii=False)


class Words(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        p = mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': self.d.name})
        p.start()
        self.addCleanup(p.stop)

    def test_defaults_are_general_words(self):
        self.assertEqual((layers.role_word('child'), layers.role_word('parent'), layers.heading_mark()), ('担当', '窓口', '##'))

    def test_layer_values_replace_the_words(self):
        put(self.d.name, 'personal', {'role_words': {'child': 'メンバー', 'parent': 'まとめ役'}, 'heading_mark': '◆'})
        self.assertEqual((layers.role_word('child'), layers.role_word('parent'), layers.heading_mark()), ('メンバー', 'まとめ役', '◆'))

    def test_heading_mark_is_used_to_write_and_read_the_lead_line(self):
        item = {'kind': 'question', 'decide': '凡例を右に置くか', 'why': '前の版の誤り: 凡例の色を数え違えていた'}
        self.assertTrue(cc.why_with_decide(item).startswith('## 決めること: 凡例を右に置くか\n\n'))
        put(self.d.name, 'personal', {'heading_mark': '◆'})
        why = cc.why_with_decide(item)
        self.assertTrue(why.startswith('◆ 決めること: 凡例を右に置くか\n\n'))
        self.assertEqual(cc.why_with_decide({**item, 'why': why}), why)  # もう付いていれば足さない
        self.assertTrue(ic.revision_head(why))  # 頭の見出しの行は飛ばして 1 行目を見る

    def test_decide_line_shows_once(self):
        """本文の途中に頭の行と同じ文があると、本文に 2 回出た"""
        lead = '## 決めること: A か'
        for name, why, want in (
                ('途中に同じ行', f'前置き\n\n{lead}\n\n理由', f'{lead}\n\n前置き\n\n理由'),
                ('1 行目に同じ行', f'{lead}\n\n理由', f'{lead}\n\n理由'),
                ('途中に違う文の行', '前置き\n\n## 決めること: B か\n\n理由', f'{lead}\n\n前置き\n\n## 決めること: B か\n\n理由'),
                ('行なし', '前置き\n\n\n理由', f'{lead}\n\n前置き\n\n\n理由')):
            with self.subTest(name):
                self.assertEqual(cc.why_with_decide({'kind': 'question', 'decide': 'A か', 'why': why}), want)

    def test_old_field_names_are_read_by_the_table(self):
        row = {'id': 'a', 'old_place': 'front-x'}
        self.assertIs(layers.renamed_fields('owner_words', row), row)  # 表が無ければそのまま
        put(self.d.name, 'personal', {'old_field_names': {'owner_words': {'old_place': 'place'}}})
        self.assertEqual(layers.renamed_fields('owner_words', row), {'id': 'a', 'place': 'front-x'})
        self.assertEqual(layers.renamed_fields('owner_words', {'place': 'new', 'old_place': 'old'}), {'place': 'new'})
        self.assertEqual(layers.renamed_fields('item', row), row)  # 記録の種類ごとの表


if __name__ == '__main__':
    unittest.main()
