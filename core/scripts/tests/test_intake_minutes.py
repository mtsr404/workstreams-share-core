"""coord_intake (intake done --minutes): 議事録の取り込みの表を、タスクと議事録の長さに突き合わせる。
次の手の数か会議の時間から決まる下限より行が少ない・作業の記録に無い id がある・「無し」の行があれば止める"""
import os
import sys
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord_intake as ci  # noqa: E402
from fakes import FakeLayers  # noqa: E402


def table(*last):
    head = '| # | 時刻 | 誰が | 何を (原文) | 期限 | 作業の記録 |\n|---|---|---|---|---|---|\n'
    return head + '\n'.join(f'| {i} | 01:00 | 本人 | 件 {i} | なし | {x} |' for i, x in enumerate(last, 1))


class WithoutMinutesReader(unittest.TestCase):
    """議事録の読み方はアダプターの関数が持つ (どのレイヤーに置いてもよい)。ここでは試しの読み方を差し、コアの下限と止め方を確認する"""
    def reader(self, steps=(), hours=0.0, text='本文'):
        impl = (f'def read_minutes(did):\n    return {text!r}\n\n\n'
                f'def minutes_next_steps(t):\n    return {list(steps)!r}\n\n\n'
                f'def minutes_hours(t):\n    return {hours!r}\n\n\n'
                'def minutes_doc_id(ref):\n    return ref[-4:] or None\n\n\n'
                "def minutes_read_error():\n    return '読めない (試し)'\n")
        fl = FakeLayers(project={'impl': impl})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def test_floor_is_the_larger_of_next_steps_and_hours(self):
        self.reader(steps=['a', 'b', 'c'], hours=0.2)
        errs = ci.check_minutes([('doc-0001', table('W-a-0302'))], {'W-a-0302'})
        self.assertIn('下限 3 行', errs[0])
        self.reader(steps=[], hours=1.0)
        errs = ci.check_minutes([('doc-0001', table('W-a-0302'))], {'W-a-0302'})
        self.assertIn('下限 5 行', errs[0])

    def test_first_line_needs_the_last_stamp_when_the_layer_gives_it(self):
        """アダプターが文字起こしの最後の時刻を返すなら、表のファイルの 1 行目にその時刻が要る (無いアダプターなら確認しない)"""
        self.reader()
        self.assertEqual(ci.check_minutes([('doc-0001', table('W-a-0302'))], {'W-a-0302'}), [])
        fl = FakeLayers(project={'impl': "def read_minutes(did):\n    return '本文'\n\n\ndef minutes_last_stamp(t):\n    return '01:02:03'\n"})
        with fl:
            errs = ci.check_minutes([('doc-0001', table('W-a-0302'))], {'W-a-0302'})
            self.assertEqual(len(errs), 1, errs)
            self.assertIn('(01:02:03) が無い', errs[0])
            self.assertEqual(ci.check_minutes([('doc-0001', '文字起こしの最後: 1:02:03\n' + table('W-a-0302'))], {'W-a-0302'}), [])
            self.assertTrue(ci.check_minutes([('doc-0001', '文字起こしの最後: 11:02:03\n' + table('W-a-0302'))], {'W-a-0302'}))

    def test_unreadable_doc_uses_the_layer_text(self):
        self.reader(text=None)
        self.assertEqual(ci.check_minutes([('doc-0001', table('W-a-0302'))], {'W-a-0302'}), ['doc-0001: 読めない (試し)'])

    def test_without_layer_only_the_table_is_checked(self):
        with FakeLayers():
            self.assertEqual(ci.check_minutes([('doc-0001', table('W-a-0302'))], {'W-a-0302'}), [])
            errs = ci.check_minutes([('doc-0001', table('W-a-0302', '無し'))], {'W-a-0302'})
        self.assertEqual(len(errs), 1)
        self.assertIn('作業の記録の欄が「無し」', errs[0])

    def test_needs_minutes(self):
        self.assertEqual(ci.needs_minutes(['週の打ち合わせの議事録', 'チャット 3 チャンネル']), ['週の打ち合わせの議事録'])


class LedgerIdWithSuffix(unittest.TestCase):
    """作業の記録の id は、数字の後ろに語が続いても (S-legend-0305-notes) 丸ごと拾う。数字の所で切ると作業の記録に無い id に見えてしまう"""

    def test_whole_id_is_picked(self):
        cases = {'S-legend-0305-notes と S-scale-0305-notes': ['S-legend-0305-notes', 'S-scale-0305-notes'],
                 'W-x-0306': ['W-x-0306'], 'F-a-b-0307-2': ['F-a-b-0307-2'], '(D-abc-0308a)': ['D-abc-0308a'],
                 '行S-x-0309の続き': ['S-x-0309'], 'S-x-0309- の': ['S-x-0309'], 'H-week0303-plan-items': []}
        for text, want in cases.items():
            self.assertEqual(ci.ledger_id().findall(text), want, text)

    def test_row_with_suffixed_ids_passes(self):
        ledger = {'S-legend-0305-notes', 'S-scale-0305-notes'}
        self.assertEqual(ci.row_errors([['1', '凡例', '描き手 A', '色の数', 'S-legend-0305-notes']], ledger), [])
        self.assertEqual(ci.row_errors([['2', '目盛り', '描き手 B', '刻みの幅', 'S-scale-0305-notes / S-legend-0305-notes']], ledger), [])
        errs = ci.row_errors([['3', 'x', 'y', 'z', 'S-legend-0305-other']], ledger)
        self.assertEqual(len(errs), 1)
        self.assertIn('作業の記録に無い id (S-legend-0305-other)', errs[0])


class SecondTableHeader(unittest.TestCase):
    """表がいくつあっても、それぞれの区切りの行のすぐ上の見出しは行に数えない"""

    def test_headers_of_every_table_are_skipped(self):
        md = ('| # | 時刻 | 発言 | 載せた行 |\n|---|---|---|---|\n| 1 | 00:01 | 「a」 | W-a-0302 |\n\n'
              '## D. 次の手との突き合わせ\n\n| 次の手 | 載せた行 |\n|---|---|\n| [描き手 C] 色を見直す | W-b-0302 |\n')
        rows = ci.table_rows(md)
        self.assertEqual([r[-1] for r in rows], ['W-a-0302', 'W-b-0302'])
        self.assertEqual(ci.row_errors(rows, {'W-a-0302', 'W-b-0302'}), [])


if __name__ == '__main__':
    unittest.main()
