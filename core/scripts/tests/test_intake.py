"""毎日の入口の読み直し (INTAKE-DUE・coord.py intake) のテスト。窓口は言われる前に、議事録・朝の連絡を読んで作業に分ける"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402
import sync_live  # noqa: E402


def tm(s):
    return time.strptime(s, '%Y-%m-%d %H:%M')


SLOTS = ('08:10', '17:40')
# 読み直しの時刻は窓口の設定 (無ければレイヤーの値。どのレイヤーに置いてもよい) で決まる。ここでは窓口の設定で渡す
CONFIG = {'intake_times': list(SLOTS)}
MEETING = '13:10 棚卸しの打ち合わせ'
READ_MINUTES = ['2015-03-19 棚卸しの打ち合わせの議事録', 'チャット #team-c 07:00〜17:00']


class Slot(unittest.TestCase):
    def test_latest_passed_time_without_record(self):
        self.assertIsNone(coord_common.intake_due_slot([], SLOTS, tm('2015-03-19 07:50')))
        self.assertEqual(coord_common.intake_due_slot([], SLOTS, tm('2015-03-19 09:00')), '2015-03-19 08:10')
        self.assertIsNone(coord_common.intake_due_slot([{'at': '2015-03-19 08:30'}], SLOTS, tm('2015-03-19 12:00')))
        self.assertEqual(coord_common.intake_due_slot([{'at': '2015-03-19 08:30'}], SLOTS, tm('2015-03-19 18:20')), '2015-03-19 17:40')


class Notice(unittest.TestCase):
    def test_first_day_is_quiet_then_rings_hourly(self):
        notified = {}
        self.assertIsNone(sync_live.intake_notification(CONFIG, notified, 10_000, tm('2015-03-18 22:00'), rows=[]))
        subject, body = sync_live.intake_notification(CONFIG, notified, 10_100, tm('2015-03-19 08:11'), rows=[], calendar=lambda d: MEETING)
        self.assertEqual(subject, 'INTAKE-DUE ' + SLOTS[0])
        self.assertIn('議事録', body)
        self.assertIn(MEETING, body)
        self.assertIsNone(sync_live.intake_notification(CONFIG, notified, 10_200, tm('2015-03-19 08:20'), rows=[]))
        self.assertIsNotNone(sync_live.intake_notification(CONFIG, notified, 13_800, tm('2015-03-19 09:15'), rows=[]))
        self.assertIsNone(sync_live.intake_notification(CONFIG, notified, 19_000, tm('2015-03-19 11:00'), rows=[{'at': '2015-03-19 10:30'}]))


class Command(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        self.map = os.path.join(tmp.name, 'map.md')
        with open(self.map, 'w') as f:
            f.write('# 地図\n')
        for p in (mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord_common, 'DASH', self.dash)):
            p.start()
            self.addCleanup(p.stop)

    def call(self, **kw):
        out = io.StringIO()
        args = {'sub': 'done', 'read': None, 'picked': None, 'map': None, 'note': None, 'limit': 10, 'minutes': None, **kw}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.intake(argparse.Namespace(**args))
            except SystemExit:
                return 1, out.getvalue()
        return 0, out.getvalue()

    def test_needs_what_was_read(self):
        self.assertEqual(self.call(picked=2, map=self.map)[0], 1)
        # 議事録を読んだ回は、議事録のチケットとタスクを突き合わせた表 (--minutes) を求める
        code, out = self.call(read=READ_MINUTES, picked=2, map=self.map)
        self.assertEqual(code, 1)
        self.assertIn('--minutes', out)
        table = os.path.join(self.dash, 'tasks.md')
        with open(table, 'w', encoding='utf-8') as f:
            f.write('| # | 何を | 作業の記録 |\n|---|---|---|\n| 1 | 棚の段階を数える | 行は不要: 前の数えで足りると分かった |\n')
        with mock.patch.object(coord.coord_intake, 'fetch_doc', return_value='棚の数え\n- [b] 上の段階\n'), mock.patch.object(coord.coord_intake, 'not_needed_max_share', return_value=1.0), \
                mock.patch.object(coord.coord_intake, 'doc_id', lambda ref: ref):  # 文書の id の形はプロジェクトのアダプターが決める (ここでは書いたまま)
            self.assertEqual(self.call(read=READ_MINUTES, picked=2, map=self.map,
                                       minutes=[f'doc-a={table}'])[0], 0)
        self.assertEqual(self.call(read=['チャット #team-c 17:00〜21:00'], picked=0, note='数えた段階に変わりは無かった')[0], 0)
        self.assertEqual(len(coord_common.intake_rows()), 2)


if __name__ == '__main__':
    unittest.main()
