"""本人の言葉のうち止まったものを毎日担当へ送り直し、週 1 回は抜き取って確認する"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_owner_words as ow  # noqa: E402
import sync_live  # noqa: E402
import sync_notices  # noqa: E402

CHILDREN = {'child-a': {}, 'child-b': {}}
LEDGER = {'W-1': {'id': 'W-1', 'mover': {'kind': 'child', 'name': 'child-b'}},
          'V9': {'id': 'V9', 'mover': {'kind': 'person', 'name': 'Dさん'}}}
# 送り直しの時と抜き取りの曜日はレイヤーの値 (どのレイヤーに置いてもよい)。ここは試しの値: 15 時・水曜 (2)
FOLLOWUP_HOUR, SAMPLE_WEEKDAY = 15, 2
NOW = time.mktime(time.strptime('2015-04-22 15:20', '%Y-%m-%d %H:%M'))  # 水曜


class Groups(unittest.TestCase):
    def test_stuck_words_go_to_the_child_or_the_ledger_mover_and_the_rest_to_the_coordinator(self):
        trace = {'w-a': {'state': 'stuck', 'ref': 'child-a'}, 'w-b': {'state': 'stuck', 'ref': 'W-1'},
                 'w-c': {'state': 'stuck', 'ref': 'V9'}, 'w-d': {'state': 'stuck', 'ref': '#321'},
                 'w-e': {'state': 'stuck', 'ref': 'child-a', 'resent_s': NOW - 60}, 'w-f': {'state': 'routed', 'ref': 'child-a'}}
        g = ow.stuck_resend_groups(trace, {'w-a': '凡例を右に寄せて'}, CHILDREN, LEDGER)
        self.assertEqual({k: [w for w, _, _ in v] for k, v in g.items()},
                         {'child-a': ['w-a'], 'child-b': ['w-b'], None: ['w-c', 'w-d']})
        self.assertIn('凡例を右に寄せて', ow.resend_text(g['child-a']))

    def test_overdue_one_day_after_resend_once(self):
        trace = {'w-a': {'state': 'stuck', 'resent_s': NOW - 25 * 3600}, 'w-b': {'state': 'stuck', 'resent_s': NOW - 3600},
                 'w-c': {'state': 'handled', 'resent_s': NOW - 30 * 3600}, 'w-d': {'state': 'stuck', 'resent_s': NOW - 30 * 3600, 'listed_s': NOW}}
        self.assertEqual(ow.overdue_after_resend(trace, NOW), ['w-a'])


class Followup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.trace = os.path.join(tmp.name, 'trace.json')
        with open(self.trace, 'w') as f:
            json.dump({'w-a': {'state': 'stuck', 'ref': 'child-a'}, 'w-d': {'state': 'stuck', 'ref': '#321'}}, f)
        with open(os.path.join(tmp.name, 'owner-words.jsonl'), 'w') as f:
            f.write(json.dumps({'id': 'w-a', 'text': '凡例を右に寄せて'}) + '\n')
        for p in (mock.patch.object(ow, 'TRACE', self.trace), mock.patch.object(sync_live, 'DASH', tmp.name),
                  mock.patch.object(sync_notices, 'words_followup_hour', lambda: FOLLOWUP_HOUR), mock.patch.object(sync_notices, 'words_sample_weekday', lambda: SAMPLE_WEEKDAY)):
            p.start()
            self.addCleanup(p.stop)

    def run_once(self, now_s, sent, checks):
        return sync_live.words_followup({'ledger': {}}, {'auditor': 'aud', 'children': CHILDREN}, self.notified, now_s, time.localtime(now_s),
                                        send=lambda c, t: sent.append((c, t)) or True, add_check=lambda cid, what: checks.append(cid) or True)

    def test_once_a_day_after_the_hour_resends_and_the_weekday_adds_the_sample_check(self):
        self.notified, sent, checks = {}, [], []
        self.assertIsNone(self.run_once(NOW - 2 * 3600, sent, checks))  # 送り直しの時 (15 時) より前は動かない
        notice = self.run_once(NOW, sent, checks)
        self.assertEqual([c for c, _ in sent], ['child-a'])
        self.assertIn('w-d', notice[1])  # 送り先の担当が分からない言葉は窓口へ回す
        # 決めた曜日は抜き取りの点検を立てる
        self.assertEqual(checks, ['chk-words-sample-20150422'])
        self.assertIsNone(self.run_once(NOW + 600, sent, checks))  # 同じ日は 1 回だけ
        self.assertEqual((len(sent), len(checks)), (1, 1))
        with open(self.trace) as f:
            t = json.load(f)
        self.assertTrue(t['w-a'].get('resent_s') and t['w-d'].get('resent_s'))
        notice = self.run_once(NOW + 26 * 3600, sent, checks)  # 翌日: 送り直してから 1 日を過ぎても、まだ閉じていない
        self.assertIn('本人の一覧に 1 チケットで出す', notice[1])
        self.assertEqual(len(checks), 1)  # 翌日 (木曜) は抜き取りを立てない (水曜の 1 つのまま)


if __name__ == '__main__':
    unittest.main()
