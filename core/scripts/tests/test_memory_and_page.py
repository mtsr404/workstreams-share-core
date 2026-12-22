"""コンテナのメモリの通知と、画面の見出し・担当のカードの決まり"""
import os
import re
import sys
import time
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import sync_live  # noqa: E402

NOW = time.mktime((2015, 3, 14, 9, 0, 0, 0, 0, -1))


def html():
    with open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8') as f:
        return f.read()


class MemoryInHeader(unittest.TestCase):
    def test_high_memory_tells_the_coordinator_once_an_hour(self):
        notified = {}
        high = {'ratio': 0.88, 'warn_ratio': 0.85, 'used_bytes': 14 * 2 ** 30, 'total_bytes': 16 * 2 ** 30}
        subject, body = sync_live.memory_notification(high, notified, NOW, candidates=lambda: 3)
        self.assertTrue(subject.startswith('MEM-HIGH'))
        self.assertIn(f"止めてよい{sync_live.machine.word('container_group')}が 3 本", body)  # 呼び名は PC の言葉
        self.assertIsNone(sync_live.memory_notification(high, notified, NOW + 1800, candidates=lambda: 3))
        self.assertIsNotNone(sync_live.memory_notification(high, notified, NOW + 3601, candidates=lambda: 3))

    def test_without_candidates_never_rings(self):
        # 止めてよいまとまりが 0 本なら、使用率が高くても通知しない (打つ手の無い通知は読み流されるため)
        mem = lambda r: {'ratio': r, 'warn_ratio': 0.85, 'used_bytes': 1, 'total_bytes': 1}  # noqa: E731
        for ratio in (0.86, 0.88, 0.95):
            self.assertIsNone(sync_live.memory_notification(mem(ratio), {}, NOW, candidates=lambda: 0))
        self.assertIsNone(sync_live.memory_notification(mem(0.86), {}, NOW, candidates=lambda: None))
        self.assertIsNone(sync_live.memory_notification({'ratio': 0.5}, {}, NOW))
        self.assertIsNone(sync_live.memory_notification({'error': 'x'}, {}, NOW))
        self.assertIsNone(sync_live.memory_notification(None, {}, NOW))

    def test_header_always_shows_memory_and_no_banner(self):
        page = html()
        self.assertIn('<span class="mem" id="mem"></span>', page)
        self.assertNotIn('mem-warn', page)


class NoExplanationInSectionHeads(unittest.TestCase):
    def test_section_heads_have_no_hint(self):
        self.assertEqual(re.findall(r'<summary>.*?class="hint".*?</summary>', html()), [])


class ChildCardsStayInside(unittest.TestCase):
    # 子のカードは長い文を折り返す: 長い段階の文のラベルが題を 1 字幅に潰したり、長い URL でカードが広がって隣に重なったりしない
    def test_cards_wrap_long_text_instead_of_overflowing(self):
        page = html()
        self.assertIn('min-width:0; overflow-wrap:anywhere;', page)
        self.assertIn('.card .top { display:flex; flex-wrap:wrap;', page)
        self.assertIn('.card .top .badge { white-space:normal;', page)
        self.assertIn("${c.tickets ? ` ・ ${esc(c.tickets)}` : ''}", page)  # 空のときに「・」だけ残さない


if __name__ == '__main__':
    unittest.main()
