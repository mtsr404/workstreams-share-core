"""Claude Code の会話の記録 (jsonl) から、ダッシュボードの「窓口とのやりとり」を構築するテスト。
記録の 1 行の読み方 (アダプターの chat_items・CHAT_PREFIXES) と、実行環境が入れる文の見分けを、コアの coord_chat と一緒に試す"""
import json
import os
import shutil
import sys
import tempfile
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_chat  # noqa: E402
import layers  # noqa: E402
import runtime  # noqa: E402

impl = layers.impl('agent')


def line(row):
    return json.dumps(row, ensure_ascii=False).encode()


def user(ts, text):
    return {'type': 'user', 'timestamp': ts, 'uuid': ts + text[:4], 'message': {'role': 'user', 'content': text}}


def tool_result(ts):
    return {'type': 'user', 'timestamp': ts, 'message': {'role': 'user', 'content': [{'type': 'tool_result', 'content': 'ok'}]}}


def queued(ts, text):
    return {'type': 'attachment', 'timestamp': ts, 'attachment': {'type': 'queued_command', 'prompt': text}}


def said(ts, *texts):
    return {'type': 'assistant', 'timestamp': ts, 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': t} for t in texts]}}


def tool_use(ts):
    return {'type': 'assistant', 'timestamp': ts, 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Bash', 'input': {}}]}}


class SyntheticRow(unittest.TestCase):
    def test_synthetic_no_response_is_not_a_reply(self):
        # Claude Code が自分で足す行 (model が <synthetic>) は窓口の本文ではないので、やりとりの欄に出さない
        row = {'type': 'assistant', 'timestamp': 't', 'message': {'model': '<synthetic>', 'role': 'assistant', 'content': [{'type': 'text', 'text': 'No response requested.'}]}}
        self.assertIsNone(impl.chat_items(line(row)))
        self.assertEqual(impl.chat_items(line(said('t', '承知しました。')))[1], [('reply', '承知しました。')])


class ChatPairs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.chat = os.path.join(self.dir, 'chat.json')
        self.logs = []

    def write_log(self, name, rows, mode='w'):
        path = os.path.join(self.dir, name)
        with open(path, mode) as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        if path not in self.logs:
            self.logs.append(path)
        return path

    def refresh(self, budget=coord_chat.READ_BUDGET_BYTES):
        return coord_chat.refresh('wt', path=self.chat, budget=budget, paths_of=lambda _: list(self.logs))

    def stored(self):
        with open(self.chat, encoding='utf-8') as f:
            return f.read()

    def pairs(self):
        return coord_chat.view(self.chat)['pairs']

    def test_reply_is_last_text_before_next_message(self):
        """組の返事は、次の発言か連絡が来る前に窓口が書いた最後の本文。その前の本文とツールの行は返事にしない"""
        self.write_log('a.jsonl', [
            user('2015-03-30T10:00:00Z', '凡例の色はいくつ?'),
            said('2015-03-30T10:00:01Z', '数えます。'), tool_use('2015-03-30T10:00:02Z'), tool_result('2015-03-30T10:00:03Z'),
            said('2015-03-30T10:00:04Z', '途中の文', '凡例は 4 色です。'),
            user('2015-03-30T10:00:05Z', runtime.delivered_text('worker-a', None, None, '片付いた')),
            said('2015-03-30T10:00:06Z', '連絡を受けた。'),
        ])
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()], [('凡例の色はいくつ?', '凡例は 4 色です。')])

    def test_newest_first_and_local_time(self):
        self.write_log('a.jsonl', [user('2015-03-30T10:00:01Z', '前の質問'), said('2015-03-30T10:00:02Z', '前の答え'),
                                   user('2015-03-30T10:00:03Z', '後の質問'), said('2015-03-30T10:00:04Z', '後の答え')])
        self.refresh()
        ps = self.pairs()
        self.assertEqual([p['said'] for p in ps], ['後の質問', '前の質問'])
        self.assertEqual(len(ps[0]['at']), 19)

    def test_system_texts_are_not_owner_words(self):
        """エージェント・実行環境・窓口のスクリプトが入れる文は、本人の発言として数えない"""
        self.write_log('a.jsonl', [
            user('2015-03-30T10:00:00Z', '<system-reminder>y</system-reminder>'),
            user('2015-03-30T10:00:01Z', 'Stop hook feedback: 見出しを付ける'),
            user('2015-03-30T10:00:02Z', 'ダッシュボードからの自動通知です: ANSWER y'),
            user('2015-03-30T10:00:03Z', '[SYSTEM] WAKE-UP'),
            user('2015-03-30T10:00:04Z', '余白は何 px?'), said('2015-03-30T10:00:05Z', '8 px です'),
        ])
        self.refresh()
        self.assertEqual([p['said'] for p in self.pairs()], ['余白は何 px?'])

    def test_queued_child_message_does_not_cut_reply(self):
        """作業の途中に担当の連絡が入っても組は切れない。途中で足された本人の発言は、その後の返事と組になる"""
        self.write_log('a.jsonl', [
            user('2015-03-30T10:00:00Z', '色の一覧を並べて'),
            queued('2015-03-30T10:00:01Z', runtime.delivered_text('worker-a', None, None, '半分まで')),
            said('2015-03-30T10:00:02Z', '色の一覧を並べました。'),
            queued('2015-03-30T10:00:03Z', '濃い順にも'),
            said('2015-03-30T10:00:04Z', '濃い順にも並べます。'),
        ])
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()],
                         [('濃い順にも', '濃い順にも並べます。'), ('色の一覧を並べて', '色の一覧を並べました。')])

    def test_reads_only_new_bytes_and_keeps_pending_reply(self):
        """2 回目からは前に読んだ所の続きだけを読む。途中までの答えは、後で読んだ本文に置き換わる"""
        path = self.write_log('a.jsonl', [user('2015-03-30T10:00:00Z', '質問'), said('2015-03-30T10:00:01Z', '仮の答え')])
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '仮の答え')
        self.write_log('a.jsonl', [said('2015-03-30T10:00:02Z', '決めた答え')], mode='a')
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()], [('質問', '決めた答え')])
        self.assertEqual(json.loads(self.stored())['files'][path]['offset'], os.path.getsize(path))

    def test_partial_last_line_is_read_next_time(self):
        path = self.write_log('a.jsonl', [user('2015-03-30T10:00:00Z', '質問')])
        line = json.dumps(said('2015-03-30T10:00:01Z', '答え'), ensure_ascii=False)
        with open(path, 'a') as f:
            f.write(line[:20])
        self.refresh()
        self.assertIsNone(self.pairs()[0]['reply'])
        with open(path, 'a') as f:
            f.write(line[20:] + '\n')
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '答え')

    def test_budget_splits_the_first_read(self):
        """1 回に読む量には上限があり、読み残した量を返す。繰り返し呼べば最後まで読める"""
        self.write_log('a.jsonl', [user(f'2015-03-30T10:00:{i:02d}Z', f'質問 {i}') for i in range(30)])
        left = self.refresh(budget=500)
        self.assertGreater(left, 0)
        while left:
            left = self.refresh(budget=500)
        self.assertEqual(len(self.pairs()), 30)

    def test_copied_lines_in_another_log_are_counted_once(self):
        """同じ行が 2 つの記録に入っていても、組は 1 つだけ作る"""
        rows = [user('2015-03-30T10:00:00Z', '重なる質問'), said('2015-03-30T10:00:01Z', '重なる答え')]
        self.write_log('a.jsonl', rows)
        self.write_log('b.jsonl', rows + [user('2015-03-30T10:00:02Z', '続き'), said('2015-03-30T10:00:03Z', '続きの答え')])
        self.refresh()
        self.assertEqual([p['said'] for p in self.pairs()], ['続き', '重なる質問'])

    def test_rewritten_log_is_read_from_start(self):
        path = self.write_log('a.jsonl', [user('2015-03-30T10:00:00Z', 'z' * 200)])
        self.refresh()
        self.write_log('a.jsonl', [user('2015-03-30T10:00:01Z', '小さい')])
        self.assertLess(os.path.getsize(path), json.loads(self.stored())['files'][path]['offset'])
        self.refresh()
        self.assertIn('小さい', [p['said'] for p in self.pairs()])

    def test_other_messages_are_stored_without_text(self):
        """担当などから届いた連絡は組の区切りに使うだけで、chat.json に本文を残さない"""
        self.write_log('a.jsonl', [user('2015-03-30T10:00:00Z', runtime.delivered_text('worker-a', None, None, 'q' * 5000))])
        self.refresh()
        self.assertNotIn('qqqq', self.stored())


if __name__ == '__main__':
    unittest.main()
