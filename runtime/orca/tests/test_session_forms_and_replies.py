"""Orca のセッションの id の 2 つの形 (環境変数の <エージェント>_00000000_0000_… と、一覧からコピーした 00000000-0000-…) で窓口の役を引けるか、
受信箱のコマンドの読み方 (message_command)、窓口が自分への自動の通知に返すのを止めるか (coord_send_guard.self_reply_reason) のテスト。
流し方: 組み立てたフォルダの根で python3 layers/runtime/tests/test_session_forms_and_replies.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest

SKILL = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
os.environ['WORKSTREAMS_SKILL'] = SKILL
for p in (os.path.join(SKILL, 'scripts'), os.path.join(SKILL, 'scripts', 'coord-template')):
    if p not in sys.path:
        sys.path.insert(0, p)
import coord_roles  # noqa: E402
import coord_send_guard as guard  # noqa: E402
import runtime  # noqa: E402

UNDERSCORE = 'claude_00000000_0000_4000_8000_000000000001'
DASH = '00000000-0000-4000-8000-000000000001'


def write(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f)


class SessionForms(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        coord = os.path.join(self.dir, 'coord')
        os.makedirs(coord)
        write(os.path.join(coord, 'config.json'), {'auditor': 'rev-a', 'children': {'rev-a': 'claude_00000000_0000_4000_8000_000000000003', 'helper-a': DASH}})
        self.coord = coord
        self.reg = os.path.join(self.dir, 'run-a.json')
        write(self.reg, {'coordinator_session': 'claude_00000000_0000_4000_8000_000000000002', 'coord_dir': coord,
                         'children': {'helper-b': DASH, 'helper-c': 'claude_00000000_0000_4000_8000_000000000004', 'rev-a': 's-x'}})

    def test_key_joins_both_forms(self):
        self.assertEqual(runtime.session_key(UNDERSCORE), DASH)
        self.assertEqual(runtime.session_key(DASH), DASH)

    def test_coordinator_in_either_form(self):
        for sid in ('00000000-0000-4000-8000-000000000002', 'claude_00000000_0000_4000_8000_000000000002'):
            self.assertEqual(coord_roles.coord_dir_of(sid, [self.reg]), self.coord, sid)
            self.assertTrue(coord_roles.is_coordinator(sid, [self.reg]))

    def test_children_in_either_form(self):
        self.assertTrue(coord_roles.child_role(UNDERSCORE, [self.reg]))  # 登録は - の形、環境変数は _ の形
        self.assertTrue(coord_roles.child_role('00000000-0000-4000-8000-000000000004', [self.reg]))
        self.assertEqual(coord_roles.child_of(UNDERSCORE, [self.reg]), (self.coord, 'helper-a'))

    def test_worktree_path_finds_the_child(self):
        self.assertTrue(coord_roles.child_role(None, [self.reg], '/Users/x/repo/.orca/worktrees/repo/helper-b/src'))
        self.assertEqual(coord_roles.child_role(None, [self.reg], '/Users/x/repo/.orca/worktrees/repo/rev-a'), 'auditor')
        self.assertFalse(coord_roles.child_role(None, [self.reg], '/Users/x/repo/.orca/worktrees/repo/helper-z'))

    def test_auditor_in_either_form(self):
        self.assertEqual(coord_roles.auditor_of('00000000-0000-4000-8000-000000000003', [self.reg]), (self.coord, 'rev-a'))


class MessageCommand(unittest.TestCase):
    def test_send_and_reply(self):
        m = runtime.message_command("orca orchestration send --to run:run-a --type=status --subject '凡例の途中' --body-file /tmp/body-a.txt --thread-id msg_0123456789ad --json")
        self.assertEqual((m['verb'], m['type'], m['to'], m['subject'], m['body_file'], m['thread']), ('send', 'status', 'run:run-a', '凡例の途中', '/tmp/body-a.txt', True))
        m = runtime.message_command("orca orchestration reply --id=msg_0123456789ae --body 了解 2>&1 | head -3")
        self.assertEqual((m['verb'], m['reply_id'], m['body']), ('reply', 'msg_0123456789ae', '了解'))
        self.assertIsNone(runtime.message_command('printf orchestration send'))
        self.assertFalse(runtime.message_command("orca orchestration send --body '閉じない引用")['parsed'])

    def test_new_workspace_reads_both_ways_to_start(self):
        new = lambda name, repo='', far=False: {'name': name, 'repo': repo, 'elsewhere': far}
        self.assertEqual(runtime.new_workspace('orca worktree create --repo path:/r --name w-a --prompt "$(cat x)"'), new('w-a', 'path:/r'))
        self.assertEqual(runtime.new_workspace('cd /r && orca orchestration worker-start --worktree new-child --name w-b --agent claude'), new('w-b'))
        self.assertEqual(runtime.new_workspace('orca orchestration worker-start --on srv --worktree new-child --name w-c'), new('w-c', far=True))
        self.assertEqual(runtime.new_workspace('orca worktree create --environment local --name w-d'), new('w-d'))
        for other in ('orca orchestration worker-start --worktree current --spec x', 'orca worktree create --help', 'orca worktree ps',
                      'orca orchestration send --body "orca worktree create --name x"'):
            self.assertIsNone(runtime.new_workspace(other), other)

    def test_workspace_and_launch_commands(self):
        self.assertTrue(runtime.creates_workspace('orca worktree create --name legend-a'))
        self.assertFalse(runtime.creates_workspace('orca orchestration send --body "orca worktree create は窓口が打つ"'))
        self.assertEqual(runtime.launch_target('orca agent launch --agent claude --worktree path:/data-a/wt', '/'), 'path:/data-a/wt')
        self.assertIsNone(runtime.launch_target('orca terminal create --worktree path:/data-a/wt --command "make serve"', '/'))
        self.assertIn('orca worktree create', runtime.raw_worktree_note())


ME = 'claude_00000000_0000_4000_8000_000000000005'
INBOX = {
    'msg_0123456789ab': {'id': 'msg_0123456789ab', 'from_handle': f'orca_session_id:{ME}', 'to_handle': 'run:run-a', 'subject': 'OWNER-CHAT-DUE 4 件'},
    'msg_0123456789ac': {'id': 'msg_0123456789ac', 'from_handle': 'orca_session_id:claude_helper', 'to_handle': 'run:run-a', 'subject': '担当の question'},
}


class SelfReply(unittest.TestCase):
    """self_reply_reason: 窓口が自分の仕組みから届いた自動の通知に返そうとしたら止める (返事が自分の受信箱に戻って、もう 1 回起きてしまう)。
