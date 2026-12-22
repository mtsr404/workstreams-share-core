"""本人のコメントを分けた結果 (差し戻しかどうかと理由) も、差し戻しの行として数える。
手で書いた監査の記録だけを数えると、コメントにしか残っていない差し戻しが次に直す候補に上がらない"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402
import coord_rejections  # noqa: E402

ANSWERS = [{'at': '2015-03-10 10:00:01', 'question_id': 'item-a', 'note': '凡例の記号が読めない'},
           {'at': '2015-03-10 10:00:02', 'question_id': 'item-x', 'note': '見た'},
           {'at': '2015-03-10 10:00:03', 'question_id': 'item-b', 'note': '手で数える所が増えるのは嫌だ'},
           {'at': '2015-03-10 09:00:01', 'question_id': 'item-c', 'note': '前に頼んだ色の順が抜けた'}]
CLASSIFIED = {'0': {'rejection': True, 'reasons': ['言葉が分からない']},
              '1': {'rejection': False, 'reasons': []},
              '2': {'rejection': True, 'reasons': ['あなたの手間が増える', '使う場面を考えていない']},
              '3': {'rejection': True, 'reasons': ['前に言ったことが抜けた']}}
AUDIT = [{'at': '2015-03-10 09:00:01', 'item': 'item-c', 'kind': '抜け・埋もれ', 'by': 'owner'},
         {'at': '2015-03-10 09:30', 'item': 'item-d', 'kind': '言葉の読み替え', 'by': 'auditor'}]


class Rows(unittest.TestCase):
    def test_classified_rejections_are_counted_without_doubling_the_audit_log(self):
        rows = coord_rejections.owner_rejection_rows(AUDIT, CLASSIFIED, ANSWERS)
        self.assertEqual([(r['item'], r['kind']) for r in rows],
                         [('item-c', '抜け・埋もれ'), ('item-a', '見出し・文脈が分からない'),
                          ('item-b', '本人の手間'), ('item-b', '使う場面を考えていない')])

    def test_they_become_candidates(self):
        now = time.mktime(time.strptime('2015-03-10 11:00', '%Y-%m-%d %H:%M'))
        rows = coord_rejections.owner_rejection_rows(AUDIT, CLASSIFIED, ANSWERS)
        kinds = [k for k, _, _ in coord_common.next_improvement_candidates(rows, [], [], now)]
        self.assertIn('見出し・文脈が分からない', kinds)  # 分けた理由は、監査の記録が使う種類の名前に読み替わる
        self.assertIn('使う場面を考えていない', kinds)


if __name__ == '__main__':
    unittest.main()
