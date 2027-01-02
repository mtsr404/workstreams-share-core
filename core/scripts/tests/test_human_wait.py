"""答えを待つ画面で動けなくなった担当を、窓口へ通知する監視 (coord_human_wait) を見る"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_human_wait as hw  # noqa: E402
import sync_live  # noqa: E402

T0 = 1428370000.0
CONFIG = {'children': {'worker-a': 'sess-a', 'worker-b': 'sess-b'}}


class Wait(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dash, self.sent, self.ok = t.name, [], True
        self.state = {'sess-a': self.st('waiting'), 'sess-b': self.st('done')}
        for p in (mock.patch.object(hw.agent, 'ask_ui_tool', return_value='PickOne'),
                  mock.patch.object(hw.layers, 'value', side_effect=lambda k, d=None: [{'name': '本体の確認', 'pattern': 'engine check', 'how': '引き継ぐ'}] if k == 'human_wait_kinds' else d)):
            p.start()
            self.addCleanup(p.stop)

    def st(self, state, since=T0, tool=None):
        return {'state': state, 'since_ms': since * 1000, 'tool': tool, 'tool_input': ''}

    def run_at(self, minutes, text='engine check: 続けるか', states=None):
        def notify(subject, body):
            self.sent.append((subject, body))
            return self.ok
        with contextlib.redirect_stdout(io.StringIO()):
            return hw.check(CONFIG, self.dash, T0 + minutes * 60, notify, states or (lambda: self.state), lambda sid: text)

    def log(self):
        with open(os.path.join(self.dash, hw.LOG), encoding='utf-8') as f:
            return [json.loads(x) for x in f]

    def test_told_after_two_minutes_with_what_and_how(self):
        self.assertEqual(self.run_at(1), [])
        self.assertEqual(self.run_at(2), ['worker-a'])
        subject, body = self.sent[0]
        self.assertEqual(subject, 'HUMAN-WAIT worker-a')
        for x in ('2 分', 'engine check: 続けるか', '本体の確認', '引き継ぐ'):
            self.assertIn(x, body)
        self.assertIn(hw.SUBJECT, sync_live.urgent_subjects())

    def test_told_again_every_half_hour_until_cleared(self):
        for m in (2, 3, 31):
            self.run_at(m)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.run_at(32), ['worker-a'])
        self.state['sess-a'] = self.st('working', T0 + 33 * 60)
        self.run_at(34)
        self.assertEqual(self.run_at(70), [])
        self.assertEqual([(r['op'], r.get('minutes')) for r in self.log()], [('told', 2), ('told', 32), ('cleared', 34)])

    def test_any_unknown_state_counts_as_waiting(self):
        for s in ('blocked', 'waiting', 'permission', 'some-new-dialog'):
            self.assertTrue(hw.waiting(s), s)
        for s in ('working', 'done', '', None):
            self.assertFalse(hw.waiting(s), s)

    def test_a_second_screen_is_told_by_itself(self):
        self.run_at(2)
        self.state['sess-a'] = self.st('waiting', T0 + 5 * 60)
        self.assertEqual(self.run_at(6), [])
        self.assertEqual(self.run_at(7), ['worker-a'])

    def test_kinds_only_choose_the_advice(self):
        self.assertIn('選択肢', hw.kind_of('PickOne', '')[0])
        self.assertIn('許可', hw.kind_of('Shell', '')[0])
        self.assertIn('分からない', hw.kind_of(None, '')[0])
        with mock.patch.object(hw, '_text', return_value=''):
            self.assertEqual(self.run_at(2), ['worker-a'])
        self.assertIn('読めなかった', self.sent[0][1])

    def test_unread_five_times_is_told_once(self):
        self.state['sess-b'] = self.st(None)
        self.state['sess-a'] = self.st('done')
        for m in range(8):
            self.run_at(m)
        self.assertEqual(len(self.sent), 1)
        self.assertIn('worker-b', self.sent[0][1])
        self.state['sess-b'] = self.st('done')
        self.run_at(9)

        def broken():
            raise RuntimeError('no runtime')
        for m in range(10, 16):
            self.run_at(m, states=broken)
        self.assertEqual(len(self.sent), 2)
        self.assertIn('worker-a worker-b', self.sent[1][1])

    def test_an_unread_round_does_not_clear_a_wait(self):
        self.run_at(2)
        keep, self.state['sess-a'] = self.state['sess-a'], self.st(None)
        self.run_at(3)
        self.state['sess-a'] = keep
        self.assertEqual(self.run_at(4), [])

    def test_failed_send_is_tried_again(self):
        self.ok = False
        self.assertEqual(self.run_at(2), [])
        self.ok = True
        self.assertEqual(self.run_at(3), ['worker-a'])


if __name__ == '__main__':
    unittest.main()
