"""CI の費用の表示 (coord_ci_cost): 見込みの計算・1 時間に 1 回だけ取る・取れないときに前の額を残す・画面の文"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_ci_cost as c  # noqa: E402
import layers  # noqa: E402

VALUE = {'owner': 'acme', 'name': '組み立ての機械', 'label': '機械', 'rate': 100, 'unit': '円', 'round': 100, 'show_rate': True}
NOW = datetime.datetime(2015, 4, 23, 3, 11, 27, tzinfo=datetime.timezone.utc).timestamp()
TODAY = datetime.date(2015, 4, 23)


def month(first, last, amount, m=4):
    return {f'2015-{m:02d}-{d:02d}': amount for d in range(first, last + 1)}


class Outlook(unittest.TestCase):
    def test_average_leaves_out_today_and_counts_the_days_after_today(self):
        o = c.outlook({**month(1, 22, 2), '2015-04-23': 50}, {}, 1000, TODAY)
        self.assertEqual((o['total'], o['average'], o['left'], o['forecast'], o['reach']), (94, 2, 7, 108, None))

    def test_average_at_the_start_of_a_month_uses_the_month_before(self):
        o = c.outlook({'2015-04-01': 1, '2015-04-02': 3}, month(1, 31, 7, 3), None, datetime.date(2015, 4, 2))
        self.assertEqual(o['average'], (1 + 6 * 7) / 7)

    def test_day_the_limit_is_reached(self):
        days = {**month(1, 22, 2), '2015-04-23': 1}  # 合計 45、平均 2、見込み 59
        for limit, day in ((59, None), (58, datetime.date(2015, 4, 30)), (47, datetime.date(2015, 4, 24)), (48, datetime.date(2015, 4, 25)), (45, TODAY), (30, TODAY), (None, None)):
            self.assertEqual(c.outlook(days, {}, limit, TODAY)['reach'], day, limit)

    def test_no_cost_at_all(self):
        self.assertEqual(c.outlook({}, {}, 10, TODAY)['forecast'], 0)


class Kept(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        real = layers.value
        self.value = dict(VALUE)
        for p in (mock.patch.object(c, 'DASH', tmp.name), mock.patch.object(c.layers, 'value', lambda k, d=None: self.value if k == 'ci_cost' else real(k, d)),
                  mock.patch.object(c.codehost, 'ci_cost', self.cost), mock.patch.object(c.codehost, 'ci_budget', lambda owner: self.limit)):
            p.start()
            self.addCleanup(p.stop)
        self.asked, self.down, self.limit = [], False, 58

    def cost(self, owner, year, m):
        self.asked.append((owner, year, m))
        return None if self.down else month(1, 22, 2) if m == 4 else {'2015-03-31': 40}

    def test_asked_once_an_hour_and_not_without_the_value(self):
        go = lambda fn: fn()  # noqa: E731
        self.assertTrue(c.refresh_due(NOW, go))
        self.assertEqual(self.asked, [('acme', 2015, 4), ('acme', 2015, 3)])
        self.assertFalse(c.refresh_due(NOW + 3599, go))
        self.down = True
        self.assertTrue(c.refresh_due(NOW + 3601, go))
        self.assertFalse(c.refresh_due(NOW + 3700, go), '読めなくても、次に試すのは 1 時間後')
        self.value.clear()
        self.assertFalse(c.refresh_due(NOW + 90000, go))
        self.assertIsNone(c.view(NOW))

    def test_the_watch_does_not_wait_and_does_not_start_twice(self):
        held = []
        self.assertTrue(c.refresh_due(NOW, held.append))
        self.assertFalse(c.refresh_due(NOW, held.append))
        self.assertEqual(self.asked, [])
        held[0]()
        self.assertEqual(len(self.asked), 2)

    def test_last_amounts_stay_with_their_time_when_it_cannot_be_read(self):
        c.refresh(NOW)
        first = c.view(NOW)
        self.assertEqual(first['stale'], '')
        self.down = True
        c.refresh(NOW + 4 * 3600)
        later = c.view(NOW + 4 * 3600)
        self.assertEqual({**later, 'stale': ''}, first)
        self.assertEqual(later['stale'], time.strftime('%-m/%-d %H:%M', time.localtime(NOW)) + ' の額')

    def test_limit_that_cannot_be_read_keeps_the_last_one(self):
        c.refresh(NOW)
        self.limit = None
        c.refresh(NOW + 3600)
        self.assertEqual(c.view(NOW)['limit'], '5,800円')

    def test_view(self):
        self.assertIsNone(c.view(NOW), 'まだ取れていない')
        c.refresh(NOW)
        v = c.view(NOW)
        self.assertEqual([v[k] for k in ('label', 'total', 'forecast', 'limit', 'over', 'prev_label', 'prev', 'change')],
                         ['機械', '4,400円', '5,800円', '5,800円', False, '3月', '4,000円', '45%増'])
        self.assertEqual((len(v['days']), v['days'][21]['text'], v['days'][22]['today'], v['days'][23]['future']), (30, '4/22 200円', True, True))
        self.assertIn('月末の見込み 5,800円 = 今の合計 4,400円 + 直近 7 日の平均 200円 × 残り 7 日', v['title'])
        self.assertIn('1 ドル 100円で換算', v['title'])
        self.limit = 50
        c.refresh(NOW)
        self.assertEqual([c.view(NOW)[k] for k in ('over', 'reach')], [True, '4/26'])


class Drawn(unittest.TestCase):
    def html(self, **over):
        with open(os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html'), encoding='utf-8') as f:
            page = f.read()
        view = {'label': '機械', 'title': 't', 'total': '100円', 'forecast': '300円', 'limit': '200円', 'over': False, 'reach': '', 'prev_label': '3月', 'prev': '400円', 'change': '25%減', 'stale': '',
                'days': [{'amount': 4, 'text': '4/1 4円', 'today': False, 'future': False}, {'amount': 2, 'text': '4/2 <2円', 'today': True, 'future': False}, {'amount': 0, 'text': '4/3 0円', 'today': False, 'future': True}], **over}
        js = "const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;');\n" + page[page.index('const costHtml'):page.index('const renderCost')] + f'\nconsole.log(costHtml({json.dumps(view)}));'
        r = subprocess.run([os.environ.get('COORD_TOOL_NODE') or layers.tool('node'), '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_one_bar_a_day(self):
        out = self.html()
        self.assertEqual(out.count('<rect'), 3)
        self.assertIn('height="16"', out)
        self.assertIn('4/2 &lt;2円 (途中)', out)
        self.assertIn('3月 400円<span class="change">より25%減</span>', out)

    def test_colour_changes_only_when_the_outlook_passes_the_limit(self):
        self.assertNotRegex(self.html(), r'class="[^"]*over')
        self.assertIn('<span class="limit">上限 200円</span>', self.html())
        over = self.html(over=True, reach='4/26')
        self.assertIn('<span class="limit over"><b>4/26</b> に上限 200円</span>', over)
        self.assertIn('<span class="over">月末', over)

    def test_nothing_used_yet(self):
        self.assertNotIn('NaN', self.html(days=[{'amount': 0, 'text': 'x', 'today': True, 'future': False}]))


if __name__ == '__main__':
    unittest.main()
