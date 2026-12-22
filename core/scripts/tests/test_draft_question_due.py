"""DRAFT-DUE のテスト: 下書きに置いたまま 30 分を超えたチケットを窓口へ通知する。同じ下書きを続けて通知するのは 1 時間おき"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402

NOW = time.mktime(time.strptime('2015-03-31 15:00:01', '%Y-%m-%d %H:%M:%S'))


def draft(id_, at, **kw):
    return {'id': id_, 'title': f'{id_} の題', 'drafted_at': at, **kw}


class DraftDue(unittest.TestCase):
    def test_rings_after_30_minutes(self):
        state = {'todo_drafts': [draft('draft-a', '2015-03-31 14:18:01'), draft('draft-b', '2015-03-31 14:38:01')]}
        subject, body = sync_live.draft_notification(state, {}, NOW)
        self.assertEqual(subject, 'DRAFT-DUE 1 件')
        self.assertIn('draft-a (42 分)', body)
        self.assertNotIn('draft-b', body)

    def test_revised_time_counts_from_the_edit(self):
        state = {'todo_drafts': [draft('draft-a', '2015-03-31 14:00:01', revised_at='2015-03-31 14:53:01')]}
        self.assertIsNone(sync_live.draft_notification(state, {}, NOW))

    def test_published_or_waiting_draft_does_not_ring(self):
        self.assertIsNone(sync_live.draft_notification({'todo_drafts': [], 'todo': [draft('draft-a', '2015-03-31 14:00:01')]}, {}, NOW))
        waiting = draft('draft-a', '2015-03-31 14:00:01', why='待つ理由: 印刷所の見積りが来るまで止める')
        self.assertIsNone(sync_live.draft_notification({'todo_drafts': [waiting]}, {}, NOW))

    def test_same_draft_once_an_hour(self):
        state = {'todo_drafts': [draft('draft-a', '2015-03-31 14:00:01')]}
        notified = {}
        self.assertIsNotNone(sync_live.draft_notification(state, notified, NOW))
        self.assertIsNone(sync_live.draft_notification(state, notified, NOW + 58 * 60))
        self.assertIsNotNone(sync_live.draft_notification(state, notified, NOW + 62 * 60))

    def test_old_draft_without_time_counts_from_first_seen(self):
        state = {'todo_drafts': [{'id': 'draft-c', 'title': '時刻の無い下書き'}]}
        notified = {}
        self.assertIsNone(sync_live.draft_notification(state, notified, NOW))
        self.assertIsNotNone(sync_live.draft_notification(state, notified, NOW + 33 * 60))
        # 下書きの一覧から外れたチケットは、最初に見た時刻も覚えておかない
        sync_live.draft_notification({'todo_drafts': []}, notified, NOW + 34 * 60)
        self.assertEqual(notified['draft_seen'], {})


if __name__ == '__main__':
    unittest.main()
