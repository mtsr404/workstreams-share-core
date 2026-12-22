"""本人のコメントを担当へ渡すとき、同じ語を含む本人の過去の発言も添えるテスト"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'coord-template'))
import coord_common as c

DECISIONS = [
    {'id': 'dec-a', 'child': 'child-a', 'question_id': 'item-old', 'answered_at': '2015-03-23 10:00:01',
     'note': 'この等高線表示は縮尺を変えても崩れない? 崩れるなら何倍から?'},
    {'id': 'dec-b', 'child': 'child-c', 'question_id': 'item-quote', 'answered_at': '2015-03-30 10:00:02',
     'note': '> 既定では切ってある等高線表示なので見本に出さない\nどうして?'},
    {'id': 'dec-c', 'child': 'child-b', 'question_id': 'contour-pr', 'answered_at': '2015-04-01 10:00:03',
     'note': '等高線表示に切り替わる?'},
    {'id': 'dec-d', 'child': 'child-d', 'question_id': 'item-s', 'answered_at': '2015-03-27 10:00:04', 'note': '保存のボタン'},
]


class PastOwnerWords(unittest.TestCase):
    def test_finds_earlier_owner_words_with_same_long_term(self):
        out = c.past_owner_words('等高線表示に切り替わる?', DECISIONS, exclude_question='contour-pr')
        self.assertEqual(len(out), 1)
        self.assertIn('dec-a', out[0])
        self.assertIn('03/23 10:00', out[0])  # 答えた月/日と時刻

    def test_quoted_ai_lines_are_not_owner_words(self):
        out = c.past_owner_words('等高線表示', DECISIONS)
        self.assertFalse(any('dec-b' in line for line in out))

    def test_one_short_term_is_not_enough(self):
        self.assertEqual(c.past_owner_words('保存して', DECISIONS), [])

    def test_two_short_terms_match(self):
        out = c.past_owner_words('保存のボタンが押せない', [dict(DECISIONS[3], note='保存とボタンの色')])
        self.assertEqual(len(out), 1)

    def test_no_terms_no_lines(self):
        self.assertEqual(c.past_owner_words('はい、それで', DECISIONS), [])

    def test_relay_text_carries_past_words(self):
        item = {'id': 'contour-pr', 'title': '地図の表示の切り替え', 'decide': '切り替えを入れるか'}
        answer = {'question_id': 'contour-pr', 'choices': [], 'note': '等高線表示に切り替わる?'}
        text = c.auto_relay_comment_text(item, answer, decisions=DECISIONS)
        self.assertIn('同じ言葉が出た本人の前の言葉', text)
        self.assertIn('dec-a', text)
        self.assertNotIn('dec-c', text)

    def test_relay_text_without_hits_is_unchanged(self):
        item = {'id': 'i', 'title': 't', 'decide': 'd'}
        answer = {'question_id': 'i', 'choices': [], 'note': 'よし'}
        self.assertNotIn('前の言葉', c.auto_relay_comment_text(item, answer, decisions=DECISIONS))


class ChatWordsAndShortKana(unittest.TestCase):
    """窓口との会話での本人の発言も探す。2 字のカタカナの語は、ありふれた語なら当てない"""

    def test_chat_words_with_short_kana_are_found_and_answer_copies_are_not(self):
        import os, json, tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'w.jsonl')
            with open(p, 'w') as f:
                for r in ({'id': 'word-a', 'at': '2015-04-01 10:00:05', 'place': 'front-x', 'text': 'ピンの色は赤にそろえる'},
                          {'id': 'word-b', 'at': '2015-04-02 10:00:06', 'place': '一覧', 'text': '[チケット item-b への答え] 選択: / ピンの数は'}):
                    f.write(json.dumps(r, ensure_ascii=False) + '\n')
            out = c.past_owner_words('ピンの数は', c.owner_words_as_notes(p))
        self.assertEqual(len(out), 1)
        self.assertIn('word-a', out[0])

    def test_common_short_kana_is_ignored(self):
        notes = [{'id': f'note-{i}', 'note': f'メモを読んで {i}', 'answered_at': '2015-03-27 14:30'} for i in range(8)]
        self.assertEqual(c.past_owner_words('メモ読ませて', notes), [])

if __name__ == '__main__':
    unittest.main()
