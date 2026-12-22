"""待つもの (coord_waits) と、誤ったつながりを外すコマンド (coord_unlink)。
目的は、外の出来事を待つ依頼・タスクが、出来事が起きたら担当を再開させ、期限を過ぎたら窓口に出ること。
誤って付けたつながりを、理由と誰が外したかを残して外し、送信先の無いものを作らないこと"""
import os
import sys
import time
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_requests as cr  # noqa: E402
import coord_unlink  # noqa: E402
import coord_waits as cw  # noqa: E402

NOW = time.mktime((2015, 4, 7, 15, 0, 0, 0, 0, -1))


def at(hours):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(NOW + hours * 3600))


def blank():
    return {'since': '2015-04-01 00:00:00', 'rows': [], 'none': {}, 'no_request': {}}


class NewWait(unittest.TestCase):
    def test_look_needs_a_time_and_the_deadline_is_within_14_days(self):
        with self.assertRaisesRegex(ValueError, '確認する時刻'):
            cw.new_wait('承認', 'look:checker', 'dash', 'coord', NOW)
        with self.assertRaisesRegex(ValueError, '14 日以内'):
            cw.new_wait('承認', 'pr:#7', 'dash', 'coord', NOW, until=at(24 * 15))
        with self.assertRaisesRegex(ValueError, '--check'):
            cw.new_wait('承認', 'crm-x', 'dash', 'coord', NOW)
        w = cw.new_wait('承認', 'look:checker', 'dash', 'coord', NOW, at=at(2))
        self.assertEqual((w['state'], w['at'], w['until']), ('waiting', at(2), at(24 * 14)))


class Judge(unittest.TestCase):
    def test_pr_arrives_when_merged(self):
        w = cw.new_wait('#7 が入る', 'pr:#7', 'dash', 'coord', NOW)
        self.assertEqual(cw.judge(w, NOW, pr=lambda r: {'state': 'open'}), (None, None))
        self.assertEqual(cw.judge(w, NOW, pr=lambda r: {'state': 'merged'})[0], 'arrived')

    def test_item_arrives_only_with_an_answer_after_the_wait_began(self):
        w = cw.new_wait('本人の答え', 'item:q-1', 'dash', 'coord', NOW)
        old = [{'question_id': 'q-1', 'at': at(-3)}]
        self.assertEqual(cw.judge(w, NOW, answers=old), (None, None))
        self.assertEqual(cw.judge(w, NOW, answers=old + [{'question_id': 'q-1', 'at': at(1)}])[0], 'arrived')

    def test_look_wakes_once_per_time_and_expires_after_the_deadline(self):
        w = cw.new_wait('承認', 'look:checker', 'dash', 'coord', NOW, at=at(1), until=at(48))
        self.assertEqual(cw.judge(w, NOW)[0], None)
        self.assertEqual(cw.judge(w, NOW + 2 * 3600)[0], 'look')
        w['asked_for'] = w['at']
        self.assertEqual(cw.judge(w, NOW + 2 * 3600)[0], None)
        self.assertEqual(cw.judge(w, NOW + 49 * 3600)[0], 'expired')


