"""本人の決定を担当ごとに記録する表 (coord_decisions) のテスト: 担当が付ける扱いの記録 (mark) の決まり、記録の無い決定が残っているときの止め方、計画に入れたという記録を見直す時刻、本人の書き込みの通知の仕方"""
import argparse
import contextlib
import io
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
sys.path.insert(0, os.path.join(HERE, '..'))
import coord  # noqa: E402
import coord_decisions as cd  # noqa: E402
import coord_decision  # noqa: E402
from fakes import FakeLayers  # noqa: E402

NOW = '2015-02-17 10:00:02'


class Ledger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name

    def add(self, idx=0, children=('child-a',), question='item-scale'):
        return cd.add_relayed(self.dash, idx, {'question_id': question, 'choices': ['縮尺の帯を地図の下に置く'], 'note': '', 'at': '2015-02-16 10:00:01'},
                              '縮尺のフォルダ', list(children), NOW)

    def test_relay_adds_one_row_per_child_and_does_not_duplicate(self):
        self.assertEqual(self.add(children=('child-a', 'child-b')), ['d0-child-a', 'd0-child-b'])
        self.assertEqual(self.add(children=('child-a',)), [])
        self.assertEqual(len(cd.read_rows(self.dash)), 2)

    def test_child_marks_only_own_decision(self):
        self.add(children=('child-a', 'child-b'))
        with self.assertRaises(KeyError):
            cd.set_mark(self.dash, 'd0-child-b', 'child-a', {'kind': 'none', 'reason': '色の名前を聞いただけ'}, NOW)
        cd.set_mark(self.dash, 'd0-child-a', 'child-a', {'kind': 'none', 'reason': '色の名前を聞いただけ'}, NOW)
        self.assertTrue(all(r.get('mark') for r in cd.read_rows(self.dash) if r['child'] == 'child-a'))

    def test_a_wrong_id_names_the_right_one(self):
        """番号だけ・ほかの担当の名前で付けようとした担当に、流し直す id を見せる"""
        self.add(idx=0, children=('child-a', 'child-b'))
        self.add(idx=1, children=('child-a',))
        self.add(idx=10, children=('child-a',))

        def error(rid, child='child-a', **kw):
            with self.assertRaises(KeyError) as e:
                cd.set_mark(self.dash, rid, child, self.NONE, NOW, **kw)
            return e.exception.args[0]
        self.assertIn('近い id: d1-child-a。', error('d1'))  # d10 は別の番号
        self.assertIn('近い id: d0-child-a。', error('d0-child-b'))
        self.assertIn('近い id: d0-child-a・d0-child-b。', error('d0', child=None))  # 窓口は全部の担当の物
        self.assertIn('近い id: d0-child-b。', error('d0', child='child-c', asked={'d0-child-b'}))
        self.assertIn('coord-decision list --all', error('d7'))
        self.assertNotIn('近い id', error('d7'))
        self.assertFalse(any(r.get('mark') for r in cd.read_rows(self.dash)))

    def asked(self, *pairs):
        with open(os.path.join(self.dash, 'events.jsonl'), 'w', encoding='utf-8') as f:
            for ref, child in pairs:
                f.write(json.dumps({'op': 'add', 'kind': 'child_ask', 'key': 'msg:' + ref, 'child': child, 'body': '図の案'}) + '\n')

    NONE = {'kind': 'none', 'reason': '色の名前を聞いただけ'}

    def test_draft_sent_as_a_report_has_an_asker_too(self):
        with open(os.path.join(self.dash, 'events.jsonl'), 'w', encoding='utf-8') as f:
            for kind, ref, child in (('child_flag', 'm-5', 'child-a'), ('coord_send', 'm-6', 'child-b')):
                f.write(json.dumps({'op': 'add', 'kind': kind, 'key': 'msg:' + ref, 'child': child}) + '\n')
        self.assertEqual((cd.asker_of({'reply_to': 'm-5'}, self.dash), cd.asker_of({'reply_to': 'm-6'}, self.dash)), ('child-a', None))

    def test_decision_kept_under_a_task_id_belongs_to_the_child_that_asked(self):
        """担当の欄の無いチケットへの答えがタスクの id で記録され、担当が「自分の決定だけ」と断られた"""
        self.asked(('m-7', 'child-a'), ('m-8', 'child-b'))
        self.add(0, children=('T-map',)); self.add(1, children=('child-b',), question='item-x')
        items = {'item-scale': {'reply_to': 'm-7'}, 'item-x': {'reply_to': 'm-7'}}
        got = cd.asked_ids(cd.read_rows(self.dash), ['child-a'], {'child-a', 'child-b'}, items, self.dash)
        self.assertEqual(got, {'d0-T-map'})  # 今いる担当の名前で記録された物は、その担当の物
        with self.assertRaises(KeyError):
            cd.set_mark(self.dash, 'd0-T-map', ['child-a'], self.NONE, NOW)
        cd.set_mark(self.dash, 'd0-T-map', ['child-a'], self.NONE, NOW, asked=got)
        self.assertIsNone(cd.asker_of({'reply_to': 'm-9'}, self.dash))
        self.assertIsNone(cd.asker_of({}, self.dash))

    def test_same_task_asked_by_two_children_is_split_by_row(self):
        self.asked(('m-7', 'child-a'), ('m-8', 'child-b'))
        self.add(0, children=('T-map',)); self.add(1, children=('T-map',), question='item-legend')
        items, rows = {'item-scale': {'reply_to': 'm-7'}, 'item-legend': {'reply_to': 'm-8'}}, cd.read_rows(self.dash)
        known = {'child-a', 'child-b'}
        self.assertEqual(cd.asked_ids(rows, ['child-a'], known, items, self.dash), {'d0-T-map'})
        self.assertEqual(cd.asked_ids(rows, ['child-b'], known, items, self.dash), {'d1-T-map'})
        with self.assertRaises(KeyError):
            cd.set_mark(self.dash, 'd1-T-map', ['child-a'], self.NONE, NOW, asked={'d0-T-map'})

    def test_closed_child_keeps_its_own_decisions(self):
        """閉じた担当の名前で記録された決定のうち、引き継いだ担当が自分で聞いた物だけを数える"""
        self.asked(('m-1', 'child-old'), ('m-2', 'child-a'))
        self.add(0, children=('child-old',)); self.add(1, children=('child-old',), question='item-legend'); self.add(2, children=('child-old',), question='item-none')
        items = {'item-scale': {'reply_to': 'm-1'}, 'item-legend': {'reply_to': 'm-2'}, 'item-none': {}}
        self.assertEqual(cd.asked_ids(cd.read_rows(self.dash), ['child-a'], {'child-a'}, items, self.dash), {'d1-child-old'})

    def test_summary_counts_marks(self):
        self.add(0)
        self.add(1, question='item-legend')
        cd.set_mark(self.dash, 'd0-child-a', 'child-a', {'kind': 'in', 'where': 'docs/map.md:4', 'quote': '帯を地図の下に置く'}, NOW)
        self.assertIn('入れた場所あり 1・計画に入れただけ 0・後にする 0・形に効かない 0・質問に答えた 0・記録なし 1', cd.summary(cd.read_rows(self.dash), 'child-a'))