担当からの連絡への返事・ほかのセッション・知らない id・send は通す"""

    def decide(self, command, me=ME):
        return guard.self_reply_reason(command, me, find=INBOX.get)

    def test_reply_to_own_auto_notice_stops(self):
        for command in ('orca orchestration reply --id msg_0123456789ab --body "見ました"', "orca orchestration reply --id=msg_0123456789ab --body ok 2>&1 | head -3"):
            self.assertIn('自動の通知', self.decide(command) or '', command)

    def test_reply_to_a_child_passes(self):
        self.assertIsNone(self.decide('orca orchestration reply --id msg_0123456789ac --body "描き進めて"'))

    def test_other_sessions_and_commands_pass(self):
        self.assertIsNone(self.decide('orca orchestration reply --id msg_0123456789ab --body ok', me='claude_reviewer'))
        self.assertIsNone(self.decide('orca orchestration send --to run:run-a --type status --subject 凡例 --body 途中'))
        self.assertIsNone(self.decide('orca orchestration reply --id msg_0123456789ff --body ok'))
        self.assertIsNone(self.decide('orca orchestration reply --id msg_0123456789ab --body ok', me=''))


class SendsToPeople(unittest.TestCase):
    def test_send_commands_are_seen(self):
        self.assertTrue(guard.sends_to_people('orca orchestration reply --id msg_0123456789ad --body "描けた"'))
        self.assertTrue(guard.sends_to_people('python3 coord.py relay helper-a'))
        self.assertFalse(guard.sends_to_people('grep 凡例 dashboard/answers.json'))


if __name__ == '__main__':
    unittest.main()
