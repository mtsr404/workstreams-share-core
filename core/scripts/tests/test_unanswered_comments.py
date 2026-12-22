"""開いたチケットに本人がコメント (選択なし) だけを書き、6 時間を過ぎても返事も閉じも無いものを一覧に出す (coord_common.unanswered_comment_items)。
返事のあったチケット・閉じたチケット・まだ新しいコメント・選択肢を選んだ答えは出さない"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402

NOW = time.mktime(time.strptime('2015-04-18 10:00:09', '%Y-%m-%d %H:%M:%S'))


class Unanswered(unittest.TestCase):
    def test_only_the_old_unreplied_comment_is_listed(self):
        todo = [{'id': 'item-p', 'status': 'open'}, {'id': 'item-q', 'status': 'open', 'reply_at': '2015-04-17 10:00:04'},
                {'id': 'item-r', 'status': 'closed'}, {'id': 'item-s', 'status': 'open'}, {'id': 'item-t', 'status': 'open'}]
        answers = [{'question_id': 'item-p', 'note': '凡例の色はいくつ?', 'choices': [], 'at': '2015-04-15 10:00:01'},
                   {'question_id': 'item-q', 'note': '見出しを短く', 'choices': [], 'at': '2015-04-17 10:00:03'},  # 返事が後にある
                   {'question_id': 'item-r', 'note': '済んだ', 'choices': [], 'at': '2015-04-15 10:00:02'},  # 閉じた
                   {'question_id': 'item-s', 'note': '今朝の分', 'choices': [], 'at': '2015-04-18 10:00:05'},  # NOW から 6 時間以内
                   {'question_id': 'item-t', 'note': '案 2 で', 'choices': ['案 2'], 'at': '2015-04-15 10:00:02'}]  # 選択の答え
        got = [t['id'] for t, _ in coord_common.unanswered_comment_items(todo, answers, NOW)]
        self.assertEqual(got, ['item-p'])


if __name__ == '__main__':
    unittest.main()
