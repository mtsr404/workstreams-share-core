"""検査・通知の文に足すレイヤーの注 (layers.note と値 <名前>_note)。
コアの文には一般の理由だけがあり、レイヤーが注を置いたときに限って、文の決まった位置へ注が入ることを確認する"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_item_checks as ic  # noqa: E402
import coord_movers  # noqa: E402
import layers  # noqa: E402


def put(root, kind, values):
    os.makedirs(os.path.join(root, kind, 'values.d'), exist_ok=True)
    with open(os.path.join(root, kind, 'values.d', 'notes.json'), 'w', encoding='utf-8') as f:
        json.dump(values, f, ensure_ascii=False)


class Note(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        p = mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': self.d.name})
        p.start()
        self.addCleanup(p.stop)

    def test_no_layer_gives_the_default(self):
        self.assertEqual(layers.note('no_options_warnings'), '')
        self.assertEqual(layers.note('x', ' (一般の理由)'), ' (一般の理由)')

    def test_later_kind_wins_and_empty_value_counts(self):
        put(self.d.name, 'project', {'x_note': ' (製品)'})
        self.assertEqual(layers.note('x', ' (一般)'), ' (製品)')
        put(self.d.name, 'personal', {'x_note': ' (個人)'})
        self.assertEqual(layers.note('x'), ' (個人)')
        put(self.d.name, 'personal', {'x_note': ''})
        self.assertEqual(layers.note('x', ' (一般)'), '')  # 空を置けば一般の理由も消せる

    def test_check_text_ends_with_the_note(self):
        base = ic.no_options_warnings({'options': []})[0]
        self.assertTrue(base.endswith('を options に足す'), base)
        put(self.d.name, 'personal', {'no_options_warnings_note': ' (試しの注)'})
        self.assertEqual(ic.no_options_warnings({'options': []})[0], base + ' (試しの注)')

    def test_note_inside_the_sentence_goes_before_the_period(self):
        """文が続く検査は、注を次の「。」の前に入れる"""
        put(self.d.name, 'personal', {'origin_missing_errors_note': ' (試しの注)'})
        item = {'kind': 'question', 'title': '表の並べ替えを足すか', 'decide': '足すか', 'why': '並べ替えがあると探しやすい。' * 3}
        errs = ic.origin_missing_errors(item)
        self.assertTrue(errs and '今出す理由: …」を書く (試しの注)。続いている話で' in errs[0], errs)

    def test_default_reason_is_replaced_by_the_layer(self):
        rows = [{'id': 'r1', 'what': 'x'}]
        self.assertIn('(古いタスクは本人には文脈の無い話に見える)。', coord_movers.hand_text(rows, 'c1'))
        put(self.d.name, 'personal', {'hand_text_note': '。試しの注'})
        self.assertIn('(古いタスクは本人には文脈の無い話に見える。試しの注)。', coord_movers.hand_text(rows, 'c1'))


if __name__ == '__main__':
    unittest.main()
