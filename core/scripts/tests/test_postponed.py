"""見直しを延ばし続けている人待ちのタスク (sync_watches.watch_postponed)"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402
import sync_watches  # noqa: E402


def ev(detail, kind='changed'):
    return {'kind': kind, 'detail': detail}


class Times(unittest.TestCase):
    def test_counts_postponing_since_the_last_real_change(self):
        for events, times in (([], 0), ([ev('found', 'added')], 0), ([ev('found', 'added'), ev('revisit_at')], 1),
                              # status に「動き 0 件」と書いただけでは数え直さない
                              ([ev('found', 'added'), ev('revisit_at status'), ev('status'), ev('waits'), ev('revisit_at')], 2),
                              ([ev('found', 'added'), ev('revisit_at'), ev('needs revisit_at'), ev('revisit_at')], 1),
                              ([ev('found', 'added'), ev('revisit_at'), ev('a → b', 'handed')], 0),
                              ([ev('found', 'imported'), ev('revisit_at'), ev('revisit_at')], 1)):
            with self.subTest(events):
                self.assertEqual(sync_watches.postponed_times(events), times)


class Watch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'state.json')
        p = mock.patch.object(sync_live, 'STATE', self.path)
        p.start()
        self.addCleanup(p.stop)
        self.sent, self.read = [], []

    def round(self, times, revisit, kind='person', section='found', ok=True):
        state = {'ledger': {section: [{'id': 'F-shelf', 'what': '棚', 'needs': '寸法の返事', 'revisit_at': revisit, 'mover': {'kind': kind, 'name': '棚の担当'}}]}}

        def history(dash, rid, limit):
            self.read.append(rid)
            return [ev('found', 'added')] + [ev('revisit_at')] * times
        return sync_watches.watch_postponed(state, notify=lambda s, b: self.sent.append((s, b)) or ok, history=history)

    def test_told_once_until_postponed_three_more_times(self):
        self.assertEqual(self.round(2, 'a'), [])
        self.assertEqual(self.round(3, 'b'), ['F-shelf'])
        self.assertIn('LEDGER-POSTPONED', self.sent[0][0])
        for word in ('F-shelf 3 回', '相手に聞く', 'やめる', 'チケットにする'):
            self.assertIn(word, self.sent[0][1])
        self.assertEqual(self.round(3, 'b'), [])
        self.assertEqual(len(self.read), 2)  # 見直しの時刻が変わらなければ、出来事を読み直さない
        self.assertEqual(self.round(5, 'c'), [])
        self.assertEqual(self.round(6, 'd'), ['F-shelf'])
        self.assertEqual(self.round(0, 'e'), [])  # 進め方が変われば数え直し
        self.assertEqual(self.round(3, 'f'), ['F-shelf'])

    def test_not_sent_is_sent_again(self):
        self.round(3, 'a', ok=False)
        self.assertEqual(self.round(3, 'a'), ['F-shelf'])

    def test_only_rows_waiting_for_a_person(self):
        self.assertEqual(self.round(9, 'a', kind='coord'), [])
        self.assertEqual(self.round(9, 'a', section='on_hold'), [])
        self.assertEqual((self.sent, self.read), ([], []))

    def test_not_in_the_neglect_count(self):
        self.round(3, 'a')
        self.assertEqual(json.load(open(os.path.join(os.path.dirname(self.path), 'postponed.json')))['F-shelf']['told'], 3)
        self.assertFalse(os.path.exists(self.path))  # state.json の ledger_neglect には書かない


if __name__ == '__main__':
    unittest.main()
