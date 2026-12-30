"""coord-checkpoint ask の 2 つの確認: 24 時間以内の本人の答えを見せる・窓口が決めた、PR を入れる順番を見せる (coord_ask_gates)"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_ask_gates as g  # noqa: E402
import coord_route  # noqa: E402

NOW = time.mktime((2015, 4, 15, 12, 0, 0, 0, 0, -1))


def at(hours_ago):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - hours_ago * 3600))


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        p = mock.patch.object(g, 'DASH', t.name)
        p.start()
        self.addCleanup(p.stop)


class RecentAnswers(Base):
    STATE = {'todo': [{'id': 'legend-900a', 'title': '凡例の色', 'task': 'F-map'}],
             'questions': [{'id': 'scale-901', 'title': '縮尺', 'task': 'F-map'}, {'id': 'frame-902', 'title': '枠', 'task': 'child-a'}]}

    def found(self, name, item, answers):
        return [r['item'] for r in g.recent_answers(name, item, 'child-a', self.STATE, answers, NOW)]

    def test_picked_answers_of_the_family_stop_and_the_task_only_shows(self):
        answers = [{'question_id': 'legend-900a', 'at': at(30), 'choices': ['赤']}, {'question_id': 'legend-900a', 'at': at(2), 'choices': ['青']},
                   {'question_id': 'scale-901', 'at': at(1), 'choices': ['右下']}, {'question_id': 'frame-902', 'at': at(1), 'choices': ['細く']}]
        self.assertEqual(self.found('legend-900b', {}, answers), ['legend-900a'])  # 24 時間より前は見ない
        rows = g.recent_answers('compass-903', {'task': 'F-map'}, 'child-a', self.STATE, answers, NOW)
        self.assertEqual([(r['item'], r['stops']) for r in rows], [('legend-900a', False), ('scale-901', False)])
        self.assertEqual(self.found('compass-903', {'task': 'child-a'}, answers), [])  # タスクの欄が担当の名前だけなら、タスクでは当てない

    def test_a_comment_only_answer_is_a_request_to_remake(self):
        for choices in ([], ['コメント']):
            self.assertEqual(self.found('legend-900b', {}, [{'question_id': 'legend-900a', 'at': at(2), 'choices': choices, 'note': '青がいい'}]), [])

    def test_family(self):
        self.assertEqual(g.family('legend-900b'), g.family('legend-900'))
        self.assertNotEqual(g.family('login-form'), g.family('login-fork'))
        self.assertNotEqual(g.family('legend-900b'), g.family('legend-901'))

    def test_the_words_are_shown_once_before_the_line_is_accepted(self):
        row = {'id': 7, 'item': 'legend-900a', 'title': '凡例の色', 'at': at(2), 'choices': ['この案'], 'note': '青がいい', 'stops': True}
        gate = lambda rows, line=None: g.answered_gate('child-a', 'legend-900b', rows, line)  # noqa: E731
        stop, text = gate([row], '濃さ')  # 見せる前に 1 行だけ付けても通さない
        self.assertTrue(stop)
        self.assertIn('> 青がいい', text)
        self.assertIn('この案', text)
        self.assertTrue(gate([row], ' ')[0])
        self.assertEqual(gate([row], '濃さ'), (False, ''))
        self.assertTrue(gate([row, {**row, 'id': 8}], '濃さ')[0])  # 後から来た答えはもう一度見せる
        self.assertEqual(gate([]), (False, ''))

    def test_other_items_of_the_task_are_shown_once_and_do_not_stop(self):
        row = {'id': 9, 'item': 'scale-901', 'title': '縮尺', 'at': at(1), 'choices': ['右下'], 'note': '', 'stops': False}
        stop, text = g.answered_gate('child-a', 'compass-903', [row], None)
        self.assertEqual((stop, '右下' in text), (False, True))
        self.assertEqual(g.answered_gate('child-a', 'compass-903', [row], None), (False, ''))


class Order(Base):
    def setUp(self):
        super().setUp()
        fl = FakeLayers(project={'layer.json': {'ordered_approvals': ['print'], 'ordered_item_words': ['印刷に回す']}})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        self.merged = set()

    def ahead(self, pr):
        return [r['pr'] for r in g.ahead(pr, g.order_rows(), lambda p: p in self.merged)]

    def test_ahead_is_everything_before_that_is_not_finished(self):
        g.set_order(['#11', 'https://example.test/pull/12', '13'])
        self.assertEqual((self.ahead('11'), self.ahead('12'), self.ahead('99')), ([], ['11'], []))
        self.merged.add('11')
        self.assertEqual((self.ahead('12'), self.ahead('13')), ([], ['12']))
        g.set_order(pr='13', state='go')
        self.assertEqual(self.ahead('13'), [])

    def test_order_is_shown_only_for_listed_approvals(self):
        note = lambda pr, **kw: g.order_note({'pr': pr, 'approval': 'print', **kw})  # noqa: E731
        self.assertEqual(note('12'), '')  # 表が無い
        g.set_order(['11', '12'])
        self.assertIn('← このチケット', note('#12'))
        self.assertEqual(note('99'), '')
        self.assertEqual(note('12', approval='design', title='凡例の形'), '')
        self.assertTrue(note('12', approval='design', options=[{'label': 'この形で印刷に回す'}]))

    def test_new_order_keeps_the_state_and_refuses_bad_rows(self):
        g.set_order(['11', '12'])
        g.set_order(pr='11', state='done')
        self.assertEqual([(r['pr'], r['state']) for r in g.set_order(['12', '11'])], [('12', 'wait'), ('11', 'done')])
        for prs in (['11', '11'], ['色']):
            with self.assertRaises(ValueError):
                g.set_order(prs)
        with self.assertRaises(ValueError):
            g.set_order(pr='77', state='go')

    def test_published_approvals_are_logged_for_the_count(self):
        g.set_order(['11', '12'])
        note = lambda pr, **kw: g.note_order({'id': f'i{pr}', 'pr': pr, 'approval': 'print', **kw}, '2015-04-13 06:00:01', lambda p: False)  # noqa: E731
        note('11'), note('12'), note('99')
        self.assertIsNone(note('12', approval='design'))
        with open(os.path.join(self.dir, g.ORDER_CHECKS), encoding='utf-8') as f:
            self.assertEqual([(r['item'], r['in_turn']) for r in map(json.loads, f)], [('i11', True), ('i12', False), ('i99', None)])

    def turn(self, state, answers, merged=(), ok=True):
        self.sent, self.told = [], []
        return g.turns_come(lambda *a: self.sent.append(a) or ok, lambda *a: self.told.append(a) or True, lambda p: p in merged, state, answers, {'child-a', 'child-b'})

    def test_child_is_told_once_when_an_answered_pr_gets_its_turn(self):
        g.set_order(['11', '12'])
        state = {'questions': [{'id': f'i{pr}', 'pr': f'#{pr}', 'approval': 'print', 'child': 'child-a'} for pr in ('11', '12', '99')]}
        yes = [{'question_id': f'i{pr}', 'choices': ['刷る']} for pr in ('11', '12', '99')]
        self.assertEqual(self.turn(state, []), [])  # 答えの前
        self.assertEqual(self.turn(state, [{'question_id': 'i11', 'choices': [g.COMMENT]}]), [])
        self.assertEqual(self.turn(state, yes, ok=False), [])  # 届かなければ次の回に送る
        self.assertEqual(self.turn(state, yes), ['i11'])  # 初めから順番の来ている PR も通知する。i12 は順番の前、i99 は表に無い
        self.assertEqual((self.sent[0][0], '刷る' in self.sent[0][2]), ('child-a', True))
        self.assertEqual((self.turn(state, yes), self.sent), ([], []))
        self.assertEqual(self.turn(state, yes, merged=['11']), ['i12'])
        g.set_order(['99'], drop=['12'])
        self.assertEqual(self.turn(state, yes, merged=['99']), [])  # もう入った

    def test_child_of_a_hand_made_item_is_read_from_the_relay(self):
        g.set_order(['11'])
        state = {'questions': [{'id': 'old', 'pr': '11', 'approval': 'print', 'task': 'F-1'}, {'id': 'new', 'pr': '11', 'approval': 'print', 'task': 'F-1'},
                               {'id': 'look', 'pr': '11', 'approval': 'design', 'title': '凡例の形'}]}
        answers = [{'question_id': 'old', 'choices': ['待つ'], 'relayed_to': ['child-a']}, {'question_id': 'new', 'choices': ['刷る'], 'relayed_to': ['child-b']},
                   {'question_id': 'look', 'choices': ['右'], 'relayed_to': ['child-a']}]
        self.assertEqual((self.turn(state, answers), self.sent[0][0]), (['new'], 'child-b'))

    def test_old_approval_is_not_used_while_it_is_asked_again(self):
        g.set_order(['11'])
        item = lambda i, **kw: {'id': i, 'pr': '11', 'approval': 'print', 'child': 'child-a', **kw}  # noqa: E731
        state = {'questions': [item('first')], 'todo': [item('again')]}
        yes = [{'question_id': 'first', 'choices': ['刷る']}]
        self.assertEqual(self.turn(state, yes), [])
        self.assertEqual(self.turn(state, yes + [{'question_id': 'again', 'choices': [g.COMMENT]}]), [])
        self.assertEqual(self.turn({'questions': [item('first'), item('again')]}, yes + [{'question_id': 'again', 'choices': ['刷る']}]), ['again'])

    def test_pr_waiting_for_an_answer_is_skipped(self):
        g.set_order(['11', '12'])
        item = lambda i, pr, **kw: {'id': i, 'pr': pr, 'approval': 'print', 'child': 'child-a', **kw}  # noqa: E731
        yes = lambda i, at='2015-04-13 06:00:01': {'question_id': i, 'choices': ['刷る'], 'at': at}  # noqa: E731
        asked = {'questions': [item('b', '12')], 'todo': [item('a', '11')]}
        self.assertEqual(self.turn(asked, [yes('b')]), ['b'])  # 前の 11 は答えを待っている
        self.assertEqual(self.turn(asked, [yes('b'), yes('a')]), ['a'])  # 答えが出たら 11 も通知する
        g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
        old = {'questions': [item('b', '12'), item('a', '11')]}
        with mock.patch.object(g.time, 'strftime', return_value='2015-04-14'):
            g.set_order(pr='11', state='ask')
            self.assertEqual(self.turn(old, [yes('a'), yes('b')]), ['b'])  # 前の答えでは 11 に戻らない
            self.assertEqual(self.turn({'questions': [*old['questions'], item('a2', '11')]}, [yes('a'), yes('b'), yes('a2', '2015-04-15')]), ['a2'])

    def test_pr_waits_for_its_after_even_while_that_one_is_asked(self):
        """after に書いた PR が答え待ちのとき、それを含む PR に順番の通知が出た"""
        p = mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json'))
        p.start()
        self.addCleanup(p.stop)
        item = lambda i, pr: {'id': i, 'pr': pr, 'approval': 'print', 'child': 'child-a'}  # noqa: E731
        yes = lambda i: {'question_id': i, 'choices': ['刷る'], 'at': '2015-04-13 06:00:01'}  # noqa: E731
        state = {'questions': [item('b', '12'), item('c', '13'), item('d', '14')], 'todo': [item('a', '11')]}
        g.write_json_atomic(g.STATE, state)
        g.write_json_atomic(os.path.join(self.dir, 'answers.json'), [yes(i) for i in 'bcd'])
        answers = [yes(i) for i in 'bcd']
        g.set_order(['11', '12', '13', '14'])
        self.assertEqual(self.turn(state, answers), ['b'])  # after が無ければ、答え待ちの 11 は飛ばす
        g.set_order(pr='12', after='11')
        g.set_order(pr='13', after='12')
        self.assertTrue(g.turn_refusal('12', self.dir, lambda p: False))  # 通知した後に after を付けたら、通知は取り消す
        self.assertEqual(self.turn(state, answers), ['d'])  # 11 を待つ 12・13 は飛ばし、後ろの 14 は止めない
        self.assertEqual(self.turn(state, answers, merged=['11', '14']), ['b'])  # 11 が入ったら、もう一度通知する
        self.assertEqual(self.turn(state, answers, merged=['11', '12', '14']), ['c'])

    def test_after_may_point_to_a_later_row(self):
        g.set_order(['11', '12', '13'])
        g.set_order(pr='11', after='13')
        self.assertEqual((self.ahead('11'), self.ahead('12'), self.ahead('13')), (['13'], [], ['12']))
        self.merged.add('13')
        self.assertEqual((self.ahead('11'), self.ahead('12')), ([], ['11']))

    def test_pr_moved_down_is_told_again_when_its_turn_comes_back(self):
        """落ちて順番を下げた PR に、2 回目の通知が出なかった"""
        ledger = {'a': [{'id': f'P-{pr}', 'pr': f'#{pr}', 'mover': {'kind': 'child', 'name': 'child-a'}} for pr in ('11', '12', '13')]}
        p = mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json'))
        p.start()
        self.addCleanup(p.stop)
        for state, name in (({'ledger': ledger}, 'pr:11'), ({'ledger': ledger, 'questions': [{'id': 'a', 'pr': '11', 'approval': 'print'}]}, 'a')):
            g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            g.write_json_atomic(g.STATE, state)
            g.write_json_atomic(os.path.join(self.dir, g.ORDER), {})  # 前の回で入った 12 は済みになっている
            answers = [{'question_id': 'a', 'choices': ['刷る']}]
            g.set_order(['11', '12', '13'])
            self.assertEqual(self.turn(state, answers), [name])
            g.set_order(['11', '13', '12'])  # 後ろだけを並べ直しても、もう一度は送らない
            self.assertEqual(self.turn(state, answers), [])
            g.set_order(['12', '11', '13'])
            self.assertEqual(self.turn(state, answers), ['pr:12'])
            self.assertTrue(g.turn_refusal('11', self.dir, lambda p: False))
            self.assertEqual(self.turn(state, answers, merged=['12']), [name])

    def test_the_refusal_lists_only_the_rows_ahead(self):
        """順番の表が長くても、断りの文に出すのは前に並ぶ PR とこの PR の行だけ"""
        g.set_order(['11', '12', '13', '14'])
        said = g.turn_refusal('12', self.dir, lambda p: False)
        self.assertIn('1. #11', said)
        self.assertIn('2. #12', said)
        self.assertNotIn('#13', said)
        self.assertNotIn('#14', said)

    def test_a_comment_without_a_choice_never_passes_even_when_the_row_is_go(self):
        """選択の無い答えの PR は、表を go にしても入れられない。断りの文は、選択肢を付けたチケットの出し直しを案内する"""
        g.set_order(['11'])
        g.set_order(pr='11', state='go')
        g.write_json_atomic(os.path.join(self.dir, 'state.json'), {'questions': [{'id': 'a', 'pr': '11', 'approval': 'print'}]})
        for choices, stops in (([], True), (['コメント'], True), (['刷る'], False)):
            g.write_json_atomic(os.path.join(self.dir, 'answers.json'), [{'question_id': 'a', 'choices': choices, 'note': '早めに', 'at': '2015-04-15 03:11:27'}])
            said = g.turn_refusal('11', self.dir, lambda p: False)
            self.assertEqual(bool(said), stops, choices)
            if stops:
                self.assertIn('選択肢を付けた短いチケットを窓口が出し直す', said)
                self.assertNotIn('--state go', said)

    def test_a_turn_taken_back_while_sending_is_not_restored(self):
        g.set_order(['11', '12'])
        g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {'turn:12': '前'})
        state = {'questions': [{'id': 'a', 'pr': '11', 'approval': 'print', 'child': 'child-a'}]}

        def send(*_):
            g.set_order(pr='12', state='ask')  # 送っている間に、窓口が 12 の承認を取り直すと書いた
            return True
        g.turns_come(send, self.fail, lambda p: False, state, [{'question_id': 'a', 'choices': ['刷る']}], {'child-a'})
        self.assertEqual(sorted(g.read_json(os.path.join(self.dir, g.TURN_TOLD), {})), ['a', 'sent:11', 'start:11', 'turn:11'])

    def test_pr_whose_last_answer_is_not_an_approval_is_skipped(self):
        rows = [{'pr': '11', 'state': 'wait'}]
        state = {'questions': [{'id': i, 'pr': '11', 'approval': 'print'} for i in ('a', 'b')]}
        ans = lambda i, at, *c: {'question_id': i, 'at': f'2015-04-1{at}', 'choices': list(c)}  # noqa: E731
        with FakeLayers(project={'layer.json': {'ordered_approvals': ['print'], 'ordered_refusal_words': ['刷らない', 'てから']}}):
            for answers, want in (([ans('a', 1, '刷る')], set()), ([ans('a', 1, '刷らない')], {'11'}), ([ans('a', 1, '色を直してから刷る')], {'11'}),
                                  ([ans('a', 1, '刷る'), ans('b', 2, g.COMMENT)], {'11'}), ([ans('a', 1, '刷る'), ans('b', 2)], {'11'}),
                                  ([ans('b', 2, '刷る'), ans('a', 1, '刷らない')], set()), ([], set())):
                self.assertEqual(g.asking_prs(rows, state, answers), want, answers)

    def test_child_is_read_from_the_open_task_of_the_pr(self):
        g.set_order(['11'])
        task = lambda name, **kw: {'id': f'P-{name}', 'pr': '#11', 'mover': {'kind': 'child', 'name': name}, **kw}  # noqa: E731
        state = {'questions': [{'id': 'new', 'pr': '11', 'approval': 'print', 'task': 'F-1'}], 'ledger': {'a': [task('child-b')]}}
        answers = [{'question_id': 'new', 'choices': ['刷る'], 'relayed_to': ['child-a']}]
        self.assertEqual((self.turn(state, answers), self.sent[0][0]), (['new'], 'child-b'))
        for tasks, want in (([task('child-a'), task('child-b')], None), ([task('gone')], None), ([task('child-a', pr='#111')], None), ([task('child-a')], 'child-a')):
            self.assertEqual(g.ledger_child('11', {'ledger': {'a': tasks}}, {'child-a', 'child-b'}), want)
        self.assertEqual(g.childless([{'pr': '11'}, {'pr': '12'}, {'pr': '13', 'state': 'done'}], state, {'child-b'}), ['#12'])

    def test_pr_approved_before_it_was_made_asks_the_child_to_check(self):
        g.set_order(['11'])
        ledger = {'a': [{'id': 'P-11', 'pr': '#11', 'mover': {'kind': 'child', 'name': 'child-a'}}]}
        state = {'questions': [{'id': 'early', 'approval': 'print'}], 'ledger': ledger}
        self.assertEqual(self.turn(state, [{'question_id': 'early', 'choices': ['刷る']}]), ['pr:11'])
        self.assertIn('自分の決定の記録で確認', self.sent[0][2])
        self.assertEqual(self.turn(state, []), [])
        waiting = {'todo': [{'id': 'ask', 'pr': '11', 'approval': 'print'}], 'ledger': ledger}
        self.assertEqual(self.turn(waiting, []), [])  # 答えを待っている
        self.assertEqual(self.turn(waiting, [{'question_id': 'ask', 'choices': ['刷る']}]), ['ask'])

    def test_turn_of_an_unknown_child_goes_to_the_coordinator_once(self):
        g.set_order(['11'])
        state = {'questions': [{'id': 'new', 'pr': '11', 'approval': 'print', 'task': 'F-1'}]}
        answers = [{'question_id': 'new', 'choices': ['刷る'], 'relayed_to': ['F-1']}]
        self.assertEqual((self.turn(state, answers), self.sent, len(self.told)), (['new'], [], 1))
        self.assertEqual((self.turn(state, answers), self.told), ([], []))

    def test_pr_to_another_branch_is_not_stopped(self):
        import coord_common
        with FakeLayers(project={'layer.json': {'ordered_base': 'main'}}):
            for fact, stops in (({'base': 'main'}, True), ({'base': 'other'}, False), (None, True)):
                with mock.patch.object(coord_common, 'pr_state', return_value=fact):
                    self.assertEqual(bool(g.turn_refusal('12', self.dir)), stops, fact)

    def batch(self, rows, merged=(), state=None, answers=None, **more):
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': rows})
        items = [{'id': f"i{r['pr']}", 'pr': r['pr'], 'approval': 'print', 'child': 'child-a' if r['pr'] == '11' else 'child-b'} for r in rows]
        answers = [{'question_id': i['id'], 'choices': ['刷る'], 'at': '2015-04-13 06:00:00'} for i in items] if answers is None else answers
        with FakeLayers(project={'layer.json': {'ordered_approvals': ['print'], 'merge_batch': {'command': './press.sh', 'max': 3, **more}}}):
            return self.turn(state or {'questions': items}, answers, merged)

    def test_only_the_named_child_may_start_a_merge(self):
        """窓口に任された担当と、順番の通知を受けたタスクの担当の両方が、同じ PR を入れ始めた。入れる担当は表でいつも 1 人に決まる"""
        both = {'child-a', 'child-b'}
        items = {'questions': [{'id': 'i11', 'pr': '11', 'approval': 'print', 'child': 'child-a'}]}
        yes = [{'question_id': 'i11', 'choices': ['刷る'], 'at': '2015-04-13 06:00:00'}]
        g.write_json_atomic(os.path.join(self.dir, 'state.json'), items)
        g.write_json_atomic(os.path.join(self.dir, 'answers.json'), yes)
        stop = lambda *me: g.turn_refusal('11', self.dir, lambda n: False, set(me), both)  # noqa: E731
        with mock.patch.object(g, 'load_config', return_value={'children': dict.fromkeys(both, 's')}), mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json')):
            g.set_order(['11'])
            self.assertIsNone(stop('child-a'))  # 通知の前から、タスクの担当だけが入れられる
            self.assertIn('入れるのは child-a', stop('child-b'))
            self.assertEqual((self.turn(items, yes), [s[0] for s in self.sent]), (['i11'], ['child-a']))
            self.assertIn('入れるのは child-a', stop('child-b'))  # 番の通知が出た後も同じ
            with self.assertRaises(ValueError):
                g.set_order(pr='11', by='gone')
            g.set_order(pr='11', by='child-b')  # 通知した後に任せる人を変えた
            self.assertIn('[入れる担当: child-b]', g.order_text(g.order_rows()))
            self.assertIsNone(stop('child-b'))
            self.assertIsNone(stop('child-a', 'child-b'))  # 2 つの担当を兼ねるセッション
            self.assertIn('--by', stop('child-a'))
            self.turn(items, yes)
            self.assertEqual([(s[0], s[1]) for s in self.sent], [('child-b', '順番が来た: #11'), ('child-a', 'child-b が入れる: #11')])
            self.assertEqual((self.turn(items, yes), self.sent), ([], []))
            g.set_order(pr='11', by='no')
            self.assertEqual((self.turn(items, yes), [s[0] for s in self.sent], stop('child-a')), (['i11'], ['child-a'], None))
            g.set_order(pr='11', by='child-b')
        rows = g.order_rows()
        self.sent, self.told = [], []
        g.turns_come(lambda *a: self.sent.append(a) or True, lambda *a: self.told.append(a) or True, lambda p: False, items, yes, {'child-a'})
        self.assertIn('入れる担当 child-b が担当の一覧に無い', self.told[0][1])  # 任せた担当が閉じていた
        self.assertEqual(rows[0]['by'], 'child-b')

    def test_a_batch_is_started_only_by_its_runner(self):
        rows = [self.ROW('11'), self.ROW('12')]
        with mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json')):
            self.batch(rows, runner='child-b')
            pairs = f"11:{'11' * 20} 12:{'12' * 20}"
            with FakeLayers(project={'layer.json': {'merge_batch': {'command': './press.sh', 'runner': 'child-b'}}}):
                stop = lambda pr, me: g.turn_refusal(pr, self.dir, lambda n: False, {me}, {'child-a', 'child-b'})  # noqa: E731
                self.assertIn('流すのは child-b だけ', stop(pairs, 'child-a'))
                self.assertIsNone(stop(pairs, 'child-b'))
                self.assertIsNone(stop('11', 'child-b'))  # 先頭が組から外れたら、流す担当が続けて 1 本で入れる
                self.assertIn('入れるのは child-b', stop('11', 'child-a'))
        g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
        self.batch([rows[0], {**rows[1], 'by': 'child-a'}], runner='child-b')  # ほかの担当に任せた PR は組に入れない
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #11'])

    def test_waiting_prs_are_put_in_one_batch(self):
        row = lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw}  # noqa: E731
        self.batch([row('11'), row('12', after='11'), row('13'), row('14', sha=''), row('15'), row('16')])
        told = [(s[0], s[1]) for s in self.sent]
        self.assertEqual(told, [('child-a', '順番が来た: #11'), ('child-b', 'まとめて入れる組に入った: #13'), ('child-b', 'まとめて入れる組に入った: #15')])
        pairs = ' '.join(f'{p}:{p * 20}' for p in ('11', '13', '15'))
        self.assertIn(f'./press.sh {pairs}\n', self.sent[0][2])  # 上限の 3 本。先に入れる PR が残る 12 と、承認されたコミットの分からない 14 は入れない
        not_in = lambda n: False  # noqa: E731
        self.assertIsNone(g.turn_refusal(pairs, self.dir, not_in))
        self.assertIsNone(g.turn_refusal(' '.join(pairs.split()[:2]), self.dir, not_in))
        for bad in (f"{pairs} 16:{'16' * 20}", pairs.replace('13' * 20, '99' * 20), ' '.join(reversed(pairs.split()))):
            self.assertIn('組と合わない', g.turn_refusal(bad, self.dir, not_in))
        self.batch([row('11'), row('12'), row('13'), row('15')], merged=['11', '13'])
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #12', 'まとめて入れる組に入った: #15'])  # 外れた PR は、次の番で改めて組む

    def test_a_running_batch_is_not_told_or_started_twice(self):
        """組が流れている間に順番の表を並べ直すと前の通知を忘れ、同じ組をもう一度通知していた"""
        import coord_common
        row = lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw}  # noqa: E731
        rows, pairs = [row('11'), row('12')], f"11:{'11' * 20} 12:{'12' * 20}"
        prs = [{'number': 90, 'head': 'press/1', 'body': f"- #11 ({'11' * 20})\n- #12 ({'12' * 20})"}, {'number': 91, 'head': 'fix', 'body': f"#13 ({'13' * 20})"}]
        with mock.patch.object(coord_common, 'pr_repo_num', side_effect=lambda ref: ('x/y', ref)), mock.patch.object(g.codehost, 'pr_list', return_value=[]) as listed:
            self.batch(rows, branch='press/')
            self.assertEqual(len(self.sent), 2)
            with FakeLayers(project={'layer.json': {'merge_batch': {'command': './press.sh', 'branch': 'press/'}}}):
                self.assertIsNone(g.turn_refusal(pairs, self.dir, lambda n: False))
                listed.return_value = prs
                self.assertIn('2 本目は流さず', g.turn_refusal(pairs, self.dir, lambda n: False))
            g._forget_turn('11'); g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            self.sent.clear()
            self.assertEqual((self.batch(rows, branch='press/'), self.sent), ([], []))
            listed.return_value = prs[1:]  # まとめの PR が閉じた
            self.batch(rows, branch='press/')
            self.assertEqual([x[1] for x in self.sent], ['順番が来た: #11', 'まとめて入れる組に入った: #12'])
            listed.return_value = None  # 読めない時は今までどおり通知する
            g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            self.sent.clear(); self.batch(rows, branch='press/')
            self.assertEqual(len(self.sent), 2)

    def test_no_other_pr_is_told_while_one_is_going_in(self):
        """入れる途中に順番の表を並べ直すと、次の PR にも通知していた"""
        import coord_common
        ledger = {'a': [{'id': f'P-{pr}', 'pr': f'#{pr}', 'mover': {'kind': 'child', 'name': 'child-a'}} for pr in ('11', '12')]}
        path, checks, draft = os.path.join(self.dir, g.TURN_TOLD), [], [False]
        ago = lambda m: g.time.strftime('%Y-%m-%d %H:%M:%S', g.time.localtime(g.time.time() - m * 60))  # noqa: E731
        with mock.patch.object(coord_common, 'pr_repo_num', side_effect=lambda ref: ('x/y', ref)), \
                mock.patch.object(g.codehost, 'pr_view', side_effect=lambda n, **kw: {'draft': draft[0]}), \
                mock.patch.object(g.codehost, 'pr_checks', side_effect=lambda n, **kw: [{'name': str(i), 'result': c} for i, c in enumerate(checks)]):
            g.set_order(['11', '12'])
            self.assertEqual(self.turn({'ledger': ledger}, []), ['pr:11'])
            g.set_order(['12', '11'])  # 前の通知は忘れるが、入れ始めた時刻は残る
            self.assertEqual(sorted(k for k in g.read_json(path, {}) if '11' in k), ['sent:11', 'start:11'])
            for minutes, is_draft, results, held in ((1, True, [], True), (20, False, ['fail', 'pending'], True), (20, False, ['pass'], True), (20, False, [], True),
                                                     (20, False, ['fail', 'pass'], False), (20, True, [], True), (31, True, [], False), (61, False, ['pending'], False)):
                g.write_json_atomic(path, {'start:11': ago(minutes)})
                checks[:], draft[0] = results, is_draft
                self.assertEqual(self.turn({'ledger': ledger}, []), [] if held else ['pr:12'], (minutes, is_draft, results))
            g.write_json_atomic(path, {'start:11': ago(20)})
            checks[:], draft[0] = ['pending'], False
            self.assertEqual(self.turn({'ledger': ledger}, [], merged=['11']), ['pr:12'])  # 入ったら次を通知する
            g.write_json_atomic(path, {'start:11': ago(20)})
            g.set_order(pr='11', state='ask')
            self.assertEqual(g.read_json(path, {}), {})
            self.assertEqual(self.turn({'ledger': ledger}, []), ['pr:12'])

    def test_pr_that_goes_in_alone_is_not_put_in_a_batch(self):
        """! の行に当たる PR は組に入れない。! の無い行に当たる PR は 1 組に 1 本だけ"""
        import coord_common
        row = lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw}  # noqa: E731
        path = os.path.join(self.dir, 'alone.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('# 刷り直しに許可の要る物\n! plates/*\nmap (old)/*.txt  # 古い地図\n')
        files = {'11': ['b.txt'], '12': ['plates/1.txt'], '13': ['map (old)/a.txt'], '14': ['c.txt'], '15': ['map (old)/b.txt', 'd.txt'],
                 '16': ['map (old)/a.txt', 'plates/2.txt'], '17': []}
        first, joined = '順番が来た: #', 'まとめて入れる組に入った: #'
        with mock.patch.object(coord_common, 'pr_repo_num', side_effect=lambda ref: ('x/y', ref)), \
                mock.patch.object(g.codehost, 'pr_view', side_effect=lambda n, **kw: {'files': files[n]}):
            for prs, told in ((('11', '12', '13', '15', '14'), [first + '11', joined + '13', joined + '14']),  # 2 本目の #15 を飛ばして次を見る
                              (('13', '15', '14'), [first + '13', joined + '14']),  # 先頭が 1 本目になる
                              (('11', '16', '17'), [first + '11', joined + '17']),  # 両方の行に当たれば組に入れない
                              (('13', '15'), [first + '13']), (('12', '14'), [first + '12']), (('16', '14'), [first + '16'])):
                g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
                self.batch([row(pr) for pr in prs], alone_file=path)
                self.assertEqual([x[1] for x in self.sent], told, prs)
                self.assertEqual('press.sh' in self.sent[0][2], len(told) > 1, prs)
            g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            self.batch([row('12'), row('14')], alone_file=path + '.none')  # 一覧を読めなければ、まとめるコマンドに任せる
            self.assertEqual([x[1] for x in self.sent], [first + '12', joined + '14'])

    def test_one_pr_is_not_kept_waiting_for_a_batch(self):
        row = lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw}  # noqa: E731
        for rows in ([row('11')], [row('11'), row('12', sha='')], [row('11', sha=''), row('12')]):
            g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            self.batch(rows)
            self.assertEqual([s[1] for s in self.sent], ['順番が来た: #11'])
            self.assertNotIn('press.sh', self.sent[0][2])

    ROW = staticmethod(lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw})

    def rows(self):
        return {r['pr']: r for r in g.order_rows()}

    def test_only_the_runner_is_given_the_batch(self):
        """組を先頭の PR の担当に流させると、組が落ちて先頭が替わるたびに流す担当が替わり、同じ PR の組が 2 つできた"""
        rows = [self.ROW('11'), self.ROW('12')]
        with mock.patch.object(g, 'load_config', side_effect=AssertionError):
            self.batch(rows, runner='child-b')
        self.assertEqual([(s[0], s[1]) for s in self.sent], [('child-b', 'まとめて入れる組の順番が来た: #11'), ('child-a', 'まとめて入れる組に入った: #11')])
        self.assertIn(f"./press.sh 11:{'11' * 20} 12:{'12' * 20}\n", self.sent[0][2])
        self.assertNotIn('press.sh', self.sent[1][2])  # 先頭の PR の担当にも、コマンドは渡さない
        self.assertIn('child-b がまとめて入れるので、自分では入れずに待つ', self.sent[1][2])
        self.assertIn('続けて child-b が 1 本で入れる', self.sent[1][2])  # 先頭には、改めての通知は出ない
        self.assertEqual((self.batch(rows, runner='child-b'), self.sent), ([], []))  # 1 回だけ
        self.assertIsNone(g.turn_refusal('11', self.dir, lambda n: False))  # 組をやめたとき、先頭を 1 本で入れられる

    def test_waiting_is_a_note_that_wakes_nobody_and_goes_away_on_the_turn(self):
        """「組に入った」は待つだけの通知なので、起こさずに次の連絡へ添える。自分の番が来たら、届いていない「待つ」は消してから送る"""
        order = []
        rows = [self.ROW('11'), self.ROW('12')]
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': rows})
        items = [{'id': f"i{r['pr']}", 'pr': r['pr'], 'approval': 'print', 'child': 'child-a' if r['pr'] == '11' else 'child-b'} for r in rows]
        answers = [{'question_id': i['id'], 'choices': ['刷る'], 'at': '2015-04-13 06:00:00'} for i in items]

        def turn():
            with FakeLayers(project={'layer.json': {'ordered_approvals': ['print'], 'merge_batch': {'command': './press.sh', 'max': 3, 'runner': 'child-b'}}}):
                g.turns_come(lambda c, s, b: order.append(('送り', c, s)) or True, lambda *a: True, lambda n: False, {'questions': items}, answers,
                             {'child-a', 'child-b'}, lambda n: False, note=lambda c, k, x: order.append(('記録' if x else '消す', c, k)) or True)
        turn()
        self.assertEqual(order, [('消す', 'child-b', 'pr:11'), ('消す', 'child-b', 'pr:12'), ('送り', 'child-b', 'まとめて入れる組の順番が来た: #11'), ('記録', 'child-a', 'pr:11')])
        order.clear()
        turn()
        self.assertEqual(order, [])
        self.lower('11')
        rows[1]['sha'] = ''
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': rows})
        turn()
        self.assertEqual(order, [('消す', 'child-a', 'pr:11'), ('送り', 'child-a', '順番が来た: #11')])

    def test_one_pr_still_goes_to_its_own_child_with_a_runner(self):
        self.batch([self.ROW('11'), self.ROW('12', sha='')], runner='child-b')
        self.assertEqual([(s[0], s[1]) for s in self.sent], [('child-a', '順番が来た: #11')])

    def lower(self, *prs):
        """並べ直して前の通知を忘れる (チケットの一覧はこのテストの物を読ませる)"""
        g.write_json_atomic(os.path.join(self.dir, 'state.json'), {'questions': [{'id': f'i{p}', 'pr': p, 'approval': 'print'} for p in prs]})
        with mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json')), FakeLayers(project={'layer.json': {'ordered_approvals': ['print']}}):
            for p in prs:
                g._forget_turn(p)

    def test_reordering_does_not_repeat_the_same_notice(self):
        """1 本足すたびに並べ直すと、同じ組と同じ番の通知が 3〜4 回届いた"""
        rows = [self.ROW('11'), self.ROW('12')]
        self.batch(rows, runner='child-b')
        self.assertEqual(len(self.sent), 2)
        self.lower('11', '12')  # 並べ直すと、番が来た記録は忘れる
        self.batch(rows, runner='child-b')
        self.assertEqual(self.sent, [])
        self.assertIsNone(g.turn_refusal(f"11:{'11' * 20} 12:{'12' * 20}", self.dir, lambda n: False))  # 送らなくても、渡した組は流せる
        self.lower('11')
        self.batch([self.ROW('11', sha='ab' * 20), self.ROW('12')], runner='child-b')  # 新しいコミット
        self.assertEqual([s[1] for s in self.sent], ['まとめて入れる組の順番が来た: #11', 'まとめて入れる組に入った: #11'])
        self.lower('11')
        self.batch([self.ROW('11', sha='ab' * 20), self.ROW('12', sha='')], runner='child-b')  # 組から外れて 1 本になった
        self.assertEqual([(s[0], s[1]) for s in self.sent], [('child-a', '順番が来た: #11')])

    def test_a_child_that_was_refused_is_told_again(self):
        """番の前だと断られた担当は次の通知を待つので、同じコミットでも送る"""
        rows = [self.ROW('11', sha=''), self.ROW('12', sha='')]
        self.batch(rows)
        self.lower('11')
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': rows[::-1]})
        self.assertIn('まだ来ていない', g.turn_refusal('11', self.dir, lambda p: False))
        self.batch(rows)
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #11'])

    def test_a_turn_that_comes_back_after_another_pr_is_told_again(self):
        """通知の後に前へ入った PR が済んだときは、断られていなくても、番が戻ったと送る"""
        rows = [self.ROW('11', sha=''), self.ROW('12', sha='')]
        self.batch(rows[:1])
        self.lower('11')
        self.batch(rows[::-1])
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #12'])
        self.batch(rows[::-1], merged=['12'])
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #11'])
        self.lower('11')
        self.batch(rows[:1])
        self.assertEqual(self.sent, [])

    def aged(self, minutes):
        """通知の時刻を minutes 分前にする"""
        path = os.path.join(self.dir, g.TURN_TOLD)
        at = g.time.strftime('%Y-%m-%d %H:%M:%S', g.time.localtime(g.time.time() - minutes * 60))
        g.write_json_atomic(path, {k: at if k.startswith('start:') else v for k, v in g.read_json(path, {}).items()})

    def test_a_batch_not_started_yet_is_not_made_again_from_the_next_pr(self):
        """渡した組が始まる前に次の PR が先頭になり、組を作り直して全員へ送り続けた"""
        rows = [self.ROW(p, state='go') for p in ('11', '12', '13', '14', '15')]
        self.batch(rows, runner='child-b')
        self.assertIn(' '.join(f'{p}:{p * 20}' for p in ('11', '12', '13')) + '\n', self.sent[0][2])
        self.aged(40)
        self.assertEqual((self.batch(rows, runner='child-b'), self.sent), ([], []))
        self.lower('11')
        self.assertEqual((self.batch(rows, runner='child-b'), self.sent), ([], []))  # 並べ直しても同じ
        self.batch([self.ROW('16', state='go', sha=''), *rows], runner='child-b')  # 渡した組の前に差し込んだ PR は、先に通知する
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #16'])
        self.aged(40)
        rows[1]['sha'] = 'ab' * 20  # 組の中のコミットが変わったら、表の先頭から組み直す
        self.batch(rows, runner='child-b')
        self.assertEqual([s[1] for s in self.sent], ['まとめて入れる組の順番が来た: #11'])
        self.assertIn(f"11:{'11' * 20} 12:{'ab' * 20} 13:{'13' * 20}\n", self.sent[0][2])
        self.batch(rows, merged=['11', '12'], runner='child-b')  # 一部だけ入った
        self.assertIn(' '.join(f'{p}:{p * 20}' for p in ('13', '14', '15')) + '\n', self.sent[0][2])

    def test_a_batch_left_for_long_lets_the_others_go(self):
        rows = [self.ROW(p, state='go') for p in ('11', '12', '13', '14', '15')]
        self.batch(rows, runner='child-b')
        self.aged(70)
        self.batch(rows, runner='child-b')
        self.assertEqual([s[1] for s in self.sent if 'まとめて入れる組の' in s[1]], ['まとめて入れる組の順番が来た: #14'])

    def held(self, state):
        g.write_json_atomic(os.path.join(self.dir, 'state.json'), state)
        p = mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json'))
        p.start()
        self.addCleanup(p.stop)
        return state

    def test_a_row_on_hold_is_not_told_or_put_in_and_does_not_stop_the_rest(self):
        """PR でないこと (配布) を待つ行に、順番の通知が出て、前の承認のまま入れられた"""
        state = self.held({'questions': [{'id': f'i{pr}', 'pr': pr, 'approval': 'print', 'child': 'child-a'} for pr in ('11', '12', '13')]})
        yes = [{'question_id': f'i{pr}', 'choices': ['刷る'], 'at': '2015-04-13 06:00:01'} for pr in ('11', '12', '13')]
        g.write_json_atomic(os.path.join(self.dir, 'answers.json'), yes)
        g.set_order(['11', '12', '13'])
        self.assertEqual(self.turn(state, yes), ['i11'])
        g.set_order(pr='11', sha='a' * 40)
        g.set_order(pr='11', state='hold', note='紙が届いてから')
        g.set_order(pr='13', after='11')
        self.assertIn('紙が届いてから', g.turn_refusal('11', self.dir, lambda p: False))  # 通知した後でも断る
        self.assertEqual(self.turn(state, yes), ['i12'])
        self.assertTrue(g.turn_refusal('13', self.dir, lambda p: False))  # after に書いた PR は待つ
        self.assertEqual(g.order_rows()[0]['sha'], 'a' * 40)
        g.set_order(pr='11', state='wait')
        self.assertEqual(self.turn(state, yes, merged=['12']), ['i11'])  # 戻したら、もう一度通知する
        self.assertIn('紙が届いてから', self.sent[0][2])

    def test_a_row_to_be_asked_again_cannot_wait(self):
        """note にだけ「聞き直す」と書いた wait の行が、前の承認のまま入れてよいと通知された"""
        g.set_order(['11', '12'])
        for state in (None, 'wait', 'go'):
            with self.assertRaises(ValueError):
                g.set_order(pr='12', state=state, note='11 に合わせて聞き直す')
        self.assertNotIn('note', g.order_rows()[1])
        g.set_order(pr='12', state='ask', note='11 に合わせて聞き直す', after='11')
        g.set_order(pr='12', state='wait', note='合わせた')

    def test_a_note_that_names_another_pr_than_after_is_warned(self):
        """待つ相手を note だけで書き換え、after が前の相手のまま残っていたので、順番の通知が出た"""
        rows = [self.ROW(n, sha='') for n in ('11', '12', '13', '14', '15')]
        warned = lambda note, after=None, gone=(): g.note_after({**rows[4], 'note': note, 'after': after}, rows, lambda n: n in gone)  # noqa: E731
        self.assertEqual(warned('#11 が入った後に 1 回だけ合わせる', '12'), ['11'])
        self.assertEqual(warned('#11 の後', '11'), [])
        self.assertEqual(warned('#11・#12 (青い棚)・#13 の後に 1 回だけ', '12'), ['11', '13'])
        self.assertEqual(warned('#12 が倉庫に入った後'), ['12'])
        self.assertEqual(warned('#11 の直後、#14 の前'), ['11'])
        self.assertEqual(warned('#11 の後', gone=['11']), [])
        self.assertEqual(warned('#99 の後。#12 とは衝突 0。#13 の前'), [])
        rows[1]['after'] = '11'
        self.assertEqual(warned('#11 の後', '12'), [])  # 12 が 11 を待つ
        with mock.patch.object(g, 'merged', return_value=False):
            line = g.note_after_lines([{**rows[4], 'note': '#13 の後', 'after': '12'}, *rows[:4]], '15')
        self.assertEqual(len(line), 1)
        self.assertIn('--pr 15 --after', line[0])

    def test_child_is_told_to_ask_again_when_its_after_went_in(self):
        g.set_order(['11', '12'])
        g.set_order(pr='12', state='ask', note='11 に合わせて聞き直す', after='11')
        state = self.held({'ledger': {'a': [{'id': 'P-12', 'pr': '#12', 'mover': {'kind': 'child', 'name': 'child-a'}}]}, 'questions': [{'id': 'old', 'pr': '12', 'approval': 'print'}]})
        yes = [{'question_id': 'old', 'choices': ['刷る'], 'at': '2015-04-13 06:00:01'}]
        self.turn(state, yes)
        self.assertEqual([s for s in self.sent if '12' in s[1]], [])
        self.turn(state, yes, merged=['11'])
        self.assertEqual([(s[0], '前の承認では入れない' in s[2]) for s in self.sent], [('child-a', True)])
        self.turn(state, yes, merged=['11'])
        self.assertEqual(self.sent, [])  # 1 回だけ
        g._forget_sent(['again:12'], self.dir)
        self.turn({**state, 'todo': [{'id': 'new', 'pr': '12', 'approval': 'print'}]}, yes, merged=['11'])
        self.assertEqual(self.sent, [])  # もうチケットを出している

    def test_a_go_row_still_waits_for_its_after(self):
        """表の先頭を待つはずの PR が、go と書いただけで先に通知された"""
        rows = [self.ROW('11', state='go', sha=''), self.ROW('12', state='go', after='11'), self.ROW('13', state='go', sha='')]
        self.assertEqual([[r['pr'] for r in g.ahead(p, rows, lambda n: False)] for p in ('11', '12', '13')], [[], ['11'], []])
        self.assertEqual(g.ahead('12', rows, lambda n: n == '11'), [])

    def test_nothing_is_told_while_the_branch_is_held(self):
        """締めている間は始められないのに、5 分ごとに先頭が替わって組の全員へ送っていた。外れたら 1 回送る"""
        rows, held = [self.ROW('11'), self.ROW('12')], ['刷り直しの確認中']
        self.batch(rows, runner='child-b')
        with mock.patch.object(g, 'merge_hold', side_effect=lambda pr: held[0]):
            for _ in range(2):
                self.assertEqual((self.batch(rows, runner='child-b'), self.sent), ([], []))
            held[0] = ''
            self.batch(rows, runner='child-b')
            self.assertEqual(len(self.sent), 2)  # 締める前に通知した組も、始められるようになったのでもう一度送る
            self.assertEqual((self.batch(rows, runner='child-b'), self.sent), ([], []))

    def test_nobody_puts_a_pr_in_while_the_branch_is_held(self):
        """入れる先を締めた後も、前に通知を受けた担当は入れられ、窓口は go と書けた"""
        g.set_order(['11', '12'])
        g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {'turn:11': '2015-04-13 06:00:00'})
        with mock.patch.object(g, 'merge_hold', side_effect=lambda pr: '' if pr == '12' else '刷り直しの確認中'), mock.patch.object(g, 'approved_refusal', return_value=None):
            self.assertIn('刷り直しの確認中', g.turn_refusal('11', self.dir, lambda p: False))
            with self.assertRaisesRegex(ValueError, '刷り直しの確認中'):
                g.set_order(pr='#11', state='go')
            g.set_order(pr='11', state='wait', note='書き換えはできる')
            g.set_order(pr='12', state='go')  # 止めていない PR
            self.assertEqual([r['state'] for r in g.order_rows()], ['wait', 'go'])

    def test_hold_is_read_from_the_layer(self):
        with FakeLayers(project={'impl': "def MERGE_HOLD(pr):\n    return '確認中' if pr == '11' else 1 / 0\n"}):
            self.assertEqual((g.merge_hold('11'), g.merge_hold('12')), ('確認中', ''))  # 読めなければ締めていないと数える
        with FakeLayers():
            self.assertEqual(g.merge_hold('11'), '')

    def test_one_pr_is_put_after_another(self):
        g.set_order(['11', '12', '13'])
        g.set_order(pr='13', note='前の一言')
        prs = lambda: [r['pr'] for r in g.order_rows()]  # noqa: E731
        g.set_order(pr='#14', insert=('#14', '#11'), note='足した', sha='ab' * 20)
        self.assertEqual((prs(), self.rows()['14']['note'], self.rows()['14'].get('after')), (['11', '14', '12', '13'], '足した', None))
        g.set_order(pr='13', insert=('13', '11'))  # 表にある PR は動かし、行の内容は残す
        self.assertEqual((prs(), self.rows()['13']['note']), (['11', '13', '14', '12'], '前の一言'))
        for bad in (('15', '99'), ('11', '11')):
            with self.assertRaises(ValueError):
                g.set_order(pr=bad[0], insert=bad)
        self.assertEqual(prs(), ['11', '13', '14', '12'])

    def test_a_missing_runner_goes_to_the_coordinator(self):
        """流す担当がいないとき、黙って先頭の PR の担当に流させない"""
        self.batch([self.ROW('11'), self.ROW('12')], runner='gone')
        self.assertEqual([s[1] for s in self.sent], ['まとめて入れる組に入った: #11', 'まとめて入れる組に入った: #12'])
        self.assertEqual((len(self.told), 'gone' in self.told[0][1]), (1, True))

    def test_a_row_marked_alone_is_not_put_in_a_batch(self):
        """「1 本で入れる」を note に書いた PR が、組に入っていた"""
        rows = [self.ROW('11'), self.ROW('12'), self.ROW('13')]
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': rows})
        g.set_order(pr='12', alone='単独の約束')
        self.assertIn('2. #12 待ち [1 本で入れる: 単独の約束]', g.order_text(g.order_rows()))
        self.batch(g.order_rows(), runner='child-b')
        self.assertIn(f"./press.sh 11:{'11' * 20} 13:{'13' * 20}\n", self.sent[0][2])
        g.set_order(pr='13', alone='後から')  # 組を決めた後に書いた
        self.assertIn('1 本で入れることになった', g.turn_refusal(f"11:{'11' * 20} 13:{'13' * 20}", self.dir, lambda n: False))
        g.set_order(pr='12', sha='ab' * 20)
        self.assertEqual(g.alone_why(self.rows()['12']), '単独の約束')  # 窓口の理由は、コミットが変わっても残る
        g.set_order(pr='12', alone='no')
        self.assertEqual(g.alone_why(self.rows()['12']), '')

    def test_prs_of_a_batch_that_fell_go_in_one_by_one(self):
        """組が落ちた 11 秒後に、落ちた原因の PR をもう一度入れた組を通知していた"""
        import coord_common
        body = lambda *prs: '\n'.join(f'- #{p} ({p * 20})' for p in prs)  # noqa: E731
        shut = [{'number': 90, 'head': 'press/1', 'state': 'closed', 'body': body('11', '12')}, {'number': 91, 'head': 'press/2', 'state': 'merged', 'body': body('13')},
                {'number': 92, 'head': 'fix', 'state': 'closed', 'body': body('14')}]
        rows = [self.ROW(p) for p in ('11', '12', '13', '14')]
        with mock.patch.object(coord_common, 'pr_repo_num', side_effect=lambda ref: ('x/y', ref)), mock.patch.object(g.codehost, 'pr_view', return_value={'state': 'open'}), \
                mock.patch.object(g.codehost, 'pr_checks', return_value=[]), \
                mock.patch.object(g.codehost, 'pr_list', side_effect=lambda **kw: shut if kw['state'] == 'closed' else []):
            self.batch(rows, branch='press/', runner='child-b')
            self.assertEqual([(s[0], s[1]) for s in self.sent], [('child-a', '順番が来た: #11')])
            self.assertEqual({p: g.alone_why(r) for p, r in self.rows().items()}, {'11': 'まとめた #90 が入らなかった', '12': 'まとめた #90 が入らなかった', '13': '', '14': ''})
            again = lambda: (g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {}), self.batch(g.order_rows(), branch='press/', runner='child-b'))  # noqa: E731
            g.set_order(pr='11', sha='ab' * 20)  # 直した新しいコミット
            g.set_order(pr='12', alone='no')  # 窓口が、原因でないと分かって戻した
            again()
            self.assertIn(f"./press.sh 11:{'ab' * 20} 12:{'12' * 20} 13:{'13' * 20}\n", self.sent[0][2])

    def test_a_pr_that_went_in_is_marked_done(self):
        """まとめの PR で入った PR が、順番の表で待ちのまま残っていた"""
        self.batch([self.ROW('11'), self.ROW('12'), self.ROW('13')], merged=['11'])
        self.assertEqual({p: r['state'] for p, r in self.rows().items()}, {'11': 'done', '12': 'wait', '13': 'wait'})
        self.assertEqual(self.rows()['11']['sha'], '11' * 20)  # 承認の記録は残す

    def test_a_stale_copy_does_not_call_a_pr_that_went_in(self):
        """読んだコピーが古く、4 分前に入った PR をもう一度組にして通知していた"""
        rows, live = [self.ROW('11'), self.ROW('12'), self.ROW('13')], {'11', '12'}
        now = mock.patch.object(g, 'merged_now', side_effect=lambda n, dash: n in live)
        with now:
            self.assertEqual((self.batch(rows), self.sent), ([], []))
            self.assertEqual({p: r['state'] for p, r in self.rows().items()}, {'11': 'done', '12': 'done', '13': 'wait'})
            self.batch(g.order_rows())
        self.assertEqual([s[1] for s in self.sent], ['順番が来た: #13'])

    def test_marking_done_does_not_bring_back_a_row_taken_out(self):
        def went_in(n):
            g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': [self.ROW('12', note='窓口が直した')]})  # 読んでいる間に、窓口が並べ替えた
            return n == '11'
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': [self.ROW('11'), self.ROW('12')]})
        state = {'questions': [{'id': 'i11', 'pr': '11', 'approval': 'print', 'child': 'child-a'}]}
        g.turns_come(lambda *a: True, lambda *a: True, went_in, state, [{'question_id': 'i11', 'choices': ['刷る']}], {'child-a'})
        self.assertEqual([(r['pr'], r['note']) for r in g.order_rows()], [('12', '窓口が直した')])

    def test_an_order_that_loses_an_unfinished_pr_is_refused(self):
        g.set_order(['11', '12', '13', '14'])
        g.set_order(pr='14', state='done')
        with self.assertRaisesRegex(ValueError, '済んでいない PR 2 本が並びに無い: 11 13。.*--drop 11 13'):
            g.set_order(['12'])
        self.assertEqual([r['pr'] for r in g.order_rows()], ['11', '12', '13', '14'])
        self.assertEqual([r['pr'] for r in g.set_order(['15', '12', '13'], drop=['#11'])], ['15', '12', '13'])  # 済んだ 14 は書かなくても抜ける

    def test_the_table_before_each_change_can_be_restored(self):
        g.set_order(['11', '12', '13'])
        g.set_order(pr='12', state='go', note='先に')
        before = g.order_rows()
        g.set_order(['13', '12', '11'])
        self.assertEqual(g.restore_order()[2], before)
        self.assertEqual(g.order_rows(), before)
        self.assertEqual([r['pr'] for r in g.restore_order()[2]], ['13', '12', '11'])  # 戻したのも取り消せる
        first = g.order_backups()[0]
        self.assertEqual((first['what'], first['pr'], [r['state'] for r in first['rows']]), ('row', '12', ['wait'] * 3))
        self.assertEqual([r['state'] for r in g.restore_order(first['at'])[2]], ['wait'] * 3)
        with self.assertRaisesRegex(ValueError, '残っていない'):
            g.restore_order('2015-03-02 04:05:06')

    def test_row_changes_do_not_push_out_the_table_before_a_new_order(self):
        g.set_order(['11', '12'])
        g.set_order(['12', '11'])
        for i in range(g.ORDER_BACKUPS_KEPT + 5):
            g.set_order(pr='11', note=f'{i} 回目')
        kept = g.order_backups()
        self.assertEqual([sum(b['what'] == w for b in kept) for w in ('order', 'row')], [1, g.ORDER_BACKUPS_KEPT])
        self.assertEqual([r['pr'] for r in next(b for b in kept if b['what'] == 'order')['rows']], ['11', '12'])
        self.assertEqual(len({b['at'] for b in kept}), len(kept))

    def test_no_change_leaves_no_copy_and_nothing_to_restore(self):
        with self.assertRaisesRegex(ValueError, '残してある前の表が無い'):
            g.restore_order()
        g.set_order(['11', '12'])
        g.set_order(['11', '12'])
        self.assertEqual(g.order_backups(), [])

    def test_a_pr_that_went_in_stays_finished_after_restoring(self):
        g.set_order(['11', '12'])
        g.set_order(['12', '11'])
        g._update_row('11', state='done')  # 並べ替えた後に、監視が入ったのを見つけた
        self.assertEqual([(r['pr'], r['state']) for r in g.restore_order()[2]], [('11', 'done'), ('12', 'wait')])

    def test_restoring_does_not_bring_back_an_approval_asked_again(self):
        """残した後に承認を取り直した PR に前の承認まで戻すと、本人の答えを待たずに順番の通知が出る"""
        old, new = 'ab' * 20, 'cd' * 20
        g.set_order(['11', '12', '13'])
        for pr in ('11', '12', '13'):
            g.set_order(pr=pr, state='wait', sha=old)
        g.set_order(['13', '12', '11'])
        g.set_order(pr='11', state='ask')                  # 答え待ち
        g.set_order(pr='12', state='ask')
        g.set_order(pr='12', state='wait', sha=new)        # 新しいコミットで承認された
        g.set_order(pr='13', note='後で', sha=new)          # 承認を取り直さずに書いた
        at = next(b['at'] for b in g.order_backups() if b['what'] == 'order')
        _, before, rows = g.restore_order(at)
        self.assertEqual([(r['pr'], r['state'], r.get('sha')) for r in rows], [('11', 'ask', None), ('12', 'wait', new), ('13', 'wait', old)])
        self.assertTrue(rows[0]['asked_at'])
        self.assertEqual(g.restore_notes(before, rows), ['#13: wait cdcdcdcd → wait abababab'])

    def command(self, *a):
        """coord.py merge-order を本物の引数の読み方で流す。(終わりの値, 標準出力, 標準エラー)"""
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(g.__file__), 'coord.py'), 'merge-order', *a], capture_output=True, text=True,
                           env={**os.environ, 'COORD_DASH_DIR': self.dir})
        return r.returncode, r.stdout, r.stderr

    def test_numbers_alone_only_show_the_rows(self):
        self.assertEqual(self.command('--set-order', '11', '12', '13')[0], 0)
        path = os.path.join(self.dir, g.ORDER)
        with open(path, encoding='utf-8') as f:
            before = f.read()
        code, out, err = self.command('#12')
        self.assertEqual((code, out.strip()), (0, '2. #12 待ち'))  # 表の中の番号のまま
        self.assertIn('表は変えていない。並べ替えるなら merge-order --set-order', err)
        code, out, err = self.command('13', '77', '--json')
        self.assertEqual(([r['pr'] for r in json.loads(out)], '順番の表に無い: 77' in err), (['13'], True))
        for bad in (['12', '--state', 'go'], ['12', '--pr', '12'], ['--state', 'go'], ['--drop', '11'], ['--set-order'], ['--set-order', '12'],
                    ['--set-order', '13', '12', '11', '--restore']):
            self.assertNotEqual(self.command(*bad)[0], 0, bad)
        with open(path, encoding='utf-8') as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.command('--set-order', '12', '13', '--drop', '11')[0], 0)
        self.assertIn('並べ替えの前 (3 行)', self.command('--restore', 'list')[1])
        self.assertEqual(self.command('--restore')[0], 0)
        self.assertEqual([r['pr'] for r in g.order_rows()], ['11', '12', '13'])

    def test_the_command_takes_only_a_full_commit(self):
        run = lambda *a: subprocess.run([sys.executable, os.path.join(os.path.dirname(g.__file__), 'coord.py'), 'merge-order', *a], capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run('--help').returncode, 0)
        r = run('--pr', '11', '--sha', 'abc123')
        self.assertEqual((r.returncode, '40 桁' in r.stderr), (2, True))

    def test_approved_commit_is_dropped_when_asked_again(self):
        g.set_order(['11'])
        g.set_order(pr='11', sha='a' * 40)
        self.assertEqual(g.order_rows()[0]['sha'], 'a' * 40)
        g.set_order(pr='11', state='ask')
        self.assertNotIn('sha', g.order_rows()[0])

    def test_approval_before_its_turn_still_goes_to_the_list(self):
        draft = os.path.join(self.dir, 'legend-900b.json')
        with open(draft, 'w', encoding='utf-8') as f:
            json.dump({'item': {'title': '凡例', 'pr': '12', 'approval': 'print'}}, f, ensure_ascii=False)
        g.set_order(['11', '12'])
        r = coord_route.route({'kind': 'child_ask', 'child': 'child-a', 'body': f'チケット: {draft}'}, {}, {'children': {}}, check=lambda i: [])[0]
        self.assertEqual(r, 'list')


if __name__ == '__main__':
    unittest.main()
