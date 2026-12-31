"""Orca のアダプター: 質問への保留の文 (hold_question) の送り方と、Orca が窓口の名前で自動で出す文の見分け。
orchestration ask の質問は 1 回の reply で答え済みになり、違う文の 2 回目を断るので、保留の文は、別の機械の担当が send --type question で送った質問にだけ返す"""
import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_child_msgs as cm  # noqa: E402
import runtime  # noqa: E402

FAR = 'structworker_0a1b2c3d-0000-4000-8000-00000000000a'
NEAR = '00000000-0000-4000-8000-000000000001'
CFG = {'orca_cli': 'orca', 'run_id': 'run-a', 'children': {'kid-near': NEAR, 'kid-far': FAR},
       'child_hosts': {'kid-far': {'host': 'srv-a', 'dispatch': 'ctx_a', 'session': FAR, 'path': '/far/ws/kid-far'}}}


class HoldQuestion(unittest.TestCase):
    def hold(self, answer=(0, '{"ok": true}', ''), **m):
        calls = []
        got = runtime.hold_question(CFG, {'id': 'msg_a', 'type': 'question', **m}, '待つ', sender='orca_session_id:front', runner=lambda argv: calls.append(argv) or answer)
        return got, (calls[0] if calls else None)

    def test_far_worker_question_is_replied(self):
        (ok, _), argv = self.hold(from_handle=FAR, payload=json.dumps({'taskId': 't', 'dispatchId': 'ctx_a'}))
        self.assertTrue(ok)
        self.assertEqual(argv, ['orca', 'orchestration', 'reply', '--id', 'msg_a', '--body', '待つ', '--from', 'orca_session_id:front', '--json'])

    def test_other_questions_get_nothing(self):
        for name, m in (('別の機械の ask', {'from_handle': FAR, 'payload': json.dumps({'dispatchId': 'ctx_b', 'question': 'よいか'})}),
                        ('同じ機械の担当', {'from_handle': runtime.session_handle(NEAR)}), ('送り手が無い', {})):
            with self.subTest(name):
                self.assertFalse(runtime.auto_answers(CFG, {'id': 'msg_a', **m}))
                (ok, why), argv = self.hold(**m)
                self.assertEqual((ok, argv), (False, None))
                self.assertIn('別の機械', why)

    def test_an_answered_question_is_read_as_answered(self):
        """別の機械の担当への返事は inbox に載らず、質問の行の question_status だけが変わる。closed は Orca が自動の文を出した物で、答えではない"""
        for status, answered in (('answered', True), ('pending', False), ('closed', False), (None, False)):
            for key in ('question_status', 'questionStatus'):
                with self.subTest(status=status, key=key):
                    self.assertEqual(bool(runtime.normalize_message({'id': 'msg_a', key: status}).get('answered')), answered)
        self.assertEqual(runtime.normalize_message({'id': 'msg_a', 'createdAt': '2015-04-08T15:00:00Z', 'question_status': 'answered'})['created_at'], '2015-04-08T15:00:00Z')

    def test_broken_payload_of_a_far_worker_is_still_held(self):
        for payload in (None, '', '{', '[]'):
            self.assertTrue(runtime.auto_answers(CFG, {'from_handle': FAR, 'payload': payload}))

    def test_refusal(self):
        (ok, why), _ = self.hold(answer=(1, '{"ok": false, "error": {"code": "dispatch_inactive"}}', ''), from_handle=FAR)
        self.assertFalse(ok)
        self.assertIn('dispatch_inactive', why)

    def test_the_reason_of_a_missing_worker_reaches_the_coordinator(self):
        body = '{"ok":false,"error":{"code":"terminal_not_found","message":"Terminal structworker_0a has no live pane"}}'
        (ok, why), _ = self.hold(answer=(1, body, ''), from_handle=FAR)
        self.assertFalse(ok)
        self.assertIn('(terminal_not_found)', cm.unheld_note('msg_a', {'msg_a': {'ok': ok, 'tries': cm.ASK_HOLD_TRIES, 'why': why[:200]}}))

    def test_automatic_texts_are_not_answers(self):
        for body in ('Your coordinator stopped without answering your question and has no worker running for it. Decide it yourself and say what you chose when you report.',
                     'Your question was removed before your coordinator read it. Decide it yourself', 'No one coordinates Run run-a now, so no one will read your question.'):
            self.assertTrue(cm.not_an_answer({'body': body}))
        self.assertFalse(cm.not_an_answer({'body': '案 1 で進めてよい'}))


if __name__ == '__main__':
    unittest.main()
