"""本人の要求 (coord_requests): 答えを要求に付ける・止まっている所を見つける・PR が入ったら済みにする"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_owner_words as ow  # noqa: E402
import coord_requests as cr  # noqa: E402
import sync_live  # noqa: E402
import sync_notices  # noqa: E402

NOW = time.mktime((2015, 4, 7, 15, 0, 0, 0, 0, -1))


def at(hours):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - hours * 3600))


def blank(**kw):
    return {'since': at(100), 'rows': [], 'none': {}, 'no_request': {}, **kw}


def watch(data, state, live=(), pr=lambda p: None, reports=lambda c: []):
    return cr.Watch(data, state, [], {}, pr, set(live), child_at=lambda c: 0.0, reports=reports)


class Answers(unittest.TestCase):
    def sort(self, data, answers, state):
        words = [{'id': ow.word_id(f'answer:{i}'), 'at': a['at'], 'text': 'x'} for i, a in enumerate(answers)]
        return cr.sort_answers(data, words, answers, state, NOW), words

    def test_comment_becomes_a_request_and_the_next_answer_joins_it(self):
        data, state = blank(), {'todo': [{'id': 'ask-a', 'title': '棚のラベル', 'ledger_row': 'row-a'}]}
        self.sort(data, [{'question_id': 'ask-a', 'choices': [], 'note': 'ラベルを大きく', 'at': at(5)}], state)
        self.assertEqual(data['rows'][0]['tasks'], ['item:ask-a', 'ledger:row-a'])
        both = [{'question_id': 'ask-a', 'choices': [], 'note': 'ラベルを大きく', 'at': at(5)}, {'question_id': 'ask-a', 'choices': ['案 2'], 'note': '', 'at': at(4)}]
        self.sort(data, both, state)
        self.assertEqual((len(data['rows']), len(data['rows'][0]['words'])), (1, 2))

    def test_words_before_the_start_are_left_alone(self):
        data = blank(since=at(1))
        self.sort(data, [{'question_id': 'ask-a', 'choices': [], 'note': 'ラベルを大きく', 'at': at(5)}], {})
        self.assertEqual(data['rows'], [])

    def test_unsorted_waits_thirty_minutes(self):
        words = [{'id': 'w-a', 'at': at(0.2), 'text': 'x'}, {'id': 'w-b', 'at': at(2), 'text': 'y'}]
        self.assertEqual([w['id'] for w in cr.unsorted(blank(), words, {}, NOW)], ['w-b'])
        self.assertEqual(cr.unsorted(blank(since=''), words, {}, NOW), [])


class Stalled(unittest.TestCase):
    def test_no_worker_then_quiet_worker(self):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], ['ledger:row-a'], NOW - 2 * 3600)
        state = {'ledger': {'found': [{'id': 'row-a', 'mover': {'kind': 'coord'}}]}}
        self.assertEqual([(x[0]['id'], x[2]) for x in cr.stalled(watch(data, state), NOW)], [(r['id'], '渡す担当がいない')])
        state['ledger']['found'][0]['mover'] = {'kind': 'child', 'name': 'child-a', 'at': at(2)}
        self.assertEqual(cr.stalled(watch(data, state, ['child-a']), NOW), [])
        self.assertIn('時間動いていない', cr.stalled(watch(data, state, ['child-a']), NOW + 13 * 3600)[0][2])

    def test_quiet_while_asking_the_owner(self):
        data = blank()
        cr.new(data, '棚のラベル', '依頼', ['w-a'], ['item:ask-a'], NOW - 30 * 3600)
        self.assertEqual(cr.stalled(watch(data, {'todo': [{'id': 'ask-a', 'published_at': at(20)}]}), NOW), [])

    def test_row_waiting_on_a_closed_item(self):
        state = {'questions': [{'id': 'ask-a'}], 'ledger': {'found': [{'id': 'row-a', 'mover': {'kind': 'owner', 'name': 'ask-a'}}]}}
        self.assertEqual(cr.waits_on_closed(state), [('row-a', 'ask-a')])


class Close(unittest.TestCase):
    def close(self, **fact):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], ['pr:#412'], NOW - 9000)
        cr.close_merged(data, {}, lambda p: {'merged_s': NOW - 60, **fact}, {'w-a': at(2)}, NOW)
        return r['state']

    def test_closed_only_when_the_pr_reached_the_user(self):
        self.assertEqual(self.close(state='merged'), 'done')
        self.assertEqual(self.close(state='open'), 'open')
        self.assertEqual(self.close(state='merged', ships_later=True), 'open')
        self.assertEqual(self.close(state='merged', merged_s=NOW - 5 * 3600), 'open')  # 言葉より前に入った PR

    def test_done_needs_evidence(self):
        row = {'kind': '依頼', 'tasks': [], 'words': []}
        self.assertTrue(cr.finish_error(row, '', {}, lambda p: None))
        self.assertTrue(cr.finish_error(row, '3f2a9c1', {}, lambda p: None))
        self.assertIsNone(cr.finish_error(row, '版 4 を配った', {}, lambda p: None))

    def test_a_new_word_reopens(self):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], [], NOW)
        r['state'] = 'done'
        cr.link(data, r, ['w-b'])
        self.assertEqual(r['state'], 'open')


class CloseFinished(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.from_file = os.path.join(tempfile.mkdtemp(), 'from.json')
        cr.write_json_atomic(self.from_file, {'at': at(50)})
        patcher = mock.patch.object(cr, 'FINISH_FROM_FILE', self.from_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def row(self, tasks, kind='依頼', hours=2):
        data = blank()
        r = cr.new(data, '棚のラベル', kind, ['w-a'], tasks, NOW - hours * 3600)
        r['touched_at'] = at(hours)
        return data, r

    def close(self, tasks, state=None, answers=(), pr=lambda p: {}, **kw):
        data, r = self.row(tasks, **kw)
        cr.close_finished(data, state or {}, list(answers), pr, NOW)
        return r

    def test_closes_with_the_last_task_when_there_is_evidence(self):
        done = {'ledger_done': [{'id': 'L1', 'verified': 'ci の記録', 'closed_at': at(1)}]}
        self.assertEqual(self.close(['ledger:L1'], done)['state'], 'done')
        self.assertEqual(self.close(['pr:#9'], pr=lambda p: {'state': 'merged', 'merged_s': NOW - 600})['state'], 'done')
        stop = [{'question_id': 'a', 'choices': ['やらない'], 'at': at(1)}]
        self.assertEqual(self.close(['item:a'], answers=stop)['state'], 'done')
        self.assertEqual(self.close(['item:a'], answers=[{'question_id': 'a', 'note': 'ありがとう', 'at': at(1)}])['state'], 'open')  # 返しだけは証拠にしない

    def test_a_picked_option_without_go_or_stop_is_unknown(self):
        picked = [{'question_id': 'a', 'choices': ['案 B'], 'at': at(1)}]
        self.assertEqual(self.close(['item:a'], answers=picked)['state'], 'open')
        data, r = self.row(['item:a'])
        self.assertEqual(cr.finish_report(data, {}, picked, lambda p: {})[0]['class'], 'unknown')

    def test_replaced_item_follows_to_the_new_one(self):
        stop = [{'question_id': 'new-item', 'choices': ['いらない'], 'at': at(1)}]
        by_reissue = {'questions': [{'id': 'old'}, {'id': 'new-item', 'reissue_of': ['old']}]}
        self.assertEqual(self.close(['item:old'], by_reissue, stop)['state'], 'done')
        by_note = {'questions': [{'id': 'old', 'closed_note': 'new-item で置き換えた'}, {'id': 'new-item'}]}
        self.assertEqual(self.close(['item:old'], by_note, stop)['state'], 'done')
        go = [{'question_id': 'new-item', 'choices': ['進める'], 'at': at(1)}]
        data, r = self.row(['item:old'])
        self.assertEqual(cr.finish_report(data, by_reissue, go, lambda p: {})[0]['class'], 'remaining')
        self.assertEqual(self.close(['item:old'], by_reissue)['state'], 'open')  # 置き換え先も答え無し

    def test_history_records_quiet_open_and_neglect(self):
        import tempfile
        d = tempfile.mkdtemp()
        with mock.patch.object(cr, 'HISTORY_FILE', os.path.join(d, 'h.jsonl')), mock.patch.object(cr, 'NEGLECT_COUNT_FILE', os.path.join(d, 'n.json')):
            cr.write_json_atomic(cr.NEGLECT_COUNT_FILE, {'n': 4})
            cr.record_quiet_history(['r-1', 'r-2'], 9, NOW)
            cr.record_quiet_history(['r-1'], 9, NOW + 60)  # 1 時間以内は足さない
            rows = [__import__('json').loads(x) for x in open(cr.HISTORY_FILE)]
        self.assertEqual([(x['quiet'], x['open'], x['neglect']) for x in rows], [(2, 9, 4)])

    def test_a_question_or_a_build_side_choice_is_not_a_refusal(self):
        cases = [{'note': 'この札は棚より先に作らないといけないもの？'}, {'choices': ['3 つの棚とも手前で止める (おすすめ)']},
                 {'note': 'その札の枠はいらない'}, {'choices': ['棚の並べ替えは止め、札の数え直しは残す']},
                 {'choices': ['入れない: 新しい棚を待つ']}, {'choices': ['A: 止めずに、係へ伝える']}]
        for c in cases:
            self.assertEqual(self.close(['item:a'], answers=[{'question_id': 'a', 'at': at(1), **c}])['state'], 'open', c)
        self.assertEqual(self.close(['item:a'], answers=[{'question_id': 'a', 'at': at(1), 'choices': ['やらない (おすすめ)']}])['state'], 'done')

    def test_approval_only_is_remaining_and_stays_open(self):
        go = [{'question_id': 'a', 'choices': ['この計画で進める (おすすめ)'], 'at': at(1)}]
        r = self.close(['item:a'], answers=go)
        self.assertEqual(r['state'], 'open')
        data, r = self.row(['item:a'])
        self.assertEqual(cr.finish_report(data, {}, go, lambda p: {})[0]['class'], 'remaining')

    def test_replaced_withdrawn_or_unverified_is_unknown_and_stays_open(self):
        self.assertEqual(self.close(['item:gone'])['state'], 'open')  # 答え無しで閉じた (置き換え・取り下げ)
        self.assertEqual(self.close(['ledger:L1'], {'ledger_done': [{'id': 'L1', 'closed_at': at(1)}]})['state'], 'open')  # verified が無い
        self.assertEqual(self.close(['pr:#9'], pr=lambda p: {'state': 'closed'})['state'], 'open')  # 入らずに閉じた PR

    def test_old_kind_closes_and_question_or_child_only_or_recent_does_not(self):
        done = {'ledger_done': [{'id': 'L1', 'verified': 'x', 'closed_at': at(1)}]}
        self.assertEqual(self.close(['ledger:L1'], done, kind='頼み')['state'], 'done')
        self.assertEqual(self.close(['ledger:L1'], done, kind='質問')['state'], 'open')
        self.assertEqual(self.close(['child:x'])['state'], 'open')
        self.assertEqual(self.close(['ledger:L1'], done, hours=0.1)['state'], 'open')

    def test_evidence_before_the_start_is_left_alone(self):
        data, r = self.row(['ledger:L1'])
        cr.write_json_atomic(self.from_file, {'at': at(0.5)})
        cr.close_finished(data, {'ledger_done': [{'id': 'L1', 'verified': 'x', 'closed_at': at(3)}]}, [], lambda p: {}, NOW)
        self.assertEqual(r['state'], 'open')

    def test_a_new_task_reopens(self):
        r = self.close(['ledger:L1'], {'ledger_done': [{'id': 'L1', 'verified': 'x', 'closed_at': at(1)}]})
        self.assertEqual(r['state'], 'done')


class RemainingTask(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.from_file = os.path.join(tempfile.mkdtemp(), 'from.json')
        cr.write_json_atomic(self.from_file, {'at': at(50)})
        patcher = mock.patch.object(cr, 'FINISH_FROM_FILE', self.from_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_finish_from_is_kept_in_its_own_file(self):
        import json
        cr.write_json_atomic(self.from_file, {})
        first = cr.finish_from(NOW)
        self.assertEqual((cr.finish_from(NOW + 999), json.load(open(self.from_file))['at']), (first, first))

    def test_a_request_with_a_live_worker_gets_no_task_but_a_closed_worker_does(self):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], ['item:a', 'child:x'], NOW - 9000)
        report = [{'id': r['id'], 'class': 'remaining', 'last_s': NOW - 3600, 'what': '', 'basis': []}]
        with mock.patch.object(cr, 'load_config', return_value={'children': {'x': {}}}):
            self.assertEqual(cr.add_remaining_tasks(data, report, NOW, run=lambda a: True), [])
        with mock.patch.object(cr, 'load_config', return_value={'children': {}}):
            self.assertEqual(cr.add_remaining_tasks(data, report, NOW, run=lambda a: True), [f"remain-{r['id']}"])

    def test_one_task_is_made_once_for_a_new_remaining_request(self):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], ['item:a'], NOW - 9000)
        report = [{'id': r['id'], 'class': 'remaining', 'last_s': NOW - 3600, 'what': '', 'basis': []}]
        calls = []
        self.assertEqual(cr.add_remaining_tasks(data, report, NOW, run=lambda a: calls.append(a) or True), [f"remain-{r['id']}"])
        self.assertEqual(cr.add_remaining_tasks(data, report, NOW, run=lambda a: calls.append(a) or True), [])
        self.assertIn('--request', calls[0])
        report[0]['last_s'] = NOW - 99 * 3600  # 今ある分 (finish_from より前) には作らない
        self.assertIn(f"ledger:remain-{r['id']}", cr._shape(data)['rows'][0]['tasks'])  # requests.json に残る形 (_shape が未知のキーを落とす)
        r['tasks'].remove(f"ledger:remain-{r['id']}")
        self.assertEqual(cr.add_remaining_tasks(data, report, NOW, run=lambda a: True), [])


class StalledTwice(unittest.TestCase):
    def test_args_tie_the_request_and_never_empty(self):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], [], NOW)
        a = cr.stall_task_args(r, '25 時間動いていない')
        self.assertEqual((a[a.index('--request') + 1], a[a.index('--id') + 1]), (r['id'], f"stall-{r['id']}"))


class QueueWait(unittest.TestCase):
    ANSWERS = [{'at': at(40 if i == 100 else 5 if i == 101 else 1)} for i in range(200)]  # 番号 100 は 40 時間前・101 は 5 時間前・ほかは 1 時間前

    def setUp(self):
        import tempfile
        self.order = os.path.join(tempfile.mkdtemp(), 'order.json')
        patcher = mock.patch.object(cr, 'ORDER_FILE', self.order)
        patcher.start()
        self.addCleanup(patcher.stop)

    def split(self, rows, tasks=('pr:#123', 'child:x'), pr_state='open', state=None, prs=None):
        import json
        with open(self.order, 'w') as f:
            json.dump({'rows': rows}, f)
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], list(tasks), NOW - 99 * 3600)
        out = cr.quiet_split([(r, '', '13 時間動いていない')], data, state or {}, NOW, lambda p: {'state': (prs or {}).get(p, pr_state)}, self.ANSWERS)
        return r, out

    def test_approved_wait_is_counted_apart_with_the_approval_time(self):
        r, out = self.split([{'pr': '123', 'state': 'wait', 'note': '承認済み (101、abc1234)'}])
        self.assertEqual((out['ids'], out['queue']), ([], [r['id']]))
        self.assertEqual(out['queue_wait'], {'n': 1, 'oldest_h': 5.0})  # 待ち始めは聞いた時刻でなく、承認の答えの時刻

    def test_pr_numbers_in_the_note_are_not_answers(self):
        """note の中の、ほかの PR の番号を本人の答えの番号と読み、待ちの時間が何百時間にもなっていた"""
        old = [{'at': at(800)}] * 101 + self.ANSWERS[101:]  # 100 番までは、ずっと前の別の答え
        for note, hours in (('101 で承認済み (abc1234 と、#100・#99 への合わせ)。#98 の後', 5.0), ('承認済み (101、#100 への合わせ)', 5.0),
                            ('承認済み (#100 への合わせ)', 0), ('#100 で承認済み', 0)):
            with mock.patch.object(self, 'ANSWERS', old):
                _, out = self.split([{'pr': '123', 'state': 'wait', 'note': note}])
            self.assertEqual(out['queue_wait']['oldest_h'], hours, note)

    def test_wait_without_a_found_approval_stays_neglect(self):
        for rows in ([{'pr': '123', 'state': 'wait'}],  # 順番を並べただけで、承認の note が無い
                     [{'pr': '123', 'state': 'wait', 'note': '承認済み (9999)'}],  # 答えが見つからない
                     [{'pr': '123', 'state': 'wait', 'note': 'ci-local 済み', 'asked_at': at(2)}]):  # 聞いた時刻は承認の時刻でない
            r, out = self.split(rows)
            self.assertEqual(out['ids'], [r['id']], rows)
            self.assertEqual(out['queue_wait']['n'], 0)

    def test_a_number_inside_a_name_is_not_an_answer_number(self):
        r, out = self.split([{'pr': '123', 'state': 'wait', 'note': '承認済み (merge-123、abc1234)'}])  # 「merge-123」の数は答えの番号でない
        self.assertEqual(out['ids'], [r['id']])

    def test_re_ask_conflict_failure_or_not_in_the_table_stays_neglect(self):
        for rows in ([{'pr': '123', 'state': 'ask', 'note': '承認済み (101)'}], [{'pr': '123', 'state': 'wait', 'note': '承認済み (101)。衝突を解いた後に聞き直す'}],
                     [{'pr': '123', 'state': 'wait', 'note': '承認済み (101)。CI の失敗を直す'}], [{'pr': '999', 'state': 'wait', 'note': '承認済み (101)'}]):
            r, out = self.split(rows)
            self.assertEqual(out['ids'], [r['id']], rows)

    def test_wait_over_a_day_after_the_approval_returns_to_neglect(self):
        r, out = self.split([{'pr': '123', 'state': 'wait', 'note': '承認済み (100)'}])  # 承認は 40 時間前
        self.assertEqual(out['ids'], [r['id']])
        self.assertEqual(out['queue_wait'], {'n': 1, 'oldest_h': 40.0})  # 順番待ちの数と長さには残る

    def test_a_merged_pr_or_no_pr_is_not_a_queue_wait(self):
        r, out = self.split([{'pr': '123', 'state': 'wait', 'note': '承認済み (101)'}], pr_state='merged')
        self.assertEqual(out['ids'], [r['id']])
        r, out = self.split([{'pr': '123', 'state': 'wait', 'note': '承認済み (101)'}], tasks=('child:x',))
        self.assertEqual(out['ids'], [r['id']])

    def where(self, rows, **kw):
        r, out = self.split(rows, **kw)
        return next(k for k in ('ids', 'owner', 'event', 'queue') if r['id'] in out[k])

    def test_waiting_for_an_earlier_pr_is_a_queue_wait_before_the_approval(self):
        first = {'pr': '124', 'state': 'ask'}
        for state in ('ask', 'go', 'wait'):
            self.assertEqual(self.where([first, {'pr': '123', 'state': state, 'after': '124'}]), 'queue', state)
        _, out = self.split([first, {'pr': '123', 'state': 'ask', 'after': '124', 'asked_at': at(3)}])
        self.assertEqual(out['queue_wait'], {'n': 1, 'oldest_h': 0})  # 待ち始めは分からないので、長さには入れない

    def test_only_an_open_earlier_pr_in_the_after_column_counts(self):
        first, mine = {'pr': '124', 'state': 'ask'}, {'pr': '123', 'state': 'ask', 'after': '124'}
        self.assertEqual(self.where([first, {'pr': '123', 'state': 'ask', 'note': '#124 の後'}]), 'ids')  # 文に書いただけ・表で下にあるだけ
        for gone in ('merged', 'closed', None):  # 入った・取り下げた・読めない
            self.assertEqual(self.where([first, mine], prs={'#124': gone}), 'ids', gone)
        self.assertEqual(self.where([mine]), 'ids')  # 先の PR が表に無い
        for state in ('done', 'hold'):
            self.assertEqual(self.where([{**first, 'state': state}, mine]), 'ids', state)
        self.assertEqual(self.where([{**first, 'after': '123'}, mine]), 'ids')  # 互いに待ち合うと、だれも進まない
        self.assertEqual(self.where([first, mine], tasks=('pr:tool#123', 'child:x')), 'ids')  # 番号が同じでも、別の所の PR

    def test_a_pr_asked_on_the_list_is_an_owner_wait_only_while_it_is_shown(self):
        ask = {'id': 'shelf-ask', 'pr': '123', 'published_at': at(2)}
        self.assertEqual(self.where([], state={'todo': [ask]}), 'owner')
        for kind in ('todo_waiting', 'todo_drafts', 'questions'):  # 本人に見えない待ち・下書き・取り下げたか答えの済んだ物
            self.assertEqual(self.where([], state={kind: [ask]}), 'ids', kind)
            self.assertEqual(self.where([], state={kind: [ask]}, tasks=('item:shelf-ask', 'child:x')), 'ids', kind)
        self.assertEqual(self.where([], state={'todo': [{**ask, 'pr': '125'}]}), 'ids')
        with mock.patch.object(self, 'ANSWERS', [{'question_id': 'shelf-ask', 'at': at(1)}]):
            self.assertEqual(self.where([], state={'todo': [ask]}), 'ids')  # 答えが届いた後は、担当の番

    def test_a_ticket_tied_to_the_open_task_is_an_owner_wait_only_while_it_is_shown(self):
        led = {'a': [{'id': 'L1'}, {'id': 'L2'}]}
        go = lambda ask, kind='todo': self.where([], state={'ledger': led, kind: [{'id': 'shelf-ask', 'published_at': at(2), **ask}]}, tasks=['ledger:L1'])  # noqa: E731
        for field in ('task', 'ledger_row'):
            self.assertEqual((go({field: 'L1'}), go({field: 'L2'})), ('owner', 'ids'), field)
            for kind in ('todo_waiting', 'todo_drafts', 'questions'):
                self.assertEqual(go({field: 'L1'}, kind), 'ids', kind)
            with mock.patch.object(self, 'ANSWERS', [{'question_id': 'shelf-ask', 'at': at(1)}]):
                self.assertEqual(go({field: 'L1'}), 'ids')  # 答えが届いた後は、担当の番
        self.assertEqual(go({'task': 'L1', 'child': 'L1'}), 'ids')  # task の欄に担当の名前が入ったチケットは、タスクに結ばれていない
        self.assertEqual(go({}), 'ids')

    def test_one_shown_pr_is_enough_for_the_owner_but_every_pr_must_wait_in_the_queue(self):
        led = {'a': [{'id': 'L1', 'pr': '#123'}, {'id': 'L2', 'pr': '#125'}, {'id': 'L3'}]}
        rows = [{'pr': '124', 'state': 'ask'}, {'pr': '125', 'state': 'ask', 'after': '124'}]
        go = lambda tasks, todo=(): self.where(rows, state={'ledger': led, 'todo': list(todo)}, tasks=[f'ledger:{t}' for t in tasks])  # noqa: E731
        ask = {'id': 'shelf-ask', 'pr': '123', 'published_at': at(2)}
        self.assertEqual((go(['L1', 'L2', 'L3'], [ask]), go(['L2', 'L3'], [ask])), ('owner', 'queue'))
        self.assertEqual((go(['L1', 'L2']), go(['L3'], [ask])), ('ids', 'ids'))  # 待っていない PR が残る・PR が無い


class StillOpen(unittest.TestCase):
    def test_closed_and_held_requests_leave_the_last_notice(self):
        data = {'rows': [{'id': 'r-1', 'state': 'done'}, {'id': 'r-10', 'state': 'open'}, {'id': 'r-2', 'state': 'hold'}]}
        self.assertEqual(cr.still_open(['r-1 a: x', 'r-10 b: y', 'r-2 c: z', 'r-9 d: w'], data), ['r-10 b: y', 'r-9 d: w'])


class Notices(unittest.TestCase):
    def test_unsorted_and_stalled_go_to_the_coordinator_once(self):
        data = blank()
        r = cr.new(data, '棚のラベル', '依頼', ['w-a'], [], NOW - 9000)
        got = lambda now: (data, [{'id': 'w-b', 'text': '別のラベル'}], [(r, '', 'タスクが 1 つも無い')])  # noqa: E731
        notified = {}
        with mock.patch.object(sync_live, 'write_json_atomic'), mock.patch.object(sync_notices._sync_live, 'write_json_atomic'):
            first = sync_notices.request_notifications(notified, NOW, refresh=got, state={})
            self.assertEqual([s.split(' ')[0] for s, _ in first], ['REQUEST-UNSORTED', 'REQUEST-STALLED'])
            self.assertEqual(sync_notices.request_notifications(notified, NOW + 7200, refresh=got, state={}), [])

    def test_the_second_stalled_notice_becomes_a_task_once_per_request_and_capped(self):
        data = blank()
        rows = [cr.new(data, f'棚のラベル {k}', '依頼', [f'w-{k}'], [], NOW - 9000) for k in range(8)]
        got = lambda now: (data, [], [(r, '', 'タスクが 1 つも無い') for r in rows] + [(rows[0], 'L9', 'x')])  # noqa: E731
        notified, made = {}, []
        with mock.patch.object(sync_live, 'write_json_atomic'), mock.patch.object(sync_notices._sync_live, 'write_json_atomic'), \
                mock.patch.object(cr, '_run_coord', side_effect=lambda a: made.append(a) or True):
            counts = []
            for k in range(4):
                sync_notices.request_notifications(notified, NOW + k * 13 * 3600, refresh=got, state={})
                counts.append(len(made))
        self.assertEqual(counts[0], 0)  # 1 回目は通知だけ
        self.assertEqual(counts[1], 5)  # 2 回目は上限 5 件
        self.assertEqual(counts[3], 8)  # 残りも後の回で。同じ依頼に 2 回は足さない (止まっている所が 2 つの依頼も 1 回)
        self.assertEqual(len({a[a.index('--id') + 1] for a in made}), 8)


class OwnerSaid(unittest.TestCase):
    """保留・止めるの本人の原文を、発言の記録で確認する。句読点の違いと、まだ集めていない発言で止めない"""
    WORDS = [{'text': '> ラベルはやめました。\n\nラベルの件は止めて, 保留'}]

    def test_punctuation_and_space_do_not_matter(self):
        for q in ('ラベルの件は止めて, 保留', 'ラベルの件は止めて、保留', 'ラベルの件は止めて 保留', '「ラベルの件は止めて、保留」'):
            self.assertTrue(cr.owner_said(q, self.WORDS), q)
        self.assertFalse(cr.owner_said('ラベルの件は進めて、保留', self.WORDS))
        self.assertFalse(cr.owner_said('保留', self.WORDS))  # 短すぎる文では確認したことにしない

    def test_collects_again_when_not_yet_recorded(self):
        rows = [[], self.WORDS]
        with mock.patch.object(ow, 'read_rows', side_effect=lambda: rows[0]), \
                mock.patch.object(ow, 'collect', side_effect=lambda: rows.pop(0)) as collect:
            self.assertTrue(cr.owner_said('ラベルの件は止めて、保留'))
        collect.assert_called_once()


if __name__ == '__main__':
    unittest.main()
