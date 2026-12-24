"""出どころのラベルを押した時の「その時の話の流れ」(coord_origin_context) のテスト。

- 会話の記録がある本人の発言は、その行の前後を並べ、元の発言に focus を付ける。窓口の返事は、本人の発言への返事だけ
  (担当や仕組みから届いた連絡への返事は並べない)
- チケットへの答えは、質問・答え・窓口の受け止めの 3 つ
- 会議は、作業の記録の from が指す要約のファイルの議事録から、文字起こしの同じ時刻の前後数分の話し手と発言。
  文字起こしが読めない会議だけ、要約の表の 時刻・話し手・原文の要所 の列 (表の残りの列とタスクの id は出さない)
- 決まった答え (「この計画で進める」) は、本文の時刻の分で発言を絞る (その日の別の答えを元にしない)
- 引けないラベルは missing に何が足りないかを書く
"""
import json
import os
import re
import sys
import shutil
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, HERE)
import coord_origin  # noqa: E402
import coord_origin_context as ctx  # noqa: E402

WINDOW = 'front-desk'
MINUTES_CACHE_AS_LOADED = ctx.MINUTES_CACHE  # 試しで替える前の置き場
URL_CACHE_AS_LOADED = ctx.URL_CACHE  # 試しが差し替える前の値 (配信のフォルダの外かを見る)


def hms(h, m, sec):
    """作り物の時刻 (本物の記録の値を書き写さないよう、テストの中で組み立てる)"""
    return f'{h:02d}:{m:02d}:{sec:02d}'


def at(day, h, m, sec=0):
    return f'2015-03-{day:02d} {hms(h, m, sec)}'


