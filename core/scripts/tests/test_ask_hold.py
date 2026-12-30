"""担当の質問が届いたら「まだ答えではない」とすぐ 1 通返す (coord_child_msgs.hold_asks)。
返した後も質問は窓口の答えていない質問に残り、実行環境が窓口の名前で自動で出す文も答えと数えない"""
import calendar
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_child_msgs as cm  # noqa: E402
import coord_common  # noqa: E402
import coord_flow  # noqa: E402
import coord_route  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402
import sync_notices as sn  # noqa: E402

NOW = calendar.timegm(time.strptime('2015-04-08T15:00:00', '%Y-%m-%dT%H:%M:%S'))
AUTO = '自分で決めてよい、と実行環境が自動で出す文'
CONFIG = {'run_id': 'r1', 'children': {'child-a': 'sid-a', 'rev-a': 'sid-r'}, 'auditor': 'rev-a'}


def iso(seconds_ago):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(NOW - seconds_ago))


def ask(id_='q-1', ago=5, body='この図を外部のサイトに公開してよいか', frm='sess:sid-a', **more):
    return {'id': id_, 'type': 'question', 'from_handle': frm, 'to_handle': runtime.run_handle('r1'), 'subject': '地図の図', 'body': body, 'created_at': iso(ago), **more}


def back(body, to='sess:sid-a', thread='q-1'):
    return {'id': 'a-1', 'type': 'status', 'from_handle': 'sess:coord', 'to_handle': to, 'thread_id': thread, 'body': body, 'created_at': iso(1)}


