"""sync_live.due_notifications のテスト: 見直しの時刻を過ぎたタスクと点検を、窓口への通知にまとめる"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402

NOW_S = 1_000_000.0
NOW = '2015-03-09 14:20'


def row(rid, revisit='2015-03-09 13:40'):
    r = {'id': rid, 'what': '表の凡例を直す', 'needs': '色の数を決める', 'status': '下書き', 'mover': {'kind': 'event', 'name': '棚の入れ替え'}}  # 進める人が担当でも窓口でもない行 (動かす人が空だと MOVER-DUE の通知が別に足される。そちらは test_movers が見る)
    if revisit:
        r['revisit_at'] = revisit
    return r


class DueNotifications(unittest.TestCase):
    def test_owner_asks_go_to_coordinator_apart_from_ledger(self):
        # 本人の指摘を追うタスクは、ほかのタスクとは別の件名で窓口へ通知する
        out = sync_live.due_notifications({'ledger': {'owner_asks': [row('item-q')], 'found': [row('item-a')]}}, {}, NOW_S, NOW)
        subjects = [s for s, _ in out]
        self.assertTrue(any(s.startswith('OWNER-ASK-DUE ') and ' 1 件' in s for s in subjects), subjects)
        self.assertTrue(any(s.startswith('LEDGER-DUE 1') for s in subjects))
        notified = {'owner_asks_s': NOW_S - 60}
        self.assertEqual(sync_live.due_notifications({'ledger': {'owner_asks': [row('item-q')]}}, notified, NOW_S, NOW), [])

    def test_future_rows_and_checks_are_quiet(self):
        state = {'ledger': {'found': [row('item-a', '2015-03-10 08:15')]},
                 'scheduled_checks': [{'id': 'chk-a', 'due': '2015-03-10 08:15', 'owner': 'owner-a', 'what': '点検の題'}]}
        self.assertEqual(sync_live.due_notifications(state, {}, NOW_S, NOW), [])

    def test_row_without_revisit_is_due(self):
        out = sync_live.due_notifications({'ledger': {'found': [row('item-a', None)]}}, {}, NOW_S, NOW)
        self.assertEqual(out[0][0], 'LEDGER-DUE 1 件')

    def test_ledger_renotifies_only_after_interval(self):
        state, notified = {'ledger': {'found': [row('item-a')]}}, {}
        self.assertEqual(len(sync_live.due_notifications(state, notified, NOW_S, NOW)), 1)
        self.assertEqual(sync_live.due_notifications(state, notified, NOW_S + 60, NOW), [])
        self.assertEqual(len(sync_live.due_notifications(state, notified, NOW_S + sync_live.LEDGER_RENOTIFY_S, NOW)), 1)

    def test_check_notifies_once_and_done_check_is_quiet(self):
        state = {'scheduled_checks': [{'id': 'chk-a', 'due': '2015-03-09 13:40', 'owner': 'owner-a', 'what': '点検の題'},
                                      {'id': 'chk-b', 'due': '2015-03-09 13:40', 'owner': 'owner-a', 'what': '点検の題', 'done': True}]}
        notified = {}
        out = sync_live.due_notifications(state, notified, NOW_S, NOW)
        self.assertEqual([s for s, _ in out], ['CHECK chk-a'])
        self.assertEqual(sync_live.due_notifications(state, notified, NOW_S + 60, NOW), [])

    def test_long_list_is_cut(self):
        rows = [row(f'row-{i}') for i in range(sync_live.LEDGER_NOTIFY_ROWS + 3)]
        _, body = sync_live.due_notifications({'ledger': {'found': rows}}, {}, NOW_S, NOW)[0]
        self.assertIn('ほか 3 件', body)
        self.assertNotIn('row-13', body)


class LedgerStewardRouting(unittest.TestCase):
    """作業の記録の見直しの通知 (LEDGER-DUE) は作業の記録の担当 (config の ledger_steward) へ届く"""
    def run_notify(self, steward, send_ok=True):
        sent, told = [], []
        with mock.patch.object(sync_live, 'read_json', side_effect=lambda p, d: {'ledger': {'found': [row('item-a', '2003-04-05 06:07')]}} if p == sync_live.STATE else {}), \
                mock.patch.object(sync_live, 'load_config', return_value={'ledger_steward': steward}), \
                mock.patch.object(sync_live, 'send_to_child', side_effect=lambda *a: sent.append(a) or send_ok), \
                mock.patch.object(sync_live, 'notify_coordinator', side_effect=lambda *a: told.append(a)), \
                mock.patch.object(sync_live, 'write_json_atomic'), \
                mock.patch.object(sync_live, 'layer_notices', return_value=[]):  # 外のインターフェースを呼ばず、ファイルにも書かない
            sync_live.notify_due()
        return sent, told

    def test_goes_to_steward_not_coordinator(self):
        sent, told = self.run_notify('keeper-a')
        self.assertEqual(len(sent), 1)
        self.assertEqual(told, [])

    def test_failed_send_falls_back_to_coordinator(self):
        self.assertEqual(len(self.run_notify('keeper-a', send_ok=False)[1]), 1)

    def test_without_steward_goes_to_coordinator(self):
        sent, told = self.run_notify(None)
        self.assertEqual((sent, len(told)), ([], 1))


class DueRowsGoToTheirHolder(unittest.TestCase):
    """担当のタスクはその担当へ、窓口のタスクは窓口へ、ほかは作業の記録の担当へ。開いた本人のチケットを待つタスクは、答えが来るまで鳴らさない"""

    def test_split_by_holder(self):
        rows = [dict(row('item-a'), mover={'kind': 'child', 'name': 'child-a'}), dict(row('item-b'), mover={'kind': 'coord'}), row('item-c')]
        subjects = sorted(s for s, _ in sync_live.due_notifications({'ledger': {'found': rows}}, {}, NOW_S, NOW))
        self.assertEqual(subjects, ['CHILD-LEDGER-DUE child-a 1 件', 'COORD-LEDGER-DUE 1 件', 'LEDGER-DUE 1 件'])

    def test_a_child_is_told_commands_it_has(self):
        # 担当のローカルに coord.py は無い。担当への通知は coord-report で返す書き方にする
        rows = [dict(row('item-a'), mover={'kind': 'child', 'name': 'child-a'}), row('item-c')]
        bodies = dict(sync_live.due_notifications({'ledger': {'found': rows}}, {}, NOW_S, NOW))
        self.assertIn('coord-report', bodies['CHILD-LEDGER-DUE child-a 1 件'])
        self.assertNotIn('coord.py', bodies['CHILD-LEDGER-DUE child-a 1 件'])
        self.assertIn('coord.py ledger done', bodies['LEDGER-DUE 1 件'])

    def test_each_holder_renotifies_on_its_own_clock(self):
        rows = [dict(row('item-a'), mover={'kind': 'child', 'name': 'child-a'}), row('item-c')]
        subjects = [s for s, _ in sync_live.due_notifications({'ledger': {'found': rows}}, {'ledger_s': NOW_S - 60}, NOW_S, NOW)]
        self.assertEqual(subjects, ['CHILD-LEDGER-DUE child-a 1 件'])

    def test_row_waiting_on_an_owner_item(self):
        state = {'ledger': {'found': [dict(row('item-a'), mover={'kind': 'owner', 'name': 'ask-a'})]}, 'todo': [{'id': 'ask-a'}]}
        self.assertEqual(sync_live.due_notifications(state, {}, NOW_S, NOW), [])
        self.assertEqual(sync_live.due_notifications({**state, 'todo': []}, {}, NOW_S, NOW)[0][0], 'COORD-LEDGER-DUE 1 件')


class LayerNoticePlace(unittest.TestCase):
    """レイヤーの通知は、登録の関数の after に書いたコアの監視のすぐ後ろに並ぶ (無ければ LAYER_NOTICES の置いてある所)"""

    def test_after_places_behind_named_core_notice(self):
        core = [('a', 'A1', None), ('a', 'A2', None), (sync_live.LAYER_NOTICES, None, None), ('b', 'B', None), ('c', 'C', 'aud')]
        layered = [('L1', None, 'b'), ('L2', None, None), ('L3', 'x', 'a'), ('L4', None, 'b'), ('L5', None, 'unknown')]
        self.assertEqual([m for m, _ in sync_live.place_layer_notices(core, layered)],
                         ['A1', 'A2', 'L3', 'L2', 'L5', 'B', 'L1', 'L4', 'C'])
        self.assertEqual(dict(sync_live.place_layer_notices(core, layered))['L3'], 'x')

    def test_layer_notices_carry_after(self):
        def fn(state, notified, now_s):
            return ('X', 'body')
        fn.after, fn.receiver = 'improve_stall_notification', 'auditor'
        impl = mock.Mock(DUE_NOTICES=(fn,))
        with mock.patch.object(sync_live.layers, 'impl', side_effect=lambda kind: impl if kind == 'runtime' else None):
            self.assertEqual(sync_live.layer_notices({}, {}, NOW_S), [(('X', 'body'), 'auditor', 'improve_stall_notification')])



class WatchSteps(unittest.TestCase):
    """監視の 1 周の手順に、レイヤーの手順 (WATCH_STEPS) を after の名前の後ろに流す"""
    def test_layer_steps_run_behind_named_step_and_unknown_at_end(self):
        got = []

        def step(name):
            def fn():
                got.append(name)
            fn.__name__ = name
            return fn
        a, b, c = step('L-after-x'), step('L-end'), step('L-unknown')
        a.after, c.after = 'x', 'nope'

        def boom():
            raise RuntimeError('layer broke')
        boom.after = 'x'
        impl = mock.Mock(WATCH_STEPS=(a, boom, b, c))
        ran = sync_live.run_watch_steps([('x', step('x')), ('y', step('y'))], impls=[None, impl])
        self.assertEqual(got, ['x', 'L-after-x', 'y', 'L-end', 'L-unknown'])
        self.assertEqual(ran, got)

    def test_core_step_failure_stops_the_round(self):
        def broken():
            raise RuntimeError('core broke')
        with self.assertRaises(RuntimeError):
            sync_live.run_watch_steps([('x', broken), ('y', lambda: self.fail('流れない'))], impls=[])

    def test_core_round_order(self):
        names = [n for n, _ in sync_live.watch_steps({})]
        self.assertEqual(names, ['notify_due', 'watch_comments', 'close_merged_pr_rows', 'watch_neglect', 'notify_unowned_prs', 'watch_folded', 'audit_watch'])


if __name__ == '__main__':
    unittest.main()
