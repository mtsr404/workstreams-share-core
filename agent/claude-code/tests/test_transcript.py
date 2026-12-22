"""Claude Code の会話の記録 (jsonl) の読み方 (アダプターの transcript_events・first_user_text) と、コアの coord_transcript の分け方を合わせて確認する"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402
import runtime  # noqa: E402
import coord_transcript as ct  # noqa: E402

impl = layers.impl('agent')


def user(text, **kw):
    return {'type': 'user', 'timestamp': '2015-03-14T10:00:00.000Z', 'message': {'content': text}, **kw}


def events(rows, sent=frozenset()):
    """jsonl の行を書いて、コアの分け方まで通した (誰, 本文)"""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 't.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)
        return [(w, t) for _, w, t in ct.read_events(path, '', set(sent))]


class Rows(unittest.TestCase):
    def test_owner_words_and_coordinator(self):
        self.assertEqual(events([user('目盛りは何本?')]), [('本人', '目盛りは何本?')])
        self.assertEqual(events([user('担当 a へ送った文')], {'担当 a へ送った文'}), [('窓口から', '担当 a へ送った文')])

    def test_message_absorbed_mid_turn_is_read(self):
        # 作業の合間に届いた連絡は、会話の行でなく添付の行 (queued_command) に入る。添付の行も連絡として読む
        row = {'type': 'attachment', 'timestamp': '2015-03-14T10:00:00.000Z',
               'attachment': {'type': 'queued_command', 'prompt': [{'type': 'text', 'text': runtime.delivered_text('x', None, None, '凡例を右に寄せて')}]}}
        self.assertEqual(events([row])[0][0], '受信 (作業の途中に届いた)')
        row['attachment']['prompt'] = '窓口からです。\n目盛りは 5 本に'
        self.assertEqual(events([row])[0][0], '窓口から (作業の途中に届いた)')

    def test_other_attachments_are_skipped(self):
        self.assertEqual(events([{'type': 'attachment', 'timestamp': '2015-03-14T10:00:00.000Z', 'attachment': {'type': 'file', 'prompt': 'x'}}]), [])

    def test_system_text_and_subagent_are_skipped(self):
        self.assertEqual(events([user('<system-reminder>')]), [])
        self.assertEqual(events([user('x', isSidechain=True)]), [])

    def test_assistant_text_actions_and_readers(self):
        row = {'type': 'assistant', 'timestamp': '2015-03-14T10:00:00.000Z', 'message': {'content': [
            {'type': 'text', 'text': '答えの文'},
            {'type': 'tool_use', 'name': 'Bash', 'input': {'command': './coord.py todo publish q --answer "q: 進める"'}},
            {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'ls'}},
            {'type': 'tool_use', 'name': 'Agent', 'input': {'prompt': '調査する'}}]}}
        self.assertEqual([w for w, _ in events([row])], ['本文', '操作', 'サブエージェント'])

    def test_same_row_copied_into_two_records_is_read_once(self):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for n in ('a', 'b'):
                paths.append(os.path.join(d, n + '.jsonl'))
                with open(paths[-1], 'w', encoding='utf-8') as f:
                    f.write(json.dumps(user('重なる行', uuid='u1')) + '\n')
            self.assertEqual([t for _, _, t in ct.read_all_events(paths, '', set())], ['重なる行'])


class ReadEvents(unittest.TestCase):
    def test_since_filters_and_broken_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 't.jsonl')
            with open(path, 'w') as f:
                f.write('{broken\n' + json.dumps(user('前の行')) + '\n' + json.dumps({**user('後の行'), 'timestamp': '2098-05-10T00:00:00.000Z'}) + '\n')
            self.assertEqual([t for _, _, t in ct.read_events(path, '2091-03-10', set())], ['後の行'])

    def test_first_user_text_skips_system_text_and_has_time(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'a.jsonl')
            with open(path, 'w', encoding='utf-8') as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in (user('<command-name>x'), user('星の数を数えて')))
            at, text = impl.first_user_text(path)
        self.assertEqual(text, '星の数を数えて')
        self.assertEqual(at, impl.local_time('2015-03-14T10:00:00.000Z'))


@unittest.skipUnless(runtime.injected_prefixes('transcript_injected'), '実行環境のアダプターが会話に入れる文を持たない組み立て')
class Injections(unittest.TestCase):
    """実行環境とエージェントが会話に入れる文は本人の発言でない。実行環境の文 (会話・ブランチの名前を付けさせる依頼など) は、
    組み立てたフォルダの実行環境のアダプターの会話の記録の頭 (インターフェース runtime.injected_prefixes の transcript_injected・transcript_injected_anywhere) から作る"""

    def test_tool_and_runtime_injections_are_not_the_owner(self):
        heads = runtime.injected_prefixes('transcript_injected')
        for text in [h + ' 続きの文' for h in heads] + ['前置き\n' + h for h in runtime.injected_prefixes('transcript_injected_anywhere')]:
            self.assertEqual(events([user(text)]), [], text)
        self.assertEqual(events([user('枠の色を替えて')])[0][0], '本人')

    def test_owner_filter_keeps_mid_work_messages(self):
        # 作業の合間に届いた本人の発言も本人の発言として数え、途中に届いたと記録する
        row = {'type': 'attachment', 'attachment': {'type': 'queued_command', 'prompt': '星は数え終わった?'}, 'timestamp': '2015-03-17T10:00:04Z'}
        self.assertEqual(events([row])[0][0], '本人 (作業の途中に届いた)')


class ReadAll(unittest.TestCase):
    """記録を全部読む (いちばん新しい 1 つの末尾だけを読むと、それより前の発言が出ない)。同じセッションのコピーは大きい方だけ"""

    def line(self, text, ts, uid):
        return json.dumps({'type': 'user', 'uuid': uid, 'timestamp': ts, 'message': {'content': text}}, ensure_ascii=False) + '\n'

    def test_every_session_file_and_copies_are_read_once(self):
        import time
        from unittest import mock
        with tempfile.TemporaryDirectory() as root:
            older = os.path.join(root, 'p1', '-x-workerb')
            newer = os.path.join(root, 'p2', '-x-workerb')
            os.makedirs(older)
            os.makedirs(newer)
            pad = json.dumps({'type': 'progress', 'data': 'x' * 70_000_000}) + '\n'  # 大きな記録の頭に前の日の発言を置く
            with open(os.path.join(older, 'a.jsonl'), 'w') as f:
                f.write(self.line('前の日の質問', '2015-03-16T10:00:01Z', 'u1') + pad + self.line('重なる行', '2015-03-16T10:00:02Z', 'u2'))
            with open(os.path.join(newer, 'b.jsonl'), 'w') as f:
                f.write(self.line('重なる行', '2015-03-16T10:00:02Z', 'u2') + self.line('次の日の質問', '2015-03-17T10:00:03Z', 'u3'))
            with open(os.path.join(newer, 'a.jsonl'), 'w') as f:  # 別のフォルダに残った同じセッションの短いコピー
                f.write(self.line('前の日の質問', '2015-03-16T10:00:01Z', 'u1'))
            os.utime(os.path.join(older, 'a.jsonl'), (1, time.time() - 100))
            with mock.patch.object(impl, '_transcript_roots', return_value=(os.path.join(root, '*'),)):
                paths = ct.transcript_paths('workerb')
                self.assertEqual([os.path.basename(p) for p in paths], ['a.jsonl', 'b.jsonl'])
                self.assertTrue(os.path.getsize(paths[0]) > 70_000_000)
                texts = [t for _, _, t in ct.read_all_events(paths, '', set(), owner_only=True)]
        self.assertEqual(texts, ['前の日の質問', '重なる行', '次の日の質問'])


if __name__ == '__main__':
    unittest.main()
