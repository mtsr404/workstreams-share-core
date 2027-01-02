"""止まっているタスクを、窓口のスクリプトが決まった時刻に洗い出す。窓口が手を打つまでは、間を空けて通知し直す"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_stalled as cs  # noqa: E402
import sync_live  # noqa: E402

NOW = '2015-03-09 10:00:01'
# 洗い出しを流す時刻はレイヤーの値 stall_sweep_slots (どのレイヤーに置いてもよい)。ここでは試しの時刻を差す
SLOTS = ('04:20', '10:00')  # 時:分。NOW の 10 時を含む


def setUpModule():
    p = mock.patch.object(cs, 'sweep_slots', return_value=SLOTS)
    p.start()
    unittest.addModuleCleanup(p.stop)


def state():
    return {'ledger': {'shelf': [{'id': 'row-p', 'what': 'ラベルの文字の大きさ', 'needs': 'ラベルの担当に渡す', 'status': '2015-03-07 変化なし',
                                   'blocked_by': [{'on': 'child-tag', 'what': '担当待ち', 'at': '2015-02-28 07:00'}]}],
                       'unassigned': [{'id': 'row-q', 'what': '下の段階の数え直し', 'needs': '数え直しの表', 'status': 'child-z の表は一覧に無い'}],
                       'on_hold': [{'id': 'hold-a', 'what': '板のラベルの発注', 'needs': '', 'status': '来月に回す'}]},
            'children': [{'key': 'child-a', 'now': '#101', 'next': '', 'note': ''}], 'children_archived': [{'key': 'child-z'}],
            'todo': [], 'todo_waiting': []}


def reply(rows):
    return json.dumps({'stalled': rows, 'counts': {'A': 0}}, ensure_ascii=False)


class Parse(unittest.TestCase):
    def test_keeps_only_real_rows_with_quotes_from_the_material(self):
        snap = cs.snapshot(state(), [], {'children': {'child-a': 'sid-0001'}}, NOW)
        rows, _ = cs.parse(reply([
            {'id': 'row-p', 'what': 'ラベルの文字', 'why': '担当が決まっていない', 'quote': '2015-03-07 変化なし', 'child': ''},
            {'id': 'row-p', 'what': '同じ行の二度目', 'why': '担当が決まっていない', 'quote': '2015-03-07 変化なし'},
            {'id': 'row-z', 'what': '作業の記録に無い行', 'why': '担当が決まっていない', 'quote': '変化なし'},
            {'id': 'row-q', 'what': '材料に無い引用', 'why': '担当が決まっていない', 'quote': '棚のラベルは全部そろった'},
        ]), snap)
        self.assertEqual([r['id'] for r in rows], ['row-p'])
        self.assertEqual(rows[0]['section'], 'shelf')
        self.assertEqual(rows[0]['status_at_sweep'], '2015-03-07 変化なし')

    def test_snapshot_carries_archived_children_and_recent_answers(self):
        snap = cs.snapshot(state(), [{'question_id': 'item-b', 'at': '2015-03-08 09:00', 'note': 'ラベルは板で'}, {'question_id': 'item-a', 'at': '2015-02-15 09:00'}],
                           {'children': {'child-a': 'sid-0001'}}, NOW)
        self.assertEqual(snap['archived'], ['child-z'])
        self.assertEqual([a['item'] for a in snap['answers']], ['item-b'])
        self.assertEqual([r['id'] for r in snap['ledger_rows']], ['row-p', 'row-q'])  # 保留のタスクは渡さない


class Waiting(unittest.TestCase):
    """LLM が止まっていると言っても、決まりどおり待っている物は出さない"""
    OPEN, MERGED = {'state': 'open'}, {'state': 'merged'}

    def setUp(self):
        self.now = time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M:%S'))
        self.prs = {}

    def reason(self, status='', order=(), pr=None, todo=(), mover='child-a'):
        row = {'id': 'row-p', 'status': status, 'pr': pr, 'mover': {'kind': 'child', 'name': mover}}
        s = {'children': [{'key': 'child-a'}], 'todo': [{'id': i, 'status': 'open'} for i in todo], 'ledger': {'shelf': [row]}}
        return cs.waiting_reason(row, s, cs.order_earlier(list(order)), self.now, lambda n: self.prs.get(str(n).lstrip('#'), self.OPEN))

    def test_earlier_prs_come_from_the_field_and_the_note(self):
        order = [{'pr': '301', 'state': 'hold', 'note': '部品の更新の後'}, {'pr': '302', 'state': 'wait', 'after': '301'},
                 {'pr': '303', 'state': 'ask', 'note': '#301 と #302 の両方が入った後。#304 より先'}, {'pr': '304', 'state': 'go', 'after': '302'},
                 {'pr': '305', 'state': 'wait', 'after': '300'}, {'pr': '300', 'state': 'done'}, {'pr': '306', 'state': 'hold', 'note': '#307 はこの後'}, {'pr': '307', 'state': 'hold'}]
        self.assertEqual(cs.order_earlier(order), {'#302': ['#301'], '#303': ['#301', '#302']})

    def test_prs_that_wait_for_each_other_are_not_waiting(self):
        self.assertEqual(cs.order_earlier([{'pr': '301', 'state': 'wait', 'after': '302'}, {'pr': '302', 'state': 'wait', 'after': '301'},
                                           {'pr': '303', 'state': 'wait', 'after': '301'}]), {'#303': ['#301']})

    def test_a_pr_behind_another_is_waiting_until_the_other_lands(self):
        order = [{'pr': '301', 'state': 'go'}, {'pr': '302', 'state': 'wait', 'after': '301'}]
        self.assertIn('#301', self.reason(pr='#302', order=order))
        self.assertEqual(self.reason(pr='#301', order=order), '')  # 今入れてよいのに、だれも入れていない
        order[0]['state'] = 'done'
        self.assertEqual(self.reason(pr='#302', order=order), '')

    def test_said_waiting_holds_until_the_awaited_thing_changes(self):
        ticket = '2015-03-08 child-a: row-p 続ける: item-b の答えを待つ'
        self.assertIn('item-b', self.reason(ticket, todo=['item-b']))
        self.assertEqual(self.reason(ticket), '')  # 答えが出て一覧から消えた
        other = '2015-03-08 child-a: row-p 続ける: #301 が入ってから始めるので待つ'
        self.assertIn('301', self.reason(other))
        self.prs['301'] = self.MERGED
        self.assertEqual(self.reason(other), '')

    def test_said_time_holds_until_it_passes(self):
        text = '2015-03-08 child-a: row-p 続ける: 計測のデータがたまるのを待つ。次は 2015-03-{} 10:00 に見る'
        self.assertIn('2015-03-10 10:00', self.reason(text.format('10')))
        self.assertEqual(self.reason(text.format('08')), '')

    def test_a_row_held_by_an_open_ticket_waits_for_the_answer(self):
        s = {'children': [], 'todo': [{'id': 'item-b', 'status': 'open'}]}
        row = {'id': 'row-p', 'status': '答えも作業もまだ', 'mover': {'kind': 'owner', 'name': 'item-b'}}
        self.assertIn('item-b', cs.waiting_reason(row, s, {}, self.now))
        s['todo'], s['todo_waiting'] = [], s['todo']
        self.assertEqual(cs.waiting_reason(row, s, {}, self.now), '')  # 答えが出て、AI が直す列へ移った
        said = {'id': 'row-p', 'status': 'child-a: row-p 続ける: item-b の答えを待つ', 'mover': {'kind': 'child', 'name': 'child-a'}}
        self.assertEqual(cs.waiting_reason(said, {**s, 'children': [{'key': 'child-a'}]}, {}, self.now), '')

    def test_a_look_time_put_off_again_is_not_waiting(self):
        s = {'children': [{'key': 'child-a'}], 'todo': []}
        row = {'id': 'row-p', 'status': '2015-03-08 child-a: row-p 続ける: 計測のデータがたまるのを待つ。次は 2015-03-10 10:00 に見る',
               'mover': {'kind': 'child', 'name': 'child-a'}}
        first = cs.waiting_reason(row, s, {}, self.now)
        log = [{'waiting': [{'id': 'row-p', 'why': first}, {'id': 'row-q', 'why': '順番の表で #301 の後'}]}]
        self.assertEqual(cs.looks_used(log), {'row-p': {'2015-03-10 10:00'}})
        used = cs.looks_used(log)['row-p']
        self.assertEqual(cs.waiting_reason(row, s, {}, self.now, put_off=used), first)  # 同じ時刻のまま待っている
        row['status'] = row['status'].replace('03-10', '03-11')
        self.assertEqual(cs.waiting_reason(row, s, {}, self.now, put_off=used), '')

    def test_the_holder_and_the_task_of_a_ticket_are_given(self):
        s = state()
        s['ledger']['shelf'][0]['mover'] = {'kind': 'child', 'name': 'child-a', 'at': '2015-03-08 09:00', 'report_pos': 3}
        s['todo'] = [{'id': 'item-b', 'child': 'child-a', 'title': '板の色', 'task': 'row-p'}]
        snap = cs.snapshot(s, [], {}, NOW)
        self.assertEqual([r['mover'] for r in snap['ledger_rows']], [{'kind': 'child', 'name': 'child-a', 'at': '2015-03-08 09:00'}, None])
        self.assertEqual(snap['todo'][0]['task'], 'row-p')

    def test_not_waiting(self):
        for name, kw in (('自分の PR が開いているだけ', {'status': '2015-03-08 child-a: row-p 続ける: #301 が入ったら閉じるので待つ', 'pr': '#301'}),
                         ('待つと書いていない', {'status': '2015-03-08 child-a: row-p 続ける: item-b を作っている', 'todo': ['item-b']}),
                         ('ほかの人が書いた文', {'status': 'item-b の答えを待つ', 'todo': ['item-b']}),
                         ('担当がもういない', {'status': '2015-03-08 child-z: row-p 続ける: item-b の答えを待つ', 'todo': ['item-b'], 'mover': 'child-z'})):
            with self.subTest(name):
                self.assertEqual(self.reason(**kw), '')

    def test_the_order_is_given_without_finished_rows(self):
        snap = cs.snapshot(state(), [], {}, NOW, [{'pr': '301', 'state': 'done'}, {'pr': '302', 'state': 'wait', 'after': '301', 'note': '次'}])
        self.assertEqual(snap['merge_order'], [{'pr': '302', 'state': 'wait', 'after': '301', 'note': '次'}])
        self.assertIn('merge_order', cs.prompt())


class Unresolved(unittest.TestCase):
    def sweep(self):
        snap = cs.snapshot(state(), [], {}, NOW)
        rows, _ = cs.parse(reply([{'id': 'row-p', 'what': 'ラベルの文字', 'why': '担当が決まっていない', 'quote': '2015-03-07 変化なし'},
                                  {'id': 'row-q', 'what': '数え直し', 'why': '担当がもういない', 'quote': 'child-z の表は一覧に無い'}]), snap)
        return {'at': NOW, 'rows': rows}

    def test_left_until_the_coordinator_acts(self):
        self.assertEqual([r['id'] for r in cs.unresolved(self.sweep(), state(), [])], ['row-p', 'row-q'])

    def test_acts_that_count(self):
        sw = self.sweep()
        s = state()
        s['ledger']['shelf'][0]['status'] = '2015-03-09 10:30 child-tag に渡した'  # 書き直した
        s['ledger']['unassigned'] = []  # 閉じた
        self.assertEqual(cs.unresolved(sw, s, []), [])
        s = state()
        ev = [{'kind': 'coord_send', 'at': '2015-03-09 10:00:02', 'child': 'child-tag', 'body': 'row-p のラベルの文字を決めて'}]
        s['ledger']['on_hold'].append(s['ledger']['unassigned'].pop())  # 保留へ移した
        self.assertEqual(cs.unresolved(sw, s, ev), [])

    def test_copying_no_change_or_an_old_send_is_not_acting(self):
        sw = self.sweep()
        s = state()
        s['ledger']['shelf'][0]['status'] = '2015-03-09 変化なし'
        ev = [{'kind': 'coord_send', 'at': '2015-03-09 09:00:01', 'body': 'row-p row-q'}]  # 洗い出しより前に送ったものは、手を打ったと数えない
        self.assertEqual([r['id'] for r in cs.unresolved(sw, s, ev)], ['row-p', 'row-q'])


class Slots(unittest.TestCase):
    def at(self, text):
        return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M'))

    def test_runs_once_per_slot_within_two_hours(self):
        self.assertEqual(cs.due_slot(self.at('2015-03-09 10:05'), []), '2015-03-09 10:00')
        self.assertIsNone(cs.due_slot(self.at('2015-03-09 10:05'), ['2015-03-09 10:00']))
        self.assertIsNone(cs.due_slot(self.at('2015-03-09 12:30'), []))
        self.assertEqual(cs.due_slot(self.at('2015-03-09 04:21'), []), '2015-03-09 04:20')
        self.assertIsNone(cs.due_slot(self.at('2015-03-09 09:59'), []))


class Notification(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(cs, 'SWEEP', os.path.join(tmp.name, 'sweep.json'))
        p.start()
        self.addCleanup(p.stop)
        self.now = time.mktime(time.strptime('2015-03-09 10:20', '%Y-%m-%d %H:%M'))

    def write_sweep(self, at=NOW):
        snap = cs.snapshot(state(), [], {}, at)
        rows, _ = cs.parse(reply([{'id': 'row-p', 'what': 'ラベルの文字', 'why': '渡した跡が無い', 'quote': '2015-03-07 変化なし'}]), snap)
        with open(cs.SWEEP, 'w') as f:
            json.dump({'at': at, 'rows': rows, 'open_rows': 3}, f, ensure_ascii=False)

    def test_starts_the_sweep_once_and_notifies_after_it_finishes(self):
        started, notified = [], {}
        self.assertIsNone(sync_live.stall_notification(notified, self.now, state(), [], start=lambda: started.append(1)))
        self.assertIsNone(sync_live.stall_notification(notified, self.now + 60, state(), [], start=lambda: started.append(1)))
        self.assertEqual(started, [1])
        self.write_sweep()
        subject, body = sync_live.stall_notification(notified, self.now + 300, state(), [], start=lambda: None)
        self.assertEqual(subject, 'STALLED-ROWS 1 件')
        self.assertIn('row-p', body)
        self.assertIn('変化なし', body)
        self.assertIsNone(sync_live.stall_notification(notified, self.now + 600, state(), [], start=lambda: None))  # 同じタスクは 3 時間のあいだ通知し直さない
        self.assertIsNotNone(sync_live.stall_notification(notified, self.now + 600 + cs.RENOTIFY_S, state(), [], start=lambda: None))

    def test_silent_when_every_row_was_handled(self):
        self.write_sweep()
        s = state()
        s['ledger']['shelf'] = []
        self.assertIsNone(sync_live.stall_notification({}, self.now, s, [], start=lambda: None))


class Effectiveness(unittest.TestCase):
    """洗い出しが見合うかを本人に見せる表: 拾えた件・見落とし・使った枠から、感度と特異度を出す"""
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        for name, path in (('SWEEP', os.path.join(t.name, 'sweep.json')), ('SWEEP_LOG', os.path.join(t.name, 'log.jsonl')),
                           ('SWEEP_CHECKS', os.path.join(t.name, 'checks.jsonl'))):
            p = mock.patch.object(cs, name, path)
            p.start()
            self.addCleanup(p.stop)

    def test_every_sweep_leaves_what_it_found_and_what_it_used(self):
        cs.run_sweep(run=lambda text: reply([{'id': 'row-p', 'what': 'ラベルの文字', 'why': '担当が決まっていない', 'quote': '2015-03-07 変化なし'}]),
                     now_s=time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M:%S')), state=state(), answers=[], config={}, order=[])
        [row] = cs._rows(cs.SWEEP_LOG)
        self.assertEqual((row['found'], row['open_rows'], row['model']), (['row-p'], 2, cs.SWEEP_MODEL))
        self.assertGreater(row['prompt_chars'], 0)

    def test_waiting_rows_are_left_out_and_kept_on_record(self):
        s = state()
        s['ledger']['shelf'][0]['pr'] = '#302'
        found = [{'id': i, 'what': '作業', 'why': '動いていない', 'quote': q} for i, q in (('row-p', '2015-03-07 変化なし'), ('row-q', 'child-z の表は一覧に無い'))]
        r = cs.run_sweep(run=lambda text: reply(found), now_s=time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M:%S')), state=s, answers=[], config={},
                         order=[{'pr': '301', 'state': 'ask'}, {'pr': '302', 'state': 'wait', 'after': '301'}])
        self.assertEqual(([x['id'] for x in r['rows']], [x['id'] for x in r['waiting']]), (['row-q'], ['row-p']))
        [row] = cs._rows(cs.SWEEP_LOG)
        self.assertEqual((row['found'], row['waiting']), (['row-q'], r['waiting']))

    def test_sensitivity_and_specificity_from_verdicts_and_owner_misses(self):
        log = [{'found': ['a', 'b', 'c'], 'open_rows': 10, 'elapsed_s': 20, 'prompt_chars': 1000}]
        checks = [{'kind': 'verdict', 'id': 'a', 'stalled': True}, {'kind': 'verdict', 'id': 'b', 'stalled': False}, {'kind': 'miss', 'id': 'z'}]
        e = cs.effectiveness(log, checks)
        self.assertEqual((e['tp'], e['fp'], e['unjudged'], e['fn'], e['tn']), (1, 1, 1, 1, 6))
        self.assertAlmostEqual(e['sensitivity'], 0.5)
        self.assertAlmostEqual(e['specificity'], 6 / 7)
        self.assertEqual((e['runs'], e['elapsed_s'], e['prompt_chars']), (1, 20.0, 1000))
        text = '\n'.join(cs.effectiveness_lines(e))
        self.assertIn('感度', text)
        self.assertIn('特異度', text)

    def test_true_negatives_count_each_row_once_across_runs(self):
        # 同じ行 (n1〜n4) が 3 回の洗い出しで開いていても、TN は行の id ごとに 1 回 (FP と同じ単位)
        ids = ['a', 'n1', 'n2', 'n3', 'n4']
        log = [{'found': ['a'] if k == 0 else [], 'open_rows': 5, 'open_ids': ids} for k in range(3)]
        checks = [{'kind': 'verdict', 'id': 'a', 'stalled': False}]
        e = cs.effectiveness(log, checks)
        self.assertEqual((e['fp'], e['tn']), (1, 4))
        self.assertAlmostEqual(e['specificity'], 4 / 5)

    def test_missed_row_is_not_a_true_negative_and_found_row_in_another_run_is_not_either(self):
        log = [{'found': [], 'open_rows': 3, 'open_ids': ['a', 'b', 'c']}, {'found': ['b'], 'open_rows': 3, 'open_ids': ['a', 'b', 'c']}]
        e = cs.effectiveness(log, [{'kind': 'miss', 'id': 'c'}])
        self.assertEqual(e['tn'], 1)

    def test_run_sweep_logs_the_open_row_ids(self):
        cs.run_sweep(run=lambda text: '{"stalled": []}', now_s=time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M:%S')), state=state(), answers=[], config={}, order=[])
        [row] = cs._rows(cs.SWEEP_LOG)
        self.assertEqual(len(row['open_ids']), row['open_rows'])

    def test_without_judgements_rates_are_not_computed(self):
        e = cs.effectiveness([], [])
        self.assertEqual((e['sensitivity'], e['specificity']), (None, None))
        self.assertIn('算出できない', '\n'.join(cs.effectiveness_lines(e)))

    def test_records_of_misses_and_verdicts_are_appended(self):
        cs.record_miss('row-x', '本人の指摘')
        cs.record_verdict('row-p', False)
        self.assertEqual([(c['kind'], c['id']) for c in cs._rows(cs.SWEEP_CHECKS)], [('miss', 'row-x'), ('verdict', 'row-p')])


if __name__ == '__main__':
    unittest.main()
