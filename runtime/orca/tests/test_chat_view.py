"""Orca の会話の記録 (agentSession.history) と worktree ps と選択肢のウィンドウの取り消しの答えを、インターフェース runtime の一般の形にする所"""
import os
import sys
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import layers  # noqa: E402

orca = layers.impl('runtime')

PAGE = {'working': True, 'actionablePromptIds': ['p2'], 'items': [
    {'itemId': 's%3Ap1', 'observedAt': 1, 'body': {'kind': 'question', 'questions': [{'header': '前の質問のウィンドウ', 'question': '色は何色?'}]}},
    {'itemId': 'u1', 'observedAt': 2, 'body': {'kind': 'message', 'role': 'user', 'blocks': [{'text': '本人が打った文'}]}},
    {'itemId': 'a1', 'observedAt': 3, 'body': {'kind': 'assistant-message', 'blocks': [{'text': '担当の答え'}]}},
    {'itemId': 's%3Ap2', 'observedAt': 4, 'body': {'kind': 'question', 'questions': [{'question': '見出しが無いときは質問の頭の 30 字までを見出しとして使う'}]}},
    {'itemId': 'u2', 'observedAt': 5, 'body': {'kind': 'message', 'role': 'user', 'text': '──── From: front'}},
    {'itemId': 'u3', 'observedAt': 6, 'body': {'kind': 'message', 'role': 'user', 'text': ''}},
]}


class ReadChatPage(unittest.TestCase):
    def test_page_becomes_the_general_shape(self):
        v = orca.read_chat_page(PAGE)
        self.assertTrue(v['working'])
        # 答えを待っているウィンドウ (actionablePromptIds に入っているもの) だけ
        self.assertEqual(v['questions'], [{'id': 's%3Ap2', 'headers': ['見出しが無いときは質問の頭の 30 字までを見出しとして使う'[:30]]}])
        # 空の文は入れない。実行環境が入れた文は、送り手を other にして残す
        self.assertEqual([(m['role'], m['text'], m['at_ms'], m.get('sender')) for m in v['messages']],
                         [('user', '本人が打った文', 2, 'owner'), ('assistant', '担当の答え', 3, None), ('user', '──── From: front', 5, 'other')])


class SessionStates(unittest.TestCase):
    def test_pane_key_gives_the_session(self):
        ps = {'result': {'worktrees': [{'agents': [{'paneKey': 'structured-agent-session-s-0001:0', 'state': 'blocked', 'stateStartedAt': 7,
                                                     'toolName': 'Bash', 'toolInput': {'command': 'pwd'}}]}]}}
        with mock.patch.object(orca, 'worktree_ps', return_value=ps):
            got = orca.session_states({})
        self.assertEqual(got, {'s-0001': {'state': 'blocked', 'since_ms': 7, 'tool': 'Bash', 'tool_input': '{"command": "pwd"}'}})


class SessionKey(unittest.TestCase):
    """Orca のセッション ID は 2 つの形で現れる (環境変数は <エージェント>_abcdef01_0000_…、一覧から写すと abcdef01-0000-…)"""
    def test_both_forms_of_one_session_match(self):
        import coord_common
        k = coord_common.session_key
        self.assertEqual(k('claude_abcdef01_0000_4000_8000_000000000001'), k('abcdef01-0000-4000-8000-000000000001'))
        self.assertEqual(k('codex_abcdef01_0000_4000_8000_00000000000a'), k('ABCDEF01-0000-4000-8000-00000000000A'))
        self.assertNotEqual(k('claude_abcdef01_0000_4000_8000_000000000001'), k('claude_abcdef01_0000_4000_8000_000000000002'))
        self.assertEqual(k(None), '')


class CancelResult(unittest.TestCase):
    def test_ok_when_any_answer_is_ok(self):
        self.assertTrue(orca.cancel_result({'answered': [{'itemId': 'item-1', 'result': {'ok': True}}]})[0])
        ok, detail = orca.cancel_result({'error': 'prompt was already answered'})
        self.assertFalse(ok)
        self.assertIn('already answered', detail)


if __name__ == '__main__':
    unittest.main()
