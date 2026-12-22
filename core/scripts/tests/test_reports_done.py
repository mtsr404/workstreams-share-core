"""担当の報告に書いた依頼を、窓口が reports を使わずに済ませたときは、処理待ち (BUSY-DUE) に数えない (coord.py reports done)。
済んだ依頼が、reports を流すまで BUSY-DUE に残り続けないようにする"""
import argparse
import contextlib
import io
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_busy  # noqa: E402
import coord_common  # noqa: E402

ASK = {'at': '2015-04-15 07:10', 'text': '窓口に頼むこと: item-p-3 の凡例が古い版なら差し替えてほしい'}
NOW = time.mktime(time.strptime('2015-04-15 08:10', '%Y-%m-%d %H:%M'))


class ReportsDone(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.answered = os.path.join(d.name, 'reports-answered.json')
        p = mock.patch.object(coord_common, 'REPORTS_ANSWERED', self.answered)
        p.start()
        self.addCleanup(p.stop)
        u = mock.patch.object(coord, 'unread_reports', return_value={'child-a': [ASK]})
        u.start()
        self.addCleanup(u.stop)

    def test_answered_ask_is_not_waiting_but_stays_unread(self):
        unread = {'child-a': [ASK]}
        self.assertEqual(len(coord_busy.overdue_reports(NOW, unread, answered={})), 1)
        with contextlib.redirect_stdout(io.StringIO()):
            coord.reports(argparse.Namespace(sub='done', child='child-a', at='2015-04-15 07:10', note='窓口が新しい版を出し直した', peek=False))
        self.assertEqual(coord_busy.overdue_reports(NOW, unread), [])
        self.assertEqual(coord.unread_reports(), {'child-a': [ASK]})  # 報告は未読のまま

    def test_report_saying_no_coordinator_work_never_waits(self):
        """「窓口に頼むこと: なし」の報告は、時間が経っても BUSY-DUE で鳴らない"""
        none = {'at': '2015-04-14 17:40', 'text': '凡例を見直した。窓口に頼むこと: なし'}
        plain = {'at': '2015-04-14 17:40', 'text': '凡例の半分を塗った'}
        self.assertEqual(coord_busy.overdue_reports(NOW, {'child-k': [none]}, answered={}), [])
        self.assertEqual(coord_busy.overdue_reports(NOW, {'child-k': [plain]}, answered={}), [])  # 依頼の無い報告は数えない

    def test_unknown_time_or_missing_note_is_refused(self):
        for ns in (argparse.Namespace(sub='done', child='child-a', at='2015-04-15 09', note='x', peek=False),
                   argparse.Namespace(sub='done', child='child-a', at='2015-04-15 07:10', note='', peek=False)):
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                coord.reports(ns)


class ListedAfterReport(unittest.TestCase):
    """窓口に頼むことに X を入れて Y を閉じるよう書いた報告は、窓口が報告より後に X を一覧へ出せば鳴らない"""
    R = {'at': '2015-04-15 10:10', 'text': '凡例の下書きを置いた。窓口に頼むこと: item-s-5 を入れ、item-s-4 を閉じて出す'}
    T = time.mktime(time.strptime('2015-04-15 11:20', '%Y-%m-%d %H:%M'))

    def rows(self, state):
        return coord_busy.overdue_reports(self.T, {'child-s': [self.R]}, answered={}, state=state)

    def test_listed_after_report_is_done(self):
        self.assertEqual(self.rows({'todo_waiting': [{'id': 'item-s-5', 'published_at': '2015-04-15 11:00:01'}]}), [])

    def test_not_listed_or_listed_before_is_waiting(self):
        self.assertEqual(len(self.rows({})), 1)
        self.assertEqual(len(self.rows({'todo_drafts': [{'id': 'item-s-5', 'drafted_at': '2015-04-15 11:00:02'}]})), 1)
        # 報告より前に出ていた item-s-4 は、名前が報告にあっても片付いたと記録しない
        self.assertEqual(len(self.rows({'todo_waiting': [{'id': 'item-s-4', 'published_at': '2015-04-15 09:00:03'}]})), 1)


class LatestPerLedgerRow(unittest.TestCase):
    def test_older_report_of_same_row_is_not_waiting(self):
        """同じタスクの報告は、古い 2 件と新しい 1 件のうち、新しいものだけを数える"""
        old = {'at': '2015-04-15 12:10', 'text': '凡例の PR を出した\n[タスク row-legend-1]\n窓口に頼むこと: 本人に見せるか決める'}
        new = {'at': '2015-04-15 12:40', 'text': '検査が通った\n[タスク row-legend-1]\n窓口に頼むこと: 本人に見せる'}
        other = {'at': '2015-04-15 12:25', 'text': '[タスク row-scale-1]\n窓口に頼むこと: 行を閉じる'}
        t = time.mktime(time.strptime('2015-04-15 13:00', '%Y-%m-%d %H:%M'))
        rows = coord_busy.overdue_reports(t, {'child-m': [old, old, other, new]}, answered={})
        self.assertEqual(sorted(r['at'] for _, _, r in rows), ['2015-04-15 12:25', '2015-04-15 12:40'])


class ClosedLedgerRow(unittest.TestCase):
    def test_report_of_closed_row_is_not_waiting(self):
        r = {'at': '2015-04-15 12:40', 'text': '検査が通った\n[タスク row-legend-1]\n窓口に頼むこと: 本人に見せる'}
        t = time.mktime(time.strptime('2015-04-15 13:00', '%Y-%m-%d %H:%M'))
        self.assertEqual(len(coord_busy.overdue_reports(t, {'child-m': [r]}, answered={}, state={})), 1)
        self.assertEqual(coord_busy.overdue_reports(t, {'child-m': [r]}, answered={}, state={'ledger_done': [{'id': 'row-legend-1'}]}), [])


class NewerVersionListed(unittest.TestCase):
    def test_newer_version_listed_after_report_is_done(self):
        """窓口に頼むことにチケットの題を見比べるよう書いた報告は、報告の後に窓口がそのチケットの新しい版 (<チケット>-2) を出せば鳴らない"""
        r = {'at': '2015-04-15 13:50', 'text': '窓口に頼むこと: item-t の凡例を前の版と比べる。古ければ todo close item-t の後で出し直す'}
        t = time.mktime(time.strptime('2015-04-15 14:30', '%Y-%m-%d %H:%M'))
        st = {'todo': [{'id': 'item-t-2', 'published_at': '2015-04-15 14:00:05'}]}
        self.assertEqual(coord_busy.overdue_reports(t, {'child-t': [r]}, answered={}, state=st), [])
        st = {'todo': [{'id': 'item-u-2', 'published_at': '2015-04-15 14:00:05'}]}
        self.assertEqual(len(coord_busy.overdue_reports(t, {'child-t': [r]}, answered={}, state=st)), 1)


if __name__ == '__main__':
    unittest.main()
