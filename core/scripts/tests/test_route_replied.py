"""担当の質問に窓口がもう返事をしていれば、coord_route はその質問を本人の一覧へ回さない"""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'coord-template'))
import coord_route as r

Q = {'id': 'msg-a', 'from_handle': 'child-a', 'to_handle': 'coord-a', 'thread_id': None, 'body': '凡例の色を何色にするか'}
HOLD = '凡例は後で決める'


def re_(body, frm='coord', to='child-a', thread='msg-a'):
    return {'id': 'msg-b', 'from_handle': frm, 'to_handle': to, 'thread_id': thread, 'body': body}


class Replied(unittest.TestCase):
    def test_detects_only_the_coordinators_reply(self):
        # 返事と数えるのは、同じ質問の筋で、窓口から担当へ向けた文だけ。
        # 担当の足し書き・別の筋・窓口の取り次ぎの束 (決まった書き出し) は返事ではない
        self.assertEqual(r.coordinator_replied('msg-a', [Q]), '')
        self.assertIn(HOLD, r.coordinator_replied('msg-a', [Q, re_(HOLD)]))
        self.assertEqual(r.coordinator_replied('msg-a', [Q, re_('色の候補を三つ足した', frm='child-a', to='coord-a')]), '')
        self.assertEqual(r.coordinator_replied('msg-a', [Q, re_('目盛りの幅の話', thread='msg-c')]), '')
        self.assertEqual(r.coordinator_replied('msg-a', [Q, re_('窓口からです。作業中に届いた連絡 5 件を順に渡す')]), '')
        self.assertIsNone(r.coordinator_replied('msg-a', [re_('y')]))

    def go(self, *answers, state=None):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'draft-a.json')
            with open(p, 'w') as f:
                json.dump({'item': {'title': '凡例の色'}}, f)
            calls, seq = [], list(answers)
            out = r.act({'route': 'list', 'child': 'child-a', 'msg_id': 'msg-a', 'draft': p}, state or {}, replied=lambda m: seq.pop(0),
                        run=lambda a: (calls.append(a[:2]), (0, ''))[1])
        return out, calls

    def test_replied_or_unknown_is_left_to_the_coordinator(self):
        for a in (HOLD, None):
            out, calls = self.go(a)
            self.assertEqual((out['acted'], calls), ('held', []))

    def test_reply_during_add_stops_the_publish(self):
        out, calls = self.go('', HOLD)
        self.assertEqual(out['acted'], 'held')
        self.assertEqual(calls, [['todo', 'add'], ['todo', 'close']])

    def test_waiting_item_is_not_returned_to_the_list(self):
        st = {'todo_waiting': [{'id': 'draft-a', 'child': 'child-a', 'title': '凡例の色 (前の版)'}]}
        out, calls = self.go(HOLD, state=st)
        self.assertEqual((out['acted'], calls), ('held', []))

    def test_unreplied_is_published(self):
        out, calls = self.go('', '')
        self.assertEqual(out['acted'], 'published')
