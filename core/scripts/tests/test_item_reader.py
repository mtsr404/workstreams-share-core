"""担当のチケットの下書きを、経緯を知らない軽いモデルに読ませる段階 (item_reader と coord-checkpoint check)。
本物のモデルは呼ばず、答えを差し替えて、渡す欄・止め方・同じ内容の 2 回目・逃げ道を見る"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import item_reader  # noqa: E402

ITEM = {'title': '甲を作るか', 'decide': '甲を作るか作らないか', 'why': '今は「確認の道具」で見ている。',
        'options': [{'label': '作る', 'description': '速くなる'}], 'checked': '担当だけが読む経緯', 'how': '担当だけが読む進め方'}


class Reader(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.answer = '{"problems": [{"kind": 1, "quote": "確認の道具", "fix": "何をするものかを書く"}]}'
        for p in (mock.patch.object(item_reader, 'owner_context', return_value=('持ち主', '知っている語: 甲。')),
                  mock.patch.object(item_reader, 'ask', side_effect=lambda text: self.calls.append(text) or (self.answer, 0.0013))):
            p.start()
            self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = os.path.join(tmp.name, 'x.reader.json')

    def test_reader_gets_only_what_the_owner_reads(self):
        """渡すのは題・決めること・本文・選択肢・図の説明だけ。担当の経緯 (checked・how) は渡さない"""
        item_reader.read(ITEM, self.cache)
        sent = self.calls[0]
        for x in ('甲を作るか', '甲を作るか作らないか', '確認の道具', '作る: 速くなる', '知っている語: 甲。'):
            self.assertIn(x, sent)
        self.assertNotIn('担当だけが読む', sent)

    def test_reply_is_read_but_never_stops_by_name(self):
        """返事に作った呼び名が入ったまま、本人に届いた。返事は指摘の材料に入れ、止める方の呼び名の確認には入れない"""
        item = {**ITEM, 'reply': '乙の札を直した'}
        item_reader.read(item, self.cache)
        self.assertIn('乙の札を直した', self.calls[0].split('チケット:\n')[-1])
        self.assertNotIn('乙の札', item_reader.name_prompt(item))
        self.assertNotIn('返事 (', item_reader.material(ITEM))
        self.assertEqual(item_reader.fix_of({'kind': 1, 'fix': '「甲」に置き換える'}), '「甲」に置き換える')
        self.assertEqual(item_reader.fix_of({'kind': 5, 'fix': '短くする'}), '短くする')

    def test_action_item_is_marked_for_the_reason_check(self):
        """本人に操作を頼むチケット (kind action) は、そのことを読み手に伝え、AI ができない理由の有無を必ず見させる"""
        item_reader.read({**ITEM, 'kind': 'action'}, self.cache)
        self.assertIn('種類: あなた (本人) に操作・入力・確認を頼むチケット', self.calls[0].split('チケット:\n')[-1])
        self.assertIn('6. 本人に操作・入力・確認を頼むのに、AI がそれをできない理由が書いていない', self.calls[0])
        item_reader.read({**ITEM, 'why': '選ぶだけの質問'}, None)
        self.assertNotIn('種類: あなた (本人)', self.calls[1].split('チケット:\n')[-1])  # 選ぶだけの質問の材料には付けない

    def test_problem_stops_with_quote_and_fix(self):
        rows = item_reader.errors(item_reader.read(ITEM, self.cache))
        self.assertIn('「確認の道具」 → 画面やコードにある名前に置き換える (何をするものかを書く)', rows[0])
        self.assertIn('読み手の指摘は当たらない', rows[-1])

    def test_quote_not_in_item_is_dropped(self):
        """チケットに無い語句を引いた指摘は、読み手の作り話なので止めない"""
        self.answer = '{"problems": [{"kind": 2, "quote": "乙の段取り", "fix": "書き直す"}]}'
        self.assertEqual(item_reader.read(ITEM, self.cache)['problems'], [])

    def test_same_text_is_read_once(self):
        item_reader.read(ITEM, self.cache)
        again = item_reader.read({**ITEM, 'checked': '別の経緯'}, self.cache)  # 読み手に渡さない欄だけ変えた
        self.assertEqual((len(self.calls), again['cached'], again['cost']), (1, True, 0))
        item_reader.read({**ITEM, 'why': '書き直した本文'}, self.cache)
        self.assertEqual(len(self.calls), 2)

    def test_override_reason_skips_the_reader(self):
        r = item_reader.read({**ITEM, 'checked': '読み手の指摘は当たらない: 確認の道具は本人が名付けた語'}, self.cache)
        self.assertEqual((r['ok'], self.calls), (True, []))

    def test_broken_answer_raises(self):
        self.answer = 'ごめんなさい'
        with self.assertRaises(ValueError):
            item_reader.read(ITEM, self.cache)


class CheckCommand(unittest.TestCase):
    """coord-checkpoint check の読み手の段階: 指摘と、呼べなかったことを返す (止めずに注意で出すのは coord_checkpoint.cmd_check)"""
    def run_check(self, ask):
        import coord_checkpoint
        with tempfile.TemporaryDirectory() as d, mock.patch.object(item_reader, 'owner_context', return_value=('持ち主', '')), \
                mock.patch.object(item_reader, 'ask', side_effect=ask):
            path = os.path.join(d, 'a.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'item': ITEM}, f, ensure_ascii=False)
            return coord_checkpoint.reader_errors(path, ITEM)

    def test_problem_is_returned(self):
        rows = self.run_check(lambda t: ('{"problems": [{"kind": 1, "quote": "確認の道具", "fix": "直す"}]}', 0.001))
        self.assertTrue(rows and '確認の道具' in rows[0])

    def test_clean_item_passes(self):
        self.assertEqual(self.run_check(lambda t: ('{"problems": []}', 0.001)), [])

    def test_reader_down_is_reported(self):
        def down(t):
            raise OSError('読み手のプログラムが無い')
        rows = self.run_check(down)
        self.assertTrue(rows and 'item_reader を呼べなかった' in rows[0])


if __name__ == '__main__':
    unittest.main()
