"""sync_live.due_notifications のテスト: 見直しの時刻を過ぎたタスクと点検を、窓口への通知にまとめる"""
import os
import sys
import tempfile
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

    def test_rows_the_child_said_are_done_are_not_sent_to_the_child_again(self):
        """担当が「<id> 済み」と返したタスクは担当へ送り直さない。続けると書き直した・持たせ直した・報告を転記していないタスクは送る"""
        def child_row(rid, status, reported='2015-03-09 12:00', handed='2015-03-08 09:00'):
            return {**row(rid), 'status': status, 'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': handed, **({'reported_at': reported} if reported else {})}}
        rows = [child_row('item-a', '03-09 12:00 child-a: item-a 済み: 凡例を刷った'), child_row('item-b', '03-09 12:00 child-a: item-b 続ける: item-a は済んだ'),
                child_row('item-c', '03-09 12:00 child-a: item-c 済み: 刷った', handed='2015-03-09 12:30'), child_row('item-d', 'item-d 済み', reported=None)]
        out = sync_live.due_notifications({'ledger': {'found': rows}}, {}, NOW_S, NOW)
        self.assertEqual([s for s, _ in out], ['CHILD-LEDGER-DUE child-a 3 件'])
        self.assertNotIn('item-a (', out[0][1])

    def test_long_list_is_cut(self):
        rows = [row(f'row-{i}') for i in range(sync_live.LEDGER_NOTIFY_ROWS + 3)]
        _, body = sync_live.due_notifications({'ledger': {'found': rows}}, {}, NOW_S, NOW)[0]
        self.assertIn('ほか 3 件', body)
        self.assertNotIn('row-13', body)


