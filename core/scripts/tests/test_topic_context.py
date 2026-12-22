"""議事録のトピックの文脈の突き合わせ (トピックごとに文脈を書き、書けていない欄を出す)"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_topics  # noqa: E402

DAY = """# 2015-03-08 のトピック

出どころの会議: 棚卸し = 棚卸しの打ち合わせ 2015-03-05 13:10

## 棚卸し

2. 段階の数え方を倉庫の担当と合わせる — Pさん / 棚卸し 00:00:11
   文脈: 中心 = 段階の数え方の統一 / 相手 = Qさんは上の段階だけ別に数えたい / あなた = 出席 (Pさん・Qさんと 3 人) / 前の決定 = 段階は 4 つのまま
6. ラベルの色を誰が決めるか — Qさん / 棚卸し 00:00:22
   文脈: 中心 = ラベルの色 / 相手 = 板の在庫が少ない
7. 棚の写真が今の並びと合っているか — Rさん / 棚卸し 00:00:33
"""


class Context(unittest.TestCase):
    def day(self):
        return coord_topics.parse(DAY, '2015-03-08')

    def test_context_line_is_read_and_missing_parts_listed(self):
        rows = {r['n']: r for g in self.day()['groups'] for r in g['rows']}
        self.assertEqual(rows[2]['context']['相手'], 'Qさんは上の段階だけ別に数えたい')
        self.assertEqual(rows[2]['context']['前の決定'], '段階は 4 つのまま')
        self.assertEqual(rows[2]['context_missing'], [])
        self.assertEqual(rows[6]['context_missing'], ['あなた', '前の決定'])
        self.assertEqual(rows[7]['context_missing'], list(coord_topics.CONTEXT_PARTS))
        self.assertEqual(len(rows), 3)  # 「文脈:」の行はトピックの行に数えない

    def test_check_lists_rows_without_full_context(self):
        bad = dict(coord_topics.check_rows(self.day()))
        self.assertEqual(set(bad), {coord_topics.label('2015-03-08#6'), coord_topics.label('2015-03-08#7')})

    def test_pushbacks_counted_by_context(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, '2015-03-08.md'), 'w', encoding='utf-8') as f:
                f.write(DAY)
            comments = os.path.join(d, 'c.json')
            with open(comments, 'w', encoding='utf-8') as f:
                json.dump({'2015-03-08#6': [{'text': '段階の数はなぜ 4 ?'}, {'text': '要するにラベルの色の話?'}],
                           '2015-03-08#7': [{'text': 'その棚の写真は撮っていないのでは?'}],
                           '2015-03-08#2': [{'text': 'これはPさんに渡す'}, {'text': 'もう済んだ件では', 'at': '2015-03-08 11:00:02'},
                                            {'text': '要するに上の段階だけ別?', 'at': '2015-03-08 10:00:01'}],  # 決まりを入れる前のコメントは、文脈ありの数に入れない
                           '2015-03-08#9': [{'text': 'どの棚の話'}]}, f, ensure_ascii=False)  # ファイルに無い行 (取り下げた行) へのコメント
            # 差し戻しの言い方 (pushback_pattern) と文脈の決まりを入れた時刻 (context_rule_since) はレイヤーの値 (どのレイヤーに置いてもよい)。ここは試しの値を差す
            vals = {'pushback_pattern': r'なぜ|要するに|もう済んだ|どの棚|[?？]\s*$', 'context_rule_since': '2015-03-08 10:30'}
            with mock.patch.object(coord_topics.layers, 'value', lambda k, d=None: vals.get(k, d)):
                st = coord_topics.pushback_stats({'topics_dir': d}, comments_path=comments)[0]
        self.assertEqual((st['rows'], st['with_context'], st['pushbacks'], st['pushed_rows'], st['pushbacks_with_context']), (3, 1, 6, 4, 1))


if __name__ == '__main__':
    unittest.main()
