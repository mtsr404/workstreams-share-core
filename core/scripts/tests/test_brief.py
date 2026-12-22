"""窓口の要約の正本 (coord_brief) のテスト。圧縮の後に要約から再起動する"""
import os
import sys
import time
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_brief as cb  # noqa: E402

NOW = time.mktime(time.strptime('2015-03-25 20:00:30', '%Y-%m-%d %H:%M:%S'))


def block(i, at, err, child='child-c'):
    return {'id': i, 'at': at, 'child': child, 'errors': [err]}


class InProgress(unittest.TestCase):
    def test_places_and_last_stop(self):
        """要約から再起動した窓口が、出しかけのチケットのフォルダをもう一度探さずに済むよう、フォルダと最後の止まりを出す。
        出し直した後の止まり・答え済みの質問・6 時間より前の止まりは出さない"""
        state = {'todo_drafts': [{'id': 'draft-a', 'child': 'child-a', 'title': '凡例の下書き', 'drafted_at': '2015-03-25 16:00:01'}],
                 'todo_waiting': [{'id': 'wait-a', 'child': 'child-b', 'title': '縮尺の待ち'}],
                 'todo': [{'id': 'open-a', 'child': 'child-c', 'title': '色を替えた版', 'published_at': '2015-03-25 19:00:03'}],
                 'questions': [{'id': 'ask-a'}]}
        blocks = [block('wait-a', '2015-03-25 17:00:01', '前の版の止まり'), block('wait-a', '2015-03-25 18:00:02', '凡例の色が三つ足りない'),
                  block('open-a', '2015-03-25 18:00:04', '色を替える前の止まり'), block('ask-a', '2015-03-25 18:00:05', '答えた質問'),
                  block('gone-a', '2015-03-25 19:00:06', '縮尺の欄が空'), block('old-a', '2015-03-25 13:00:01', '7 時間前')]
        rows = {r[0]: r for r in cb.in_progress(state, blocks, NOW)}
        self.assertEqual(set(rows), {'wait-a', 'gone-a', 'draft-a'})
        self.assertEqual((rows['wait-a'][3], rows['wait-a'][4]), ('待ち', '凡例の色が三つ足りない'))
        self.assertTrue(rows['gone-a'][3].startswith('どこにも無い'))
        self.assertEqual(rows['draft-a'][3], '下書き')
        self.assertEqual([r[0] for r in cb.in_progress(state, blocks, NOW)][0], 'gone-a')  # 止まった時刻の新しい順に並ぶ


class BriefText(unittest.TestCase):
    def test_sections(self):
        state = {'todo': [{'id': 'open-a', 'child': 'child-c', 'title': '色'}],
                 'todo_waiting': [{'id': 'wait-a', 'child': 'child-c', 'title': '縮尺', 'waiting_reason': '担当が凡例の色を数えている'}]}
        words = [{'at': '2015-03-25 19:00:07', 'place': 'front-x', 'id': 'word-a', 'text': '地図の縮尺を一段だけ下げて'}]
        answers = [{'question_id': 'open-a', 'at': '2015-03-25 19:00:08', 'note': '凡例の字が小さい。'}]
        decisions = {'rows': [{'id': 'item-c', 'title': '地図の縮尺', 'choices': ['次の版で替える'], 'answered_at': '2015-03-25 18:00:09'}]}
        queue = {'rows': [{'title': '担当の質問 child-c: 縮尺', 'age_min': 7}]}
        text = cb.brief_text(state, [], words, answers, decisions, queue, notes='本人は地図の画像で確認する', now_s=NOW)
        for part in ('## 窓口の進行中の操作', '### 開いている (1 件)', '待つ理由: 担当が凡例の色を数えている', '- child-c: open-a (開いている), wait-a (待ち)',
                     '地図の縮尺を一段だけ下げて', '凡例の字が小さい。 (まだ渡していない)', 'item-c 地図の縮尺: 次の版で替える',
                     '1. 担当の質問 child-c: 縮尺 (7 分)', '本人は地図の画像で確認する'):
            self.assertIn(part, text)

    def test_words_are_newest_first_by_time_not_by_file_order(self):
        # 後から取り込んだ古い答えは記録の末尾に入る。ファイルの順で読むと、それを直近の発言として出していた
        words = [{'at': '2015-03-25 19:00:07', 'id': 'word-new', 'text': '縮尺を一段だけ下げて'},
                 {'at': '2015-03-01 10:00:00', 'id': 'word-old', 'text': '[チケット a への答え] 凡例を左上に'}]
        text = cb.brief_text({}, [], words, [], [], {}, now_s=NOW)
        self.assertLess(text.index('word-new'), text.index('word-old'))

    def test_empty(self):
        text = cb.brief_text({}, [], [], [], [], {}, now_s=NOW)
        self.assertIn('(出しかけのチケットは無い)', text)
        self.assertIn('## キュー', text)


if __name__ == '__main__':
    unittest.main()
