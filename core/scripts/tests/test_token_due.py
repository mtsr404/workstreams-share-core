"""窓口と子の使用量 (トークン) の測り方のテスト。会話の記録の読み方はエージェントのアダプター (agent.usage_turns) が持つので、
ここでは試しの応答に差し替えて、コアの数え方 (直近のウィンドウ・本体と下請けの会話の分け・時間ごとのまとめ) を確認する。
本物の会話の記録の読み方は、エージェントのアダプターのテストが確認する"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_tokens  # noqa: E402

NOW = time.mktime(time.strptime('2015-03-31 18:40', '%Y-%m-%d %H:%M'))


def turn(at_utc, read, context=None, sub=None):
    return {'sub': bool(sub), 'source': sub or 'main', 'at': at_utc, 'read': read, 'context': read if context is None else context}


class Measure(unittest.TestCase):
    def patch(self, rows, prompts=None):
        seen = []

        def usage_turns(name, since_s):
            seen.append((name, since_s))
            return iter(rows)
        for target, fn in (('usage_turns', usage_turns), ('subagent_first_prompt', lambda src, limit=60: (prompts or {}).get(src, ''))):
            p = mock.patch.object(coord_tokens.agent, target, fn)
            p.start()
            self.addCleanup(p.stop)
        return seen

    def test_usage_of_splits_subagents_and_asks_for_the_window(self):
        seen = self.patch([turn('2015-03-31T09:15:00Z', 120, 200), turn('2015-03-31T09:25:00Z', 340, 600),
                           turn('2015-03-31T09:35:00Z', 75_000_000, sub='a.jsonl')], {'a.jsonl': '表を数える係'})
        u = coord_tokens.usage_of('kid', NOW)
        self.assertEqual(seen, [('kid', NOW - 3600)])
        self.assertEqual((u['main_read'], u['turns'], u['read'], u['avg_context']), (460, 2, 460 + 75_000_000, 400))
        self.assertEqual(u['subagents'], [(75_000_000, '表を数える係')])

    def test_usage_by_hour_buckets_local_hours_and_skips_rows_without_time(self):
        self.patch([turn('2015-03-31T08:15:00Z', 12), turn(None, 99), turn('2015-03-31T09:10:00Z', 31), turn('2015-03-31T09:25:00Z', 5, sub='x')])
        hours = coord_tokens.usage_by_hour('kid', NOW - 4 * 3600, NOW)
        self.assertEqual(sum(b['read'] for b in hours.values()), 43)
        self.assertEqual(sum(b['sub_read'] for b in hours.values()), 5)
        self.assertEqual(sum(b['turns'] for b in hours.values()), 2)
        self.assertEqual(len(hours), 2)

    def test_without_agent_layer_usage_is_zero(self):
        self.patch([])
        self.assertEqual(coord_tokens.usage_of('kid', NOW)['turns'], 0)
        self.assertEqual(coord_tokens.usage_by_hour('kid', NOW - 3600, NOW), {})


if __name__ == '__main__':
    unittest.main()