class NoneHelp(unittest.TestCase):
    def test_help_says_none_is_not_for_done_answers(self):
        """--none を作業が済んだ答えに付けて、はじかれてから知る往復を減らす (help に書く)"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            coord_decision.main(['mark', '--help'])
        self.assertIn('作業が済んだ答えには使えない', out.getvalue().replace('\n', '').replace(' ', ''))
        self.assertIn('作業が済んだ答えには使えない', coord_decision.__doc__)


class MarkErrors(unittest.TestCase):
    def test_in_needs_file_line_and_quote(self):
        self.assertTrue(cd.mark_errors('in', where='docs/map.md', quote='帯を地図の下に置く'))
        self.assertTrue(cd.mark_errors('in', where='docs/map.md:4', quote=''))
        self.assertEqual(cd.mark_errors('in', where='docs/map.md:4', quote='縮尺の帯を下に置く'), [])

    def test_later_needs_owner_words(self):
        # 担当の判断だけで後に回すと、本人に聞き直さないまま止まる
        errors = cd.mark_errors('later', when='2015-02-27 14:30', wait='配色の見本', owner_said=None)
        self.assertTrue(any(f'{cd.ask_kind()} で本人に聞く' in e for e in errors))  # 質問の呼び名は実行環境の言葉
        self.assertEqual(cd.mark_errors('later', when='2015-02-27 14:30', wait='配色の見本', owner_said='見本が届いてから選ぶ'), [])

    def test_none_needs_reason(self):
        self.assertTrue(cd.mark_errors('none', reason=''))
        self.assertEqual(cd.mark_errors('none', reason='色の名前を聞いただけで、地図の形は変わらない'), [])


class PlanMark(unittest.TestCase):
    """計画のメモ (.scratch・git が無視するファイル) を指す記録は、成果物に入れたという記録と分けて計画に入れたという記録にし、見直す時刻を求める (メモを指すだけでは、決定はまだ成果物に入っていない)"""
    def ns(self, where, revisit=None):
        return argparse.Namespace(where=where, quote='帯の案を設計に足す', when=None, wait=None, owner_said=None, reason=None, revisit=revisit)

    def test_scratch_becomes_plan_and_needs_revisit(self):
        mark, errors = cd.mark_from_args(self.ns('.scratch/map-notes/plan-a.md:5'))
        self.assertEqual(mark['kind'], 'plan')
        self.assertTrue(any('--revisit' in e for e in errors))
        mark, errors = cd.mark_from_args(self.ns('.scratch/map-notes/plan-a.md:5', '2015-02-27 15:30'))
        self.assertEqual((mark['kind'], mark['revisit'], errors), ('plan', '2015-02-27 15:30', []))

    def test_git_ignored_file_is_plan_and_tracked_dir_is_in(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(['git', 'init', '-q', d], check=True)
            with open(os.path.join(d, '.gitignore'), 'w') as f:
                f.write('notes/\n')
            self.assertEqual(cd.mark_from_args(self.ns('notes/plan.md:3', '2015-02-27 15:30'), cwd=d)[0]['kind'], 'plan')
            self.assertEqual(cd.mark_from_args(self.ns('docs/design.md:3'), cwd=d)[0]['kind'], 'in')

    def test_absolute_path_in_other_worktree_is_judged_by_its_own_git(self):
        """cwd と別のリポジトリのファイルを絶対パスで指したら、そのリポジトリの git で見る (cwd の git に聞くと git の外として計画に数えられた)"""
        with tempfile.TemporaryDirectory() as coord_dir, tempfile.TemporaryDirectory() as other:
            subprocess.run(['git', 'init', '-q', coord_dir], check=True)
            subprocess.run(['git', 'init', '-q', other], check=True)
            with open(os.path.join(other, '.gitignore'), 'w') as f:
                f.write('notes/\n')
            self.assertEqual(cd.mark_from_args(self.ns(os.path.join(other, 'docs/design.md:3')), cwd=coord_dir)[0]['kind'], 'in')
            self.assertEqual(cd.mark_from_args(self.ns(os.path.join(other, 'notes/plan.md:3'), '2015-02-27 15:30'), cwd=coord_dir)[0]['kind'], 'plan')

    def test_tool_dirs_outside_git_are_in_but_their_scratch_is_plan(self):
        """git の外に置く本番のファイルのフォルダ (レイヤーの値 tool_roots) のファイルは、git の外でも「入れた」と数える"""
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as home:
            root_a, root_b = os.path.join(home, 'tools-a'), os.path.join(home, 'tools-b')
            with FakeLayers(personal={'layer.json': {'tool_roots': [root_a, root_b]}}):
                sk = os.path.join(root_a, 'kit/scripts/run.py:12')
                self.assertEqual(cd.mark_from_args(self.ns(sk), cwd=d)[0]['kind'], 'in')
                self.assertEqual(cd.mark_from_args(self.ns(os.path.join(root_b, 'stop-check.py:10')), cwd=d)[0]['kind'], 'in')
                self.assertEqual(cd.mark_from_args(self.ns(os.path.join(root_a, 'x/.scratch/a.md:1'), '2015-02-27 15:30'), cwd=d)[0]['kind'], 'plan')
                self.assertEqual(cd.mark_from_args(self.ns(os.path.join(home, 'tools-a-other/a.py:1'), '2015-02-27 15:30'), cwd=d)[0]['kind'], 'plan')

    def test_due_plans_after_revisit(self):
        rows = [{'id': 'plan-a', 'mark': {'kind': 'plan', 'revisit': '2015-02-25 14:30'}},
                {'id': 'plan-b', 'mark': {'kind': 'plan', 'revisit': '2015-03-09 14:30'}},
                {'id': 'in-c', 'mark': {'kind': 'in', 'where': 'docs/map.md:1'}}]
        self.assertEqual([r['id'] for r in cd.due_plans(rows, '2015-02-25 15:30')], ['plan-a'])


class ChildCommand(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.coord_dir = tmp.name
        os.makedirs(os.path.join(tmp.name, 'dashboard'))
        self.dash = os.path.join(tmp.name, 'dashboard')
        cd.add_relayed(self.dash, 0, {'question_id': 'item-scale', 'choices': ['帯を下に置く']}, '縮尺のフォルダ', ['child-a'], NOW)
        p = mock.patch.object(coord_decision, 'find_child', return_value=(tmp.name, {}, 'child-a'))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(coord_decision, 'load', return_value=cd)
        p.start()
        self.addCleanup(p.stop)
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        with open(os.path.join(self.work.name, 'design.md'), 'w') as f:
            f.write('# 地図\n縮尺の帯を地図の下に置き、1 km ごとに目盛りを付ける\n')

    def run_cmd(self, *argv):
        cwd = os.getcwd()
        os.chdir(self.work.name)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                code = coord_decision.main(list(argv))
        finally:
            os.chdir(cwd)
        return code, out.getvalue() + err.getvalue()

    def test_later_without_owner_words_is_refused(self):
        code, msg = self.run_cmd('mark', 'd0-child-a', '--later', '2015-02-27 14:30', '--wait', '配色の見本')
        self.assertEqual(code, 2)
        self.assertIsNone(cd.read_rows(self.dash)[0]['mark'])

    def test_list_shows_unmarked(self):
        code, msg = self.run_cmd('list')
        self.assertEqual(code, 0)
        self.assertIn('記録なし 1', msg)

    def test_find_falls_back_to_each_word(self):
        # 語を全部含む答えが無ければ、1 語ずつの答えを並べる (全部の語で 0 件、1 語ずつなら見つかる探し漏れがあった)
        code, msg = self.run_cmd('find', '縮尺', '無い語')
        self.assertEqual(code, 0)
        self.assertIn('1 語ずつの件数: 「縮尺」1 件・「無い語」0 件', msg)
        self.assertIn('d0-child-a', msg)
        self.assertNotIn('本人:', msg)  # 答えの文は出さず、題だけ
        code, msg = self.run_cmd('find', 'd0')  # 題で見つけた決定を、番号で引き直して読む
        self.assertIn('本人:', msg)
        code, msg = self.run_cmd('find', '無い語', 'もっと無い語')
        self.assertIn('1 語ずつでも無い', msg)


    def test_find_includes_answers_not_relayed_to_any_worker(self):
        """担当へ渡していない本人の答え (窓口が持つチケットへの答え) も find に出す。題は一覧の記録から引く。渡した答えは二重に出さない"""
        with open(os.path.join(self.dash, 'answers.json'), 'w', encoding='utf-8') as f:
            json.dump([{'question_id': 'item-scale', 'choices': ['帯を下に置く'], 'at': '2015-02-20 10:03:17'},
                       {'question_id': 'coord-standing', 'choices': ['許す (作って確認、消す)'], 'note': '', 'at': '2015-02-21 08:41:53'}], f, ensure_ascii=False)
        with open(os.path.join(self.dash, 'state.json'), 'w', encoding='utf-8') as f:
            json.dump({'questions': [{'id': 'coord-standing', 'title': '確認用の見本の地図を作ってよいか', 'status': 'closed'}]}, f, ensure_ascii=False)
        code, msg = self.run_cmd('find', '見本の地図')
        self.assertIn('a1 「確認用の見本の地図を作ってよいか」 本人: 許す (作って確認、消す)', msg)
        code, msg = self.run_cmd('find', '帯を下に置く')
        self.assertIn('d0-child-a', msg)
        self.assertNotIn('a0 ', msg)


    def test_find_shows_one_answer_once(self):
        """同じ答えを何人もの担当へ渡しても 1 件にまとめ、1 語ずつの検索でも同じ答えを語の数だけ並べない"""
        row = lambda i, child, title: {'id': f'd{i}-{child}', 'child': child, 'answer_idx': i, 'title': title, 'choices': ['決めた'], 'answered_at': f'2015-02-2{i} 10:00:00'}  # noqa: E731
        rows = [row(1, 'child-a', '地図の色'), row(1, 'child-b', '地図の色'), row(2, 'child-a', '地図の幅')]
        self.assertEqual([x.split(' 「')[0].split(' ', 2)[2] for x in cd.search(rows, ['地図'])], ['d2-child-a', 'd1-child-a (ほか 1 人の担当にも渡した)'])
        self.assertIn('ほか 1 件', cd.search(rows, ['地図'], 1, rest=True)[-1])
        self.assertEqual(len(cd.search(rows, ['地図'], 1)), 1)  # 送る時のチェックは答えの行だけを使う
        self.assertEqual(cd.search(rows, ['child-a']), [])  # 担当の名前で、その担当の決定を全部は出さない
        self.assertEqual((len(cd.search(rows, ['d1'])), len(cd.search(rows, ['2']))), (1, 1))
        head, first, second = cd.search_each(rows, ['地図', '色'])
        self.assertEqual(head, '1 語ずつの件数: 「地図」2 件・「色」1 件')
        self.assertIn('d1-child-a 「地図の色」 (地図・色)', first)  # 当たった語の多い答えが先
        self.assertIn('d2-child-a', second)

    def write_reports(self, *texts):
        os.makedirs(os.path.join(self.dash, 'reports'), exist_ok=True)
        with open(os.path.join(self.dash, 'reports', 'child-a.jsonl'), 'w', encoding='utf-8') as f:
            for i, t in enumerate(texts):
                f.write(json.dumps({'at': f'2015-02-2{i} 11:1{i}', 'text': t}, ensure_ascii=False) + '\n')

    def test_find_and_list_show_the_last_work_report_of_the_decision(self):
        """決定に結んだ作業の報告の最後の 1 行を並べる (記録だけを見て、済んだ作業を「まだ」と報告した)"""
        self.write_reports('d0 の帯を描き始めた', '関わりのない報告', 'item-scale 済み: 帯を地図の下に置いた')
        code, msg = self.run_cmd('find', '縮尺')
        self.assertIn('作業の報告 (child-a 02-22 11:12): item-scale 済み: 帯を地図の下に置いた', msg)
        code, msg = self.run_cmd('list', '--all')
        self.assertIn('item-scale 済み', msg)

    def test_none_mark_is_refused_when_a_report_says_done(self):
        """作業の報告に「済み」がある決定に「形に効かない」を付けさせない。どこで済んだかを --in で記録させる"""
        self.write_reports('item-scale 済み: 帯を地図の下に置いた')
        code, msg = self.run_cmd('mark', 'd0-child-a', '--none', '操作の答えなので形に効かない')
        self.assertEqual(code, 2)
        self.assertIn('作業の報告に「済み」がある', msg)
        self.assertIsNone(cd.read_rows(self.dash)[0]['mark'])

    def test_only_the_decision_key_followed_by_done_counts(self):
        """「済み」は、決定に結ぶ id (決定の id・d<番号>・チケットの id) の直後のものだけを数える。「確認済み」「取り込み済み」で形に効かない記録を止めない"""
        for text in ('item-scale の画面は確認済み。本人の答えを待つ', 'd0-child-a のブランチは取り込み済み'):
            self.write_reports(text)
            self.assertIsNone(cd.done_report_for_none(cd.read_rows(self.dash)[0], cd.read_reports(self.dash), cd.read_items(self.dash)), text)
        for text in ('item-scale 済み: 帯を置いた', 'item-scale: 済み', 'd0-child-a は済んだ'):
            self.write_reports(text)
            self.assertTrue(cd.done_report_for_none(cd.read_rows(self.dash)[0], cd.read_reports(self.dash), cd.read_items(self.dash)), text)
        self.write_reports('item-scale の画面は確認済み')
        code, msg = self.run_cmd('mark', 'd0-child-a', '--none', '操作の答えなので形に効かない')
        self.assertEqual(code, 0, msg)


class MergedPrMark(unittest.TestCase):
    """マージで済んだ決定は --in "#<PR>@<マージの commit>" で付けられる。commit が共有のブランチに入り、--quote が commit の文にあるときだけ通す"""

    def test_merged_commit_passes_and_unmerged_or_wrong_quote_is_stopped(self):
        import coord_decisions as cd
        import subprocess as sp
        with FakeLayers(), tempfile.TemporaryDirectory() as origin, tempfile.TemporaryDirectory() as work:
            g = lambda d, *x: sp.run(['git', '-C', d, *x], capture_output=True, text=True, check=True)  # noqa: E731
            g(origin, 'init', '-q', '-b', 'main'); g(origin, 'config', 'user.email', 't@t'); g(origin, 'config', 'user.name', 't')
            with open(os.path.join(origin, 'a.ts'), 'w') as f:
                f.write('a\n')
            g(origin, 'add', '.'); g(origin, 'commit', '-qm', '凡例を地図の下に置く (#12)')
            merged = g(origin, 'rev-parse', 'HEAD').stdout.strip()
            g(origin, 'commit', '-q', '--allow-empty', '-m', 'Merge pull request #14 from x/y\n\n縮尺の帯を足す')
            merge14 = g(origin, 'rev-parse', 'HEAD').stdout.strip()
            sp.run(['git', 'clone', '-q', origin, work], capture_output=True, check=True)
            g(work, 'config', 'user.email', 't@t'); g(work, 'config', 'user.name', 't')
            g(work, 'commit', '-q', '--allow-empty', '-m', 'まだ出していない直し (#13)')
            local = g(work, 'rev-parse', 'HEAD').stdout.strip()
            ok = argparse.Namespace(where=f'#12@{merged[:10]}', quote='凡例を地図の下に置く', when=None, wait=None, owner_said=None, reason=None, revisit=None)
            mark, errors = cd.mark_from_args(ok, cwd=work)
            self.assertEqual((mark['kind'], errors), ('in', []))
            self.assertEqual(cd.quote_errors(f'#14@{merge14[:10]}', '縮尺の帯を足す', work), [])
            self.assertIn('入っていない', cd.quote_errors(f'#13@{local[:10]}', 'まだ出していない直し', work)[0])
            self.assertIn('PR #99 が無い', cd.quote_errors(f'#99@{merged[:10]}', '凡例を地図の下に置く', work)[0])  # PR の番号と結ばない commit
            self.assertIn('commit', cd.quote_errors(f'#12@{merged[:10]}', '別の決定の一文', work)[0])
            self.assertIn('既定の題', cd.quote_errors(f'#14@{merge14[:10]}', 'Merge pull request #14', work)[0])
            self.assertIn('無い', cd.quote_errors('#12@deadbeef00', '凡例を地図の下に置く', work)[0])
            self.assertIn('別のリポジトリ', cd.quote_errors(f'other#12@{merged[:10]}', '凡例を地図の下に置く', work)[0])
            self.assertTrue(cd.quote_errors(f'#12@{merged[:10]}', '凡例を地図の下に置く', None))  # worktree が分からない
            self.assertTrue(cd.mark_errors('in', where=f'#12@{merged[:10]}', quote=''))  # 引く文は要る
            sp.run(['git', '-C', work, 'remote', 'remove', 'origin'], capture_output=True, check=True)
            self.assertIn('git fetch', cd.quote_errors(f'#12@{merged[:10]}', '凡例を地図の下に置く', work)[0])  # 共有のブランチが無い

    def test_pr_merged_in_a_batch_is_marked_by_its_own_commits(self):
        """まとめて入れた PR のマージの commit には PR の題が無い。その PR の commit の文は通し、同じ組の別の PR の文は通さない"""
        import coord_decisions as cd
        import subprocess as sp
        with FakeLayers(), tempfile.TemporaryDirectory() as origin, tempfile.TemporaryDirectory() as work:
            g = lambda *x: sp.run(['git', '-C', origin, *x], capture_output=True, text=True, check=True).stdout.strip()  # noqa: E731
            g('init', '-q', '-b', 'main'); g('config', 'user.email', 't@t'); g('config', 'user.name', 't')
            g('commit', '-q', '--allow-empty', '-m', 'はじめ')
            for pr, text in (('21', '等高線を茶色にする'), ('22', '駅の名前を太くする')):
                g('checkout', '-q', '-b', f'pr{pr}', 'main'); g('commit', '-q', '--allow-empty', '-m', text)
            g('checkout', '-q', '-b', 'batch', 'main')
            stacked = {}
            for pr in ('21', '22'):
                g('merge', '-q', '--no-ff', '-m', f'Merge pull request #{pr} from x/pr{pr}', f'pr{pr}')
                stacked[pr] = g('rev-parse', 'HEAD')
            g('checkout', '-q', 'main'); g('merge', '-q', '--no-ff', '-m', 'Merge pull request #30 from x/batch\n\nまとめて入れる: #21 #22', 'batch')
            whole = g('rev-parse', 'HEAD')
            sp.run(['git', 'clone', '-q', origin, work], capture_output=True, check=True)
            self.assertEqual(cd.quote_errors(f'#21@{stacked["21"]}', '等高線を茶色にする', work), [])
            self.assertEqual(cd.quote_errors(f'#22@{stacked["22"]}', '駅の名前を太くする', work), [])
            self.assertIn('無い', cd.quote_errors(f'#22@{stacked["22"]}', '等高線を茶色にする', work)[0])  # 同じ組の別の PR の文
            self.assertIn('無い', cd.quote_errors(f'#21@{whole}', '駅の名前を太くする', work)[0])  # 組の全部のマージは、どの PR の文か分からない
            self.assertIn('既定の題', cd.quote_errors(f'#21@{stacked["21"]}', 'Merge pull request #21', work)[0])


class QuoteMustBeInFile(unittest.TestCase):
    """記録に引いた文がファイルに無ければ止める (ファイルに無い文を引いて記録できないようにする)"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        with open(os.path.join(self.dir, 'a.ts'), 'w', encoding='utf-8') as f:
            f.write('// 凡例の枠の太さを地図の縮尺から決める。\nconst x = 1\n')

    def test_quote_present_passes(self):
        import coord_decisions as cd
        self.assertEqual(cd.quote_errors('a.ts:1', '凡例の枠の太さを 地図の縮尺から決める。', self.dir), [])

    def test_quote_absent_is_stopped(self):
        import coord_decisions as cd
        errs = cd.quote_errors('a.ts:1', '凡例を左に寄せる', self.dir)
        self.assertTrue(errs and '--none' in errs[0])

    def test_unreadable_file_is_stopped(self):
        import coord_decisions as cd
        self.assertTrue(cd.quote_errors('nope/b.ts:3', '凡例の枠', self.dir))

    def test_line_only_on_the_shared_branch_passes_with_old_local_file(self):
        # 共有のブランチ (レイヤーが決めていなければリモートの既定のブランチ) にマージ済みの行は、窓口の worktree の同じファイルが古い版でも通す
        import coord_decisions as cd
        import subprocess as sp
        with FakeLayers(), tempfile.TemporaryDirectory() as origin, tempfile.TemporaryDirectory() as work:
            g = lambda d, *x: sp.run(['git', '-C', d, *x], capture_output=True, check=True)
            g(origin, 'init', '-q', '-b', 'main'); g(origin, 'config', 'user.email', 't@t'); g(origin, 'config', 'user.name', 't')
            with open(os.path.join(origin, 'a.ts'), 'w') as f:
                f.write('old\n')
            g(origin, 'add', '.'); g(origin, 'commit', '-qm', 'old')
            sp.run(['git', 'clone', '-q', origin, work], capture_output=True, check=True)
            with open(os.path.join(origin, 'a.ts'), 'w') as f:
                f.write('old\nexport const legendWidth = 2;\n')
            g(origin, 'commit', '-qam', 'new'); g(work, 'fetch', '-q', 'origin')
            self.assertEqual(cd.quote_errors('a.ts:2', 'export const legendWidth = 2;', work), [])
            self.assertTrue(cd.quote_errors('a.ts:2', 'ファイルに無い一行', work))


