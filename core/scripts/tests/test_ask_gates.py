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
        g.set_order(['99'])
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

    def test_pr_moved_down_is_told_again_when_its_turn_comes_back(self):
        """落ちて順番を下げた PR に、2 回目の通知が出なかった"""
        ledger = {'a': [{'id': f'P-{pr}', 'pr': f'#{pr}', 'mover': {'kind': 'child', 'name': 'child-a'}} for pr in ('11', '12', '13')]}
        p = mock.patch.object(g, 'STATE', os.path.join(self.dir, 'state.json'))
        p.start()
        self.addCleanup(p.stop)
        for state, name in (({'ledger': ledger}, 'pr:11'), ({'ledger': ledger, 'questions': [{'id': 'a', 'pr': '11', 'approval': 'print'}]}, 'a')):
            g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            g.write_json_atomic(g.STATE, state)
            answers = [{'question_id': 'a', 'choices': ['刷る']}]
            g.set_order(['11', '12', '13'])
            self.assertEqual(self.turn(state, answers), [name])
            g.set_order(['11', '13', '12'])  # 後ろだけを並べ直しても、もう一度は送らない
            self.assertEqual(self.turn(state, answers), [])
            g.set_order(['12', '11', '13'])
            self.assertEqual(self.turn(state, answers), ['pr:12'])
            self.assertTrue(g.turn_refusal('11', self.dir, lambda p: False))
            self.assertEqual(self.turn(state, answers, merged=['12']), [name])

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
        self.assertEqual(sorted(g.read_json(os.path.join(self.dir, g.TURN_TOLD), {})), ['a', 'start:11', 'turn:11'])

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

    def test_pr_that_just_went_in_is_not_told_again(self):
        """まとめの PR が閉じた直後、前に読んだコピーでは入っていない PR を、もう一度先頭にして通知していた"""
        row = lambda pr: {'pr': pr, 'state': 'wait', 'sha': pr * 20}  # noqa: E731
        rows = [row(p) for p in ('11', '12', '13', '14', '15')]
        items = [{'id': f"i{r['pr']}", 'pr': r['pr'], 'approval': 'print', 'child': 'child-a'} for r in rows]
        answers = [{'question_id': i['id'], 'choices': ['刷る'], 'at': '2015-04-13 06:00:00'} for i in items]
        g.write_json_atomic(os.path.join(self.dir, g.ORDER), {'rows': rows})
        sent = []
        with FakeLayers(project={'layer.json': {'ordered_approvals': ['print'], 'merge_batch': {'command': './press.sh', 'max': 3}}}), \
                mock.patch.object(g, 'merged', lambda pr: False), mock.patch.object(g, 'merged_now', lambda pr, dash: pr in ('11', '13')):
            g.turns_come(lambda *a: sent.append(a) or True, self.fail, g.merged, {'questions': items}, answers, {'child-a'})
        self.assertEqual([s[1] for s in sent], ['順番が来た: #12', 'まとめて入れる組に入った: #14', 'まとめて入れる組に入った: #15'])
        self.assertIn(f"./press.sh 12:{'12' * 20} 14:{'14' * 20} 15:{'15' * 20}\n", sent[0][2])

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
            self.assertEqual([k for k in g.read_json(path, {}) if '11' in k], ['start:11'])
            for minutes, is_draft, results, held in ((1, True, [], True), (20, False, ['fail', 'pending'], True), (20, False, ['pass'], True), (20, False, [], True),
                                                     (20, False, ['fail', 'pass'], False), (20, True, [], False), (61, False, ['pending'], False)):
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
        import coord_common
        row = lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw}  # noqa: E731
        path = os.path.join(self.dir, 'alone.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('# 刷り直しに許可の要る物\n! plates/*\nmap (old)/a.txt  # 古い地図\n')
        files = {'11': ['b.txt'], '12': ['plates/1.txt'], '13': ['map (old)/a.txt'], '14': ['c.txt']}
        with mock.patch.object(coord_common, 'pr_repo_num', side_effect=lambda ref: ('x/y', ref)), \
                mock.patch.object(g.codehost, 'pr_view', side_effect=lambda n, **kw: {'files': files[n]}):
            self.batch([row('11'), row('12'), row('13'), row('14')], alone_file=path)
            self.assertEqual([x[1] for x in self.sent], ['順番が来た: #11', 'まとめて入れる組に入った: #14'])
            self.sent.clear()
            self.batch([row('12'), row('14')], alone_file=path)
            self.assertEqual([x[1] for x in self.sent], ['順番が来た: #12'])
            self.assertNotIn('press.sh', self.sent[0][2])

    def test_one_pr_is_not_kept_waiting_for_a_batch(self):
        row = lambda pr, **kw: {'pr': pr, 'state': 'wait', 'sha': pr * 20, **kw}  # noqa: E731
        for rows in ([row('11')], [row('11'), row('12', sha='')], [row('11', sha=''), row('12')]):
            g.write_json_atomic(os.path.join(self.dir, g.TURN_TOLD), {})
            self.batch(rows)
            self.assertEqual([s[1] for s in self.sent], ['順番が来た: #11'])
            self.assertNotIn('press.sh', self.sent[0][2])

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
