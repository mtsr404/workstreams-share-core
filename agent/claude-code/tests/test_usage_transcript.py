"""Claude Code の会話の記録 (jsonl) から使用量を測る。アダプターの usage_turns・subagent_first_prompt が、コアの coord_tokens を通して正しい数を返すか"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template'))
import coord_tokens  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('agent')

NOW = 1_430_000_000


def iso(seconds_ago):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(NOW - seconds_ago))


def turn(mid, seconds_ago, read, created=0):
    return {'type': 'assistant', 'timestamp': iso(seconds_ago), 'message': {'id': mid, 'usage': {'cache_read_input_tokens': read, 'input_tokens': 10, 'cache_creation_input_tokens': created}}}


class Measure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = os.path.join(tmp.name, '-Users-x-worktrees-helper-a')
        os.makedirs(os.path.join(self.folder, 's1', 'subagents'))
        p = mock.patch.object(impl, '_transcript_roots', return_value=(tmp.name,))
        p.start()
        self.addCleanup(p.stop)

    def write(self, path, rows):
        with open(path, 'w') as f:
            for r in rows:
                f.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + '\n')
        os.utime(path, (NOW, NOW))

    def test_counts_only_the_last_hour_and_splits_subagents(self):
        self.write(os.path.join(self.folder, 's1.jsonl'), [turn('old', 7200, 900), turn('m1', 1800, 310), turn('m1', 1799, 310), turn('m2', 60, 470), '壊れた行'])
        self.write(os.path.join(self.folder, 's1', 'subagents', 'agent-a.jsonl'),
                   [{'type': 'user', 'timestamp': iso(100), 'message': {'content': '凡例を数える係です。色を 6 つ数える'}}, turn('s1', 50, 230_000_000)])
        u = coord_tokens.usage_of('helper-a', NOW)
        self.assertEqual(u['main_read'], 780)  # 同じ id の行は 1 回だけ足し、直近 1 時間の外の行は足さない
        self.assertEqual(u['turns'], 2)
        self.assertEqual(u['read'], 780 + 230_000_000)
        self.assertEqual(u['subagents'], [(230_000_000, '凡例を数える係です。色を 6 つ数える')])

    def test_reads_tail_across_chunks(self):
        rows = [turn(f'm{i}', 3500 - i, 1) for i in range(3000)]
        self.write(os.path.join(self.folder, 's1.jsonl'), rows)
        with mock.patch.object(impl, 'USAGE_CHUNK', 4096):
            self.assertEqual(coord_tokens.usage_of('helper-a', NOW)['turns'], 3000)

    def test_average_context(self):
        self.write(os.path.join(self.folder, 's1.jsonl'), [turn('m1', 60, 512_000)])
        self.assertEqual(coord_tokens.usage_of('helper-a', NOW)['avg_context'], 512_010)


# 時の枠は PC の時刻帯で切る。どの時刻帯でも同じ枠に入るよう、記録の時刻 (UTC) をローカルの時刻から作る
NOW_STATS = time.mktime(time.strptime('2015-02-24 15:40', '%Y-%m-%d %H:%M'))


def utc_of_local(local):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.mktime(time.strptime(local, '%Y-%m-%d %H:%M:%S'))))


class UsageByHour(unittest.TestCase):
    def test_splits_hours_and_subagents(self):
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, '-w-helper-a')
            os.makedirs(os.path.join(folder, 's', 'subagents'))
            turn = lambda mid, at, read: json.dumps({'type': 'assistant', 'timestamp': at, 'message': {'id': mid, 'usage': {'cache_read_input_tokens': read}}})  # noqa: E731
            with open(os.path.join(folder, 's.jsonl'), 'w') as f:
                f.write('\n'.join([turn('a', utc_of_local('2015-02-24 14:00:01'), 13), turn('a', utc_of_local('2015-02-24 14:00:02'), 13),
                                   turn('b', utc_of_local('2015-02-24 15:00:01'), 21)]) + '\n')
            with open(os.path.join(folder, 's', 'subagents', 'agent-x.jsonl'), 'w') as f:
                f.write(turn('c', utc_of_local('2015-02-24 15:00:02'), 6) + '\n')
            with mock.patch.object(impl, '_transcript_roots', return_value=(root,)):
                hours = coord_tokens.usage_by_hour('helper-a', NOW_STATS - 4 * 3600, NOW_STATS)
        self.assertEqual(hours['2015-02-24 14'], {'read': 13, 'sub_read': 0, 'turns': 1, 'context': 13})
        self.assertEqual(hours['2015-02-24 15'], {'read': 21, 'sub_read': 6, 'turns': 1, 'context': 21})


if __name__ == '__main__':
    unittest.main()