class Hold(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dash, self.sent, self.ok = d.name, [], True
        p = mock.patch.object(runtime, 'not_answer_prefixes', lambda: (AUTO,))
        p.start()
        self.addCleanup(p.stop)
        self.far = True
        p = mock.patch.object(runtime, 'auto_answers', lambda cfg, m: self.far)
        p.start()
        self.addCleanup(p.stop)

    def hold(self, messages, now=NOW, read=None, on_send=None):
        """read は送る直前の読み直し (無ければ messages のまま)"""
        def send(cfg, m, body, sender=None):
            self.sent.append((m['id'], body, sender))
            if on_send:
                on_send(m)
            return self.ok, '断られた'
        return cm.hold_asks(messages, CONFIG, now, own='sess:coord', send=send, dash=self.dash, read=read or (lambda: (messages, None)))

    def holds(self):
        return coord_common.read_json(os.path.join(self.dash, cm.ASK_HOLDS_FILE), {})

    def test_one_hold_per_question_in_the_coordinators_name(self):
        self.assertEqual(self.hold([ask()]), 1)
        self.assertEqual(self.hold([ask()], NOW + 20), 0)
        self.assertEqual(self.sent, [('q-1', cm.ASK_HOLD_TEXT, 'sess:coord')])
        self.assertIn('許可でもありません', cm.ASK_HOLD_TEXT)
        self.assertIn('この件に関わらない作業を進めてよい', cm.ASK_HOLD_TEXT)
        self.assertIn('自動の連絡が届いても、答えではありません', cm.ASK_HOLD_TEXT)

    def test_only_where_the_runtime_sends_the_automatic_text(self):
        self.far = False
        self.assertEqual(self.hold([ask()]), 0)
        self.assertEqual(self.sent, [])
        self.assertFalse(os.path.exists(os.path.join(self.dash, cm.ASK_HOLDS_FILE)))

    def test_questions_that_are_not_held(self):
        for name, m in (('言葉が無い', ask(body='凡例の元の表はどこにあるか')), ('古い', ask(ago=cm.ASK_HOLD_WINDOW_S + 1)),
                        ('通知', {**ask(), 'type': 'status'}), ('ほかの窓口宛て', {**ask(), 'to_handle': runtime.run_handle('r2')}),
                        ('窓口自身', ask(frm='sess:coord')), ('監査役', ask(frm=runtime.session_handle('sid-r')))):
            with self.subTest(name):
                self.assertEqual(self.hold([m]), 0)
        self.assertEqual(self.sent, [])

    def test_words_that_need_a_real_answer(self):
        for body in ('有料の測定を 3 回流す', '費用は 200 円', '古い表を消してよいですか', '本番の値を読む', '外部のサイトに書き込む', '承認を取り直す', '統合の枝をマージする'):
            with self.subTest(body):
                self.assertTrue(cm.wants_hold({'body': body}))
        for body in ('下書きの PR を push する', 'commit を分ける', 'この形で進めてよいか', '案 1 でいいですか', '外部の部品の説明を読んだ'):
            with self.subTest(body):
                self.assertFalse(cm.wants_hold({'body': body}))
        with mock.patch.object(cm.layers, 'value_lists', lambda k: ['検証の棚'] if k == 'ask_hold_words' else []):
            self.assertTrue(cm.wants_hold({'subject': '検証の棚に入れる'}))
        self.assertFalse(cm.wants_hold({'subject': '検証の棚に入れる'}))

    def test_a_real_answer_already_given_is_not_followed_by_a_hold(self):
        self.assertEqual(self.hold([ask(), back('公開してよい')]), 0)

    def test_an_answer_that_lands_after_the_first_read_stops_the_hold(self):
        for name, latest in (('返事が一覧に載る', [ask(), back('公開してよい')]), ('質問の行だけが答え済みになる (別の機械の担当)', [ask(answered=True)])):
            with self.subTest(name):
                self.assertEqual(self.hold([ask()], read=lambda: (latest, None)), 0)  # noqa: B023
        self.assertEqual((self.sent, self.holds()), ([], {}))

    def test_a_question_marked_done_after_the_first_read_stops_the_hold(self):
        def read():
            cm.mark_child_asks(['q-1'], 'done', note='始めてよいと返した', dash=self.dash)
            return [ask()], None
        self.assertEqual(self.hold([ask()], read=read), 0)
        self.assertEqual((self.sent, self.holds()), ([], {}))

    def test_records_that_are_not_the_coordinators_answer_do_not_stop_the_hold(self):
        for i, via in enumerate(('route', 'superseded')):
            cm.mark_child_asks([f'q-{i}'], via, dash=self.dash)
            self.assertEqual(self.hold([ask(f'q-{i}')]), 1, via)

    def test_an_answer_that_lands_while_another_question_is_held(self):
        two = [ask(), ask('q-2')]
        self.assertEqual(self.hold(two, on_send=lambda m: cm.mark_child_asks(['q-2'], 'send', dash=self.dash)), 1)
        self.assertEqual([i for i, *_ in self.sent], ['q-1'])

    def test_an_answer_after_the_hold_comes_second(self):
        self.assertEqual(self.hold([ask()], on_send=lambda m: cm.mark_child_asks(['q-1'], 'done', dash=self.dash)), 1)
        self.assertEqual(self.hold([ask(answered=True)], NOW + 20), 0)
        self.assertEqual(len(self.sent), 1)

    def test_a_failed_second_read_waits_for_the_next_round(self):
        for latest in ((None, 'TimeoutExpired'), ([], None)):
            self.assertEqual(self.hold([ask()], read=lambda: latest), 0)  # noqa: B023
        self.assertEqual((self.sent, self.holds()), ([], {}))
        self.assertEqual(self.hold([ask()], NOW + 20), 1)

    def test_the_second_read_happens_only_when_a_hold_is_due(self):
        reads = []
        self.hold([ask(body='凡例の元の表はどこにあるか')], read=lambda: reads.append(1) or ([], None))
        self.assertEqual(reads, [])

    def test_answered_question_is_not_closed_by_the_flag_alone(self):
        self.assertEqual([r['id'] for r in coord_common.open_child_asks([ask(answered=True)], 'r1', {}, {}, NOW, due_s=0)], ['q-1'])

    def test_a_failed_hold_is_tried_again_up_to_the_limit(self):
        self.ok = False
        for i in range(cm.ASK_HOLD_TRIES + 2):
            self.assertEqual(self.hold([ask()], NOW + i), 0)
        self.assertEqual(len(self.sent), cm.ASK_HOLD_TRIES)

    def test_held_question_stays_open_until_a_real_answer(self):
        rows = lambda *ms: [r['id'] for r in coord_common.open_child_asks(list(ms), 'r1', {}, {}, NOW, due_s=0)]  # noqa: E731
        q = ask()
        self.assertEqual(rows(q, back(cm.ASK_HOLD_TEXT)), ['q-1'])
        self.assertEqual(rows(q, back(AUTO + '。続き')), ['q-1'])
        self.assertEqual(rows(q, back(cm.ASK_HOLD_TEXT), back('公開してよい')), [])

    def test_held_question_is_in_the_overdue_list_after_the_usual_wait(self):
        rows = lambda ago, *ms: [r['id'] for r in coord_common.open_child_asks([ask(ago=ago), *ms], 'r1', {}, {}, NOW)]  # noqa: E731
        late, held = cm.CHILD_ASK_DUE_S + 60, (back(cm.ASK_HOLD_TEXT), back(AUTO))
        self.assertEqual(rows(late, *held), ['q-1'])
        self.assertEqual(rows(cm.CHILD_ASK_DUE_S - 60, *held), [])
        self.assertEqual(rows(late, *held, back('公開してよい')), [])

    def test_routing_does_not_take_a_hold_for_the_coordinators_answer(self):
        replied = lambda *ms: coord_route.coordinator_replied('q-1', list(ms), {})  # noqa: E731
        self.assertEqual(replied(ask(), back(cm.ASK_HOLD_TEXT)), '')
        self.assertEqual(replied(ask(), back(AUTO)), '')
        self.assertIn('まだ出さない', replied(ask(), back(cm.ASK_HOLD_TEXT), back('まだ出さない')))

    def test_no_automatic_text_without_a_runtime_adapter(self):
        with mock.patch.object(runtime, 'not_answer_prefixes', lambda: ()):
            self.assertFalse(cm.not_an_answer(back(AUTO)))
            self.assertFalse(cm.not_an_answer(back('')))


class Intake(unittest.TestCase):
    def setUp(self):
        self.order = []
        for target, name, value in ((sync_live, 'load_config', lambda: {**CONFIG, 'route': 'live'}), (sn, 'child_handles', lambda c: {}),
                                    (coord_flow, 'coordinator_handle', lambda run: 'sess:coord'),
                                    (coord_flow, 'record_inbox', lambda ms, *a, **k: self.order.append('record') or [m['id'] for m in ms]),
                                    (sn, '_shadow_routes', lambda n, now: self.order.append('route'))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_hold_goes_out_before_the_slow_routing(self):
        with mock.patch.object(cm, 'hold_asks', lambda ms, *a, **k: self.order.append('hold')):
            sync_live.intake_inbox(set(), lambda *a: ([ask()], None), NOW)
        self.assertEqual(self.order, ['hold', 'record', 'route'])

    def test_the_second_read_uses_the_same_inbox(self):
        reads, got = [], []
        with mock.patch.object(cm, 'hold_asks', lambda ms, *a, read=None, **k: got.append(read())):
            sync_live.intake_inbox(set(), lambda *a: reads.append(a) or ([ask()], None), NOW)
        self.assertEqual(got, [([ask()], None)])
        self.assertEqual((len(reads), reads[0]), (2, reads[1]))

    def test_failing_hold_does_not_stop_the_intake(self):
        with mock.patch.object(cm, 'hold_asks', side_effect=OSError('x')), mock.patch('builtins.print'):
            self.assertEqual(sync_live.intake_inbox(set(), lambda *a: ([ask()], None), NOW), 1)
        self.assertEqual(self.order, ['record', 'route'])


if __name__ == '__main__':
    unittest.main()
