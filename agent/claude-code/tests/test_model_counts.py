"""チケットを作ったモデルを、Claude Code の会話の記録 (本体と下請けの jsonl) から数える (インターフェース agent.model_counts・model_label)"""
import json
import os
import sys
import tempfile
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import agent  # noqa: E402

WT = '/home/u/work/child-a'
FOLDER = '-home-u-work-child-a'


def row(model, mid, at):
    return json.dumps({'type': 'assistant', 'timestamp': at, 'message': {'model': model, 'id': mid}}) + '\n'


class ModelCounts(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = t.name
        d = os.path.join(t.name, FOLDER)
        os.makedirs(os.path.join(d, 'conv-1', 'subagents'))
        with open(os.path.join(d, 'conv-1.jsonl'), 'w') as f:
            f.write(row('claude-opus-9-1', 'm1', '2031-05-14T04:13:27Z') + row('claude-opus-9-1', 'm1', '2031-05-14T04:13:28Z')
                    + row('<synthetic>', 'm2', '2031-05-14T04:13:29Z') + row('claude-opus-9-1', 'm3', '2031-05-14T04:41:53Z')
                    + row('claude-opus-9-1', 'm4', '2031-05-13T04:13:27Z'))
        with open(os.path.join(d, 'conv-1', 'subagents', 'a.jsonl'), 'w') as f:
            f.write(row('claude-sonnet-9-1', 's1', '2031-05-14T04:22:11Z') + row('claude-sonnet-9-1', 's2', '2031-05-14T04:23:12Z'))
        with open(os.path.join(d, 'conv-2.jsonl'), 'w') as f:
            f.write(row('claude-haiku-9', 'h1', '2031-05-14T04:31:47Z'))
        late = self.window()[1]  # 記録の書き換えの時刻が範囲の始めより前の記録は読まないので、試しの記録は範囲の終わりの時刻にする
        for p in ('conv-1.jsonl', 'conv-2.jsonl', os.path.join('conv-1', 'subagents', 'a.jsonl')):
            os.utime(os.path.join(d, p), (late, late))

    def window(self):
        import calendar
        return calendar.timegm((2031, 5, 14, 3, 47, 0)), calendar.timegm((2031, 5, 14, 5, 19, 0))

    def test_counts_main_and_sub_in_the_window(self):
        since, until = self.window()
        main, sub = agent.model_counts(WT, since, until, roots=[self.root])
        self.assertEqual(main, {'claude-opus-9-1': 2, 'claude-haiku-9': 1})
        self.assertEqual(sub, {'claude-sonnet-9-1': 1})

    def test_session_limits_to_that_conversation(self):
        since, until = self.window()
        main, _ = agent.model_counts(WT, since, until, 'conv-2', roots=[self.root])
        self.assertEqual(main, {'claude-haiku-9': 1})

    def test_labels(self):
        self.assertEqual(agent.model_label('claude-opus-9-1'), 'Opus 9.1')
        self.assertEqual(agent.model_label('claude-haiku-9'), 'Haiku 9')
        self.assertEqual(agent.model_label('other-model'), 'other-model')
        self.assertRegex('Sonnet 9.1', agent.lite_models())


def usage_row(text_ctx, side=False, kind='assistant'):
    return json.dumps({'type': kind, 'isSidechain': side, 'timestamp': '2031-05-14T04:13:27Z',
                       'message': {'id': 'u', 'model': 'claude-opus-9-1', 'content': [],
                                   'usage': {'input_tokens': 10, 'cache_read_input_tokens': text_ctx, 'cache_creation_input_tokens': 5}}}) + '\n'


class ContextAndSessions(unittest.TestCase):
    """本人の答え待ちに入った担当へ要約を送るかの材料 (インターフェース agent.context_size・session_transcripts・compact_command。コアの coord_compact が読む)"""

    def test_context_size_is_the_last_main_reply(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'conv.jsonl')
            with open(path, 'w') as f:
                f.write(usage_row(10) + usage_row(250_000) + usage_row(900_000, side=True) + json.dumps({'type': 'user', 'message': {}}) + '\n')
            self.assertEqual(agent.context_size(path), 250_015)
            self.assertEqual(agent.context_size(os.path.join(d, 'missing.jsonl')), 0)
            with open(path, 'a') as f:
                f.write(json.dumps({'type': 'user', 'isCompactSummary': True, 'message': {'content': 'x'}}) + '\n')
            self.assertEqual(agent.context_size(path), 0)  # 要約の後にまだ応答が無い
            with open(path, 'a') as f:
                f.write(usage_row(30_000))
            self.assertEqual(agent.context_size(path), 30_015)

    def test_session_transcripts_pick_the_session_in_the_shared_place(self):
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, FOLDER)
            os.makedirs(folder)
            for name in ('conv-1', 'conv-2'):
                open(os.path.join(folder, f'{name}.jsonl'), 'w').close()
            self.assertEqual([os.path.basename(p) for p in agent.session_transcripts(WT, 'conv-2', roots=[root])], ['conv-2.jsonl'])
            self.assertEqual(agent.session_transcripts(WT, 'conv-9', roots=[root]), [])

    def test_compact_command(self):
        self.assertEqual(agent.compact_command(), '/compact')


if __name__ == '__main__':
    unittest.main()
