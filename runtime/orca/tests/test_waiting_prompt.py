"""担当の画面に出て、人の入力を待っている文の読み取り (waiting_prompt)"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template'))
import layers  # noqa: E402

impl = layers.impl('runtime')
CHAT = 'aaaa0000-0000-4000-8000-00000000000f'
CFG = {'children': {'near': '00000000-0000-4000-8000-000000000001', 'far': 'structworker_x'}, 'orca_cli': 'orca',
       'child_hosts': {'far': {'host': 'srv-a', 'session': 'structworker_x', 'path': '/far/kid'}}}
READ = {'result': {'entries': [{'kind': 'message', 'text': '進めています'}, {'kind': 'question', 'text': '続けるか', 'pending': True}]}}
PS = {'result': {'worktrees': [{'path': '/far/kid', 'agents': [{'address': 'orca_session_id:x', 'orcaSessionId': CHAT, 'paneKey': f'structured-agent-session-{CHAT}:1', 'state': 'waiting'}]}]}}


class Prompt(unittest.TestCase):
    def read(self, sid, code=0):
        calls = []

        def run(argv):
            calls.append(argv)
            return (code, json.dumps(PS if 'ps' in argv else READ), '')
        return impl.waiting_prompt(CFG, sid, run), calls

    def test_only_the_pending_entry(self):
        text, calls = self.read(CFG['children']['near'])
        self.assertEqual(text, '続けるか')
        self.assertNotIn('--environment', calls[-1])

    def test_far_worker_is_read_on_its_host(self):
        text, calls = self.read('structworker_x')
        self.assertEqual(text, '続けるか')
        self.assertIn(f'orca_session_id:{CHAT}', calls[-1])
        self.assertEqual(calls[-1][calls[-1].index('--environment') + 1], 'srv-a')

    def test_unreadable_is_empty(self):
        self.assertEqual(self.read(CFG['children']['near'], code=1)[0], '')


if __name__ == '__main__':
    unittest.main()