class DirectSameSession(unittest.TestCase):
    def test_coordinator_text_sent_under_the_other_name_is_not_direct(self):
        # child-a と child-b が 1 つのセッションを共有するとき、窓口が child-a 宛てに送った relay を、child-b への本人の書き込みと数えない
        import sync_live
        with tempfile.TemporaryDirectory() as dash, mock.patch.object(sync_live, 'DASH', dash), \
                mock.patch.object(sync_live, 'DIRECT_NOTIFIED', os.path.join(dash, 'direct.json')), \
                mock.patch.object(sync_live, 'load_config', return_value={'children': {'child-a': 's1', 'child-b': 's1', 'child-c': 's2'}}), \
                mock.patch.object(sync_live, 'notify_coordinator') as notify:
            body = '【本人の答え (原文のまま)】 凡例は地図の右下に置き、枠の線は細くする'
            with open(os.path.join(dash, 'sent-by-coord.json'), 'w') as f:
                json.dump({'child-a': [body]}, f)
            with open(os.path.join(dash, 'direct.json'), 'w') as f:
                json.dump({'child-b': 1, 'child-c': 1}, f)
            sync_live.notify_new_direct({'child-b': (body, 5), 'child-c': (body, 5)})
            self.assertEqual([c.args[0] for c in notify.call_args_list], ['DIRECT child-c'])

    def test_owner_words_in_the_auditor_session_do_not_go_to_the_coordinator(self):
        # 監査役の会話への本人の書き込みを窓口へ DIRECT で届けない (窓口の受信箱を埋める)
        import sync_live
        with tempfile.TemporaryDirectory() as dash, mock.patch.object(sync_live, 'DASH', dash), \
                mock.patch.object(sync_live, 'DIRECT_NOTIFIED', os.path.join(dash, 'direct.json')), \
                mock.patch.object(sync_live, 'load_config', return_value={'auditor': 'auditor-a', 'children': {'auditor-a': 's1', 'child-c': 's2'}}), \
                mock.patch.object(sync_live, 'notify_coordinator') as notify:
            with open(os.path.join(dash, 'direct.json'), 'w') as f:
                json.dump({'auditor-a': 1, 'child-c': 1}, f)
            sync_live.notify_new_direct({'auditor-a': ('凡例の枠を細く', 5), 'child-c': ('縮尺の帯も', 5)})
            self.assertEqual([c.args[0] for c in notify.call_args_list], ['DIRECT child-c'])
            with open(os.path.join(dash, 'direct.json')) as f:
                self.assertEqual(json.load(f)['auditor-a'], 5)

    def test_retro_sent_by_the_coordinator_is_not_direct(self):
        # 窓口が送った振り返りのコマンドを、DIRECT (本人が担当の会話に直接書いた) と出さない
        import sync_live
        import coord
        retro = '/retro'  # レイヤーの値 retro_command (振り返りのコマンド) の試しの値
        fake_runtime = (
            'SENT = []\n'
            'def send_to_session(cfg, sid, body, queue=True, tmp_dir=None):\n'
            '    SENT.append((sid, body))\n'
            '    return 0, "送った"\n')
        cfg = {'children': {'child-d': 's1', 'child-c': 's2'}}
        with FakeLayers(runtime={'impl': fake_runtime}, personal={'layer.json': {'retro_command': retro}}) as fl, \
                tempfile.TemporaryDirectory() as dash, mock.patch.object(sync_live, 'DASH', dash), mock.patch.object(coord, 'DASH', dash), \
                mock.patch.object(sync_live, 'DIRECT_NOTIFIED', os.path.join(dash, 'direct.json')), \
                mock.patch.object(sync_live, 'load_config', return_value=cfg), mock.patch.object(coord, 'load_config', return_value=cfg), \
                mock.patch.object(sync_live, 'notify_coordinator') as notify, \
                contextlib.redirect_stdout(io.StringIO()):
            sent = fl.module('runtime').SENT
            coord.child_retro(argparse.Namespace(key='child-d'))
            self.assertEqual(sent, [('s1', retro)])  # コマンドの前に窓口の頭書きを足さない。足すとエージェントがコマンドと読まない
            with open(os.path.join(dash, 'direct.json'), 'w') as f:
                json.dump({'child-d': 1, 'child-c': 1}, f)
            sync_live.notify_new_direct({'child-d': (retro, 5), 'child-c': (retro, 5)})
            # 窓口が送っていない担当の会話に出た同じ文は、本人が書いたものとして通知する
            self.assertEqual([c.args[0] for c in notify.call_args_list], ['DIRECT child-c'])
            sync_live.notify_new_direct({'child-d': ('閉じる前に凡例の色も', 9), 'child-c': (retro, 5)})
            self.assertEqual([c.args[0] for c in notify.call_args_list], ['DIRECT child-c', 'DIRECT child-d'])
            # カードを片付けた後の担当には、片付けたカードに記録したセッションへ送る
            state = os.path.join(dash, 'state.json')
            with open(state, 'w') as f:
                json.dump({'children_archived': [{'key': 'child-e', 'session': 's9'}]}, f)
            with mock.patch.object(coord, 'STATE', state):
                coord.child_retro(argparse.Namespace(key='child-e'))
                self.assertEqual(sent[-1], ('s9', retro))
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                    coord.child_retro(argparse.Namespace(key='child-z'))

    def test_no_retro_command_means_no_retro(self):
        """振り返りのコマンドが決まっていなければ流さない (流せないと言って止まる)。閉じる前の振り返りも求めない"""
        import coord
        with FakeLayers(), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                coord.child_retro(argparse.Namespace(key='child-d'))
            self.assertTrue(coord.retro_done('child-d'))


