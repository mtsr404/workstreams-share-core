"""年を書いていない日付は、今に一番近い年と読む。
年末に書いた年明けの予定を今年と読んで「過ぎた日時を待ったまま」と通知し、先の日時を待つ担当を手すきと数えていた"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_item_checks  # noqa: E402
import coord_movers as cm  # noqa: E402
import sync_notices  # noqa: E402


def sec(text):
    return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M'))


JAN = sec('2016-01-03 10:00')
DEC = JAN - 6 * 86400


def md(now_s, days, clock=' 10:00'):
    """now_s から days 日後の日付を、年を書かない形 (月/日 時:分) で書く"""
    t = time.localtime(now_s + days * 86400)
    return f'{t.tm_mon}/{t.tm_mday}{clock}'


class NearYear(unittest.TestCase):
    def read(self, text, now_s):
        return cc.card_date_s(cc.CARD_DATE.search(text), now_s)

    def test_card_date_takes_the_nearest_year(self):
        for now_s in (DEC, JAN):
            for days in (-150, -20, -5, 5, 20, 150):
                self.assertEqual(self.read(md(now_s, days), now_s), now_s + days * 86400, (now_s, days))
        self.assertEqual(self.read('2/29 10:00', DEC), sec('2016-02-29 10:00'))
        self.assertEqual(self.read('2/30 10:00', DEC), 0)
        self.assertEqual(self.read(md(DEC, 5, ''), DEC), sec('2016-01-02 23:59'))

    def test_card_that_waits_for_january_is_not_past(self):
        card = lambda **k: {'children': [{'key': 'kid-u', **k}]}  # noqa: E731
        ahead, past = md(DEC, 5), md(DEC, -5)
        self.assertEqual(cc.past_card_next(card(next=f'{ahead} の後に棚を数える'), DEC), [])
        self.assertEqual(cc.past_card_next(card(stage=f'待ち: 棚の色は {ahead} の後'), DEC, field='stage'), [])
        self.assertTrue(sync_notices.waits_until_card_time(card(stage=f'待ち: {ahead} の回'), 'kid-u', DEC))
        self.assertEqual(len(cc.past_card_next(card(next=f'{past} に棚を数える'), DEC)), 1)
        self.assertEqual(len(cc.past_card_next(card(stage=f'待ち: {md(JAN, -5)} の回'), JAN, field='stage')), 1)

    def test_waiting_line_for_january_is_ahead(self):
        line = lambda when, now_s: cc.waiting_line_until_s(f'棚は並べた\nwaiting: 時刻 {when}', now_s)  # noqa: E731
        self.assertEqual(line(md(DEC, 5), DEC), DEC + 5 * 86400)
        self.assertEqual(line(md(JAN, -5), JAN), 0)

    def test_row_that_waits_for_january_is_not_past(self):
        rows = lambda now_s, days: cc.past_date_ledger_rows({'ledger': {'found': [{'id': 'row-a', 'status': f"{md(now_s, days, '')} の後に数える"}]}}, now_s)  # noqa: E731
        self.assertEqual(rows(DEC, 5), [])
        self.assertEqual(len(rows(DEC, -5)), 1)
        self.assertEqual(len(rows(JAN, -5)), 1)

    def test_december_written_in_january_is_not_ahead(self):
        self.assertIsNone(cm.next_look(f'次は {md(JAN, -5)}。取引先の返事を待つ', JAN))
        self.assertEqual(cm.next_look(f'次は {md(DEC, 5)}。取引先の返事を待つ', DEC), '2016-01-02 10:00')
        self.assertEqual(coord_item_checks.far_deadlines(f'{md(JAN, -5)} までに出す', JAN), [])
        self.assertEqual(coord_item_checks.far_deadlines(f'{md(DEC, 5)} までに出す', DEC)[0][1], 120)


if __name__ == '__main__':
    unittest.main()
