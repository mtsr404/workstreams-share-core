"""選択と依頼の文が一緒に来た答えのテスト。選択だけを見てチケットを閉じず、依頼に応えた出し直しが届くまで一覧の外の待ちに置く。
依頼の文は選択とは別の仕事なので、閉じてしまうと誰も拾わず、出し直しの結果も本人の目に入らないまま残る"""
import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import layers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402


def answer(choices, note, qid='item-a', at='2015-03-16 07:00:01'):
    return {'question_id': qid, 'choices': choices, 'note': note, 'at': at, 'processed_at': '2015-03-16 07:00:02'}


def state():
    return {'todo': [{'id': 'item-a', 'title': '見出しの統一', 'child': 'child-a'}, {'id': 'item-b', 'title': '表の並べ替え'}], 'questions': []}


class CloseAnsweredItems(unittest.TestCase):
    def test_choice_with_note_waits_instead_of_closing(self):
        s = state()
        closed = coord.close_answered_items(s, [answer(['1 色だけ替える', '2 形も「丸」に替える'], '2 で\nついでに凡例の並びも見直して。')], {'item-a'})
        self.assertEqual(closed, [])
        self.assertEqual([t['id'] for t in s['todo']], ['item-b'])
        self.assertEqual(s['questions'], [])
        moved = s[cc.TODO_WAITING][0]
        self.assertEqual(moved['id'], 'item-a')
        self.assertIn('「1 色だけ替える」「2 形も「丸」に替える」', moved['waiting_reason'])
        self.assertIn('凡例の並びも見直して', moved['waiting_reason'])
        self.assertTrue(moved['waiting_since'])

    def test_choice_without_note_closes_with_every_choice(self):
        s = state()
        closed = coord.close_answered_items(s, [answer(['A', 'B'], '  ')], {'item-a'})
        self.assertEqual(closed, ['item-a'])
        self.assertEqual(s['questions'][0]['closed_note'], '本人が 2015-03-16 07:00 に「A」「B」と答えた')
        self.assertFalse(s.get(cc.TODO_WAITING))

    def test_done_choice_with_note_also_waits(self):
        # 「済んだ」の選択でも、残りの直しを頼む文が付けば待ちに置く
        s = state()
        coord.close_answered_items(s, [answer(['済んだ'], '凡例が線に重なっている')], {'item-a'})
        self.assertEqual([t['id'] for t in s[cc.TODO_WAITING]], ['item-a'])

    def test_comment_only_is_not_a_choice_with_request(self):
        self.assertFalse(cc.choice_with_request({'choices': ['コメント'], 'note': '理由も書いて'}))
        self.assertFalse(cc.choice_with_request({'choices': [], 'note': '理由も書いて'}))
        self.assertTrue(cc.choice_with_request({'choices': ['A'], 'note': '理由も書いて'}))


class WaitingResultBack(unittest.TestCase):
    def setUp(self):
        self.now = time.mktime(time.strptime('2015-03-16 08:00:01', '%Y-%m-%d %H:%M:%S'))
        self.state = {cc.TODO_WAITING: [{'id': 'item-a', 'title': '見出しの統一', 'child': 'child-a', 'waiting_since': '2015-03-16 07:00:02',
                                         'waiting_reason': '本人が「2」を選び、依頼を書いた'}]}

    def flag(self, at, ev='ev-1', child='child-a', kind='child_flag'):
        return {'id': ev, 'kind': kind, 'child': child, 'at': at, 'subject': '見出しの統一: そろえた版を出した'}

    def test_report_after_waiting_is_notified_once(self):
        notified = {}
        subject, body = sync_live.waiting_result_notification(self.state, notified, self.now, [self.flag('2015-03-16 07:35:01')])
        self.assertEqual(subject, 'WAITING-RESULT-BACK 1 件')
        self.assertIn('item-a', body)
        self.assertIn('07:35 に返した', body)
        self.assertIn(f"{runtime.word('owner_view_short')}に開いただけでは本人に届かない", body)  # 本人の画面の呼び名は実行環境の言葉
        self.assertIsNone(sync_live.waiting_result_notification(self.state, notified, self.now, [self.flag('2015-03-16 07:35:01')]))
        # 担当からの返しが新しく届けば、もう一度通知する
        self.assertIsNotNone(sync_live.waiting_result_notification(self.state, notified, self.now + 3600,
                                                                   [self.flag('2015-03-16 07:35:01'), self.flag('2015-03-16 08:15:01', 'ev-2', kind='child_ask')]))

    def test_no_notice_before_grace_or_for_old_or_other_reports(self):
        self.assertIsNone(sync_live.waiting_result_notification(self.state, {}, self.now, [self.flag('2015-03-16 07:53:01')]))  # 15 分たっていない
        self.assertIsNone(sync_live.waiting_result_notification(self.state, {}, self.now, [self.flag('2015-03-16 06:40:01')]))  # 待ちの前
        self.assertIsNone(sync_live.waiting_result_notification(self.state, {}, self.now, [self.flag('2015-03-16 07:35:01', child='child-b')]))
        self.assertIsNone(sync_live.waiting_result_notification({}, {}, self.now, [self.flag('2015-03-16 07:35:01')]))