class StewardTakesTheReviewNotices(unittest.TestCase):
    """作業の記録と要求の見直しの通知は、窓口でなく作業の記録の担当が受ける。担当がいない・届かないときだけ窓口へ"""
    CONFIG = {'ledger_steward': 'keeper-a', 'children': {'keeper-a': 's1'}}

    def test_only_the_review_notices_go_to_the_steward(self):
        for subject in ('LEDGER-NEGLECT 新しく', 'LEDGER-POSTPONED 見直し', 'OWNER-ASK-DUE まだ', 'COORD-LEDGER-DUE 1 件', 'MOVER-DUE 無し', 'WAIT-LOOK w1'):
            self.assertEqual(sync_live.steward_receiver(subject, self.CONFIG), 'keeper-a', subject)
            self.assertIsNone(sync_live.steward_receiver(subject, {'ledger_steward': 'keeper-a', 'children': {}}), subject)
        for subject in ('WAIT-ARRIVED w1', 'WAIT-EXPIRED w1', 'CHILD-GONE x', 'ANSWER-PENDING-DUE'):
            self.assertIsNone(sync_live.steward_receiver(subject, self.CONFIG), subject)

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        p = mock.patch.object(sync_live, 'DASH', t.name)
        p.start()
        self.addCleanup(p.stop)

    def deliver(self, config, send_ok=True, now=False):
        sent, told = [], []
        with mock.patch.object(sync_live, 'load_config', return_value=config), \
                mock.patch.object(sync_live, 'send_to_child', side_effect=lambda *a: sent.append(a) or send_ok), \
                mock.patch.object(sync_live, 'notify_coordinator', side_effect=lambda *a: told.append(a) or True):
            fn = sync_live.deliver_to_steward_now if now else sync_live.deliver_to_steward
            self.assertTrue(fn('MOVER-DUE 無し 1 件', '動かない: item-a'))
        return sent, told

    def test_delivery_and_fallback(self):
        sent, told = self.deliver(self.CONFIG, now=True)
        self.assertEqual((sent[0][:2], told), (('keeper-a', 'MOVER-DUE 無し 1 件'), []))
        self.assertIn('本人の判断が要る物', sent[0][2])
        sent, told = self.deliver({'children': {}})
        self.assertEqual((sent, told), ([], [('MOVER-DUE 無し 1 件', '動かない: item-a')]))
        sent, told = self.deliver(self.CONFIG, send_ok=False, now=True)
        self.assertIn('keeper-a に届かず', told[0][0])
        self.assertEqual(self.deliver(self.CONFIG), ([], []))  # 急ぎでない通知は溜めるだけ

    def flush(self, now_s, config=None, ok=True):
        sent, told = [], []
        with mock.patch.object(sync_live, 'load_config', return_value=config or self.CONFIG), \
                mock.patch.object(sync_live, 'send_to_child', side_effect=lambda *a: sent.append(a) or ok), \
                mock.patch.object(sync_live, 'notify_coordinator', side_effect=lambda *a: told.append(a) or True):
            sync_live.flush_steward_digest(now_s)
        return sent, told

    def test_digest_is_one_message_per_30_minutes_with_each_row_once(self):
        with mock.patch.object(sync_live, 'load_config', return_value=self.CONFIG):
            sync_live.deliver_to_steward('LEDGER-NEGLECT 1 件', 'row-a-1 [found] 動いていない\n片付け方の文')
            sync_live.deliver_to_steward('COORD-LEDGER-DUE 2 件', '[found] row-a-1 (状態): 題\n[found] row-b-2 (状態): 題\n片付け方の文')
            sync_live.deliver_to_steward('MOVER-DUE 1 件', '済んだと返した: row-b-2 (child-b)')
        sent, _ = self.flush(NOW_S)
        self.assertEqual(len(sent), 1)
        text = sent[0][2]
        self.assertEqual([text.count(w) for w in ('row-a-1', 'row-b-2', '片付け方の文')], [1, 1, 1])
        self.assertIn('動いていない (ほかの通知: COORD-LEDGER-DUE)', text)
        self.assertNotIn('MOVER-DUE 1 件\n\n', text)
        self.deliver(self.CONFIG)
        self.assertEqual(self.flush(NOW_S + 1799), ([], []))
        self.assertEqual(len(self.flush(NOW_S + 1800)[0]), 1)
        self.assertEqual(self.flush(NOW_S + 9999), ([], []))  # 空なら送らない

    def test_card_wait_of_a_child_with_one_task_slows_its_notice_to_once_a_day(self):
        def rows(n):
            return [dict(row(f'item-{i}'), mover={'kind': 'child', 'name': 'child-a'}) for i in range(n)]
        for n, until, hours, sent in ((1, '2099-03-19 08:20 棚の寸法の返事', 4, 0), (1, '2099-03-19 08:20 棚の寸法の返事', 25, 1), (1, '1969-03-19 08:20 棚の寸法の返事', 4, 1),
                                      (1, '', 4, 1), (2, '2099-03-19 08:20 棚の寸法の返事', 4, 1)):  # 2 つ持つ担当の待ちは、どちらの物か分からない
            state = {'ledger': {'found': rows(n)}, 'children': [{'key': 'child-a', 'wait_until': until}]}
            out = sync_live.due_notifications(state, {'ledger_child_s:child-a': NOW_S - hours * 3600}, NOW_S, NOW)
            self.assertEqual(len(out), sent, (n, until, hours))

    def test_reason_of_a_refused_send_is_logged_and_told(self):
        import subprocess
        import sync_notices
        import sync_watches
        for code, err, why in ((1, '送らなかった:\n 文に使えない値がある', '送らなかった: 文に使えない値がある'), (3, '', '終わりの値 3')):
            with mock.patch.object(sync_watches.subprocess, 'run', return_value=subprocess.CompletedProcess([], code, '', err)), mock.patch('builtins.print') as say:
                self.assertFalse(sync_watches.send_to_child('keeper-a', 'MOVER-DUE 1 件', '行'))
            self.assertIn(why, ' '.join(str(x) for x in say.call_args.args))
            self.assertIn(f'理由: {why}', sync_notices.undelivered_notice(('MOVER-DUE 1 件', '行'), 'keeper-a')[1])
        self.assertNotIn('理由: ', sync_notices.undelivered_notice(('MOVER-DUE 1 件', '行'), 'keeper-a')[1])  # 前の理由を次に使わない

    def test_digest_that_cannot_be_delivered_goes_to_the_coordinator(self):
        self.deliver(self.CONFIG)
        self.assertIn('keeper-a に届かず', self.flush(NOW_S, ok=False)[1][0][0])
        self.deliver(self.CONFIG)
        self.assertEqual(self.flush(NOW_S + 1800, config={'children': {}}), ([], [('MOVER-DUE 無し 1 件', '動かない: item-a')]))

    def test_long_digest_leaves_the_rest_for_the_next_one(self):
        with mock.patch.object(sync_live, 'load_config', return_value=self.CONFIG):
            for i in range(3):
                sync_live.deliver_to_steward(f'STALLED-ROWS {i}', f'row-{i}-1 ' + '長' * 7000)
        self.assertEqual(['row-0' in self.flush(NOW_S)[0][0][2], 'row-1' in self.flush(NOW_S + 1800)[0][0][2]], [True, True])

    def test_notify_due_sends_the_coordinators_rows_to_the_steward(self):
        rows = {'ledger': {'found': [{**row('item-a', '2003-04-05 06:07'), 'mover': {'kind': 'coord'}}]}}
        sent, told, kept = [], [], []
        with mock.patch.object(sync_live, 'read_json', side_effect=lambda p, d: rows if p == sync_live.STATE else {}), \
                mock.patch.object(sync_live, 'load_config', return_value=self.CONFIG), \
                mock.patch.object(sync_live, 'send_to_child', side_effect=lambda *a: sent.append(a) or True), \
                mock.patch.object(sync_live, 'notify_coordinator', side_effect=lambda *a: told.append(a)), \
                mock.patch.object(sync_live, 'write_json_atomic', side_effect=lambda p, d: kept.extend(d['items']) if p.endswith('steward-digest.json') else None), \
                mock.patch.object(sync_live, 'layer_notices', return_value=[]):
            sync_live.notify_due()
        self.assertIn('COORD-LEDGER-DUE 1 件', [i['subject'] for i in kept])
        self.assertFalse([t for t in told if 'LEDGER' in t[0]])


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

    def test_steps_marked_apart_are_left_to_the_counting_process(self):
        near, far = (lambda: None), (lambda: self.fail('監視の 1 周で流れた'))
        near.__name__, far.__name__, far.apart = 'near', 'far', True
        impl = mock.Mock(WATCH_STEPS=(near, far))
        self.assertEqual(sync_live.run_watch_steps([], impls=[impl]), ['near'])
        self.assertEqual(sync_live.layer_steps([None, impl], apart=True), [far])

    def test_core_step_failure_stops_the_round(self):
        def broken():
            raise RuntimeError('core broke')
        with self.assertRaises(RuntimeError):
            sync_live.run_watch_steps([('x', broken), ('y', lambda: self.fail('流れない'))], impls=[])

    def test_core_round_order(self):
        names = [n for n, _ in sync_live.watch_steps({})]
        self.assertEqual(names, ['notify_due', 'watch_comments', 'watch_neglect', 'watch_postponed', 'notify_unowned_prs', 'watch_folded', 'watch_item_tasks', 'watch_closed_items', 'audit_watch'])


if __name__ == '__main__':
    unittest.main()
