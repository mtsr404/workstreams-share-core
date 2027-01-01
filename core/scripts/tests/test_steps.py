"""担当がタスクを分けた作業 (step)。下位のエージェントに渡す作業ごとに 1 件、さらに分ければその下に 1 件 (深さの限りは無い)。
見ること: 担当が自分のタスクの下にだけ足せる・閉じるには証拠が要る・開いた作業が残るタスクは閉じない・
担当が下位のエージェントに渡すとき、依頼の文に記録した作業の id が無ければフックが止める。
中央を相手にするテストは、テストのたびに中央を一時のフォルダと空きポートで起動する (本物の中央・本物の記録に触れない)"""
import argparse
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, os.path.join(HERE, '..'))
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_report  # noqa: E402
import coord_turn_rules as rules  # noqa: E402
import ledger_central as lc  # noqa: E402
from test_ledger_central import StoreBase  # noqa: E402

KID = {'kind': 'child', 'name': 'kid', 'at': '2015-03-10 09:00'}


def ledger_state():
    row = {'from': '会議', 'needs': '-', 'status': '着手', 'added_at': '2015-03-10 09:00', 'revisit_at': '2015-03-12 09:00'}
    return {'todo': [], 'ledger': {'unassigned': [{**row, 'id': 'A-1', 'what': '画面を直す', 'mover': dict(KID)},
                                                  {**row, 'id': 'B-1', 'what': '別の担当の行', 'mover': {'kind': 'child', 'name': 'other'}}],
                                   'found': [], 'on_hold': []}, 'ledger_done': []}


class StepsBase(StoreBase):
    def setUp(self):
        super().setUp()
        with open(self.path, 'w') as f:
            json.dump(ledger_state(), f, ensure_ascii=False)
        self.write(self.read())

    def close_row(self, row_id):
        s = self.read()
        r = next(x for x in s['ledger']['unassigned'] if x['id'] == row_id)
        s['ledger']['unassigned'].remove(r)
        s['ledger_done'].append({**r, 'section': 'unassigned', 'closed_at': '2015-03-10 11:00', 'closed_how': 'verified', 'evidence': '画面で確認した'})
        return self.write(s)

    def open_ids(self):
        return [r['id'] for r in self.read()['ledger']['unassigned']]


class Central(StepsBase):
    def test_add_any_depth_and_close_with_evidence(self):
        one = lc.steps_add(self.dir, 'A-1', 'kid', 'ボタンを直す')
        deep = lc.steps_add(self.dir, one['id'], 'kid', '暗い色の時')
        deeper = lc.steps_add(self.dir, deep['id'], 'kid', 'もう一段')
        self.assertEqual([one['id'], deep['id'], deeper['id']], ['A-1.1', 'A-1.1.1', 'A-1.1.1.1'])
        self.assertEqual(lc.steps_counts(self.dir), {'A-1': {'open': 3, 'all': 3}})
        with self.assertRaises(lc.StepRefused):
            lc.steps_close(self.dir, deeper['id'], 'done', '済', 'kid')  # 証拠にならない
        with self.assertRaises(lc.StepRefused):
            lc.steps_close(self.dir, deep['id'], 'done', 'コミット 1a2b3c4', 'kid')  # 開いた子がある
        lc.steps_close(self.dir, deeper['id'], 'done', 'テストの出力 12 件通った', 'kid')
        self.assertEqual(lc.steps_list(self.dir, roots=['A-1'], open_only=True)[0]['id'], 'A-1.1')

    def test_only_the_child_that_moves_the_row_adds_under_it(self):
        with self.assertRaises(lc.StepRefused) as e:
            lc.steps_add(self.dir, 'B-1', 'kid', 'x')
        self.assertIn('other', str(e.exception))
        with self.assertRaises(lc.StepRefused):
            lc.steps_add(self.dir, 'Z-9', 'kid', 'x')

    def test_row_with_open_steps_stays_open(self):
        one = lc.steps_add(self.dir, 'A-1', 'kid', 'ボタンを直す')
        warns = self.close_row('A-1')
        self.assertIn('A-1', self.open_ids())
        self.assertTrue(any(one['id'] in w for w in warns), warns)
        lc.steps_close(self.dir, one['id'], 'dropped', '仕様が変わって要らなくなった', 'kid')
        self.close_row('A-1')
        self.assertNotIn('A-1', self.open_ids())