class SameSessionMarks(unittest.TestCase):
    def test_child_with_two_names_can_mark_either(self):
        # 2 つの名前を持つ担当は、どちらの名前のセッションからも扱いを記録できる
        with tempfile.TemporaryDirectory() as dash:
            cd.add_relayed(dash, 7, {'question_id': 'q', 'choices': ['A']}, 't', ['child-a'], NOW)
            cd.set_mark(dash, 'd7-child-a', ['child-b', 'child-a'], {'kind': 'none', 'reason': '色の名前を聞いただけで形は変わらない'}, NOW)
            self.assertEqual(cd.read_rows(dash)[0]['mark']['kind'], 'none')
            with self.assertRaises(KeyError):
                cd.set_mark(dash, 'd7-child-a', ['child-c'], {'kind': 'none', 'reason': 'x' * 8}, NOW)


class DirectDigest(unittest.TestCase):
    def test_same_child_within_30_minutes_is_one_notice(self):
        # 同じ担当の DIRECT が続けて窓口を再開させないよう、30 分の中は 1 通にまとめる
        import sync_live
        sent = []
        with tempfile.TemporaryDirectory() as dash, mock.patch.object(sync_live, 'DASH', dash):
            send = lambda s, b: sent.append((s, b))  # noqa: E731
            sync_live.queue_direct('child-f', '凡例', 0)
            sync_live.flush_direct(5_000, send)
            sync_live.queue_direct('child-f', '縮尺', 0)
            sync_live.queue_direct('child-f', '方位', 0)
            sync_live.flush_direct(5_900, send)  # 前の通知から 15 分。まだ送らない
            self.assertEqual([s for s, _ in sent], ['DIRECT child-f'])
            sync_live.flush_direct(6_900, send)  # 30 分を過ぎた。2 件を 1 通で送る
            self.assertEqual([s for s, _ in sent], ['DIRECT child-f', 'DIRECT child-f (2 件)'])
            self.assertIn('縮尺\n\n方位', sent[1][1])
            sync_live.flush_direct(9_000, send)
            self.assertEqual(len(sent), 2)


