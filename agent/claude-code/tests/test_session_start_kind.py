"""Claude Code の会話の始まりのフック (SessionStart) の起点 compact・clear・startup を、コアの一般の種類
(summarized・cleared・started) に読み替える (このレイヤーの session_start_kind) ことのテスト"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import agent  # noqa: E402
import layers  # noqa: E402


class SessionStartKind(unittest.TestCase):
    def test_claude_code_sources_map_to_the_core_kinds(self):
        impl = layers.impl('agent')
        self.assertEqual({s: impl.session_start_kind(s) for s in ('compact', 'clear', 'startup')},
                         {'compact': 'summarized', 'clear': 'cleared', 'startup': 'started'})
        self.assertEqual(agent.session_start_kind('clear'), 'cleared')  # コアのインターフェースを通す
        self.assertEqual(agent.session_start_kind('resume'), 'resume')  # 知らない起点はそのまま (コアは何も戻さない)
        self.assertIsNone(agent.session_start_kind(None))


if __name__ == '__main__':
    unittest.main()
