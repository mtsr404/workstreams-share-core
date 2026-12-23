"""coord-op-guard: フックは会話の記録の場所を控えるだけで判定しない。直前の発言はこのアダプターの recent_context が会話の記録から取る"""
import importlib.util
import os
import tempfile
import unittest
from unittest import mock

from _base import HOOKS, SKILL, hear, run, say  # noqa: F401

import coord_op_guard  # noqa: E402
import coord_roles  # noqa: E402


def load_hook():
    spec = importlib.util.spec_from_file_location('coord_op_guard_hook', os.path.join(HOOKS, 'coord-op-guard.py'))
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    return hook


def load_impl():
    """コアの agent を通して、このアダプターの recent_context を呼ぶ (組み立てた後の置き場に左右されない)"""
    import agent
    return agent


class OpGuardHook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.coord_dir = tmp.name
        os.makedirs(os.path.join(tmp.name, 'dashboard'))
        self.transcript = os.path.join(tmp.name, 'talk.jsonl')
        with open(self.transcript, 'w', encoding='utf-8') as f:
            f.write(hear('2031-01-02T03:17:41Z', '甲を作って'))
            f.write(say('2031-01-02T03:18:43Z', '甲はまだ残っている'))
            f.write(run('2031-01-02T03:19:47Z', 'coord ledger done F-1 --note x'))
            f.write(say('2031-01-02T03:20:53Z', '後の発言'))

    def test_hook_only_remembers(self):
        """フックは控えるだけで、判定を呼ばない"""
        hook = load_hook()
        with mock.patch.object(coord_roles, 'coord_dir_of', return_value=self.coord_dir), \
                mock.patch.object(coord_op_guard, 'judge', side_effect=AssertionError('呼ばない')):
            self.assertTrue(hook.record({'tool_name': 'Bash', 'transcript_path': self.transcript,
                                         'tool_input': {'command': 'coord ledger done F-1 --note x'}}, 'sess-b'))
            self.assertFalse(hook.record({'tool_name': 'Read', 'transcript_path': self.transcript}, 'sess-b'))
        self.assertEqual(coord_op_guard.transcript_of(self.coord_dir, 'sess-b'), self.transcript)

    def test_recent_context_reads_the_talk_before_the_time(self):
        """直前の発言は、人の文・AI の本文・流したコマンドを古い順に取り、until より後は見ない"""
        ctx = load_impl().recent_context(self.transcript, until='2031-01-02T03:20:53Z')
        self.assertEqual([k for k, _ in ctx], ['user', 'text', 'command'])
        self.assertIn('まだ残っている', ctx[1][1])
        self.assertEqual(load_impl().recent_context(self.transcript, max_items=1), [('text', '後の発言')])
        self.assertEqual(load_impl().recent_context(self.transcript, max_items=1, with_time=True), [('text', '後の発言', '2031-01-02T03:20:53Z')])


if __name__ == '__main__':
    unittest.main()