class Sweep(unittest.TestCase):
    def test_arrival_wakes_the_worker_once_and_moves_the_turn(self):
        data = blank()
        row = cr.new(data, 'ダッシュボード', '依頼', ['w-a'], ['child:dash'], NOW)
        cr.set_turn(row, 'other', '承認を待つ', '', NOW)
        row['waits'] = [cw.new_wait('#7 が入る', 'pr:#7', 'dash', 'coord', NOW)]
        merged = {'state': 'merged'}
        out = cw.sweep_owner(row['id'], row, NOW + 60, pr=lambda r: merged)
        self.assertEqual([(s.split()[0], to) for s, _, to in out], [('WAIT-ARRIVED', 'dash')])
        self.assertEqual((row['turn']['who'], row['turn']['by']), ('worker', 'dash'))
        self.assertEqual(row['waits'][0]['state'], 'arrived')
        self.assertEqual(cw.sweep_owner(row['id'], row, NOW + 120, pr=lambda r: merged), [])

    def test_look_goes_to_the_checker_and_expiry_goes_to_the_front(self):
        row = {'id': 'F-1', 'waits': [cw.new_wait('承認', 'look:checker', 'dash', 'coord', NOW, at=at(1), until=at(3))]}
        out = cw.sweep_owner('F-1', row, NOW + 2 * 3600)
        self.assertEqual([(s.split()[0], to) for s, _, to in out], [('WAIT-LOOK', 'checker')])
        out = cw.sweep_owner('F-1', row, NOW + 4 * 3600)
        self.assertEqual([(s.split()[0], to) for s, _, to in out], [('WAIT-EXPIRED', None)])
        self.assertEqual(row['waits'][0]['state'], 'expired')

    def test_event_rows_get_a_wait_at_their_revisit_time(self):
        row = {'id': 'Z3', 'mover': {'kind': 'event', 'name': '次の打ち合わせ'}, 'revisit_at': at(5)}
        w = cw.event_wait(row, NOW)
        self.assertEqual((w['check'], w['at'], w['wake']), ('look:coord', at(5), 'coord'))
        row['waits'] = [w]
        self.assertIsNone(cw.event_wait(row, NOW))
        self.assertIsNone(cw.event_wait({'id': 'X', 'mover': {'kind': 'coord'}}, NOW))