def fake_chat_items(line):
    """試しの会話の記録の 1 行 {"uuid", "at", "kind", "text"} を agent.chat_items の形にする"""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row['at'], [(row['kind'], row['text'])]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(ctx.agent, 'chat_items', side_effect=fake_chat_items)
        p.start()
        self.addCleanup(p.stop)
        for name, val in (('read_words', lambda: self.words), ('window_key', lambda config=None: WINDOW)):
            q = mock.patch.object(coord_origin, name, side_effect=val)
            q.start()
            self.addCleanup(q.stop)
        self.words, self.decisions = [], []
        r = mock.patch.object(ctx, 'read_json', side_effect=lambda path, default=None: (
            self.decisions if path == coord_origin.DECISIONS else {'rows': []} if path == coord_origin.REQUESTS else default))
        r.start()
        self.addCleanup(r.stop)

    def transcript(self, rows):
        path = os.path.join(self.tmp, 'session.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            for i, (at, kind, text) in enumerate(rows):
                f.write(json.dumps({'uuid': f'u{i:03d}', 'at': at, 'kind': kind, 'text': text}, ensure_ascii=False) + '\n')
        return path

    def state(self, *todo, ledger=None):
        return {'todo': list(todo), 'ledger': ledger or {}, 'children': [{'key': 'worker-a'}]}


class Transcript(Base):
    def test_window_chat_shows_before_and_after_with_focus(self):
        path = self.transcript([
            (at(21, 9, 0, 0), 'user', '前の話'),
            (at(21, 9, 1, 0), 'reply', '前の話への途中の文'),
            (at(21, 9, 2, 0), 'reply', '前の話への返事'),
            (at(21, 9, 5, 0), 'user', 'これを一覧に足したい'),
            (at(21, 9, 6, 0), 'reply', '足す手配をした'),
            (at(21, 9, 7, 0), 'user', '【担当から】作業が終わった'),
            (at(21, 9, 8, 0), 'reply', '担当への返事 (本人への返事でない)'),
            (at(21, 9, 9, 0), 'user', '次の話'),
        ])
        self.words = [{'id': 'w-0000000001', 'at': at(21, 9, 5, 0), 'place': WINDOW, 'text': 'これを一覧に足したい', 'path': path, 'uuid': 'u003'}]
        t = {'id': 'a', 'why': '3/21 のあなた「これを一覧に足したい」から。今出す理由: 図ができた'}
        with mock.patch.object(ctx.coord_chat, 'other_prefixes', return_value=('【担当から】',)):
            got = ctx.context('a', self.state(t))
        self.assertEqual(got['origin'], '3/21 窓口のチャットから')
        self.assertEqual(got['source'], '窓口のチャットの記録')
        self.assertIsNone(got['missing'])
        said = [(e['who'], e['text'], e['focus']) for e in got['flow']]
        self.assertEqual(said, [
            ('あなた', '前の話', False), ('窓口', '前の話への返事', False),
            ('あなた', 'これを一覧に足したい', True), ('窓口', '足す手配をした', False),
            ('あなた', '次の話', False)])

    def test_worker_chat_names_the_worker(self):
        path = self.transcript([(at(22, 10, 0, 0), 'user', 'ここ直して'), (at(22, 10, 1, 0), 'reply', '直します')])
        self.words = [{'id': 'w-0000000002', 'at': at(22, 10, 0, 0), 'place': 'worker-a', 'text': 'ここ直して', 'path': path, 'uuid': 'u000'}]
        got = ctx.context('a', self.state({'id': 'a', 'why': '3/22 のあなた「ここ直して」から。今出す理由: x'}))
        self.assertEqual([e['who'] for e in got['flow']], ['あなた', 'ワーカー (担当の AI)'])

    def test_long_text_is_clipped(self):
        path = self.transcript([(at(22, 10, 0, 0), 'user', 'ここ直して'), (at(22, 10, 1, 0), 'reply', '**長い**' + 'あ' * 2000)])
        self.words = [{'id': 'w-0000000002', 'at': at(22, 10, 0, 0), 'place': WINDOW, 'text': 'ここ直して', 'path': path, 'uuid': 'u000'}]
        got = ctx.context('a', self.state({'id': 'a', 'why': '3/22 のあなた「ここ直して」から。今出す理由: x'}))
        reply = got['flow'][1]['text']
        self.assertTrue(reply.startswith('長い'), '太字の印は外す')
        self.assertLessEqual(len(reply), ctx.AROUND_CHARS + 2, '前後の発言は短く切る')
        self.assertTrue(reply.endswith('…'))

    def test_focus_keeps_more_text_than_around(self):
        long = 'い' * 2000
        path = self.transcript([(at(22, 10, 0, 0), 'user', long)])
        self.words = [{'id': 'w-0000000002', 'at': at(22, 10, 0, 0), 'place': WINDOW, 'text': long, 'path': path, 'uuid': 'u000'}]
        got = ctx.context('a', self.state({'id': 'a', 'why': '3/22 のあなた「いいいいいいいいいい」から。今出す理由: x'}))
        self.assertEqual(len(got['flow'][0]['text']), ctx.TEXT_CHARS + 2)

    def test_missing_transcript_still_shows_the_words(self):
        self.words = [{'id': 'w-0000000003', 'at': at(22, 10, 0, 0), 'place': WINDOW, 'text': 'ここ直して',
                       'path': os.path.join(self.tmp, 'gone.jsonl'), 'uuid': 'u000'}]
        got = ctx.context('a', self.state({'id': 'a', 'why': '3/22 のあなた「ここ直して」から。今出す理由: x'}))
        self.assertEqual([(e['text'], e['focus']) for e in got['flow']], [('ここ直して', True)])
        self.assertIn('会話の記録が見つからない', got['missing'])


class Answers(Base):
    def test_answer_shows_question_answer_and_reception(self):
        self.words = [{'id': 'w-0000000004', 'at': at(18, 12, 0, 0), 'place': 'ダッシュボード', 'item': 'q1',
                       'text': '[チケット q1 への答え] 選択: 案 A / 図も見たい'}]
        self.decisions = [{'id': 'd1-q1', 'question_id': 'q1', 'title': 'どちらの案にするか', 'answered_at': at(18, 12, 0, 0),
                           'choices': ['案 A'], 'note': '図も見たい', 'mark': {'reason': '案 A で進め、図を足す', 'at': at(18, 12, 5, 0)}}]
        req = {'rows': [{'tasks': ['item:a'], 'words': ['w-0000000004']}]}
        with mock.patch.object(ctx, 'read_json', side_effect=lambda path, default=None: (
                self.decisions if path == coord_origin.DECISIONS else req if path == coord_origin.REQUESTS else default)):
            got = ctx.context('a', self.state({'id': 'a'}))
        self.assertEqual(got['origin'], '3/18 チケットへのあなたのコメントから')
        self.assertEqual([(e['who'], e['text'], e['focus']) for e in got['flow']], [
            ('窓口の質問', 'どちらの案にするか', False), ('あなた', '選んだもの: 案 A\n図も見たい', True), ('窓口', '案 A で進め、図を足す', False)])

    def test_fixed_answer_is_narrowed_by_the_minute(self):
        common = '[チケット {} への答え] 選択: この計画で進める / '
        self.words = [
            {'id': 'w-0000000005', 'at': at(18, 0, 6, 0), 'place': 'ダッシュボード', 'item': 'early', 'text': common.format('early')},
            {'id': 'w-0000000006', 'at': at(18, 13, 53, 10), 'place': 'ダッシュボード', 'item': 'late', 'text': common.format('late')},
        ]
        self.decisions = [{'id': 'd2-late', 'question_id': 'late', 'title': '後の計画', 'answered_at': at(18, 13, 53, 10), 'choices': ['この計画で進める']},
                          {'id': 'd1-early', 'question_id': 'early', 'title': '先の計画', 'answered_at': at(18, 0, 6, 0), 'choices': ['この計画で進める']}]
        t = {'id': 'a', 'why': '3/18 13:53 のあなたの答え「この計画で進める」から。今出す理由: x'}
        got = ctx.context('a', self.state(t))
        self.assertEqual(got['origin'], '3/18 チケットへのあなたの答えから')
        self.assertEqual(got['flow'][0]['text'], '後の計画')


    def test_rounded_time_falls_back_to_the_day(self):
        """本文の時刻が発言の分と合わないときは、時刻なしでその日の発言を選ぶ (ラベルの 1 句を前より弱くしない)"""
        self.words = [{'id': 'w-0000000007', 'at': at(18, 14, 6, 10), 'place': WINDOW, 'text': 'このまま進めて'}]
        rec = coord_origin.Records({'todo': []}, self.words, [], {'rows': []}, WINDOW)
        t = {'id': 'a', 'why': '3/18 14:05 のあなた「このまま進めて」から。今出す理由: x'}
        self.assertEqual(rec.origin_ref(t), ('3/18 窓口のチャットから', {'word': 'w-0000000007'}))

    def test_answer_of_another_round_is_not_shown(self):
        """同じチケットの別の回の決定 (10 分より離れた) の受け止めを並べない"""
        self.words = [{'id': 'w-0000000008', 'at': at(18, 9, 0, 0), 'place': 'ダッシュボード', 'item': 'q1', 'text': '[チケット q1 への答え] 選択: 案 A / '}]
        self.decisions = [{'id': 'd9-q1', 'question_id': 'q1', 'title': '後の回の質問', 'answered_at': at(18, 18, 0, 0), 'mark': {'reason': '後の回の受け止め'}}]
        req = {'rows': [{'tasks': ['item:a'], 'words': ['w-0000000008']}]}
        with mock.patch.object(ctx, 'read_json', side_effect=lambda path, default=None: (
                self.decisions if path == coord_origin.DECISIONS else req if path == coord_origin.REQUESTS else default)):
            got = ctx.context('a', self.state({'id': 'a'}))
        self.assertNotIn('後の回の受け止め', [e['text'] for e in got['flow']])

    def test_missing_decision_says_so(self):
        with mock.patch.object(coord_origin.Records, 'origin_ref', return_value=('3/18 チケットへのあなたの答えから', {'decision': 'gone'})):
            got = ctx.context('a', self.state({'id': 'a'}))
        self.assertEqual(got['flow'], [])
        self.assertIn('決定の記録が見つからない', got['missing'])


class Meeting(Base):
    """会議のラベル: 要約のファイルの議事録の URL から文字起こしを引き、同じ時刻の前後数分の話し手と発言。読めなければ要約の表の 3 列"""
    DOC = 'https://docs.example.com/d/sample-minutes-doc-0001/edit'

    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, 'notes-worker')
        os.makedirs(self.root)
        self.minutes = {}
        for name, val in (('MINUTES_CACHE', os.path.join(self.tmp, 'cache')), ('URL_CACHE', os.path.join(self.tmp, 'cache', 'urls.json'))):
            q = mock.patch.object(ctx, name, val)
            q.start()
            self.addCleanup(q.stop)
        for name, fn in (('can_read', lambda: True), ('doc_id', lambda ref: ref.split('/d/')[1].split('/')[0] if '/d/' in ref else None),
                         ('_call', lambda n, did: self.minutes.get(did) if n == 'read_minutes' else None)):
            q = mock.patch.object(ctx.coord_intake, name, side_effect=fn)
            q.start()
            self.addCleanup(q.stop)
        q = mock.patch.object(ctx, 'resolve_worktree', side_effect=lambda v, c: self.root if v == 'notes-worker' else None)
        q.start()
        self.addCleanup(q.stop)
        q = mock.patch.dict(ctx._MINUTES_FAILED, clear=True)  # 読めなかった記録をテストの間で持ち越さない
        q.start()
        self.addCleanup(q.stop)

    def summary(self, url=True):
        rows = [(hms(0, 10, 0), '甲', '「前の話」', 'F-one'), (hms(0, 12, 9), '乙', '「この話」', 'F-two'), (hms(0, 13, 0), '甲', '「後の話」', 'タスクは不要')]
        with open(os.path.join(self.root, 'm.md'), 'w', encoding='utf-8') as f:
            f.write('# 週の定例\n\n' + (f'議事録: {self.DOC}\n\n' if url else '')
                    + '| 時刻 | 発言者 | 原文の要所 | 種類 | 作業の記録 |\n|---|---|---|---|---|\n'
                    + ''.join(f'| {a} | {w} | {t} | 要望 | {r} |\n' for a, w, t, r in rows))
        return {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} (notes-worker/m.md)'}]}

    def transcript_text(self):
        def block(h, m, sec, *said):
            return f'{hms(h, m, sec)}\n\n' + ''.join(f'{w}：{t}\n' for w, t in said) + '\n'
        return (f'## 完全なメモ\n話の要約 ({hms(0, 12, 9)})\n\n## 文字起こし\n\n'
                + block(0, 5, 0, ('甲', '遠い前の話'))
                + block(0, 11, 0, ('甲', 'すぐ前の話'), ('乙', 'うん'))
                + block(0, 12, 9, ('乙', 'この話を'), ('甲', 'そうですね'))
                + block(0, 14, 30, ('乙', '後の話'))
                + block(0, 30, 0, ('甲', '遠い後の話')))

    def test_transcript_lines_around_the_time(self):
        lr = self.summary()
        self.minutes['sample-minutes-doc-0001'] = self.transcript_text()
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['origin'], '3/18 週の定例の議事録から')
        self.assertEqual(got['source'], '3/18 週の定例の文字起こし')
        self.assertIsNone(got['missing'])
        self.assertEqual([(e['at'], e['who'], e['text'], e['focus']) for e in got['flow']], [
            (hms(0, 11, 0), '甲', 'すぐ前の話', False),
            (hms(0, 12, 9), '乙', 'この話を', True), ('', '甲', 'そうですね', True),
            (hms(0, 14, 30), '乙', '後の話', False)])

    def test_backchannels_are_dropped_and_same_speaker_joined(self):
        """相づちは出さず、相づちを挟んで続いた同じ話し手の発言は 1 つにまとめる"""
        text = f'{hms(0, 12, 9)}\n甲：前半の話で\n乙：うん。うん。\n甲：後半に続く\n乙：はい、ええ。\n乙：なるほど分かった\n甲：うーん…\n甲：短い\n'
        self.assertEqual([(e['who'], e['text']) for e in ctx.transcript_flow(text, hms(0, 12, 9))],
                         [('甲', '前半の話で 後半に続く'), ('乙', 'なるほど分かった'), ('甲', '短い')])

    def test_colons_inside_words_are_not_speakers(self):
        text = f'{hms(0, 12, 9)}\n甲：資料は\nhttps://docs.example.com/x を見て\n明日 10:30 に集まる\n'
        self.assertEqual([(e['who'], e['text']) for e in ctx.transcript_flow(text, hms(0, 12, 9))],
                         [('甲', '資料は https://docs.example.com/x を見て 明日 10:30 に集まる')])

    def test_focus_moves_past_a_backchannel_only_block(self):
        text = f'{hms(0, 11, 0)}\n甲：前の話\n{hms(0, 12, 9)}\n乙：はい。\n{hms(0, 13, 0)}\n甲：次の話\n'
        self.assertEqual([(e['text'], e['focus']) for e in ctx.transcript_flow(text, hms(0, 12, 9))],
                         [('前の話', False), ('次の話', True)])

    def test_backchannel_words_are_read_when_used(self):
        text = f'{hms(0, 12, 9)}\n甲：了解\n乙：本題\n'
        with mock.patch.object(ctx.layers, 'value', side_effect=lambda k, d=None: ('了解',) if k == 'backchannel_words' else d):
            self.assertEqual([e['text'] for e in ctx.transcript_flow(text, hms(0, 12, 9))], ['本題'])

    def test_cut_flow_keeps_the_time_on_its_first_line(self):
        said = ''.join(f'{"甲" if k % 2 else "乙"}：発言その{k}番目\n' for k in range(40))
        flow = ctx.transcript_flow(f'{hms(0, 12, 9)}\n{said}', hms(0, 12, 9))
        self.assertEqual(len(flow), ctx.MEET_MAX)
        self.assertEqual(flow[0]['at'], hms(0, 12, 9))

    def test_transcript_is_read_once(self):
        lr = self.summary()
        self.minutes['sample-minutes-doc-0001'] = self.transcript_text()
        ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.minutes.clear()  # 2 回目はコピーから読む
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual([e['text'] for e in got['flow'] if e['focus']], ['この話を', 'そうですね'])

    def test_without_transcript_shows_only_speaker_and_words(self):
        lr = self.summary(url=False)
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['source'], '3/18 週の定例の議事録の要約')
        self.assertIn('文字起こしを読めなかった', got['missing'])
        self.assertEqual([(e['at'], e['who'], e['text'], e['focus']) for e in got['flow']], [
            (hms(0, 10, 0), '甲', '「前の話」', False), (hms(0, 12, 9), '乙', '「この話」', True), (hms(0, 13, 0), '甲', '「後の話」', False)])
        shown = json.dumps(got['flow'], ensure_ascii=False)
        for col in ('要望', 'F-one', 'F-two', 'タスクは不要'):
            self.assertNotIn(col, shown, '表の残りの列とタスクの id は出さない')

    def test_unreadable_transcript_falls_back_to_the_table(self):
        lr = self.summary()  # URL はあるが読めない
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual([e['text'] for e in got['flow'] if e['focus']], ['「この話」'])

    def test_table_prefers_the_row_that_starts_at_the_time(self):
        with open(os.path.join(self.root, 'm.md'), 'w', encoding='utf-8') as f:
            f.write('| 時刻 | 発言者 | 原文の要所 |\n|---|---|---|\n'
                    f'| {hms(0, 10, 0)}〜{hms(0, 12, 9)} | 甲 | 前の話 |\n| {hms(0, 12, 9)}〜{hms(0, 13, 0)} | 乙 | この話 |\n')
        lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} (notes-worker/m.md)'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual([(e['at'], e['text']) for e in got['flow'] if e['focus']], [(hms(0, 12, 9), 'この話')])

    def test_meeting_card_keeps_the_meeting_even_if_a_word_is_linked(self):
        """ラベルが議事録なら、要求の記録がチャットの発言を結んでいても議事録を開く"""
        lr = self.summary(url=False)
        path = self.transcript([(at(18, 10, 0, 0), 'user', 'チャットの話')])
        self.words = [{'id': 'w-0000000009', 'at': at(18, 10, 0, 0), 'place': WINDOW, 'text': 'チャットの話', 'path': path, 'uuid': 'u000'}]
        req = {'rows': [{'tasks': ['item:a'], 'words': ['w-0000000009']}]}
        with mock.patch.object(ctx, 'read_json', side_effect=lambda p, d=None: req if p == coord_origin.REQUESTS else [] if p == coord_origin.DECISIONS else d):
            got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['source'], '3/18 週の定例の議事録の要約')
        self.assertNotIn('チャットの話', json.dumps(got, ensure_ascii=False))

    def test_meeting_path_outside_the_worktree_is_not_read(self):
        with open(os.path.join(self.tmp, 'secret.md'), 'w', encoding='utf-8') as f:
            f.write(f'| 時刻 | 発言者 | 原文の要所 |\n|---|---|---|\n| {hms(0, 12, 9)} | 甲 | 外の話 |\n')
        lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} (notes-worker/../secret.md)'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertNotIn('外の話', json.dumps(got, ensure_ascii=False))
        self.assertIn('worktree の外', got['missing'])

    def test_meeting_path_can_be_absolute_inside_the_worktrees(self):
        """作業の記録の from が議事録の絶対パスを書いていても読む (頭の / を落として worktree の名前と読むと、ラベルが開かなくなる)"""
        with open(os.path.join(self.root, 'm.md'), 'w', encoding='utf-8') as f:
            f.write(f'| 時刻 | 発言者 | 原文の要所 |\n|---|---|---|\n| {hms(0, 12, 9)} | 甲 | この話 |\n')
        lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} ({self.root}/m.md)'}]}
        with mock.patch.object(ctx, 'worktree_parent', return_value=self.tmp):
            got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual([e['text'] for e in got['flow'] if e['focus']], ['この話'])

    def test_absolute_meeting_path_outside_the_worktrees_is_not_read(self):
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        with open(os.path.join(outside, 'secret.md'), 'w', encoding='utf-8') as f:
            f.write(f'| 時刻 | 発言者 | 原文の要所 |\n|---|---|---|\n| {hms(0, 12, 9)} | 甲 | 外の話 |\n')
        for base in (self.root, ''):  # 並べるフォルダの外・並べるフォルダが分からない
            lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} ({outside}/secret.md)'}]}
            with mock.patch.object(ctx, 'worktree_parent', return_value=base):
                got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
            self.assertNotIn('外の話', json.dumps(got, ensure_ascii=False))
            self.assertIn('worktree の外', got['missing'])

    def test_cache_is_outside_the_served_dashboard_folder(self):
        """読んだ議事録のコピーは、ダッシュボードのサーバーが配信するフォルダの外に置く"""
        self.assertFalse(os.path.realpath(MINUTES_CACHE_AS_LOADED).startswith(os.path.realpath(ctx.DASH) + os.sep))

    def test_failing_adapter_falls_back_to_the_table(self):
        lr = self.summary()
        with mock.patch.object(ctx.coord_intake, '_call', side_effect=RuntimeError('鍵が切れた')):
            got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual([e['text'] for e in got['flow'] if e['focus']], ['「この話」'])

    def test_unreadable_minutes_are_not_read_again_soon(self):
        lr = self.summary()
        calls = []
        with mock.patch.object(ctx.coord_intake, '_call', side_effect=lambda n, did: calls.append(did)), \
                mock.patch.dict(ctx._MINUTES_FAILED, clear=True):
            ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
            ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(len(calls), 1)

    def test_old_cache_is_read_again(self):
        lr = self.summary()
        self.minutes['sample-minutes-doc-0001'] = self.transcript_text().replace('この話を', '途中まで')
        ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        cache = os.path.join(ctx.MINUTES_CACHE, 'sample-minutes-doc-0001.txt')
        os.utime(cache, (0, 0))
        self.minutes['sample-minutes-doc-0001'] = self.transcript_text()
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertIn('この話を', [e['text'] for e in got['flow']])

    def test_table_header_with_other_words_is_not_taken(self):
        with open(os.path.join(self.root, 'm.md'), 'w', encoding='utf-8') as f:
            f.write(f'| 時刻 (目安) | 発言者 | 原文の要所 |\n|---|---|---|\n| {hms(0, 12, 9)} | 甲 | この話 |\n')
        lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} (notes-worker/m.md)'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['flow'], [])
        self.assertIn('行がありません', got['missing'])

    def test_one_digit_hour_matches(self):
        with open(os.path.join(self.root, 'm.md'), 'w', encoding='utf-8') as f:
            f.write(f'| 時刻 | 発言者 | 原文の要所 |\n|---|---|---|\n| {hms(0, 12, 9)[1:]} 〜 {hms(0, 13, 0)} | 甲 | この話 |\n')
        lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)[1:]} (notes-worker/m.md)'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual([(e['at'], e['text']) for e in got['flow'] if e['focus']], [(hms(0, 12, 9)[1:], 'この話')])

    def test_transcript_file_itself(self):
        with open(os.path.join(self.root, 't.txt'), 'w', encoding='utf-8') as f:
            f.write(self.transcript_text())
        lr = {'working': [{'id': 'F-x', 'from': f'週の定例 3/18 {hms(0, 12, 9)} (notes-worker/t.txt)'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['source'], '3/18 週の定例の文字起こし')

    def test_meeting_without_file_says_what_is_missing(self):
        lr = {'working': [{'id': 'F-x', 'from': f'3/18 週の定例 議事録 {hms(1, 57, 42)}'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertIn('議事録のファイルの場所が無い', got['missing'])


    def test_minutes_url_is_given_with_the_flow(self):
        """前後の発言と一緒に、元の議事録の URL を返す (本人が元の議事録を開けるように)"""
        lr = self.summary()
        self.minutes['sample-minutes-doc-0001'] = self.transcript_text()
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['url'], self.DOC)

    def test_minutes_url_is_given_even_when_only_the_table_is_read(self):
        lr = self.summary()
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['source'], '3/18 週の定例の議事録の要約')
        self.assertEqual(got['url'], self.DOC)

    def test_no_url_when_the_summary_has_none(self):
        lr = self.summary(url=False)
        with mock.patch.object(ctx.coord_intake, 'find_minutes', return_value=None):
            got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertNotIn('url', got)

    def find(self, docs):
        """議事録を探すアダプター (find_minutes) の差し替え。呼ばれた語を self.searched に残す"""
        self.searched = []
        def fn(words):
            self.searched.append(words)
            return docs
        q = mock.patch.object(ctx.coord_intake, 'find_minutes', side_effect=fn)
        q.start()
        self.addCleanup(q.stop)

    DOC2 = 'https://docs.example.com/d/sample-minutes-doc-0002/edit'
    TITLE = '週の定例 - 2015/03/18 10:00 JST - 自動のメモ'

    def test_url_is_found_by_the_title_of_the_copy(self):
        """コピーの頭に URL が無ければ、コピーの 1 行目の題と同じ題の文書を探し、1 つだけなら返して控える"""
        lr = self.summary(url=False)
        with open(os.path.join(self.root, 'm.md'), encoding='utf-8') as f:
            body = f.read().replace('# 週の定例', '# ' + self.TITLE, 1)
        with open(os.path.join(self.root, 'm.md'), 'w', encoding='utf-8') as f:
            f.write(body)
        self.find([('2015-03-18', self.TITLE, self.DOC2), ('2015-03-18', self.TITLE + ' のコピー', self.DOC)])
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['url'], self.DOC2)
        self.assertEqual(self.searched, [self.TITLE])
        ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(len(self.searched), 1)  # 2 回目は控えから

    def test_url_is_found_by_the_meeting_name_and_time_without_a_file(self):
        """出どころに議事録のファイルが無くても、「M/D HH:MM <会議> の文字起こし」の会議の名前と日付・時刻を含む題で探す"""
        lr = {'working': [{'id': 'F-x', 'from': f'3/18 10:00 週の定例 の文字起こし {hms(0, 12, 9)}'}]}
        self.find([('2015-03-18', self.TITLE, self.DOC2), ('2015-03-11', '週の定例 - 2015/03/11 10:00 JST - 自動のメモ', self.DOC)])
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(got['url'], self.DOC2)
        self.assertEqual(self.searched, ['週の定例'])

    def test_two_candidates_are_not_shown_and_a_miss_is_not_searched_again_soon(self):
        lr = {'working': [{'id': 'F-x', 'from': f'3/18 10:00 週の定例 の文字起こし {hms(0, 12, 9)}'}]}
        self.find([('2015-03-18', self.TITLE, self.DOC2), ('2015-03-18', self.TITLE + ' (複製)', self.DOC)])
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertNotIn('url', got)
        ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(len(self.searched), 1)

    def test_failing_search_is_tried_again(self):
        """アダプターが読めない (None) ときは控えず、次に押した時に探し直す"""
        lr = {'working': [{'id': 'F-x', 'from': f'3/18 10:00 週の定例 の文字起こし {hms(0, 12, 9)}'}]}
        self.find(None)
        ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr), config={})
        self.assertEqual(len(self.searched), 2)

    def test_url_cache_is_outside_the_served_dashboard_folder(self):
        self.assertFalse(os.path.realpath(URL_CACHE_AS_LOADED).startswith(os.path.realpath(ctx.DASH) + os.sep))

