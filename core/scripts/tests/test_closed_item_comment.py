"""status が closed のチケットへのコメントの文 (closed_item_comment_note)"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402

ANS = {'question_id': 'meeting-tasks', 'choices': [], 'note': 'これは何をするということ?'}


class ClosedItemComment(unittest.TestCase):
    def test_closed_item_gets_note(self):
        with FakeLayers():
            item = {'id': 'meeting-tasks', 'title': '会議 A の作業', 'status': 'closed'}
            text = cc.auto_relay_comment_text(item, ANS, decisions=[])
            self.assertIn(cc.closed_item_comment_note(), text)
            self.assertIn('自分のセッションに書いて終えず', text)
            self.assertIn('窓口へ「本人へチャットで返して」', text)

    def test_open_item_has_no_note(self):
        with FakeLayers():
            item = {'id': 'x', 'title': 't', 'status': 'open'}
            self.assertNotIn(cc.closed_item_comment_note(), cc.auto_relay_comment_text(item, ANS, decisions=[]))

    def test_words_come_from_the_layers(self):
        with FakeLayers(runtime={'impl': "WORDS = {'session_place': '部屋'}"}):
            self.assertIn('自分の部屋に書いて', cc.closed_item_comment_note())


if __name__ == '__main__':
    unittest.main()