class ReviewFixes(unittest.TestCase):
    def test_waits_on_a_closed_request_are_dropped_without_a_notice(self):
        data = blank()
        row = cr.new(data, 'ダッシュボード', '依頼', ['w-a'], [], NOW)
        row['waits'] = [cw.new_wait('承認', 'look:coord', 'coord', 'coord', NOW, at=at(1))]
        row['state'] = 'done'
        self.assertEqual(cw.sweep_owner(row['id'], row, NOW + 2 * 3600), [])
        self.assertEqual(row['waits'][0]['state'], 'dropped')

    def test_an_event_row_is_not_given_a_new_wait_until_its_revisit_changes(self):
        row = {'id': 'Z3', 'mover': {'kind': 'event', 'name': '次の打ち合わせ'}, 'revisit_at': at(-1)}
        row['waits'] = [cw.event_wait(row, NOW)]
        row['waits'][0]['state'] = 'arrived'
        self.assertIsNone(cw.event_wait(row, NOW + 600))
        row['revisit_at'] = at(30)
        self.assertEqual(cw.event_wait(row, NOW + 600)['at'], at(30))

    def test_ids_do_not_collide_in_the_same_second(self):
        ids = {cw.new_wait('x', 'pr:#1', 'dash', 'coord', NOW)['id'] for _ in range(20)}
        self.assertEqual(len(ids), 20)

    def test_overlap_does_not_match_inside_a_longer_word(self):
        state = {'ledger': {'found': [{'id': 'Z3', 'waits': [cw.new_wait('x', 'look:coord', 'coord', 'coord', NOW, at=at(1))]}]}}
        self.assertIsNone(cw.overlap_error('PZ3 のラベルを見る', blank(), state))
        self.assertIsNotNone(cw.overlap_error('Z3 の続き', blank(), state))

    def test_the_outbox_is_emptied_once_taken(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'wait-outbox.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump([['WAIT-ARRIVED wt-1', '届いた', 'dash'], ['壊れた']], f)
            self.assertEqual(cw.take_outbox(path), [('WAIT-ARRIVED wt-1', '届いた', 'dash')])
            self.assertEqual(cw.take_outbox(path), [])


class Overlap(unittest.TestCase):
    def test_a_check_about_a_request_with_an_open_wait_is_refused(self):
        data = blank()
        row = cr.new(data, 'ダッシュボード', '依頼', ['w-a'], [], NOW)
        state = {'ledger': {'found': [{'id': 'F-2', 'waits': []}]}}
        self.assertIsNone(cw.overlap_error(f'{row["id"]} の承認を見る', data, state))
        row['waits'] = [cw.new_wait('承認', 'look:coord', 'coord', 'coord', NOW, at=at(1))]
        self.assertIn(row['id'], cw.overlap_error(f'{row["id"]} の承認を見る', data, state))
        self.assertIsNone(cw.overlap_error(f'{row["id"]}0 の承認を見る', data, state))


class Unlink(unittest.TestCase):
    def setUp(self):
        self.data = blank()
        self.trial = cr.new(self.data, '色のサンプルのチェック', '依頼', ['w-t'], ['child:swatch', 'child:legend', 'item:legend-plan'], NOW)
        self.lead = cr.new(self.data, '棚のラベルの列', '依頼', ['w-l'], [], NOW)

    def test_move_a_task_to_the_right_request_and_keep_the_record(self):
        msg = coord_unlink.unlink(self.data, self.trial, 'child:legend', '棚のラベルの列の担当', '窓口', to=self.lead['id'], now_s=NOW)
        self.assertIn(self.lead['id'], msg)
        self.assertEqual(self.trial['tasks'], ['child:swatch', 'item:legend-plan'])
        self.assertEqual(self.lead['tasks'], ['child:legend'])
        u = self.trial['unlinked'][0]
        self.assertEqual((u['ref'], u['by'], u['to'], u['why']), ('child:legend', '窓口', self.lead['id'], '棚のラベルの列の担当'))

    def test_moving_into_a_closed_request_does_not_reopen_it(self):
        self.lead['state'] = 'done'
        coord_unlink.unlink(self.data, self.trial, 'w-t', '別のチケットへの答え', '窓口', to=self.lead['id'], now_s=NOW)
        coord_unlink.unlink(self.data, self.trial, 'item:legend-plan', '別件', '窓口', to=self.lead['id'], now_s=NOW)
        self.assertEqual((self.lead['state'], self.lead['words'], self.lead['tasks']), ('done', ['w-l', 'w-t'], ['item:legend-plan']))
        self.assertNotIn('reopened', self.lead)

    def test_a_destination_is_needed_unless_another_request_still_holds_it(self):
        with self.assertRaisesRegex(ValueError, '送信先'):
            coord_unlink.unlink(self.data, self.trial, 'item:legend-plan', '別件', '窓口')
        cr.link(self.data, self.lead, (), ['item:legend-plan'], NOW)
        coord_unlink.unlink(self.data, self.trial, 'item:legend-plan', '別件', '窓口', now_s=NOW)
        self.assertNotIn('item:legend-plan', self.trial['tasks'])

    def test_words_go_to_none_and_tasks_go_to_no_request(self):
        with self.assertRaisesRegex(ValueError, '言葉の送信先'):
            coord_unlink.unlink(self.data, self.trial, 'w-t', '別件', '窓口', no_request='x')
        with self.assertRaisesRegex(ValueError, 'タスクの送信先'):
            coord_unlink.unlink(self.data, self.trial, 'child:swatch', '別件', '窓口', none='x')
        coord_unlink.unlink(self.data, self.trial, 'w-t', '別のチケットへの答え', '窓口', none='挨拶', now_s=NOW)
        self.assertEqual((self.trial['words'], self.data['none']), ([], {'w-t': '挨拶'}))
        coord_unlink.unlink(self.data, self.trial, 'child:swatch', '担当が見つけた', '窓口', no_request='担当が見つけた不具合', now_s=NOW)
        self.assertEqual(self.data['no_request'], {'child:swatch': '担当が見つけた不具合'})

    def test_needs_a_reason_and_a_link_that_exists(self):
        with self.assertRaisesRegex(ValueError, '--why'):
            coord_unlink.unlink(self.data, self.trial, 'child:legend', ' ', '窓口', to=self.lead['id'])
        with self.assertRaisesRegex(ValueError, '付いていない'):
            coord_unlink.unlink(self.data, self.lead, 'child:legend', '別件', '窓口', to=self.trial['id'])

    def test_automatic_linking_does_not_undo_it_but_request_add_does(self):
        coord_unlink.unlink(self.data, self.trial, 'child:legend', '別件', '窓口', to=self.lead['id'], now_s=NOW)
        cr.link(self.data, self.trial, (), ['child:legend'], NOW)  # 答えの振り分けなどの自動の結び付け
        self.assertNotIn('child:legend', self.trial['tasks'])
        cr.link(self.data, self.trial, (), ['child:legend'], NOW, relink_by='窓口')
        self.assertIn('child:legend', self.trial['tasks'])
        self.assertEqual(self.trial['unlinked'][0]['relinked']['by'], '窓口')
        self.assertEqual(cr.unlinked_refs(self.trial), set())


class Gaps(unittest.TestCase):
    def test_waiting_on_others_without_a_wait_is_a_gap(self):
        data = blank()
        row = cr.new(data, 'ダッシュボード', '依頼', ['w-a'], [], NOW - 3600)
        cr.set_turn(row, 'other', '承認を待つ', '', NOW - 3600)
        gaps = cr.gaps(data, {}, [], {}, set(), lambda p: None, NOW)
        self.assertEqual([g['key'] for g in gaps['wait']], [row['id']])
        row['waits'] = [cw.new_wait('承認', 'look:coord', 'coord', 'coord', NOW - 3600, at=at(1))]
        self.assertEqual(cr.gaps(data, {}, [], {}, set(), lambda p: None, NOW)['wait'], [])



from types import SimpleNamespace  # noqa: E402

from test_ledger_tree import TreeBase  # noqa: E402
from test_movers import coord  # noqa: E402


class ThroughCentral(TreeBase):
    """コマンドから中央を通して書く。外したつながりが古い版の書き戻しで戻らないこと・タスクの待つものが監視で届くこと"""

    def setUp(self):
        super().setUp()
        self.requests = os.path.join(self.dir, 'requests.json')
        p = unittest.mock.patch.object(cr, 'REQUESTS', self.requests)
        p.start()
        self.addCleanup(p.stop)

    def cmd(self, **kw):
        base = dict(sub=None, id=None, word=None, said=None, task=None, meeting=None, quote=None, why=None, evidence=None, owner_said=None,
                    limit=60, text=None, turn=None, next=None, by=None, to=None, no_request=None, none=None, what=None, kind=None)
        base.update(kw)
        coord.request_cmd(SimpleNamespace(**base))

    def test_unlink_survives_a_stale_write_back(self):
        with cr.Edit(self.requests) as data:
            trial = cr.new(data, '色のサンプルのチェック', '依頼', ['w-t'], ['child:swatch', 'child:legend'], NOW)
            lead = cr.new(data, '棚のラベル', '依頼', ['w-l'], [], NOW)
        stale = cr.load(self.requests)
        self.cmd(sub='unlink', id=trial['id'], task=['child:legend'], why='棚のラベルの担当', to=lead['id'])
        with cr.Edit(self.requests) as data:  # 外す前の記録から丸ごと書き戻す
            data.clear()
            data.update(stale)
        rows = {r['id']: r for r in cr.load(self.requests)['rows']}
        self.assertEqual(rows[trial['id']]['tasks'], ['child:swatch'])
        self.assertEqual(rows[lead['id']]['tasks'], ['child:legend'])
        self.assertEqual(rows[trial['id']]['unlinked'][0]['by'], '窓口')
        self.cmd(sub='add', id=trial['id'], task=['child:legend'])  # 手で付け直す
        self.assertIn('child:legend', {r['id']: r for r in cr.load(self.requests)['rows']}[trial['id']]['tasks'])

    def test_a_task_wait_arrives_by_the_sweep(self):
        self.add('F-ext')
        w = {'on': 'F-ext', 'what': '#7 が入る', 'check': 'pr:#7', 'wake': 'child-a', 'at': None, 'until': None, 'by': None}
        coord_waits_cmd = __import__('coord_waits').wait_cmd
        coord_waits_cmd(SimpleNamespace(sub='add', id=None, evidence=None, note=None, why=None, all=False, json=False, **w))
        row = next(r for rows in self.read()['ledger'].values() for r in rows if r['id'] == 'F-ext')
        self.assertEqual(row['waits'][0]['state'], 'waiting')
        out = cw.sweep(time.time(), pr=lambda ref: {'state': 'merged'}, ci=lambda ref: None)
        self.assertEqual([(n[0].split()[0], n[2]) for n in out], [('WAIT-ARRIVED', 'child-a')])
        row = next(r for rows in self.read()['ledger'].values() for r in rows if r['id'] == 'F-ext')
        self.assertEqual(row['waits'][0]['state'], 'arrived')
        self.assertEqual(cw.sweep(time.time(), pr=lambda ref: {'state': 'merged'}, ci=lambda ref: None), [])

    def test_check_add_is_refused_when_the_task_has_an_open_wait(self):
        self.add('F-ext')
        w = {'on': 'F-ext', 'what': '承認', 'check': 'look:coord', 'wake': 'coord', 'at': '2099-01-01 10:00', 'until': None, 'by': None}
        with unittest.mock.patch('time.time', return_value=time.mktime((2098, 12, 25, 10, 0, 0, 0, 0, -1))):
            __import__('coord_waits').wait_cmd(SimpleNamespace(sub='add', id=None, evidence=None, note=None, why=None, all=False, json=False, **w))
        msg = self.refused(coord.check_add, SimpleNamespace(id='chk-1', due='2099-01-01 10:00', owner='coord', what='F-ext の承認を見る'))
        self.assertIn('待つもの', msg)
        coord.check_add(SimpleNamespace(id='chk-2', due='2099-01-01 10:00', owner='coord', what='別の件を見る'))
        self.assertEqual([c['id'] for c in self.read()['scheduled_checks']], ['chk-2'])

    def test_check_add_passes_with_a_reason_while_on_trial(self):
        import coord_trials
        self.add('F-ext')
        w = {'on': 'F-ext', 'what': '承認', 'check': 'look:coord', 'wake': 'coord', 'at': '2099-01-01 10:00', 'until': None, 'by': None}
        with unittest.mock.patch('time.time', return_value=time.mktime((2098, 12, 25, 10, 0, 0, 0, 0, -1))):
            __import__('coord_waits').wait_cmd(SimpleNamespace(sub='add', id=None, evidence=None, note=None, why=None, all=False, json=False, **w))
        rows = []
        trial = {'wait_check_overlap': {'kind': 'check'}}
        with unittest.mock.patch.object(coord_trials, 'trials', return_value=trial), \
                unittest.mock.patch.object(coord_trials, 'tracked', return_value=True), \
                unittest.mock.patch.object(coord_trials, 'record', side_effect=rows.append), \
                unittest.mock.patch.dict(coord_trials.PASSES, {'wait_check_overlap': '待つものとは別の確認'}):
            coord.check_add(SimpleNamespace(id='chk-1', due='2099-01-01 10:00', owner='coord', what='F-ext のラベルの確認'))
        self.assertEqual([c['id'] for c in self.read()['scheduled_checks']], ['chk-1'])
        gate = [r for r in rows if r.get('t') == 'gate']
        self.assertEqual(gate[0]['fired']['wait_check_overlap']['passed'], '待つものとは別の確認')
        self.assertTrue(any(r.get('t') == 'ms' and r.get('check') == 'wait_check_overlap' for r in rows))


class GapWaitRecord(unittest.TestCase):
    def test_only_new_and_resolved_requests_are_recorded(self):
        import coord_trials
        rows = []
        g = lambda k: {'key': k, 'at': '', 'what': k}  # noqa: E731
        with unittest.mock.patch.object(coord_trials, 'tracked', return_value=True), \
                unittest.mock.patch.object(coord_trials, 'record', side_effect=rows.append):
            cr._note_gap_wait([g('r-1'), g('r-2')], [g('r-2'), g('r-3')])
            cr._note_gap_wait([g('r-2'), g('r-3')], [g('r-2'), g('r-3')])
        self.assertEqual([(r['t'], r.get('n') or r['fired']['request_gap_wait']['n']) for r in rows], [('gate', 1), ('resolved', 1)])
        self.assertEqual(rows[1]['sample'], 'r-1')

    def test_off_level_stops_counting(self):
        import coord_findings
        data = blank()
        row = cr.new(data, 'ダッシュボード', '依頼', ['w-a'], [], NOW - 3600)
        cr.set_turn(row, 'other', '承認を待つ', '', NOW - 3600)
        with unittest.mock.patch.dict(coord_findings.CHECK_LEVELS, {'request_gap_wait': 'off'}):
            self.assertEqual(cr.gaps(data, {}, [], {}, set(), lambda p: None, NOW)['wait'], [])


if __name__ == '__main__':
    unittest.main()
