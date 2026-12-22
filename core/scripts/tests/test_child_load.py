"""担当の手持ちの数え方と、仕事を持つ担当へ新しい仕事を渡すのを止める検査 (coord.mover_or_die) のテスト"""
import argparse
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord  # noqa: E402
import coord_common as cc  # noqa: E402


def state(n_rows, n_items, child='child-a'):
    rows = [{'id': f'row-{i}', 'mover': {'kind': 'child', 'name': child}} for i in range(n_rows)]
    rows.append({'id': 'row-other', 'mover': {'kind': 'child', 'name': 'child-b'}})
    return {'ledger': {'found': rows}, 'todo': [{'id': f'item-{i}', 'child': child} for i in range(n_items)], 'children': [{'key': child}]}


class Load(unittest.TestCase):
    def test_counts_rows_and_items(self):
        self.assertEqual(len(cc.child_load('child-a', state(3, 4))), 7)  # ほかの担当のタスクは数えない

    def mover(self, s, working, over_cap=None, row_ids=None):
        a = argparse.Namespace(to='child:child-a', section='found', revisit=None, over_cap=over_cap, row_ids=row_ids)
        live = {'children': {'child-a': {'working': working}}}
        with mock.patch.object(coord, 'read_json', side_effect=lambda p, d: live if p == coord.LIVE else d), \
             mock.patch.object(coord.coord_movers, 'errors', return_value=[]), \
             mock.patch.object(coord, 'load_config', return_value={'children': {'child-a': 'sess-a'}}):
            out = io.StringIO()
            with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
                try:
                    coord.mover_or_die(a, s)
                except SystemExit:
                    return out.getvalue()
        return None

    def test_child_with_any_work_is_refused(self):
        """タスクか一覧のチケットを 1 つでも持つ担当には、作業中かどうかによらず新しい仕事を渡さず、新しい担当を立てるよう案内する"""
        self.assertIn('新しい担当', self.mover(state(1, 0), False))
        self.assertIn('新しい担当', self.mover(state(0, 1), True))

    def test_free_child_or_continuation_passes(self):
        self.assertIsNone(self.mover(state(0, 0), True))
        self.assertIsNone(self.mover(state(3, 4), True, over_cap='PR の 2 段階目の続き'))

    def test_handing_back_own_row_is_not_new_work(self):
        """ledger hand で渡すタスクそのものは、渡す先の手持ちに数えない (ほかに持つものがあれば止める)"""
        self.assertIsNone(self.mover(state(1, 0), False, row_ids=['row-0']))
        self.assertIn('新しい担当', self.mover(state(1, 1), False, row_ids=['row-0']))

    def test_hand_accepts_over_cap(self):
        """止めたときの案内が挙げる --over-cap を、ledger hand のコマンドも受け付ける"""
        import subprocess
        out = subprocess.run([sys.executable, os.path.join(TEMPLATE, 'coord.py'), 'ledger', 'hand', '--help'], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn('--over-cap', out.stdout)


if __name__ == '__main__':
    unittest.main()
