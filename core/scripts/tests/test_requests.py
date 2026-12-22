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
