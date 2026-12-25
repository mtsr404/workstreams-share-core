"""日時を書かないタスクの見直しは 4 時間後。PR を待つタスクは日時を置かず、その PR が入った時に担当を再開させる"""
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_item_checks as checks  # noqa: E402
import coord_movers  # noqa: E402
import coord_report  # noqa: E402
import coord_requests as cr  # noqa: E402
import coord_waits as cw  # noqa: E402

NOW = time.mktime(time.strptime('2031-01-02 06:00', '%Y-%m-%d %H:%M'))
LATER = '2031-01-02 10:00'


class FirstLook(unittest.TestCase):
    def test_without_a_time_the_first_look_is_in_four_hours(self):
        self.assertEqual(coord_movers.first_look(NOW), LATER)
        for kind in ('child', 'coord'):
            self.assertEqual(coord_movers.default_revisit({'kind': kind, 'name': 'kid'}, NOW), LATER)
        self.assertIsNone(coord_movers.default_revisit({'kind': 'person', 'name': '甲'}, NOW))


class WaitsForPr(unittest.TestCase):
    def rows(self):
        state = {'ledger': {}, 'todo': [{'id': 'shelf', 'child': 'kid', 'pr': '123', 'title': '棚'}]}
        self.assertEqual(len(cc.add_pr_rows(state, '2031-01-02 06:00')), 1)
        return state, state['ledger']['unassigned'][0]

    def test_an_added_pr_row_has_no_time_and_is_not_due(self):
        state, row = self.rows()
        self.assertNotIn('revisit_at', row)
        self.assertEqual((cc.pr_waits(row), row['waits'][0]['wake']), (['#123'], 'kid'))
        self.assertEqual(cc.ledger_due_rows(state, '2031-01-09 06:00'), [])
        self.assertEqual(len(cc.ledger_due_rows({'ledger': {'a': [{'id': 'x'}]}}, '2031-01-09 06:00')), 1)  # 待つ物の無いタスクは、今までどおり期限切れ

    def test_when_the_pr_goes_in_the_worker_is_told_and_a_time_is_set(self):
        for fact, said in ((None, None), ('open', None), ('merged', 'が入った'), ('closed', '入らずに閉じられた')):
            _, row = self.rows()
            row['waits'][0]['until'] = '2031-01-09 06:00'
            out = cw.sweep_owner(row['id'], row, NOW, pr=lambda ref: {'state': fact})
            if said is None:
                self.assertEqual((out, row.get('revisit_at')), ([], None), fact)
            else:
                self.assertEqual((len(out), out[0][2], row['revisit_at']), (1, 'kid', LATER), fact)
                self.assertIn(said, out[0][1])

    def test_a_wait_that_runs_out_goes_to_the_coordinator_and_becomes_due(self):
        _, row = self.rows()
        row['waits'][0]['until'] = '2031-01-02 05:00'
        out = cw.sweep_owner(row['id'], row, NOW, pr=lambda ref: {'state': 'open'})
        self.assertEqual((out[0][0].split()[0], out[0][2], row['revisit_at']), ('WAIT-EXPIRED', None, LATER))

    def test_the_own_pr_does_not_hide_a_quiet_request(self):
        state, row = self.rows()
        request = {'id': 'r-1', 'tasks': [f"ledger:{row['id']}"]}
        self.assertFalse(cr.has_open_wait(request, state))
        row['waits'].append(cw.new_wait('#124 が入る', 'pr:#124', 'kid', 'coord', NOW))
        self.assertTrue(cr.has_open_wait(request, state))


class NamedWait(unittest.TestCase):
    def test_a_far_time_names_who_or_what_is_waited_for(self):
        for why in ('お客さまの返事', '甲さんの確認', '10:30 の会議', '2 日分のデータがたまる', 'チケット shelf-ask-1 の答え'):
            self.assertTrue(checks.wait_reason_given(why), why)
        for why in ('', '夜に流す', '翌朝に始める', '先に別の作業をする', 'PR #123 が入ってから', 'ci-local の順番', '列が空いてから'):
            self.assertFalse(checks.wait_reason_given(why), why)

    def test_the_card_stops_a_far_wait_without_a_name(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        at = lambda h: time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + h * 3600))  # noqa: E731
        self.assertIn('待つ相手', coord_report.edit_card('/c', 'kid', 'wait-until', f'{at(9)} 夜に流す', run=run))
        run.assert_not_called()
        for value in (f'{at(9)} 甲さんの返事', f'{at(2)} 列が空く'):
            self.assertIsNone(coord_report.edit_card('/c', 'kid', 'wait-until', value, run=run), value)


if __name__ == '__main__':
    unittest.main()
