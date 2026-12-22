"""監査役が監視するチケット (config の auditor_watch) に本人の答えかコメントが入ったら、AUDIT-WATCH をその場で監査役へ送る。
最初の 1 回は今ある答えを既読にするだけで送らず、送れなかった答えは次の回にもう一度送る"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402

CFG = {'auditor': 'aud', 'auditor_watch': ['item-b']}


def ans(qid, at, note=''):
    return {'question_id': qid, 'choices': [], 'note': note, 'at': at}


class AuditWatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.seen = os.path.join(tmp.name, 'seen.json')
        self.sent = []

    def run_watch(self, answers, cfg=CFG, ok=True):
        return sync_live.audit_watch(cfg, answers, send=lambda c, s, b: self.sent.append((c, s, b)) or ok, seen_path=self.seen)

    def test_first_run_does_not_flood_then_new_watched_answers_go_at_once(self):
        old = [ans('item-b', '2015-04-18 09:00', '前の回')]
        self.assertEqual(self.run_watch(old), [])
        answers = old + [ans('item-a', '2015-04-18 13:01'), ans('item-b', '2015-04-18 13:02', '凡例を右へ'), ans('item-b', '2015-04-18 13:03', '線を細く')]
        self.assertEqual(self.run_watch(answers), [2, 3])
        self.assertEqual([(c, s) for c, s, _ in self.sent], [('aud', 'AUDIT-WATCH item-b')] * 2)
        self.assertIn('凡例を右へ', self.sent[0][2])
        self.assertEqual(self.run_watch(answers), [])  # 2 度送らない

    def test_failed_send_is_retried_next_time(self):
        self.run_watch([])
        answers = [ans('item-b', '2015-04-18 13:02', 'x')]
        self.assertEqual(self.run_watch(answers, ok=False), [])
        self.assertEqual(self.run_watch(answers), [0])

    def test_no_watch_list_sends_nothing(self):
        self.run_watch([])
        self.assertEqual(self.run_watch([ans('item-b', 'x', 'y')], cfg={'auditor': 'aud'}), [])
        self.assertEqual(self.sent, [])


if __name__ == '__main__':
    unittest.main()
