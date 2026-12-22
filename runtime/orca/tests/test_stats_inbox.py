"""実行環境のアダプター Orca: 窓口の受信箱 (orchestration の答え) を時間ごと・送り手の種類ごとに数える
(数えるのはコアの coord_stats.inbox_by_hour。アダプターが読んだ答えから数えるまでを通しで確認する)"""
import json
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_stats  # noqa: E402

CONFIG = {'run_id': 'run-a', 'coordinator_worktree': '/w/hub-a/', 'children': {'helper-a': 's-a', 'rev-a': 's-rev', 'fixer-a': 's-fix'},
          'auditor': 'rev-a', 'tool_children': ['fixer-a']}


def message(subject, sender, created, type_='status', to='run:run-a'):
    return {'subject': subject, 'from_handle': f'orca_session_id:{sender}' if sender else 'orca_session_id:unknown', 'type': type_, 'to_handle': to, 'created_at': created}


class Inbox(unittest.TestCase):
    def test_counts_by_hour_and_sender_kind(self):
        rows = [message('ANSWER q-legend', 's-board', '2015-02-17T10:00:01Z'),
                message('helper-a: 凡例の途中', 's-a', '2015-02-17T10:00:02Z'),
                message('helper-a: 目盛りを聞きたい', 's-a', '2015-02-17T10:00:03Z', 'question'),
                message('rev-a: 見直しの結果', 's-rev', '2015-02-17T10:00:04Z'),
                message('fixer-a: スクリプトを直した', 's-fix', '2015-02-17T11:00:01Z'),
                message('TOKEN-DUE 2 件', None, '2015-02-17T11:00:02Z'),
                message('別の回へ', 's-a', '2015-02-17T11:00:03Z', to='run:run-b'),
                message('担当への返り', 's-a', '2015-02-17T11:00:04Z', to='orca_session_id:s-a')]
        run = mock.Mock(return_value=mock.Mock(stdout=json.dumps({'result': {'messages': rows}})))
        # 時刻を UTC に決めて数える (地方時への変換は夏時間のある地域でずれるので、テストでは作らない)
        with mock.patch.dict(os.environ, {'TZ': 'UTC'}):
            time.tzset()
            self.addCleanup(time.tzset)
            counts = coord_stats.inbox_by_hour(CONFIG, run=run)
        self.assertEqual(counts, {'2015-02-17 10': {'owner_answer': 1, 'child_status': 1, 'child_ask': 1, 'auditor': 1},
                                  '2015-02-17 11': {'tool_child': 1, 'auto': 1}})
        self.assertIn('orchestration', run.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
