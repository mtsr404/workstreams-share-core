"""実行環境から様子を取れない子の状態 (コアの coord_common.transcript_tail_state) を、Claude Code の会話の記録 (jsonl) で確認する。
記録の保存先の形 (<フォルダ>/-<パス>-< worktree >/<セッション>.jsonl) と行の形はこのアダプターのもの"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template'))
import coord_common  # noqa: E402


class TranscriptTail(unittest.TestCase):
    def test_transcript_tail(self):
        with tempfile.TemporaryDirectory() as d:
            folder = os.path.join(d, '-home-p-trees-child-a')
            os.makedirs(folder)
            with open(os.path.join(folder, 'sess-a.jsonl'), 'w') as f:
                for row in ({'type': 'user', 'message': {'content': '表に合計の行を足して'}, 'timestamp': '2015-03-18T13:00:01Z'},
                            {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': '確認の返事が来るまで止める'}]}, 'timestamp': '2015-03-18T13:00:02Z'},
                            {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': 'Bash'}]}, 'timestamp': '2015-03-18T13:00:03Z'}):
                    f.write(json.dumps(row, ensure_ascii=False) + '\n')
            role, text, at = coord_common.transcript_tail_state('child-a', roots=(d,))
        self.assertEqual((role, text), ('assistant', '確認の返事が来るまで止める'))
        self.assertIsNone(coord_common.transcript_tail_state('child-z', roots=('/nonexistent',)))


if __name__ == '__main__':
    unittest.main()
