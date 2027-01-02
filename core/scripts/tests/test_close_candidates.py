"""閉じてよい担当の候補 (coord_common.close_candidates / close_blockers) と、候補を定期に通知する処理のテスト"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402
import sync_live  # noqa: E402

NOW = 1_000_000.0
OLD_MS = (NOW - 4 * 3600) * 1000
NEW_MS = (NOW - 60) * 1000
CLEAN = {'dirty': False, 'unpushed': False, 'prs': ['merged']}


def state(phase='done', stage='凡例の作業を終えた', todo=None, checks=None):
    return {'children': [{'key': 'child-a', 'phase': phase, 'stage': stage}], 'todo': todo or [], 'scheduled_checks': checks or []}


def live(**kw):
    return {'child-a': {'working': False, 'last_at_ms': OLD_MS, **kw}}


class Candidates(unittest.TestCase):
    """閉じる候補 = 仕事の無い担当 (開いたタスク 0・本人の答え待ちのチケット 0・開いた PR 0)。窓口のフックの通知と同じ判定"""
    def cand(self, s, l=None, **kw):
        return coord_common.close_candidates(s, live() if l is None else l, NOW, **kw)

    def test_child_without_work_is_candidate_whatever_the_card_says(self):
        # 前の判定は、カードが作業中・待ちのままの仕事の無い担当を拾えず 0 件と出していた
        self.assertEqual(self.cand(state()), ['child-a'])
        self.assertEqual(self.cand(state('working', '凡例の下書き中')), ['child-a'])
        self.assertEqual(self.cand(state('pr_waiting', '待ち (#103 の公開)')), ['child-a'])

    def test_open_task_keeps_child(self):
        s = {**state('working', '凡例の下書き中'), 'ledger': {'found': [{'id': 'F-a', 'mover': {'kind': 'child', 'name': 'child-a'}}]}}
        self.assertEqual(self.cand(s), [])
        s['ledger']['found'][0]['mover'] = {'kind': 'child', 'name': 'child-b'}
        self.assertEqual(self.cand(s), ['child-a'])

    def test_task_on_hold_still_keeps_child(self):
        s = {**state(), 'ledger': {'on_hold': [{'id': 'F-a', 'mover': {'kind': 'child', 'name': 'child-a'}}]}}
        self.assertEqual(self.cand(s), [])

    def test_open_pr_keeps_child(self):
        self.assertEqual(self.cand(state(), open_heads={'u/kid-a'}, branches={'child-a': 'refs/heads/u/kid-a'}), [])
        self.assertEqual(self.cand(state(), open_heads={'u/other'}, branches={'child-a': 'u/kid-a'}), ['child-a'])
        self.assertEqual(self.cand(state(), open_heads=None, branches={'child-a': 'u/kid-a'}), ['child-a'])  # 読めなければ PR は見ない

    def test_owner_waiting_card_and_pause_are_not(self):
        self.assertEqual(self.cand(state('human_waiting', '待ち (本人の選択)')), [])
        self.assertEqual(self.cand(state('working', '待ち (閉じる前に本人が見る)')), [])
        self.assertEqual(self.cand(state('done', '一時停止 (翌週まで)')), [])

    def test_draft_or_waiting_item_keeps_child(self):
        self.assertEqual(self.cand({**state(), 'todo_drafts': [{'child': 'child-a'}]}), [])
        self.assertEqual(self.cand({**state(), 'todo_waiting': [{'id': 'i', 'child': 'child-a'}]}), [])

    def test_running_or_just_active_is_not(self):
        self.assertEqual(self.cand(state(), live(last_at_ms=NEW_MS)), [])
        self.assertEqual(self.cand(state(), live(last_at_ms=(NOW - 14 * 60) * 1000)), [])  # 次の仕事を受け取る合間
        self.assertEqual(self.cand(state(), live(last_at_ms=(NOW - 31 * 60) * 1000)), ['child-a'])
        self.assertEqual(self.cand(state(), live(working=True)), [])
        self.assertEqual(self.cand(state(), live(blocked={'since_ms': 1})), [])

    def test_child_without_card_is_counted(self):
        self.assertEqual(self.cand({'children': []}), ['child-a'])

    def test_already_closed_child_is_not(self):
        # config.json の children から外れた担当は live に出ない
        self.assertEqual(self.cand(state(), {}), [])

    def test_standing_child_is_never_a_candidate(self):
        with mock.patch.object(coord_common, 'load_config', return_value={'auditor': 'child-a'}):
            self.assertEqual(self.cand(state()), [])

    def test_item_or_open_check_keeps_child(self):
        self.assertEqual(self.cand(state(todo=[{'child': 'child-a'}])), [])
        self.assertEqual(self.cand(state(checks=[{'id': 'chk-a', 'what': 'child-a の凡例を見直す'}])), [])


class Blockers(unittest.TestCase):
    def test_clean_merged_child_can_close(self):
        self.assertEqual(coord_common.close_blockers('pr_waiting', CLEAN), [])

    def test_done_child_without_pr_can_close(self):
        self.assertEqual(coord_common.close_blockers('done', {**CLEAN, 'prs': []}), [])

    def test_uncommitted_or_unpushed_stops(self):
        self.assertIn('未コミットがある', coord_common.close_blockers('done', {**CLEAN, 'dirty': True}))
        self.assertIn('push していないコミットがある', coord_common.close_blockers('done', {**CLEAN, 'unpushed': True}))

    def test_open_or_unmerged_pr_stops(self):
        self.assertIn('開いている PR がある', coord_common.close_blockers('done', {**CLEAN, 'prs': ['open', 'merged']}))
        self.assertIn('PR がマージされていない', coord_common.close_blockers('pr_waiting', {**CLEAN, 'prs': ['closed']}))

    def test_stage_close_child_needs_merged_pr_when_it_has_one(self):
        self.assertIn('PR がマージされていない', coord_common.close_blockers('working', {**CLEAN, 'prs': ['closed']}))
        self.assertEqual(coord_common.close_blockers('working', {**CLEAN, 'prs': []}), [])

    def test_unread_report_stops(self):
        self.assertIn('未読の報告がある', coord_common.close_blockers('done', {**CLEAN, 'unread_reports': True}))

    def test_unknown_facts_stop_on_the_safe_side(self):
        self.assertEqual(len(coord_common.close_blockers('done', {})), 3)


class Notification(unittest.TestCase):
    def test_notifies_every_six_hours_only_with_candidates(self):
        notified = {}
        subject, body = sync_live.close_notification(state(), live(), notified, NOW)
        self.assertEqual(subject, 'CLOSE-DUE 1 件')
        self.assertIn('child-a', body)
        self.assertIsNone(sync_live.close_notification(state(), live(), notified, NOW + 60))
        self.assertIsNotNone(sync_live.close_notification(state(), live(), notified, NOW + sync_live.CLOSE_RENOTIFY_S))

    def test_no_candidate_is_quiet(self):
        self.assertIsNone(sync_live.close_notification(state('working', '凡例の下書き中'), live(working=True), {}, NOW))


if __name__ == '__main__':
    unittest.main()
