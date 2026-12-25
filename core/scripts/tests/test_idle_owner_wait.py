"""CHILD-IDLE-DUE と、開いたチケットを待つカード (waits_on_open_owner_item)・先の時刻を待つカード (waits_until_card_time)・待ちを書いていないカードの書き換え (mark_idle_cards_waiting)"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live as sl  # noqa: E402

STATE = {'children': [{'key': 'a', 'stage': '答え待ち', 'now': 'item-x の答えを待っている'},
                      {'key': 'b', 'stage': '着手', 'now': '調査している'},
                      {'key': 'c', 'stage': '待ち', 'now': ''}],
         'todo': [{'id': 'item-x', 'status': 'open', 'child': 'a'}, {'id': 'item-y', 'status': 'open', 'child': 'b'}]}
STATES = {k: {'state': '手が空いて待っている', 'since_s': 1, 'text': 't'} for k in ('a', 'b', 'c')}


class IdleOwnerWait(unittest.TestCase):
    def test_owner_waiting_child_skipped(self):
        r = sl.child_idle_notification(STATES, [], {}, 3600, state=STATE)
        self.assertNotIn('a (', r[1])

    def test_stale_card_still_reported(self):
        r = sl.child_idle_notification(STATES, [], {}, 3600, state=STATE)
        self.assertIn('b (', r[1])

    def test_no_open_item_still_reported(self):
        r = sl.child_idle_notification(STATES, [], {}, 3600, state=STATE)
        self.assertIn('c (', r[1])

    def test_without_state_unchanged(self):
        r = sl.child_idle_notification(STATES, [], {}, 3600)
        self.assertIn('a (', r[1])


class IdleWaitsUntilTime(unittest.TestCase):
    """カードに書いた先の時刻を待つ担当には、その時刻まで通知しない"""
    NOW = time.mktime((2001, 3, 4, 12, 30, 0, 0, 0, -1))

    def due(self, stage, now_s=None):
        now_s = now_s or self.NOW
        return sl.child_idle_notification({'k': {'state': '手が空いて待っている', 'since_s': now_s - 2000, 'text': 't'}}, [], {}, now_s,
                                          state={'children': [{'key': 'k', 'stage': stage}]})

    def test_time_still_ahead_is_skipped(self):
        self.assertIsNone(self.due('待ち: 03/04 14:30 の確認'))

    def test_reported_after_the_time(self):
        self.assertIsNotNone(self.due('待ち: 3/4 14:30 の確認', self.NOW + 3 * 3600))

    def test_date_only_or_not_waiting_is_reported(self):
        self.assertIsNotNone(self.due('待ち: 3/6 のリリース'))
        self.assertIsNotNone(self.due('実装 (3/4 14:30 まで)'))


    def test_waiting_line_in_the_last_text_is_skipped_until_its_time(self):
        """カードの段階に待ちと時刻が無くても、最後の本文の「waiting: 時刻 <月/日 時:分>」が先なら通知しない
        (先の時刻まで待つと書いたのに、段階が「測りの期間 (<日付> まで)」で 30 分ごとに鳴り直した)"""
        def due(text, now_s):
            return sl.child_idle_notification({'k': {'state': '手が空いて待っている', 'since_s': now_s - 2000, 'text': text}}, [], {}, now_s,
                                              state={'children': [{'key': 'k', 'stage': '測りの期間 (3/11 まで)'}]})
        text = '判定の記録がたまるのを待つ。\nwaiting: 時刻 3/11 10:00 (1 週分の判定がたまる時刻)'
        self.assertIsNone(due(text, self.NOW))
        self.assertIsNotNone(due(text, self.NOW + 8 * 86400))
        self.assertIsNotNone(due('判定の記録がたまるのを待つ。', self.NOW))

    def test_card_wait_until_field_is_skipped_until_its_time(self):
        def due(now_s):
            return sl.child_idle_notification({'k': {'state': '手が空いて待っている', 'since_s': now_s - 2000, 'text': 't'}}, [], {}, now_s,
                                              state={'children': [{'key': 'k', 'stage': '測りの期間', 'wait_until': '2001-03-11 10:00 判定がたまる'}]})
        self.assertIsNone(due(self.NOW))
        self.assertIsNotNone(due(self.NOW + 8 * 86400))

class MarkIdleCardsWaiting(unittest.TestCase):
    """自分のチケットの答えを待つだけになった担当のカードを、窓口のスクリプトが「待ち」に書き換える"""
    def run_mark(self, cards, todo, states):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'state.json')
            json.dump({'children': cards, 'todo': todo}, open(p, 'w'))
            done = sl.mark_idle_cards_waiting(states, 0, state_path=p)
            return done, {c['key']: (c['stage'], c.get('phase')) for c in json.load(open(p))['children']}

    def test_idle_child_with_own_open_item_is_marked(self):
        done, cards = self.run_mark([{'key': 'a', 'stage': 'PR', 'phase': 'working'}], [{'id': 'x-1', 'status': 'open', 'child': 'a'}],
                                    {'a': {'state': '手が空いて待っている'}})
        self.assertEqual(done, ['a'])
        self.assertTrue(cards['a'][0].startswith('待ち: チケット x-1 の本人の答え'))
        self.assertEqual(cards['a'][1], 'human_waiting')
        r = sl.child_idle_notification({'a': {'state': '手が空いて待っている', 'since_s': 1, 'text': 't'}}, [], {}, 3600,
                                       state={'children': [{'key': 'a', 'stage': cards['a'][0]}], 'todo': [{'id': 'x-1', 'status': 'open', 'child': 'a'}]})
        self.assertIsNone(r)

    def test_working_or_itemless_or_already_waiting_is_left(self):
        cards = [{'key': 'w', 'stage': '実装'}, {'key': 'n', 'stage': '実装'}, {'key': 'y', 'stage': '待ち: x-2 の答え'}]
        todo = [{'id': 'x-1', 'status': 'open', 'child': 'w'}, {'id': 'x-2', 'status': 'open', 'child': 'y'}, {'id': 'x-3', 'status': 'closed', 'child': 'n'}]
        states = {'w': {'state': '作業中'}, 'n': {'state': '手が空いて待っている'}, 'y': {'state': '手が空いて待っている'}}
        done, out = self.run_mark(cards, todo, states)
        self.assertEqual(done, [])
        self.assertEqual(out['w'][0], '実装')

    def test_mark_is_taken_off_when_its_items_left_the_list(self):
        """自分で書いた待ちは、チケットが一覧から無くなったら外す (作業中の担当のカードも)。担当が書いた段階と、まだ開いているチケットの待ちは触らない"""
        idle = {'a': {'state': '手が空いて待っている'}}
        _, cards = self.run_mark([{'key': 'a', 'stage': 'PR'}], [{'id': i, 'status': 'open', 'child': 'a'} for i in ('x-1', 'x-2')], idle)
        card = {'key': 'a', 'stage': cards['a'][0], 'phase': cards['a'][1]}
        self.assertEqual(self.run_mark([card], [{'id': 'x-2', 'status': 'open', 'child': 'a'}], {})[0], [])
        done, out = self.run_mark([card, {'key': 'b', 'stage': '待ち: チケット x-1 の本人の答え'}], [], {'a': {'state': '作業中'}})
        self.assertEqual((done, out['a'][1], out['b'][0]), (['a'], 'working', '待ち: チケット x-1 の本人の答え'))
        self.assertNotIn('待ち', out['a'][0])
        self.assertEqual(self.run_mark([{**card, 'stage': out['a'][0]}], [], {})[0], [])  # 2 回は書き換えない
        _, out = self.run_mark([card], [{'id': 'x-3', 'status': 'open', 'child': 'a'}], idle)  # 次のチケットを待つなら、その待ちになる
        self.assertTrue(out['a'][0].startswith('待ち: チケット x-3 の本人の答え'))


if __name__ == '__main__':
    unittest.main()
