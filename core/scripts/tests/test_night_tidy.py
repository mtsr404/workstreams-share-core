"""夜の整理: 決まった夜の時刻に 1 回だけ、閉じた担当のカード・届かない決まり・古い質問の重い欄を片付け、
作業の記録の古いタスクと依存を作業の記録の担当に見てもらい、朝に結果を窓口へ渡す。本人が決めることがある朝だけ一覧にチケットを出す"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_night  # noqa: E402
import sync_live  # noqa: E402

NOW_S = time.mktime(time.strptime('2015-03-17 00:40', '%Y-%m-%d %H:%M'))


START, UNTIL = '00:40', '04:50'


def tm(text):
    return time.strptime(text, '%Y-%m-%d %H:%M')


class Pure(unittest.TestCase):
    def test_slim_moves_heavy_fields_of_old_closed_questions_only(self):
        state = {'questions': [
            {'id': 'q-old', 'title': '凡例の色', 'revised_at': '2015-03-10 13:20', 'coldread': {'text': 'x' * 100}, 'judge_record': [1], 'why': '残す欄'},
            {'id': 'q-new', 'title': '目盛り', 'revised_at': '2015-03-16 21:30', 'coldread': {'at': '2015-03-16 21:30'}},
            {'id': 'q-notime', 'title': '単位', 'coldread': {'text': 'y'}},
        ]}
        moved = coord_night.slim_questions(state, NOW_S)
        self.assertEqual([m['id'] for m in moved], ['q-old'])
        self.assertEqual(set(moved[0]['fields']), {'coldread', 'judge_record'})
        old, new, notime = state['questions']
        self.assertNotIn('coldread', old)
        self.assertEqual(old['why'], '残す欄')
        self.assertEqual(old['detail_moved'], '2015-03-17')
        self.assertIn('coldread', new)
        self.assertIn('coldread', notime)  # 最後に触った時刻の無い質問は移さない

    def test_closed_children_skip_ones_with_open_items(self):
        state = {'children': [{'key': 'fin-a', 'phase': 'done'}, {'key': 'shut-b', 'phase': 'working', 'stage': '閉じた (前の月)'},
                              {'key': 'drop-c', 'stage': '本人が消した'}, {'key': 'run-d', 'phase': 'working', 'stage': '凡例を描いている'}],
                 'todo': [{'id': 'item-a', 'task': 'drop-c'}]}
        quiet = lambda key: 0  # noqa: E731
        self.assertEqual(coord_night.closed_children(state, {}, NOW_S, spoke=quiet), (['fin-a', 'shut-b'], ['drop-c']))
        # 閉じたカードでも、24 時間の中で動いた担当は残す
        live = {'shut-b': {'last_at': '2015-03-16 21:30'}, 'fin-a': {'working': True}}
        self.assertEqual(coord_night.closed_children(state, live, NOW_S, spoke=quiet), ([], ['fin-a', 'shut-b', 'drop-c']))
        # 状態の読めない担当は会話の記録の更新時刻で見る。keep_keys に挙げた担当も残す
        self.assertEqual(coord_night.closed_children(state, {'fin-a': {'error': 'x'}}, NOW_S, spoke=lambda k: NOW_S - 600 if k == 'fin-a' else 0),
                         (['shut-b'], ['fin-a', 'drop-c']))
        self.assertEqual(coord_night.closed_children(state, {}, NOW_S, keep_keys={'shut-b'}, spoke=quiet), (['fin-a'], ['shut-b', 'drop-c']))

    def test_unreachable_rule_targets_are_dropped_and_finished_rules_closed(self):
        state = {'pending_rules': [
            {'id': 'rule-a', 'targets': ['run-d', 'drop-c'], 'delivered': ['run-d']},
            {'id': 'rule-b', 'targets': ['run-d', 'drop-c'], 'delivered': []},
            {'id': 'rule-c', 'targets': ['drop-c'], 'delivered': ['drop-c']},
        ]}
        dropped, closed = coord_night.drop_unreachable_rules(state, {'run-d'})
        self.assertEqual((dropped, closed), (2, 2))
        self.assertEqual([r['id'] for r in state['pending_rules']], ['rule-b'])
        self.assertEqual(state['pending_rules'][0]['targets'], ['run-d'])
        self.assertEqual(state['pending_rules'][0]['unreachable'], ['drop-c'])
        self.assertEqual(sorted(r['id'] for r in state['rules_done']), ['rule-a', 'rule-c'])

    def test_stale_rows_are_shown_once_a_week(self):
        state = {'ledger': {'found': [
            {'id': 'row-old', 'added_at': '2015-03-05 13:20', 'revisit_at': '2015-03-20 08:30'},
            {'id': 'row-new', 'added_at': '2015-03-15 13:20'},
            {'id': 'row-nodate'},
        ]}}
        self.assertEqual(coord_night.stale_rows(state, NOW_S), [('found', 'row-old'), ('found', 'row-nodate')])
        self.assertEqual(state['ledger']['found'][0]['night_seen_at'], '2015-03-17')
        self.assertEqual(coord_night.stale_rows(state, NOW_S + 86400), [])  # 次の夜には同じタスクを出さない
        self.assertEqual(len(coord_night.stale_rows(state, NOW_S + 7 * 86400)), 3)  # 7 日たてばまた出す (足したばかりだったタスクも古くなる)

    def test_due_once_a_day_and_not_after_until(self):
        n = {}
        self.assertFalse(coord_night.due(tm('2015-03-17 00:39'), n, {}, 'k', START, UNTIL))
        self.assertTrue(coord_night.due(tm('2015-03-17 00:40'), n, {}, 'k', START, UNTIL))
        self.assertFalse(coord_night.due(tm('2015-03-17 04:50'), n, {}, 'k', START, UNTIL))
        n['k'] = '2015-03-17'
        self.assertFalse(coord_night.due(tm('2015-03-17 01:30'), n, {}, 'k', START, UNTIL))

    def test_summary_lines_say_when_steward_did_not_finish(self):
        report = {'tidy': {'archived_children': ['fin-a'], 'rules_dropped': 4, 'rules_closed': 2, 'slimmed_questions': 6,
                           'state_kb_before': 5200, 'state_kb_after': 4100, 'open_rows': 87}, 'containers': {'stopped': []}, 'steward': {'error': 'x'}}
        lines = '\n'.join(coord_night.summary_lines(report))
        self.assertIn('外した担当のカード: 1 枚 (fin-a)', lines)
        self.assertIn('作業の記録の担当が朝までに終えなかった', lines)
        report['steward'] = {'done_at': 'x', 'picked': 3, 'closed_rows': 4, 'linked': 18, 'items': ['draft-a.json']}
        self.assertIn('依存をつないだタスク: 18 件', '\n'.join(coord_night.summary_lines(report)))

    def test_item_only_when_the_owner_has_something_to_decide(self):
        """本人に決めることが無ければ、一覧にチケットを出さない。チケットの題と本文に、窓口の内側の言葉を書かない"""
        report = {'tidy': {'archived_children': ['fin-a']}, 'containers': {'stopped': ['box-a']}, 'steward': {'done_at': 'x', 'picked': 3, 'closed_rows': 4, 'linked': 18}}
        self.assertIsNone(coord_night.summary_item('2015-03-25', report))
        report['steward']['items'] = ['draft-a.json', 'draft-b.json']
        item = coord_night.summary_item('2015-03-25', report)
        self.assertIn('2 件', item['title'])
        for word in ('決まり', 'コンテナ', '依存', 'ワーカー'):
            self.assertNotIn(word, item['title'] + item['why'], word)
        self.assertIn(item["work_stage"], coord.coord_common.work_stages())
        # 控えのパスは evidence に置き、checked には書かない
        self.assertNotIn('/', item['checked'])
        self.assertTrue(item['evidence'][0].endswith('2015-03-25'))
        import coord_common
        import coord_item_checks
        # 長さの検査は登録の一覧 (CHECK_MARKS の理由 length) を通して見る。どのレイヤーにも無ければ止める頭の文字列も無い
        marks = tuple(m for m, r in coord_item_checks.check_marks() if r == 'length')
        self.assertFalse([e for e in coord_common.item_errors({**item, 'id': 'night-0001', 'child': None}) if marks and e.startswith(marks)])


class Commands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.dash = os.path.join(tmp.name, 'dashboard')
        os.makedirs(self.dash)
        self.state = os.path.join(self.dash, 'state.json')
        self.config = os.path.join(tmp.name, 'config.json')
        with open(self.state, 'w') as f:
            json.dump({'children': [{'key': 'fin-a', 'phase': 'done'}, {'key': 'keeper-a', 'phase': 'working'}],
                       'todo': [], 'questions': [{'id': 'q-old', 'revised_at': '2015-03-01 13:20', 'coldread': {'text': 'x' * 1000}}],
                       'pending_rules': [{'id': 'rule-a', 'targets': ['fin-a', 'keeper-a'], 'delivered': ['keeper-a']}],
                       'ledger': {'found': [{'id': 'F-a', 'what': '凡例を描く', 'added_at': '2015-03-01 13:20'}, {'id': 'F-b', 'what': '凡例を配る'}]},
                       'scheduled_checks': [{'id': 'chk-a', 'due': '2015-03-10 08:30', 'done': False}]}, f)
        with open(self.config, 'w') as f:
            json.dump({'run_id': 'run-a', 'children': {'fin-a': 's-a', 'keeper-a': 's-b'}, 'ledger_steward': 'keeper-a'}, f)
        self.sent = []
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'CONFIG', self.config),
                  mock.patch.object(coord.coord_common, 'DASH', self.dash),
                  mock.patch.object(coord_night, 'NIGHT_DIR', os.path.join(self.dash, 'night')),
                  mock.patch.object(coord, 'load_config', side_effect=lambda: json.load(open(self.config))),
                  mock.patch.object(coord, 'deliver', side_effect=lambda child, f, text, q, **kw: self.sent.append((child, text)) or 0)):
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                with mock.patch.object(sys, 'argv', ['coord.py', *argv]):
                    coord.main()
            except SystemExit as e:
                return e.code or 0, out.getvalue()
        return 0, out.getvalue()

    def read(self):
        with open(self.state) as f:
            return json.load(f)

    def test_night_run_tidies_backs_up_and_asks_steward(self):
        code, out = self.run_cmd('night', 'run', '--no-containers', '--day', '2015-03-17')
        self.assertEqual(code, 0, out)
        s = self.read()
        self.assertEqual([c['key'] for c in s['children']], ['keeper-a'])
        self.assertEqual(s['pending_rules'], [])
        self.assertNotIn('coldread', s['questions'][0])
        report = coord_night.read_report('2015-03-17')
        self.assertEqual(report['tidy']['archived_children'], ['fin-a'])
        self.assertIn('found/F-a', report['tidy']['stale_rows'])
        self.assertEqual(report['tidy']['overdue_checks'], ['chk-a'])
        self.assertTrue(os.path.isfile(os.path.join(report['tidy']['backup'], 'state.json')))
        self.assertEqual(report['steward']['to'], 'keeper-a')
        self.assertEqual(self.sent[0][0], 'keeper-a')
        self.assertIn('ledger link', self.sent[0][1])
        with open(os.path.join(self.dash, 'night', coord_night.DETAIL_FILE)) as f:
            self.assertEqual(json.loads(f.readline())['id'], 'q-old')
        # 同じ夜の 2 回目は断る
        self.assertNotEqual(self.run_cmd('night', 'run', '--no-containers', '--day', '2015-03-17')[0], 0)

    def test_ledger_link_and_unlink(self):
        self.assertEqual(self.run_cmd('ledger', 'link', 'F-b', '--on', 'F-a', '--what', '描き終えてから配る')[0], 0)
        self.assertEqual(self.read()['ledger']['found'][1]['blocked_by'][0]['on'], 'F-a')
        self.assertNotEqual(self.run_cmd('ledger', 'link', 'F-b', '--on', 'F-b', '--what', 'x')[0], 0)
        self.assertEqual(self.run_cmd('ledger', 'unlink', 'F-b', '--on', 'F-a')[0], 0)
        self.assertNotIn('blocked_by', self.read()['ledger']['found'][1])

    def test_record_and_report_item(self):
        self.run_cmd('night', 'run', '--no-containers', '--day', '2015-03-17')
        draft = os.path.join(self.dir, 'draft-a.json')
        with open(draft, 'w') as f:
            json.dump({'item': {'kind': 'question'}}, f)
        self.assertEqual(self.run_cmd('night', 'record', '--day', '2015-03-17', '--picked', '1', '--linked', '2', '--item', draft)[0], 0)
        self.assertNotEqual(self.run_cmd('night', 'record', '--day', '2015-03-17', '--item', '/no-such/draft.json')[0], 0)
        code, out = self.run_cmd('night', 'report', '--day', '2015-03-17')
        path = out.strip().splitlines()[-1]
        with open(path) as f:
            item = json.load(f)['item']
        self.assertIn('1 件', item['title'])  # 作業の記録の担当の下書きが 1 件ある夜は、本人が決めることがあるのでチケットにする
        self.assertEqual(coord.child_item_fields(path)['kind'], 'action')
        # 下書きの無い夜は NO-ITEM
        self.run_cmd('night', 'run', '--no-containers', '--day', '2015-03-18')
        self.run_cmd('night', 'record', '--day', '2015-03-18', '--picked', '1')
        code, out = self.run_cmd('night', 'report', '--day', '2015-03-18')
        self.assertEqual(out.strip().splitlines()[-1], 'NO-ITEM')


class MorningNotice(unittest.TestCase):
    """朝の通知: 本人が決めることの無い朝は窓口への報告だけにし、ある朝はチケットを出す手を窓口に書く"""

    def notice(self, stdout, items=()):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(coord_night, 'NIGHT_DIR', d), \
                mock.patch.object(sync_live.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=stdout, stderr='')):
            coord_night.write_report('2015-03-25', {'tidy': {'archived_children': ['fin-a']}, 'steward': {'done_at': 'x', 'items': list(items)}})
            return sync_live.night_report_notification('2015-03-25')

    def test_no_item_morning_is_a_report_only(self):
        subject, body = self.notice('NO-ITEM\n')
        self.assertIn('一覧には出さない', body)
        self.assertNotIn('todo add', body)
        self.assertIn('外した担当のカード: 1 枚', body)

    def test_item_morning_asks_to_publish(self):
        subject, body = self.notice('/data-a/2015-03-25.item.json\n', items=['/data-a/draft-a.json'])
        self.assertIn('todo add --id night-2015-03-25 --from-child /data-a/2015-03-25.item.json', body)
        self.assertIn('チケット: /data-a/draft-a.json', body)


class Schedule(unittest.TestCase):
    # 時刻は窓口の config (night_tidy_at・night_report_at) で渡す (レイヤーの値でも渡せる)
    CFG = {'night_tidy_at': START, 'night_report_at': '06:20'}

    def test_runs_at_night_and_reports_in_the_morning(self):
        notified, runs = {}, []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(coord_night, 'NIGHT_DIR', d):
            self.assertIsNone(sync_live.night_notifications(self.CFG, notified, tm('2015-03-17 00:41'), run=lambda: runs.append(1), report=lambda day: ('R', day)))
            self.assertEqual(runs, [1])
            sync_live.night_notifications(self.CFG, notified, tm('2015-03-17 00:42'), run=lambda: runs.append(1), report=lambda day: ('R', day))
            self.assertEqual(runs, [1])  # 一晩に 1 回
            # 結果が書かれる前は、朝の時刻を過ぎても渡さない
            self.assertIsNone(sync_live.night_notifications(self.CFG, notified, tm('2015-03-17 06:21'), run=lambda: None, report=lambda day: ('R', day)))
            coord_night.write_report('2015-03-17', {'tidy': {'at': 'x'}})
            self.assertEqual(sync_live.night_notifications(self.CFG, notified, tm('2015-03-17 06:22'), run=lambda: None, report=lambda day: ('R', day)), ('R', '2015-03-17'))
            self.assertIsNone(sync_live.night_notifications(self.CFG, notified, tm('2015-03-17 06:50'), run=lambda: None, report=lambda day: ('R', day)))

    def test_started_late_after_until_is_skipped(self):
        runs = []
        sync_live.night_notifications({}, {}, tm('2015-03-17 07:30'), run=lambda: runs.append(1), report=lambda day: None)
        self.assertEqual(runs, [])


if __name__ == '__main__':
    unittest.main()
