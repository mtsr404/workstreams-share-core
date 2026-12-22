"""Claude Code の会話記録 (jsonl・worktree のパスを - でつないだフォルダ) から、 worktree で最後に話したセッションの最後の発言を読む
(コアの transcript_tail_state も一緒に流す)"""
import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_common  # noqa: E402

ASK = '窓口へ: 凡例の版を分けたいので、 worktree をもう一つ用意して。'


def utc(t):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


def write_transcript(folder, name, rows):
    with open(os.path.join(folder, f'{name}.jsonl'), 'w', encoding='utf-8') as f:
        for role, text, t in rows:
            content = [{'type': 'text', 'text': text}] if role == 'assistant' else text
            f.write(json.dumps({'type': role, 'message': {'content': content}, 'timestamp': utc(t)}, ensure_ascii=False) + '\n')


class TwoSessionsInOneWorkplace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.folder = os.path.join(self.root, '-Users-x-worktrees-app-kid-y')
        os.makedirs(self.folder)
        self.now = time.time()
        write_transcript(self.folder, 's-old', [('user', '版を分けて', self.now - 5400), ('assistant', ASK + '用意できたら移る。', self.now - 40 * 60)])
        write_transcript(self.folder, 's-new', [('user', '線を細く', self.now - 900), ('assistant', '線の太さを詰めている', self.now - 90)])
        write_transcript(self.folder, 's-yesterday', [('assistant', '前の日の締め', self.now - 29 * 3600)])
        os.utime(os.path.join(self.folder, 's-yesterday.jsonl'), (self.now - 29 * 3600, self.now - 29 * 3600))

    def test_the_last_talking_session_is_read_not_the_last_written_file(self):
        # 古い記録のファイルに題の行 (custom-title) が足されて更新時刻が新しくなっても、発言の時刻で最後のセッションを選ぶ
        old = os.path.join(self.folder, 's-new.jsonl')
        write_transcript(self.folder, 's-new', [('assistant', '一日前の書きかけ', self.now - 27 * 3600)])
        with open(old, 'a') as f:
            f.write(json.dumps({'type': 'custom-title', 'title': '試しの題'}) + '\n')
        os.utime(old, (self.now, self.now))
        role, text, _ = coord_common.transcript_tail_state('kid-y', roots=(self.root,), now_s=self.now)
        self.assertIn('worktree をもう一つ', text)


if __name__ == '__main__':
    unittest.main()
