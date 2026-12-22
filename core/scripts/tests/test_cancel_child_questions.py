"""sync_live.cancel_child_questions のテスト: 担当のセッションに選択肢のウィンドウが出たまま残っていたら、監視が見つけて取り消す
(本人への質問は窓口の一覧を通すので、担当のセッションのウィンドウは答える人がいない)"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402

CONFIG = {'auditor': 'auditor-a', 'children': {'child-a': 'session-a', 'child-b': 'session-b', 'auditor-a': 'session-auditor'}}
OK = (True, '取り消した')


def live(**children):
    """監視が今書く live.json の形 (選択肢の並びは pending_in_session)"""
    return {'children': {n: {'pending_in_session': ['凡例の並び'], 'pending_item': item} if item else {'pending_in_session': []} for n, item in children.items()}}


class CancelChildQuestions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(sync_live, 'QUESTION_CANCELLED', os.path.join(tmp.name, 'question-cancelled.json'))
        p.start(); self.addCleanup(p.stop)
        self.runs, self.notes = [], []

    def cancel(self, data, raw_direct=None, result=OK):
        def run(sid):
            self.runs.append(sid)
            return result
        sync_live.cancel_child_questions(data, raw_direct or {}, CONFIG, run=run, notify=lambda s, b: self.notes.append((s, b)))

    def test_open_question_in_a_child_session_is_cancelled_and_told_in_one_line(self):
        self.cancel(live(**{'child-a': 'item-a', 'child-b': None}))
        self.assertEqual(self.runs, ['session-a'])
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(self.notes[0][0], 'QUESTION-CANCELLED child-a')
        self.assertNotIn('\n', self.notes[0][1])

    def test_same_question_is_tried_once_but_a_new_one_is_tried_again(self):
        self.cancel(live(**{'child-a': 'item-a'}))
        self.cancel(live(**{'child-a': 'item-a'}))
        self.assertEqual(len(self.runs), 1)
        self.cancel(live(**{'child-a': 'item-b'}))
        self.assertEqual(len(self.runs), 2)

    def test_auditor_and_unregistered_sessions_are_left_alone(self):
        self.cancel(live(**{'auditor-a': 'item-a', 'stranger-a': 'item-z'}))
        self.assertEqual(self.runs, [])

    def test_owner_asking_for_choices_in_the_session_keeps_the_question(self):
        # 本人が選択肢を頼むときの言い回しはレイヤーの値。ここでは試しの値「並びから選ばせて」を差す
        with mock.patch.object(sync_live, 'owner_asked_for_choices', lambda: ('並びから選ばせて',)):
            self.cancel(live(**{'child-a': 'item-a'}), {'child-a': ('凡例の件は並びから選ばせて', 1)})
        self.assertEqual(self.runs, [])

    def test_older_live_file_is_read_through_the_old_field_names_table(self):
        # 前の版が書いた live.json の欄の名前は、値 old_field_names の表で今の名前に読み替える (試しの古い名前 choices_old)
        old = {'children': {'child-a': {'choices_old': ['凡例の並び'], 'pending_item': 'item-a'}}}
        self.cancel(old)
        self.assertEqual(self.runs, [])
        with FakeLayers(personal={'layer.json': {'old_field_names': {'live': {'choices_old': 'pending_in_session'}}}}):
            self.cancel(old)
        self.assertEqual(self.runs, ['session-a'])

    def test_failure_is_told_as_failed_and_not_retried_every_minute(self):
        bad = (False, '取り消す相手のウィンドウが見つからない')
        self.cancel(live(**{'child-a': 'item-a'}), result=bad)
        self.cancel(live(**{'child-a': 'item-a'}), result=bad)
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(self.notes[0][0], 'QUESTION-CANCEL-FAILED child-a')
        self.assertIn('ウィンドウは残っている', self.notes[0][1])


# セッションの id の 2 つの形をそろえる所 (session_key) のテストは、実行環境のアダプターのテストにある

class FollowUpAfterCancel(unittest.TestCase):
    """取り消した後、担当のチケットが一覧に出るのを待つ。20 分の間にチケットが無ければ、窓口へ 1 度だけ通知する
    (取り消しだけで終えず、正常な流れに戻すところまでやる)"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, file in (('QUESTION_CANCELLED', 'question-cancelled.json'), ('QUESTION_FOLLOWUP', 'question-cancel-followup.json')):
            p = mock.patch.object(sync_live, name, os.path.join(tmp.name, file))
            p.start(); self.addCleanup(p.stop)
        self.notes = []

    def cancel_at(self, now_s):
        sync_live.cancel_child_questions(live(**{'child-a': 'item-a'}), {}, CONFIG, run=lambda sid: OK,
                                         notify=lambda s, b: self.notes.append((s, b)), now_s=now_s)

    def follow(self, state, now_s):
        sync_live.question_cancel_followups(state, now_s, notify=lambda s, b: self.notes.append((s, b)))

    def test_no_item_after_twenty_minutes_is_told_once(self):
        t0 = 1_447_000_000
        self.cancel_at(t0)
        self.notes.clear()
        self.follow({'todo': []}, t0 + 10 * 60)
        self.assertEqual(self.notes, [])
        self.follow({'todo': []}, t0 + 21 * 60)
        self.assertEqual(len(self.notes), 1)
        self.assertTrue(self.notes[0][0].startswith('QUESTION-CANCELLED-NO-ITEM child-a'))
        self.assertIn(f'同じ質問を {sync_live._ask_kind()} で送らせ', self.notes[0][1])  # 質問の送り方の名前は実行環境の言葉
        self.follow({'todo': []}, t0 + 40 * 60)
        self.assertEqual(len(self.notes), 1)

    def test_item_from_the_child_after_the_cancel_ends_the_watch(self):
        t0 = 1_447_000_000
        self.cancel_at(t0)
        self.notes.clear()
        after = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t0 + 5 * 60))
        before = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t0 - 60))
        self.follow({'todo': [{'id': 'item-c', 'child': 'child-a', 'published_at': before}]}, t0 + 6 * 60)
        self.follow({'todo': [{'id': 'item-d', 'child': 'child-a', 'published_at': after}]}, t0 + 7 * 60)
        self.follow({'todo': []}, t0 + 30 * 60)
        self.assertEqual(self.notes, [])


if __name__ == '__main__':
    unittest.main()