class NoRecord(Base):
    def test_found_by_ai_has_no_flow_of_talk(self):
        lr = {'found': [{'id': 'F-x', 'from': '担当 x の作業中に見つけた'}]}
        got = ctx.context('a', self.state({'id': 'a', 'task': 'F-x'}, ledger=lr))
        self.assertEqual(got['origin'], coord_origin.FOUND)
        self.assertIn('人の発言から生まれたチケットではない', got['missing'])

    def test_found_in_body_says_no_talk(self):
        got = ctx.context('a', self.state({'id': 'a', 'why': '3/18 sample-app の担当が見つけたから。今出す理由: x'}))
        self.assertEqual(got['origin'], coord_origin.FOUND)
        self.assertEqual(got['missing'], ctx.FOUND_NOTE)
        # チケットを出すときに自動で作ったタスクは、出所の手がかりに数えない
        made = {'found': [{'id': 'F-a', 'from': coord_origin.FROM_ITEM + 'a', 'section': 'found'}]}
        self.assertNotEqual(ctx.context('a', self.state({'id': 'a', 'task': 'F-a', 'why': 'x'}, ledger=made))['origin'], coord_origin.FOUND)

    def test_nothing_recorded(self):
        got = ctx.context('a', self.state({'id': 'a'}))
        self.assertEqual(got['origin'], coord_origin.NONE)
        self.assertEqual(got['missing'], ctx.NO_RECORD)

    def test_unknown_item(self):
        self.assertIsNone(ctx.context('zzz', self.state({'id': 'a'})))


