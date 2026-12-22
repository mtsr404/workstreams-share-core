"""Claude Code のサブエージェントの会話の記録 (<フォルダ>/<プロジェクト>/<セッション>/subagents/agent-<id>.jsonl) の読み方 (アダプターの subagent_transcript) と、
コアの差し戻しの分け役の記録の確認 (coord_checkpoints.judge_transcript_errors) を一緒に試す"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_checkpoints  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('agent')


def write(root, agent_id, request, answer, started, agent_type='general-purpose'):
    folder = os.path.join(root, 'proj', 'session', 'subagents')
    os.makedirs(folder, exist_ok=True)
    at = datetime.datetime.fromtimestamp(started, datetime.timezone.utc).isoformat()[:-6] + 'Z'
    lines = [{'type': 'user', 'isSidechain': True, 'agentId': agent_id, 'timestamp': at, 'message': {'role': 'user', 'content': request}},
             {'type': 'assistant', 'isSidechain': True, 'agentId': agent_id, 'timestamp': at,
              'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'r0', 'name': 'Read', 'input': {'file_path': '/x.txt'}},
                                                          {'type': 'text', 'text': answer}]}}]
    with open(os.path.join(folder, f'agent-{agent_id}.jsonl'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(json.dumps(x, ensure_ascii=False) for x in lines) + '\n')
    with open(os.path.join(folder, f'agent-{agent_id}.meta.json'), 'w', encoding='utf-8') as f:
        json.dump({'agentType': agent_type}, f)


class SubagentTranscript(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        p = mock.patch.object(impl, '_transcript_roots', return_value=(self.root, '$NO_SUCH_VAR_X/projects'))
        p.start()
        self.addCleanup(p.stop)

    def test_reads_first_request_last_reply_start_and_type(self):
        write(self.root, 'a0000000000000001', '頼む文', '0: 差し戻しでない', 1_800_000_000.0)
        tr = coord_checkpoints.judge_transcript('a0000000000000001')
        self.assertEqual((tr['first'], tr['last'], tr['started'], tr['agent_type']), ('頼む文', '0: 差し戻しでない', 1_800_000_000.0, 'general-purpose'))
        self.assertEqual(coord_checkpoints.judge_transcript_errors('a0000000000000001', ' 頼む 文 ', tr['last'], transcript=tr), [])

    def test_unknown_or_unsafe_id_is_not_found_and_says_how_to_record(self):
        self.assertIsNone(coord_checkpoints.judge_transcript('../../etc'))
        self.assertIsNone(coord_checkpoints.judge_transcript('a0000000000000999'))
        errors = coord_checkpoints.judge_transcript_errors('a0000000000000999', '頼む文', 'x')
        self.assertIn('Agent の prompt に頼む文だけを入れて', errors[0])
        self.assertIn('agentId', errors[0])


if __name__ == '__main__':
    unittest.main()