class ResumeShowsWaiting(unittest.TestCase):
    def test_waiting_report_names_the_child(self):
        st = {cc.TODO_WAITING: [{'id': 'item-a', 'title': '見出しの統一', 'child': 'child-a', 'waiting_since': '2015-03-16 07:00:02', 'waiting_reason': 'x'}]}
        with mock.patch.object(coord, 'read_json', return_value=st), contextlib.redirect_stdout(io.StringIO()) as out:
            problems = coord.waiting_report()
        self.assertIn('担当 child-a', out.getvalue())
        self.assertTrue(problems)

    def test_resume_shows_waiting_items(self):
        """本物の再開の点検 (coord.resume) が、本人に見えない待ちのチケットを出し、要対応に数える。
        server・監視・受信箱などの外の点検は、問題が無い答えに差し替える"""
        import tempfile
        import coord_brief
        import coord_busy
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = os.path.join(tmp.name, 'state.json')
        live = os.path.join(tmp.name, 'live.json')
        with open(state, 'w') as f:
            json.dump({cc.TODO_WAITING: [{'id': 'item-a', 'title': '見出しの統一', 'child': 'child-a', 'waiting_since': '2015-03-16 07:00:02',
                                          'waiting_reason': '担当の出し直し待ち'}]}, f)
        with open(live, 'w') as f:
            json.dump({'children': {}}, f)
        ok = subprocess.CompletedProcess([], 0, 'ok', '')
        for p in (mock.patch.object(coord, 'STATE', state), mock.patch.object(coord, 'LIVE', live),
                  mock.patch.object(coord, 'NOTIFY_LOG', os.path.join(tmp.name, 'notify.log')),
                  mock.patch.object(coord, 'load_config', return_value={'port': 1, 'children': {}, 'run_id': 'r1'}),
                  mock.patch.object(cc, 'probe_server', return_value=(True, 200)), mock.patch.object(coord.machine, 'listen_pids', return_value=[]),
                  mock.patch.object(cc, 'pid_alive', return_value=None), mock.patch.object(cc, 'service_pid', return_value=None),
                  mock.patch.object(coord.subprocess, 'run', return_value=ok), mock.patch.object(coord.runtime, 'available', return_value=False),
                  mock.patch.object(coord.runtime, 'inbox_unread', return_value=([], None)), mock.patch.object(cc, 'child_states', return_value={}),
                  mock.patch.object(coord, 'backlog_report', return_value=[]), mock.patch.object(coord, 'audit_report', return_value=[]),
                  mock.patch.object(coord, 'drafts_report', return_value=[]), mock.patch.object(coord, 'stalled_report', return_value=[]),
                  mock.patch.object(coord, 'movers_report', return_value=[]), mock.patch.object(coord, 'unread_reports_report', return_value=[]),
                  mock.patch.object(coord, 'close_report', return_value=[]), mock.patch.object(coord, 'print_answer_stats'),
                  mock.patch.object(coord_brief, 'resume_lines', return_value=[]), mock.patch.object(coord_brief, 'write_brief', return_value='brief.md'),
                  mock.patch.object(coord_busy, 'QUEUE', os.path.join(tmp.name, 'queue.json'))):
            p.start()
            self.addCleanup(p.stop)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            coord.resume(argparse.Namespace(no_restart=True))
        self.assertIn(f'本人に見えない待ちのチケット ({layers.child_word()}の結果待ち): 1 件', out.getvalue())
        self.assertIn('担当 child-a', out.getvalue())
        last = out.getvalue().strip().splitlines()[-1]
        self.assertIn('待ちのチケット 1 件', last)

if __name__ == '__main__':
    unittest.main()
