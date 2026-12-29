"""本人の依頼に結ばれたタスクを 24 時間を超えて先へ送る決定は、窓口・担当が自分でしない (本人の一覧のチケットにして、本人のチケットを待つ形で持たせる)。
本人の依頼が本人の知らないうちに先送りされ続けないように、待つかどうかを窓口と担当だけで決めない"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402,F401
import coord_ledger_cmd as lc  # noqa: E402


class LongWait(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with open(os.path.join(tmp.name, 'requests.json'), 'w') as f:
            json.dump({'rows': [{'id': 'r-1', 'state': 'open', 'tasks': ['ledger:F-kou']},
                                {'id': 'r-2', 'state': 'done', 'tasks': ['ledger:F-otsu']}]}, f)
        p = mock.patch.object(lc._coord, 'DASH', tmp.name)
        p.start()
        self.addCleanup(p.stop)
        self.now = time.mktime(time.strptime('2031-01-02 03:17', '%Y-%m-%d %H:%M'))

    def err(self, rows, revisit, mover):
        return lc.long_wait_error(rows, revisit, mover, now_s=self.now)

    def test_more_than_a_day_on_a_requested_task_is_the_owners_call(self):
        self.assertIn('本人の一覧のチケット', self.err(['F-kou'], '2031-01-27 10:00', {'kind': 'event', 'name': '甲'}))
        self.assertIn('本人の一覧のチケット', self.err(['F-kou'], '2031-01-27 10:00', {'kind': 'child', 'name': 'kid'}))

    def test_short_waits_owner_items_and_untied_tasks_pass(self):
        self.assertIsNone(self.err(['F-kou'], '2031-01-03 02:00', {'kind': 'child', 'name': 'kid'}))  # 24 時間以内
        self.assertIsNone(self.err(['F-kou'], '2031-01-27 10:00', {'kind': 'owner', 'name': 'item-a'}))  # 本人のチケットを待つ
        self.assertIsNone(self.err(['F-otsu'], '2031-01-27 10:00', {'kind': 'coord'}))  # 閉じた依頼
        self.assertIsNone(self.err(['F-hei'], '2031-01-27 10:00', {'kind': 'coord'}))  # 依頼に結ばれていない


class WaitReason(unittest.TestCase):
    """先の見直しの日時には、待つ理由を書く"""

    def setUp(self):
        self.now = time.mktime(time.strptime('2031-01-02 18:00', '%Y-%m-%d %H:%M'))

    def err(self, revisit, why=None, kind='child'):
        return lc.wait_reason_error(revisit, {'kind': kind, 'name': 'kid'}, why, now_s=self.now)

    def test_a_far_time_needs_a_reason(self):
        for why in (None, '', '  ', '明日の朝', '10:00 まで待つ', '翌朝のため'):
            self.assertIn('待つ理由が無い', self.err('2031-01-03 10:00', why) or '', why)
        self.assertIsNone(self.err('2031-01-03 10:00', '10:30 の会議で決まる'))
        self.assertIsNone(self.err('2031-01-03 10:00', 'リリース'))

    def test_near_times_and_named_waits_pass(self):
        self.assertIsNone(self.err('2031-01-02 22:00'))
        self.assertIsNone(self.err(None))
        for kind in ('owner', 'event', 'person'):
            self.assertIsNone(self.err('2031-01-27 10:00', kind=kind))
        self.assertIn('待つ理由が無い', self.err('2031-01-02 22:01', kind='coord'))

    def test_the_reason_is_kept_and_dropped_with_the_time(self):
        class A:
            why = '会議の後'
        row = {}
        lc.keep_reason(row, A)
        self.assertEqual(row, {'revisit_why': '会議の後'})
        A.why = None
        lc.keep_reason(row, A)
        self.assertEqual(row, {})


class FarDeadline(unittest.TestCase):
    """窓口が担当へ書く期限も、先の日時なら待つ理由が要る"""

    def setUp(self):
        self.now = time.mktime(time.strptime('2031-01-02 18:00', '%Y-%m-%d %H:%M'))

    def err(self, text):
        import coord_item_checks
        with mock.patch.dict(os.environ):
            os.environ.pop('COORD_AUTO_SEND', None)
            return coord_item_checks.far_deadline_errors(text, False, now_s=self.now)

    def test_far_deadlines_are_stopped(self):
        for text in ('明日 10:00 までに結果を送ってください', '1/3 の 12:00 までに直してください', '09:30 までに返してください', '今日の 23:00 までに報告', '20:00 までに返してください'):
            self.assertEqual(len(self.err(text)), 1, text)

    def test_a_reason_or_a_near_time_passes(self):
        for text in ('明日 10:00 までに送ってください\n待つ理由: 10:30 の会議で使う', '18:45 までに送ってください', '20:00 までに送ってください\n待つ理由: 取引先の返事', '19:30 までに直してください\n待つ理由: 19:45 の会議で使う', '今日の 9:00 までに送った物を見る', 'できたら送ってください',
                     '明日 10:00 までに来なければ、次へ進んで報告する', '計測は 10:00 に始まる'):
            self.assertEqual(self.err(text), [], text)
        self.assertEqual(len(self.err('明日 10:00 までに送ってください\n待つ理由: 明日の朝')), 1)

    def test_a_condition_or_someone_elses_arrival_is_not_a_request(self):
        for text in ('20:00 までに届かなくても、状況を送ってください', '20:00 までにマージされなければ、案内は出さず報告する', '20:00 までに main に入れば出し、入らなければ回します',
                     '結果は 20:00 までに担当から直接届く', '20:00 までに結果と一覧を送ります', '20:00 までに原因を確認させています'):
            self.assertEqual(self.err(text), [], text)
        for text in ('20:00 までに結果を送ってください', '20:00 までに下書きを送る'):
            self.assertEqual(len(self.err(text)), 1, text)
        self.assertEqual(len(self.err('明日 10:00 までに結果を返します')), 1)

    def test_a_date_far_back_in_the_year_is_next_year(self):
        import coord_item_checks
        now = time.mktime(time.strptime('2031-10-04 06:00', '%Y-%m-%d %H:%M'))
        self.assertEqual(round(coord_item_checks.far_deadlines('1/27 10:00 までに出す', now)[0][1]), 2764)

    def test_automatic_sends_are_not_checked(self):
        import coord_item_checks
        with mock.patch.dict(os.environ, {'COORD_AUTO_SEND': '1'}):
            self.assertEqual(coord_item_checks.far_deadline_errors('明日 10:00 までに送ってください', False, now_s=self.now), [])


if __name__ == '__main__':
    unittest.main()