class Page(unittest.TestCase):
    """画面: ラベルは押せるボタンで、押しても答えを送らない (カードの送るボタンは、役の無いボタンを全部拾う)"""
    def setUp(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8') as f:
            self.src = f.read()

    def test_origin_is_a_button_that_opens_the_flow(self):
        self.assertIn('<button type="button" class="item-origin" data-origin=', self.src)
        self.assertIn("fetch('/api/origin?id=' + encodeURIComponent(id)", self.src)

    def test_flow_can_be_picked_from_a_by_id_copy(self):
        """画面を埋め込むアプリは ?id を見ず、チケットごとにまとめた by_id を返す (スマホでラベルを開けなかった)"""
        body = self.src[self.src.index('async function openOrigin'):self.src.index('function closeOrigin')]
        self.assertIn('if (o && o.by_id) { o = o.by_id[id];', body)

    def test_send_button_selector_skips_the_origin(self):
        sel = re.search(r'button:not\(\.open\):not\(\.more\)[^`]*', self.src)[0]
        self.assertIn(':not(.item-origin)', sel)


class Phrase(unittest.TestCase):
    def test_origin_ref_keeps_the_phrase(self):
        """origin_ref は origin と同じ 1 句を返す (ラベルの言い方は変えない)"""
        w = {'id': 'w-0000000001', 'at': '2015-03-21 09:10', 'place': WINDOW, 'text': 'これを一覧に足したい。急ぎ'}
        rec = coord_origin.Records({'todo': []}, [w], [], {'rows': []}, WINDOW)
        t = {'id': 'a', 'why': '3/21 夕方のあなた「これを一覧に足したい」から。今出す理由: 図ができた'}
        self.assertEqual(rec.origin_ref(t), (rec.origin(t), {'word': 'w-0000000001'}))


if __name__ == '__main__':
    unittest.main()
