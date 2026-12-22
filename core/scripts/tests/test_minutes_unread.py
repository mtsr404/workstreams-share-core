"""議事録の保存先にあるのに取り込みの記録に無い議事録を通知する (フォルダの読み方はレイヤーのアダプターの minutes_documents が持つ。どのレイヤーに置いてもよい)"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import sync_live  # noqa: E402

NOW = time.mktime(time.strptime('2015-04-08 21:00', '%Y-%m-%d %H:%M'))
# 同じ日の 2 本 (取り込み済みの倉庫の棚卸しと、まだの研修の手順) と、通知始めた日より前の 1 本
DOCS = [('2015-04-08', '倉庫の棚卸し の議事録 (2015/04/08)', 'doc-pppppppppppppppppppppppp'),
        ('2015-04-08', '新人研修の手順 の議事録 (2015/04/08)', 'doc-qqqqqqqqqqqqqqqqqqqqqqqq'),
        ('2015-04-01', '配送の見直し の議事録 (2015/04/01)', 'doc-rrrrrrrrrrrrrrrrrrrrrrrr')]
ROWS = [{'minutes': ['https://example.com/doc/doc-pppppppppppppppppppppppp=/x/table.md']}]


class MinutesUnread(unittest.TestCase):
    def test_only_unread_minutes_since_start_once(self):
        notified = {'minutes_since': '2015-04-08'}
        subject, body = sync_live.minutes_unread_notification({}, notified, NOW, rows=ROWS, listing=lambda: DOCS)
        self.assertEqual(subject, 'MINUTES-UNREAD 1 本')
        self.assertIn('新人研修', body)
        self.assertNotIn('棚卸し', body)
        self.assertNotIn('配送の見直し', body)  # 通知始めた日 (minutes_since) より前の議事録は数えない
        self.assertIsNone(sync_live.minutes_unread_notification({}, notified, NOW + 4000, rows=ROWS, listing=lambda: DOCS))  # 1 度だけ

    def test_hourly_and_unreadable_place(self):
        notified = {'minutes_since': '2015-04-08', 'minutes_poll_s': NOW - 60}
        self.assertIsNone(sync_live.minutes_unread_notification({}, notified, NOW, rows=ROWS, listing=lambda: DOCS))
        self.assertIsNone(sync_live.minutes_unread_notification({}, {}, NOW, rows=ROWS, listing=lambda: None))


if __name__ == '__main__':
    unittest.main()
