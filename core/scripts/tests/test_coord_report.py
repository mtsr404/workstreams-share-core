"""担当の進捗の報告 (coord_report と coord.py reports) のテスト"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402
import coord_report  # noqa: E402
import ledger_central  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# 試しの実行環境: 窓口の inbox へ送った通知を記録する (通知の送り方は実行環境のアダプターのテストで確認する)
FAKE_RUNTIME = '''
STATUS = []
def notify(run_id, subject, body, cfg=None, runner=None, timeout=60):
    STATUS.append({'run_id': run_id, 'subject': subject, 'body': body})
    return True, ''
'''


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.coord_dir = os.path.join(self.root, 'coord')
        os.makedirs(os.path.join(self.coord_dir, 'dashboard'))

    def registry(self, config):
        with open(os.path.join(self.coord_dir, 'config.json'), 'w') as f:
            json.dump(config, f)
        path = os.path.join(self.root, 'run_a.json')
        with open(path, 'w') as f:
            json.dump({'coord_dir': self.coord_dir}, f)
        return path


class FindChild(Base):
    def test_finds_child_by_session(self):
        path = self.registry({'children': {'child-k': 'sid-k'}})
        coord_dir, _, name = coord_report.find_child('sid-k', [path])
        self.assertEqual((coord_dir, name), (self.coord_dir, 'child-k'))

    def test_unknown_session_and_broken_entries_are_skipped(self):
        path = self.registry({'children': {'child-k': 'sid-k'}})
        broken = os.path.join(self.root, 'run_b.json')
        with open(broken, 'w') as f:
            f.write('{}')
        self.assertIsNone(coord_report.find_child('sid-zz', [broken, path]))
        self.assertIsNone(coord_report.find_child(None, [path]))


class Main(Base):
    def run_main(self, config, text='凡例の枠を描いた', args=None):
        path = self.registry(config)
        with FakeLayers(runtime={'impl': FAKE_RUNTIME}) as fl, \
                mock.patch.object(coord_report.layers, 'registry_files', return_value=[path]), mock.patch.object(sys, 'argv', ['coord-report', *(args or [text])]), \
                mock.patch.dict(os.environ, {coord_report.runtime.session_env(): 'sid-k'}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return coord_report.main(), list(fl.module('runtime').STATUS)

    def test_supported_coordinator_gets_a_file_not_a_message(self):
        code, sent = self.run_main({'children': {'child-k': 'sid-k'}, 'child_reports': True, 'run_id': 'run-a'})
        self.assertEqual(code, 0)
        self.assertEqual(sent, [])
        with open(os.path.join(self.coord_dir, 'dashboard', 'reports', 'child-k.jsonl')) as f:
            self.assertEqual(json.loads(f.readline())['text'], '凡例の枠を描いた')

    def test_older_coordinator_falls_back_to_status(self):
        # child_reports の無い窓口は報告のファイルを読まないので、status で送る
        code, sent = self.run_main({'children': {'child-k': 'sid-k'}, 'run_id': 'run-a'})
        self.assertEqual(code, 0)
        self.assertEqual(sent, [{'run_id': 'run-a', 'subject': 'child-k: 進捗', 'body': '凡例の枠を描いた'}])
        self.assertFalse(os.path.exists(os.path.join(self.coord_dir, 'dashboard', 'reports')))

    def test_written_text_check_refuses_before_keeping(self):
        # 担当が窓口へ送る文と同じ、書いて残す文のチェック (窓口のフォルダの coord_common) に当たれば残さない
        import coord_checkpoint
        fake = mock.Mock(written_text_errors=lambda t: ['言い換えがある'] if '言い換え' in t else [])
        with mock.patch.object(coord_checkpoint, 'load_common', return_value=fake):
            code, _ = self.run_main({'children': {'child-k': 'sid-k'}, 'child_reports': True, 'run_id': 'run-a'}, text='言い換えの文')
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(os.path.join(self.coord_dir, 'dashboard', 'reports', 'child-k.jsonl')))
            code, _ = self.run_main({'children': {'child-k': 'sid-k'}, 'child_reports': True, 'run_id': 'run-a'})
            self.assertEqual(code, 0)

    def test_check_shows_every_problem_and_sends_nothing(self):
        import coord_send_guard
        path = os.path.join(self.coord_dir, 'body.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('送る文')
        config = {'children': {'child-k': 'sid-k'}, 'child_reports': True, 'run_id': 'run-a'}
        for errors, want in ((['甲', '乙'], 1), ([], 0)):
            with mock.patch.object(coord_send_guard, 'text_errors', return_value=errors):
                code, sent = self.run_main(config, args=['check', path])
            self.assertEqual((code, sent), (want, []))
        self.assertEqual(self.run_main(config, args=['check', path + '-none'])[0], 2)
        for bad, why in ((path + '-none', 'ファイルが無い'), (path, 'UTF-8 でない')):
            if bad == path:
                with open(path, 'wb') as f:
                    f.write(b'\xff\xfe')
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.run_main(config, args=['check', bad])[0], 2)
            self.assertEqual(coord_report.check_pr(['--title', '題', path + '-none'])[0], 2)
            text = coord_report.unreadable(bad)
            for part in (bad, why, 'worktree の中 (.scratch/ など)'):
                self.assertIn(part, text)

    def test_session_outside_any_coordinator_fails(self):
        code, _ = self.run_main({'children': {'child-k': 'sid-zz'}, 'child_reports': True, 'run_id': 'run-a'})
        self.assertEqual(code, 1)


class Reports(Base):
    def setUp(self):
        super().setUp()
        dash = os.path.join(self.coord_dir, 'dashboard')
        patches = [mock.patch.object(coord_common, 'REPORTS', os.path.join(dash, 'reports')),
                   mock.patch.object(coord_common, 'REPORTS_READ', os.path.join(dash, 'reports-read.json')),
                   mock.patch.object(coord, 'REPORTS_READ', os.path.join(dash, 'reports-read.json')),
                   mock.patch.object(coord, 'load_config', return_value={'children': {'child-k': 'sid-k', 'child-q': 'sid-q'}})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.state = os.path.join(dash, 'state.json')
        with open(self.state, 'w', encoding='utf-8') as f:
            json.dump({'ledger': {'found': [{'id': 'row-m', 'status': '数え始め', 'mover': {'kind': 'child', 'name': 'child-k'}}]}}, f)
        self.central = mock.patch.object(ledger_central, 'write_state', side_effect=lambda path, state, actor, write, read, **k: write(path, state) or [])
        for p in (mock.patch.object(coord, 'STATE', self.state), self.central):
            p.start()
            self.addCleanup(p.stop)
        coord_report.append_report(self.coord_dir, 'child-k', '目盛り 1')

    def read(self, peek=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.reports(argparse.Namespace(peek=peek))
        return out.getvalue()

    def test_read_once_then_only_new_ones(self):
        self.assertIn('目盛り 1', self.read())
        self.assertIn('未読の報告はない', self.read())
        coord_report.append_report(self.coord_dir, 'child-k', '目盛り 2')
        out = self.read()
        self.assertIn('目盛り 2', out)
        self.assertNotIn('目盛り 1', out)

    def row_status(self):
        with open(self.state, encoding='utf-8') as f:
            return json.load(f)['ledger']['found'][0]['status']

    def test_reading_writes_the_row_report_to_the_ledger_first(self):
        # 監視が見る前に窓口が読んでも、タスクの報告はタスクの今の文になる
        coord_report.append_report(self.coord_dir, 'child-k', 'row-m 続ける: 棚を数えた')
        self.assertIn('棚を数えた', self.read())
        self.assertIn('row-m 続ける: 棚を数えた', self.row_status())
        self.assertEqual(coord_common.unread_reports(), {})

    def test_a_look_that_is_not_used_is_told_for_the_own_row_only(self):
        note = lambda text, child='child-k': coord_report.unused_look_note(self.coord_dir, child, text)  # noqa: E731
        self.assertIn('使われない', note('row-m 続ける: 次は 2015-04-12 10:00 に見る'))
        for text in ('row-m 続ける: 棚を数えた', 'row-x 続ける: 次は 2015-04-12 10:00 に見る', '次は 2015-04-12 10:00 に見る'):
            self.assertIsNone(note(text), text)
        self.assertIsNone(note('row-m 続ける: 次は 2015-04-12 10:00 に見る', 'child-x'))
        os.remove(self.state)  # 作業の記録を読めなくても、報告は止めない
        self.assertIsNone(note('row-m 続ける: 次は 2015-04-12 10:00 に見る'))

    def test_reports_stay_unread_when_the_ledger_cannot_be_written(self):
        coord_report.append_report(self.coord_dir, 'child-k', 'row-m 続ける: 棚を数えた')
        with mock.patch.object(ledger_central, 'write_state', side_effect=ledger_central.LedgerUnavailable('止まった')), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.read()
        self.assertEqual(len(coord_common.unread_reports()['child-k']), 2)
        self.assertEqual(self.row_status(), '数え始め')

    def test_peek_keeps_unread(self):
        self.read(peek=True)
        self.assertEqual(len(coord_common.unread_reports()['child-k']), 1)

    def test_child_without_reports_is_absent(self):
        self.assertEqual(list(coord_common.unread_reports()), ['child-k'])

    def test_lines_added_after_listing_stay_unread(self):
        # 一覧を取った後に担当が書き足した行は、未読のまま残す
        real = coord.unread_reports

        def add_after_listing():
            rows = real()
            coord_report.append_report(self.coord_dir, 'child-k', '書き足しの行')
            return rows
        with mock.patch.object(coord, 'unread_reports', side_effect=add_after_listing):
            self.read()
        self.assertEqual([r['text'] for r in coord_common.unread_reports()['child-k']], ['書き足しの行'])

    def test_report_of_closed_child_stays_readable(self):
        # 閉じた担当が config.json から消えても、読んでいない報告は読める
        with mock.patch.object(coord, 'load_config', return_value={'children': {}}):
            self.assertIn('目盛り 1', self.read())

    def test_broken_line_does_not_stop_reading(self):
        with open(os.path.join(self.coord_dir, 'dashboard', 'reports', 'child-k.jsonl'), 'ab') as f:
            f.write(b'{"at": "broken\n\xff\xfe\n')
        coord_report.append_report(self.coord_dir, 'child-k', '壊れた後の行')
        rows = coord_common.read_reports('child-k')
        self.assertEqual((len(rows), rows[-1]['text']), (4, '壊れた後の行'))


class TaskText(Base):
    """coord-report task: 手渡しの文で切れたタスクの全文・元の 1 通・その id の commit を、担当が読むだけで引ける"""
    RUNTIME = "def pattern(key):\n    return {'message_id_written': r'msg_[0-9a-f]{12}'}.get(key)\n"

    def setUp(self):
        super().setUp()
        long_what = '色の表の修正 3 つ: ' + '(1) 凡例の順を替える ' * 20
        state = {'ledger': {'fixes': [{'id': 'F-colors-1', 'what': long_what, 'from': '振り返り msg_0123456789ab', 'needs': '次の担当に渡す',
                                       'status': '窓口が受けた', 'revisit_at': '2015-03-28 10:00', 'mover': {'kind': 'child', 'name': 'w-a'},
                                       'blocked_by': [{'on': '次の担当', 'what': '立つとまとめて渡せる'}]}]},
                 'ledger_done': [{'id': 'F-old-2', 'what': '済んだ直し', 'from': '窓口', 'note': '入った'}]}
        with open(os.path.join(self.coord_dir, 'dashboard', 'state.json'), 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)
        self.long_what = long_what

    def text(self, row_id, message=None):
        with FakeLayers(runtime={'impl': self.RUNTIME}):
            return coord_report.task_text(self.coord_dir, row_id, message=message or (lambda mid: None),
                                          commits=lambda rid: [f'abc1234 2015-03-28 09:00 {rid} を直す'])

    def test_full_fields_message_and_commits(self):
        out = self.text('F-colors-1', message=lambda mid: {'subject': '振り返りの結果', 'body': '1. 全文が見えない\n2. チェックが遅い'} if mid == 'msg_0123456789ab' else None)
        self.assertIn(self.long_what, out)  # 手渡しの文の 160 字で切らない
        self.assertIn('要るもの: 次の担当に渡す', out)
        self.assertIn('待つもの: 次の担当', out)
        self.assertIn('動かす人 child:w-a', out)
        self.assertIn('元の 1 通 msg_0123456789ab', out)
        self.assertIn('2. チェックが遅い', out)
        self.assertIn('abc1234 2015-03-28 09:00 F-colors-1 を直す', out)

    def test_closed_rows_and_unknown_ids(self):
        out = self.text('F-old-2')
        self.assertIn('区分 閉じた', out)
        self.assertIn('閉じた理由: 入った', out)
        self.assertIsNone(self.text('F-none'))
        self.assertIn('inbox から引けなかった', self.text('F-colors-1'))

    def test_hand_text_points_to_the_command(self):
        import coord_movers
        with FakeLayers():
            self.assertIn('coord-report task <タスクの id>', coord_movers.hand_text([{'id': 'F-colors-1', 'what': 'x'}], 'w-a'))


class WordsHelp(unittest.TestCase):
    def test_help_ends_with_the_words_of_the_layer(self):
        """報告とチケットのどちらの help にも、レイヤーが置いた語の表が出る。レイヤーに無いとき・表の関数が落ちたときも help は出る"""
        import coord_checkpoint
        table = "def words():\n    return '止まる語: ひかえ→記録 100%'\nWRITTEN_WORDS_HELP = words\n"
        for impl, shown in ((table, True), ('', False), ('def words():\n    raise ValueError\nWRITTEN_WORDS_HELP = words\n', False)):
            with FakeLayers(personal={'impl': impl}):
                for run in (lambda: self.report_help(), lambda: coord_checkpoint.main(['--help'])):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), contextlib.suppress(SystemExit):
                        run()
                    self.assertGreater(len(out.getvalue()), 200)
                    self.assertEqual('ひかえ→記録 100%' in out.getvalue(), shown)

    def report_help(self):
        with mock.patch.object(sys, 'argv', ['coord-report', '--help']):
            coord_report.main()


class EditCard(unittest.TestCase):
    """担当が自分のカードの段階・今・次を直す (「stage を直して」と窓口へ頼まずに済むように)"""

    def setUp(self):
        self.calls = []

    def run_fake(self, code=0, err=''):
        def run(args, **kw):
            self.calls.append(args)
            return mock.Mock(returncode=code, stderr=err, stdout='')
        return run

    def test_stage_now_next_go_to_child_edit_of_own_card(self):
        for field in ('stage', 'now', 'next'):
            self.assertIsNone(coord_report.edit_card('/coord', 'child-k', field, ' 保留: 印刷のサンプル ', run=self.run_fake()))
        self.assertEqual(self.calls[0][1:], ['/coord/coord.py', 'child', 'edit', 'child-k', '--field', 'stage', '--value', '保留: 印刷のサンプル'])
        self.assertEqual([c[-3] for c in self.calls], ['stage', 'now', 'next'])

    def test_title_badge_and_empty_values_are_refused_without_calling(self):
        for field, value in (('title', 'x'), ('badge', 'done'), ('stage', '  ')):
            self.assertIsNotNone(coord_report.edit_card('/coord', 'child-k', field, value, run=self.run_fake()))
        self.assertEqual(self.calls, [])

    def test_the_child_can_clear_its_wait_but_not_the_other_fields(self):
        self.assertIsNone(coord_report.edit_card('/coord', 'child-k', 'wait-until', ' ', run=self.run_fake()))
        self.assertEqual(self.calls[-1][-4:], ['--field', 'wait_until', '--value', ''])
        for field in ('stage', 'now', 'next'):
            self.assertEqual(coord_report.edit_card('/coord', 'child-k', field, '', run=self.run_fake()), '値が空')

    def test_wait_until_goes_to_the_wait_until_field_with_a_time_and_what(self):
        """時刻を待って止まるときは wait-until に「<時刻> <何を待つか>」を書く (止まる前の検査と監視が読む)"""
        self.assertIsNone(coord_report.edit_card('/coord', 'child-k', 'wait-until', '2015-03-28 09:00 朝の確認', run=self.run_fake()))
        self.assertEqual(self.calls[0][-4:], ['--field', 'wait_until', '--value', '2015-03-28 09:00 朝の確認'])
        for bad in ('明日の朝', '2015-03-28 09:00', '3/28 09:00 朝の確認'):
            self.assertIn('wait-until は', coord_report.edit_card('/coord', 'child-k', 'wait-until', bad, run=self.run_fake()))
        self.assertEqual(len(self.calls), 1)

    def test_every_field_edit_card_sends_is_accepted_by_child_edit(self):
        """edit_card が渡す欄の名前は、窓口の coord.py child edit の --field が受け付ける名前と同じ (ずれると担当のカードの更新が毎回落ちる)"""
        import re as _re
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template', 'coord.py'), encoding='utf-8').read()
        m = _re.search(r"child\.add_parser\('edit'\)\n.*?choices=\(([^)]*)\)", src, _re.S)
        accepted = set(_re.findall(r"'([a-z_]+)'", m.group(1)))
        for field in coord_report.CARD_FIELDS:
            self.calls.clear()
            value = '2015-03-28 09:00 朝の確認' if field == 'wait-until' else 'x'
            self.assertIsNone(coord_report.edit_card('/coord', 'child-k', field, value, run=self.run_fake()))
            self.assertIn(self.calls[0][-3], accepted, field)

    def test_failure_of_child_edit_is_returned(self):
        self.assertIn('無い', coord_report.edit_card('/coord', 'child-k', 'stage', 's', run=self.run_fake(1, 'child-k のカードが無い')))

    def test_without_arguments_the_card_is_shown_and_not_changed(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'dashboard'))
            path = os.path.join(d, 'dashboard', 'state.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'children': [{'key': 'child-k', 'stage': '着手', 'now': '棚を数えている', 'wait_until': '2015-03-28 09:00 朝の確認'}]}, f)

            def show(child):
                with mock.patch.object(coord_report, 'find_child', return_value=(d, {}, child)), mock.patch.object(coord_report, 'edit_card') as edit, \
                        mock.patch.object(sys, 'argv', ['coord-report', 'card']), \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    code = coord_report.main()
                edit.assert_not_called()
                return code, out.getvalue()
            self.assertEqual(show('child-k'), (0, 'stage: 着手\nnow: 棚を数えている\nnext: (空)\nwait-until: 2015-03-28 09:00 朝の確認\n'))
            self.assertEqual(show('child-x'), (1, ''))

    def test_the_time_is_kept_only_when_the_worker_wrote_its_own_now(self):
        for who, field, kept in (('child-k', 'now', True), ('child-k', 'next', False), ('child-q', 'now', False), ('', 'now', False)):
            card = {'key': 'child-k'}
            edit = mock.MagicMock()
            edit.return_value.__enter__.return_value = {'children': [card]}
            with mock.patch.object(coord, 'StateEdit', edit), mock.patch.object(coord_common, 'written_text_errors', return_value=[]), \
                    mock.patch.dict(os.environ, {'COORD_FROM_CHILD': who}), contextlib.redirect_stdout(io.StringIO()):
                coord.child_edit(argparse.Namespace(key='child-k', field=field, value='x'))
            self.assertEqual((card[field], 'now_set_at' in card), ('x', kept), (who, field))

    def test_several_fields_in_one_call(self):
        """本人の答えが届くたびに stage・now・next を 3 回打たずに済むよう、欄と値の組を並べて受ける (1 組の形もそのまま)"""
        self.assertEqual(coord_report.card_pairs(['stage', '答え待ち', 'now', 'A', 'next', 'B']),
                         [('stage', '答え待ち'), ('now', 'A'), ('next', 'B')])
        self.assertEqual(coord_report.card_pairs(['next', 'B']), [('next', 'B')])
        self.assertEqual(coord_report.card_pairs(['now', 'A', 'wait-until', '2015-03-28 09:00 朝の確認']), [('now', 'A'), ('wait-until', '2015-03-28 09:00 朝の確認')])
        for bad in ([], ['stage'], ['stage', 'a', 'now'], ['stage', 'a', 'stage', 'b'], ['title', 'x']):
            self.assertIsNone(coord_report.card_pairs(bad), bad)

    def test_several_fields_stop_at_the_first_failure(self):
        found = ('/coord', {}, 'child-k')
        with mock.patch.object(coord_report, 'find_child', return_value=found), \
                mock.patch.object(coord_report, 'edit_card', side_effect=[None, '直せなかった', None]) as edit, \
                mock.patch.object(sys, 'argv', ['coord-report', 'card', 'stage', 's', 'now', 'n', 'next', 'x']), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(coord_report.main(), 2)
        self.assertEqual([c.args[2] for c in edit.call_args_list], ['stage', 'now'])
        self.assertIn('stage', out.getvalue())


class SendToOther(unittest.TestCase):
    """担当がほかの担当へ、窓口の受信箱を通さずに送る"""
    CONFIG = {'children': {'child-k': 'sid-k', 'child-m': 'sid-m'}}

    def run_to(self, *args, code=0):
        self.calls = []

        def run(argv, **kw):
            self.calls.append((argv, kw['env']))
            return argparse.Namespace(returncode=code, stdout='', stderr='送れない' if code else '')
        with mock.patch.object(coord_report, 'find_child', return_value=('/coord', self.CONFIG, 'child-k')), \
                mock.patch.object(coord_report.subprocess, 'run', run), \
                mock.patch.object(coord_report.send_to_other, '__defaults__', (run,)), \
                mock.patch.object(coord_report, 'written_text_errors', side_effect=lambda d, t: ['鍵の値がある'] if '鍵' in t else []), \
                mock.patch.object(sys, 'argv', ['coord-report', 'to', *args]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            return coord_report.main(), err.getvalue()

    def test_later_is_passed_on_and_asks_for_no_answer(self):
        for args in (('child-m', '--later', '棚の札を刷り終えた'), ('--later', 'child-m', '棚の札を刷り終えた')):
            self.assertEqual(self.run_to(*args)[0], 0)
            argv, _ = self.calls[-1]
            self.assertEqual((argv[3], argv[-1]), ('child-m', '--later'))
            self.assertTrue(argv[5].endswith('棚の札を刷り終えた'))  # 返し方の行を付けない
        self.assertEqual(self.run_to('child-m', '--later')[0], 2)

    def test_a_message_that_wants_no_reply_is_sent_and_points_to_later(self):
        run = lambda argv, **kw: argparse.Namespace(returncode=0, stdout='届いた', stderr='')  # noqa: E731
        with mock.patch.object(coord_report, 'written_text_errors', return_value=[]):
            def out(text, **kw):
                return coord_report.send_to_other('/coord', {'children': {'child-m': 's'}}, 'child-k', 'child-m', text, run=run, **kw)[1]
            self.assertIn('--later', out('棚の札を刷り終えた。返事は不要です'))
            self.assertEqual(out('棚の札を刷り終えた。返事は不要です', later=True), '届いた')
            self.assertEqual(out('棚の札を見てほしい'), '届いた')

    def test_goes_through_the_coordinators_send_with_the_senders_name(self):
        self.assertEqual(self.run_to('child-m', '余白を 8px にした')[0], 0)
        (argv, env), = self.calls
        self.assertEqual(argv[1:5], ['/coord/coord.py', 'send', 'child-m', '--text'])
        self.assertTrue(argv[5].startswith('窓口の担当 child-k からです'))
        self.assertIn('余白を 8px にした', argv[5])
        self.assertIn('承認の代わりにもなりません', argv[5].split('\n')[0])
        self.assertIn('coord-report to child-k', argv[5])
        self.assertEqual((env['COORD_AUTO_SEND'], env['COORD_FROM_CHILD']), ('1', 'child-k'))

    def test_bad_targets_and_texts_are_not_sent(self):
        for args, why in ((('child-x', '文'), 'child-m'), (('child-k', '文'), '自分'), (('child-m', ' '), '使い方'), (('child-m',), '使い方'), (('child-m', '鍵'), '鍵の値')):
            code, err = self.run_to(*args)
            self.assertEqual((code, self.calls), (2, []), args)
            self.assertIn(why, err)

    def test_failure_is_reported(self):
        self.assertEqual(self.run_to('child-m', '文', code=4), (4, '送れない\n'))


class NoneForCoordinatorIsNotAnAsk(unittest.TestCase):
    """窓口に頼むことが なし・不要 の類なら依頼に数えず、BUSY-DUE に出さない"""

    def test_none_variants_are_not_asks_and_real_asks_still_are(self):
        for t in ('凡例を直した。窓口に頼むこと: なし', '窓口に頼むこと：無し', '窓口に頼むこと: 不要', '窓口に頼むこと: 要らない'):
            self.assertFalse(coord_report.report_asks(t), t)
            self.assertFalse(coord_common.report_asks(t), t)
        for t in ('窓口に頼むこと: 色サンプルを本人に見せて', '窓口に頼むこと：目盛りの幅を決めて'):
            self.assertTrue(coord_report.report_asks(t), t)
            self.assertTrue(coord_common.report_asks(t), t)


if __name__ == '__main__':
    unittest.main()
