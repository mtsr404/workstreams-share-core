"""見回りのテスト: 担当の報告の「窓口に頼むこと」が、途中のブランチに入っただけの PR がその先へ届くのを待つ依頼 (レイヤーの値 pr_waits_beyond) なら、
届くまで窓口の待ちに数えない。報告から 24 時間を過ぎたら数え直す"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_busy as cb  # noqa: E402

PRS = {'111': {'state': 'merged', 'base': 'release'}, '112': {'state': 'merged', 'base': 'main'}, '113': {'state': 'open', 'base': 'release'}}
BEYOND = [{'base': 'release', 'wait': 'main\\s*に入'}]
NOW = time.mktime(time.strptime('2031-03-05 12:00', '%Y-%m-%d %H:%M'))


def report(hand, at='2031-03-05 10:00'):
    return {'at': at, 'text': f'版を出しました。\n窓口に頼むこと: {hand}'}


class ReportWaitsBeyond(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(cb.coord_common.layers, 'value', side_effect=lambda k: BEYOND if k == 'pr_waits_beyond' else None)
        p.start()
        self.addCleanup(p.stop)

    def check(self, hand, at='2031-03-05 10:00'):
        r = report(hand, at)
        return cb.waits_beyond(r['text'], cb.report_s(r), NOW, pr=PRS.get)

    def test_pr_in_middle_branch_waiting_beyond_is_quiet(self):
        self.assertTrue(self.check('#111 が main に入ったら、続きを始めるよう伝える'))

    def test_pr_already_beyond_still_counts(self):
        self.assertFalse(self.check('#112 が main に入ったら通知する'))

    def test_open_pr_or_other_ask_still_counts(self):
        self.assertFalse(self.check('#113 が main に入ったら通知する'))
        self.assertFalse(self.check('#111 の確認を頼む'))

    def test_old_report_counts_again(self):
        self.assertFalse(self.check('#111 が main に入ったら通知する', at='2031-03-04 10:00'))

    def test_overdue_reports_skips_it(self):
        unread = {'child-a': [report('#111 が main に入ったら、続きを始めるよう伝える'), report('#111 の確認を頼む', at='2031-03-05 10:05')]}
        out = cb.overdue_reports(NOW, unread, answered={}, state={}, replies={}, pr=PRS.get)
        self.assertEqual([r['text'].splitlines()[-1] for _, _, r in out], ['窓口に頼むこと: #111 の確認を頼む'])

    def test_without_layer_value_counts(self):
        with mock.patch.object(cb.coord_common.layers, 'value', return_value=None):
            self.assertFalse(self.check('#111 が main に入ったら通知する'))


if __name__ == '__main__':
    unittest.main()
