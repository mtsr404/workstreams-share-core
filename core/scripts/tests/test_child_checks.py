"""担当の側だけの確認 (coord_child_checks): 本人が前に禁じた語・暗い図と暗く出るページを止め、
禁じた見せ方の一覧と同じ件への本人の前のコメントを読み手に渡す"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402

BANNED = [{'pattern': r'\d[\d.,]*\s*ドル(?!\s*(?:=\s*)?\d)', 'why': '試しの理由 甲'}, {'pattern': '乙語', 'why': '試しの理由 乙'}]


class ChildChecks(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(personal={'layer.json': {'owner_banned_words': BANNED, 'owner_banned_styles': ['暗い地の図']}})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        import coord_child_checks
        self.cc = coord_child_checks
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_banned_words_stop_but_quotes_of_the_owner_do_not(self):
        item = {'title': '費用は 1 回 0.5 ドル', 'why': '「乙語は使わない」から。1 ドル 155 円で直した'}
        rows = self.cc.banned_word_errors(item)
        self.assertEqual(len(rows), 1)
        self.assertIn('0.5 ドル', rows[0])
        self.assertIn('試しの理由 甲', rows[0])
        self.assertEqual(self.cc.banned_word_errors({'why': '乙語を使う'})[0].count('乙語'), 1)

    def test_numbered_option_labels_stop(self):
        rows = self.cc.banned_word_errors({'options': [{'label': '1. 作る'}, {'label': '作らない'}, {'label': '12 画面を置き換える'}]})
        self.assertEqual(len(rows), 1)
        self.assertIn('1. 作る', rows[0])

    def test_dark_image_and_dark_page_stop(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('PIL が無い')
        dark, light = os.path.join(self.dir, 'dark.png'), os.path.join(self.dir, 'light.png')
        Image.new('RGB', (40, 30), (24, 26, 30)).save(dark)
        Image.new('RGB', (40, 30), (250, 250, 248)).save(light)
        page = os.path.join(self.dir, 'page.html')
        with open(page, 'w') as f:
            f.write('<style>@media (prefers-color-scheme: dark) { body { background: #000 } }</style>')
        rows = self.cc.dark_errors({'images': [{'path': dark}, {'path': light}], 'open': [{'kind': 'file', 'path': page}]})
        self.assertEqual(len(rows), 2)
        self.assertIn('dark.png', rows[0])
        self.assertIn('page.html', rows[1])

    def test_past_comments_of_the_same_matter_and_child(self):
        dash = self.dir
        with open(os.path.join(dash, 'state.json'), 'w') as f:
            json.dump({'questions': [{'id': 'kou-redo-2031', 'child': 'child-a'}, {'id': 'kou-redo-2031b', 'child': 'child-a'},
                                     {'id': 'kou-redo-2032', 'child': 'child-b'}, {'id': 'otsu-2031', 'child': 'child-a'}]}, f)
        with open(os.path.join(dash, 'answers.json'), 'w') as f:
            json.dump([{'question_id': 'kou-redo-2031', 'note': '前のコメント 一', 'at': '2031-01-02 03:04:05'},
                       {'question_id': 'kou-redo-2031b', 'note': '前のコメント 二', 'at': '2031-01-03 03:04:05'},
                       {'question_id': 'kou-redo-2031b', 'choices': ['作る'], 'at': '2031-01-03 04:04:05'},
                       {'question_id': 'kou-redo-2032', 'note': 'ほかの担当', 'at': '2031-01-04 03:04:05'},
                       {'question_id': 'otsu-2031', 'note': 'ほかの件', 'at': '2031-01-04 03:04:05'}], f)
        got = self.cc.past_comments(dash, 'child-a', 'kou-redo-2031c')
        self.assertEqual([t for _, _, t in got], ['前のコメント 一', '前のコメント 二'])
        self.assertEqual(self.cc.stem('kou-redo-2031c'), 'kou-redo')

    def test_reader_gets_the_context_and_reads_again_when_it_changes(self):
        import item_reader
        item = {'title': '甲を作るか', 'decide': '甲', 'why': '本文'}
        ctx = {'banned': self.cc.banned_styles(), 'comments': [('2031-01-02 03:04:05', 'kou', '図を明るくする')]}
        text = item_reader.prompt(item, ctx)
        for x in ('暗い地の図', '図を明るくする', '7. ', '8. '):
            self.assertIn(x, text)
        self.assertNotIn('8. ', item_reader.prompt(item, {'banned': ['暗い地の図']}))
        self.assertNotEqual(item_reader.digest(item), item_reader.digest(item, ctx))
        got = item_reader.parse('{"problems": [{"kind": 8, "quote": "図を明るくする", "fix": "入れる"}]}', item, ctx)
        self.assertFalse(got['ok'])


if __name__ == '__main__':
    unittest.main()
