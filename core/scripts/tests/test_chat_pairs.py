"""ダッシュボードの「窓口とのやりとり」(本人が投げた質問とその答えの一覧を切り替えて見る欄) のテスト。
会話の記録の 1 行の読み方はエージェントのアダプター (agent.chat_items) が持つ。ここでは試しの読み方 (1 行 = {"at", "items"} の JSON) に差し替えて、
コアの構築の仕方 (返事の区切り・読み残し・重なり) を確認する。特定のエージェントの記録の読み方は、そのアダプターのテストで確認する"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_chat  # noqa: E402


def fake_items(line):
    row = json.loads(line)
    return (row['at'], [tuple(x) for x in row['items']]) if row.get('items') else None


def user(at, text):
    return {'at': at, 'items': [['user', text]]}


def queued(at, text):
    return {'at': at, 'items': [['queued', text]]}


def said(at, text):
    return {'at': at, 'items': [['reply', text]]}


def tool(at):
    return {'at': at}


class ChatPairs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.chat = os.path.join(self.dir, 'chat.json')
        self.logs = []
        p = mock.patch.object(coord_chat.agent, 'chat_items', fake_items)
        p.start()
        self.addCleanup(p.stop)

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

    def pairs(self):
        return coord_chat.view(self.chat)['pairs']

    def test_reply_is_last_text_before_next_message(self):
        """返事 = 次の発言か連絡が届く前に、窓口が書いた最後の本文。ほかからの連絡の後に書いた本文は、本人への返事に数えない"""
        self.write_log('a.jsonl', [
            user('2015-03-30 10:00:01', '縮尺の目盛りは何本?'), said('2015-03-30 10:00:02', '数えます。'), tool('2015-03-30 10:00:03'),
            said('2015-03-30 10:00:04', '目盛りは 4 本でした。'),
            user('2015-03-30 10:00:05', '窓口から: 担当の報告'), said('2015-03-30 10:00:06', '報告を受けました。')])
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()], [('縮尺の目盛りは何本?', '目盛りは 4 本でした。')])

    def test_answer_after_messages_goes_to_the_quoted_pair_and_reports_fold(self):
        """連絡をはさんだ後でも、頭に本人の発言を引いた本文はその発言の組の返事になる。引いていない本文は組の下の reports (この間の窓口の報告) に畳む"""
        self.write_log('a.jsonl', [
            user('2015-03-30 10:00:01', '凡例の箱を地図の左上に移せる?'), said('2015-03-30 10:00:02', '受けた。担当に回す。'),
            user('2015-03-30 10:00:03', '窓口から: 担当の報告 1'), said('2015-03-30 10:00:04', '担当の報告を一覧に足した。'),
            user('2015-03-30 10:00:05', '窓口から: 担当の報告 2'),
            said('2015-03-30 10:00:06', '> 凡例の箱を地図の左上に移せる?\n移せる。左上に移した図を一覧に出した。')])
        self.refresh()
        [p] = self.pairs()
        self.assertIn('左上に移した図を一覧に出した', p['reply'])
        self.assertIn('受けた。担当に回す。', p['reply'])
        self.assertEqual([r['text'] for r in p['reports']], ['担当の報告を一覧に足した。'])

    def test_quote_of_an_older_question_goes_to_that_pair(self):
        """新しい発言の後でも、前の発言を引いた本文は前の発言の組に入る"""
        self.write_log('a.jsonl', [
            user('2015-03-30 10:00:01', '凡例の箱を地図の左上に移せる?'), user('2015-03-30 10:00:02', '川の色はもう少し濃くできる?'),
            said('2015-03-30 10:00:03', '> 凡例の箱を地図の左上に移せる?\n移せる。'), said('2015-03-30 10:00:04', '> 川の色はもう少し濃くできる?\n濃くした。')])
        self.refresh()
        got = {p['said']: p['reply'] for p in self.pairs()}
        self.assertTrue(got['凡例の箱を地図の左上に移せる?'].endswith('移せる。'))
        self.assertTrue(got['川の色はもう少し濃くできる?'].endswith('濃くした。'))
        self.assertNotIn('移せる。', got['川の色はもう少し濃くできる?'])

    def test_reply_quoting_owner_wins_over_later_unrelated_text(self):
        """質問を引いて答えた本文の後に、引いていない別件の本文が続いたら、返事は引いた方。2 回に分けて読んでも結果は変わらない"""
        q = '【地図の係から】川の色が薄すぎる。 どうしてだろう?'
        rows = [user('2015-03-30 10:00:01', q), said('2015-03-30 10:00:02', '「川の色が薄すぎる。どうしてだろう?」への答え: 透明度が 40% でした。'),
                said('2015-03-30 10:00:03', '橋の絵を地図の右下に置いた。')]
        self.write_log('a.jsonl', rows[:2])
        self.refresh()
        self.write_log('a.jsonl', rows[2:] + [user('2015-03-30 10:00:04', '窓口から: 担当の報告')], mode='a')
        self.refresh()
        self.assertTrue(self.pairs()[0]['reply'].endswith('透明度が 40% でした。'))

    def test_later_text_that_also_quotes_or_no_quote_keeps_last(self):
        self.write_log('a.jsonl', [user('2015-03-30 10:00:01', '短い'), said('2015-03-30 10:00:02', '前'), said('2015-03-30 10:00:03', '後')])
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '後')
        self.write_log('b.jsonl', [user('2015-03-30 11:00:01', '川の色が薄すぎる理由を調査して'), said('2015-03-30 11:00:02', '川の色が薄すぎる理由: 透明度'),
                                   said('2015-03-30 11:00:03', '川の色が薄すぎる理由をもう一度: 線の太さ')])
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '川の色が薄すぎる理由をもう一度: 線の太さ')

    def test_core_notices_are_not_owner_words(self):
        self.write_log('a.jsonl', [user('2015-03-30 10:00:01', 'ダッシュボードからの自動通知です: ANSWER x'),
                                   user('2015-03-30 10:00:02', 'CHILD-WAKE child-a'), user('2015-03-30 10:00:03', '地図を北向きに'),
                                   said('2015-03-30 10:00:04', '向けます')])
        self.refresh()
        self.assertEqual([p['said'] for p in self.pairs()], ['地図を北向きに'])

    def test_queued_other_message_does_not_cut_reply(self):
        """途中に届いたほかからの連絡では組を区切らない。本人の言葉が途中に届いたら、それも 1 組にする"""
        self.write_log('a.jsonl', [user('2015-03-30 10:00:01', '地図に川を足して'), queued('2015-03-30 10:00:02', '窓口から: 途中の報告'),
                                   said('2015-03-30 10:00:03', '川を足しました。'), queued('2015-03-30 10:00:04', 'それと橋も'),
                                   said('2015-03-30 10:00:05', '橋も描きます。')])
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()],
                         [('それと橋も', '橋も描きます。'), ('地図に川を足して', '川を足しました。')])

    def test_notice_between_replies_keeps_the_answer(self):
        """作業の終わりの通知 (区切りにはしない届いた文) が間に入ったら、その前の返事 (本人への答え) を落とさない。
        通知への対応の本文が答えを上書きして、本人の質問の答えが一覧に出ないのを防ぐ。答えが先、対応が後に並ぶ"""
        notice = '<task-notification><task-id>b1</task-id><status>completed</status></task-notification>'
        rows = [user('2015-03-30 10:00:01', '地図の縮尺は?'), said('2015-03-30 10:00:02', '縮尺は 1 万分の 1 です。'),
                user('2015-03-30 10:00:03', notice), said('2015-03-30 10:00:04', 'テストの監視が終わりました。')]
        self.write_log('a.jsonl', rows)
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '縮尺は 1 万分の 1 です。\n\nテストの監視が終わりました。')
        self.write_log('a.jsonl', [user('2015-03-30 10:00:05', 'ありがとう、次の質問')], mode='a')
        self.refresh()
        pair = [p for p in self.pairs() if p['said'].startswith('地図の縮尺')][0]
        self.assertEqual(pair['reply'], '縮尺は 1 万分の 1 です。\n\nテストの監視が終わりました。')

    def test_notice_without_earlier_reply_changes_nothing(self):
        notice = '<task-notification><task-id>b1</task-id></task-notification>'
        self.write_log('a.jsonl', [user('2015-03-30 10:00:01', '縮尺は?'), user('2015-03-30 10:00:02', notice), said('2015-03-30 10:00:03', '4 本です。')])
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()], [('縮尺は?', '4 本です。')])

    def test_reply_parts_are_capped_to_three(self):
        notice = '<task-notification><task-id>b1</task-id></task-notification>'
        rows = [user('2015-03-30 10:00:01', '地図を作って')]
        for i in range(5):
            rows += [said(f'2015-03-30 10:00:{10 + 2 * i}', f'返事 {i}'), user(f'2015-03-30 10:00:{11 + 2 * i}', notice)]
        self.write_log('a.jsonl', rows)
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '返事 2\n\n返事 3\n\n返事 4')

    def test_reads_only_new_bytes_and_partial_line_next_time(self):
        path = self.write_log('a.jsonl', [user('2015-03-30 10:00:01', '縮尺は?'), said('2015-03-30 10:00:02', '書きかけ')])
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '書きかけ')
        line = json.dumps(said('2015-03-30 10:00:03', '書き終わり'), ensure_ascii=False)
        with open(path, 'a') as f:
            f.write(line[:10])
        self.refresh()
        self.assertEqual(self.pairs()[0]['reply'], '書きかけ')
        with open(path, 'a') as f:
            f.write(line[10:] + '\n')
        self.refresh()
        self.assertEqual([(p['said'], p['reply']) for p in self.pairs()], [('縮尺は?', '書き終わり')])
        with open(self.chat, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['files'][path]['offset'], os.path.getsize(path))

    def test_budget_and_copies(self):
        """読む量には 1 回ごとの上限があり、残りは次の回から続けて読む。同じ行が別の記録に写っていても 1 組に数える"""
        rows = [user(f'2015-03-30 10:00:{i:02d}', f'質問 {i}') for i in range(30)]
        self.write_log('a.jsonl', rows)
        self.write_log('b.jsonl', rows[:5])
        left = self.refresh(budget=500)
        self.assertGreater(left, 0)
        while left:
            left = self.refresh(budget=500)
        self.assertEqual(len(self.pairs()), 30)

    def test_without_agent_layer_nothing_is_read(self):
        self.write_log('a.jsonl', [user('2015-03-30 10:00:01', '縮尺は?')])
        with mock.patch.object(coord_chat.agent, 'chat_items', lambda line: None):
            self.refresh()
        self.assertEqual(self.pairs(), [])


if __name__ == '__main__':
    unittest.main()