class Commands(StepsBase):
    """coord.py step (担当は coord-report step で呼ぶ) と、ledger done の前の確認"""

    def setUp(self):
        super().setUp()
        for name, value in (('STATE', self.path), ('DASH', self.dir)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'die', side_effect=lambda msg: (_ for _ in ()).throw(SystemExit(msg)))
        p.start()
        self.addCleanup(p.stop)

    def step(self, sub, sid=None, **kw):
        a = argparse.Namespace(**{'sub': sub, 'id': sid, 'child': 'kid', 'what': None, 'parent': None, 'evidence': None, 'why': None, 'root': None, **kw})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.step_cmd(a)
        return out.getvalue()

    def test_add_without_parent_uses_the_one_row_the_child_moves(self):
        self.assertIn('A-1.1 を足した', self.step('add', what='ボタンを直す'))
        self.assertIn('A-1.1.1 を足した', self.step('add', what='色', parent='A-1.1'))
        with self.assertRaises(SystemExit) as e:
            self.step('add', what='x', child='nobody')
        self.assertIn('開いたタスクが無い', str(e.exception))

    def test_list_folds_closed_branches(self):
        self.step('add', what='一')
        self.step('add', what='二')
        self.step('add', what='二の下', parent='A-1.2')
        self.step('done', 'A-1.1', evidence='テストの出力 3 件通った')
        out = self.step('list', root='A-1')
        self.assertIn('タスク A-1', out)
        self.assertIn('[開] A-1.2 二 (下 0/1 済み)', out)
        self.assertIn('済み 1', out)
        self.assertNotIn('A-1.1 一', out)

    def test_done_and_drop_need_text(self):
        self.step('add', what='一')
        with self.assertRaises(SystemExit):
            self.step('done', 'A-1.1')
        with self.assertRaises(SystemExit) as e:
            self.step('drop', 'A-1.1', why='短')
        self.assertIn('理由', str(e.exception))

    def test_a_dropped_step_is_kept_for_the_daily_sheet(self):
        import coord_no_drop
        self.step('add', what='棚 B のラベル')
        with mock.patch.object(coord_no_drop, 'log') as log:
            self.step('drop', 'A-1.1', why='棚 A と一緒に貼る形にした')
        self.assertEqual((log.call_args.kwargs['how'], log.call_args.kwargs['id']), ('step', 'A-1.1'))

    def test_ledger_done_stops_on_open_steps(self):
        self.step('add', what='一')
        with self.assertRaises(SystemExit) as e:
            coord.refuse_open_children(self.read(), {'id': 'A-1'})
        self.assertIn('A-1.1', str(e.exception))
        self.assertIn('step done', str(e.exception))


class ReportArgs(unittest.TestCase):
    def test_step_args(self):
        self.assertEqual(coord_report.step_args(['add', '画面を直す', '--parent', 'A-1.2']), ['add', '--what', '画面を直す', '--parent', 'A-1.2'])
        self.assertEqual(coord_report.step_args(['done', 'A-1.1', '--evidence', 'x']), ['done', 'A-1.1', '--evidence', 'x'])
        self.assertEqual(coord_report.step_args(['list']), ['list'])
        for bad in ([], ['add'], ['add', '--parent', 'x'], ['done'], ['close', 'x']):
            self.assertIsNone(coord_report.step_args(bad), bad)

    def test_run_step_passes_the_child_name(self):
        seen = []

        def run(args, **kw):
            seen.append(args)
            return mock.Mock(returncode=0, stdout='A-1.1 を足した', stderr='')
        self.assertEqual(coord_report.run_step('/c', 'kid', ['add', '--what', 'x'], run=run), (0, 'A-1.1 を足した'))
        self.assertEqual(seen[0][-4:], ['--what', 'x', '--child', 'kid'])


class SubagentStep(unittest.TestCase):
    """担当が下位のエージェントに渡す作業は、記録した作業の id (step: <id>) を依頼の文に書く"""

    def setUp(self):
        import tempfile
        import shutil
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.coord = os.path.join(self.dir, 'coord')
        os.makedirs(self.coord)
        cc.write_json_atomic(os.path.join(self.coord, 'config.json'), {'children': {'kid': 'sess-kid', 'aud': 'sess-aud'}, 'auditor': 'aud'})
        self.reg = os.path.join(self.dir, 'run_a.json')
        cc.write_json_atomic(self.reg, {'coordinator_session': 'sess-front', 'coord_dir': self.coord})
        for name, value in (('subagent_tools', ('Agent',)), ('subagent_prompt_field', 'prompt')):
            p = mock.patch.object(rules.agent, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def reason(self, prompt, session='sess-kid', tool='Agent', live=frozenset({'A-1.1'}), rows=('A-1',)):
        return rules.subagent_step_reason(session, tool, {'prompt': prompt}, [self.reg], lookup=lambda d, c: live, held=lambda d, c: list(rows))

    def test_child_needs_an_open_step_of_its_own(self):
        self.assertIn('coord-report step add', self.reason('画面を直す'))
        self.assertIsNone(self.reason('step: A-1.1\n画面を直す'))
        self.assertIsNone(self.reason('依頼\nStep： A-1.1'))
        self.assertIn('A-1.9', self.reason('step: A-1.9\n画面を直す'))

    def test_others_and_unknown_central_pass(self):
        self.assertIsNone(self.reason('画面を直す', session='sess-front'))
        self.assertIsNone(self.reason('画面を直す', session='sess-aud'))
        self.assertIsNone(self.reason('画面を直す', session='nobody'))
        self.assertIsNone(self.reason('画面を直す', tool='Bash'))
        self.assertIsNone(self.reason('step: A-1.9', live=None))
        self.assertIsNone(self.reason('画面を直す', live=None))  # 中央に届かなければ、step: の行が無くても通す

    def test_child_without_open_rows_passes(self):
        # 動かす開いたタスクが無い担当 (調査物・評価) は、分ける先が無いので通す (step add も「開いたタスクが無い」で断られる)
        self.assertIsNone(self.reason('調査する', rows=(), live=frozenset()))
        self.assertIn('coord-report step add', self.reason('調査する', rows=('A-1',), live=frozenset()))

    def test_held_rows_come_from_the_state_copy(self):
        os.makedirs(os.path.join(self.coord, 'dashboard'))
        cc.write_json_atomic(os.path.join(self.coord, 'dashboard', 'state.json'), {'ledger': {'unassigned': [
            {'id': 'A-1', 'mover': {'kind': 'child', 'name': 'kid'}}, {'id': 'B-1', 'mover': {'kind': 'child', 'name': 'other'}}]}})
        self.assertEqual(rules.held_rows_of(self.coord, 'kid'), ['A-1'])
        self.assertEqual(rules.held_rows_of(self.coord, 'nobody'), [])


if __name__ == '__main__':
    unittest.main()