class SearchOwnerAnswers(unittest.TestCase):
    """本人が前に出した答えを語で探す (担当が窓口へ聞く前に引くためのもの)"""

    def test_all_words_newest_first(self):
        import coord_decisions as cd
        rows = [{'id': 'dec-a', 'title': '地図の凡例', 'choices': ['右下'], 'note': '凡例は右下に固定する。', 'answered_at': '2015-02-28 19:40'},
                {'id': 'dec-b', 'title': '地図の検索の欄', 'choices': ['右上'], 'note': '凡例と重なるので右上', 'answered_at': '2015-02-28 18:20'},
                {'id': 'dec-c', 'title': '色', 'choices': ['濃い青'], 'note': '', 'answered_at': '2015-03-01 09:10'}]
        out = cd.search(rows, ['凡例'])
        self.assertEqual([o.split()[2] for o in out], ['dec-a', 'dec-b'])
        self.assertEqual(len(cd.search(rows, ['凡例', '地図の凡例'])), 1)
        self.assertEqual(cd.search(rows, ['無い語']), [])


class MarkPointsAtCoordRecord(unittest.TestCase):
    """決定の印の入れた場所 (where) が窓口の記録 (dashboard の json) を指すなら止める
    (印が窓口の記録を指すと、決定が実行されないまま見えなくなる)"""

    def test_coord_records_are_refused_and_artifacts_pass(self):
        import coord_decisions as cd
        for w in ('dashboard/state.json:12', '/x/coord/dashboard/answers.json:3', 'dashboard/events.jsonl:9'):
            self.assertTrue(cd.mark_errors('in', where=w, quote='帯を地図の下に置く'), w)
        for w in ('docs/map.md:42', 'web/app/x.tsx:4', '/x/coord/dashboard/index.html:88', '/x/coord/coord_topics.py:14'):
            self.assertEqual(cd.mark_errors('in', where=w, quote='帯を地図の下に置く'), [], w)


if __name__ == '__main__':
    unittest.main()
