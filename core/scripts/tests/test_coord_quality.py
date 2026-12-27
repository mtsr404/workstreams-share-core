"""文を送るコマンドが、文に関わる記録を添える仕組みのテスト (どれも止めない)。
事実の言い違いは、送る前に元の記録が目の前にあれば気づきやすい。止める検査では事実は直らないので、記録を添えて見せる。
1. send の文に出る id (チケット・PR・タスク・担当) ごとに、今の記録を添える
2. 本人の答えを、結びつくタスクに close_candidate として付ける。待っていた PR が入ったタスクは窓口のスクリプトが閉じる。担当へ渡した答えも窓口のまとめに残す
3. 根拠の無い言い切りの報告には、頭に担当の推定 (確認していない) を付ける (下書きには付けない)"""
import argparse
import importlib.util
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
from fakes import CODEHOST, FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_report  # noqa: E402
import sync_live  # noqa: E402
import test_movers  # noqa: E402

ANSWERS = [{'question_id': 'item-p', 'choices': ['濃い色にする'], 'note': '', 'at': '2015-03-14 10:00:01',
            'relayed_at': '2015-03-14 10:00:02', 'relayed_to': ['worker-f']}]
STATE = {'todo': [{'id': 'item-p'}],
         'ledger': {'unassigned': [{'id': 'row-a', 'what': '凡例の色の案', 'status': '凡例の PR #201 を出した', 'mover': {'kind': 'child', 'name': 'worker-e'}},
                                   {'id': 'row-b', 'what': 'x', 'status': '#201 の配布待ち', 'mover': {'kind': 'coord'}},
                                   {'id': 'row-c', 'what': 'item-p の答えで描くかを決める', 'status': '答え待ち', 'mover': {'kind': 'owner', 'name': 'item-p'}},
                                   {'id': 'row-d', 'kind': 'fix', 'what': '目盛りの直し', 'pr': '#202', 'status': '直した', 'mover': {'kind': 'child', 'name': 'worker-e'}},
                                   # 閉じてはいけないタスク: 状態の文に PR の番号が経緯として書かれているだけ
                                   {'id': 'row-e', 'what': '定時の数え', 'status': '2015-03-14 09:30 済み: #203 の図を 2 枚描いた', 'mover': {'kind': 'coord'}},
                                   {'id': 'row-f', 'what': '古い部品', 'status': '#201 の後も古いまま', 'mover': {'kind': 'coord'}}],
                    'human': [{'id': 'row-g', 'what': '本人の数え', 'status': '#201 を出した', 'mover': {'kind': 'person', 'name': '本人'}}]},
         'ledger_done': [{'id': 'row-h', 'closed_at': '2015-03-13 09:00', 'closed_note': '済み'}]}
PRS = {'201': {'state': 'merged', 'merged_at': '2015-03-13T10:00:00Z', 'base': 'main'},
       '202': {'state': 'merged', 'merged_at': '2015-03-14T10:00:00Z', 'base': 'main'},
       '203': {'state': 'open', 'merged_at': None, 'base': 'main'}}
CH_203 = {'state': 'open', 'merged_at': None, 'base': 'main'}  # 試しのコードホスト (fakes.CODEHOST) の答えの形 (インターフェースの一般の欄)


class Facts(unittest.TestCase):
    def test_the_errors_get_their_records(self):
        text = '本人の答えは来ていないはず。item-p は 3 択。#201 は main。row-a と row-h を見る。worker-z へ'
        with FakeLayers():  # 担当の居場所の呼び名は実行環境の言葉。アダプターの無い一般の言い方で見る
            lines = cc.facts_for_text(text, STATE, ANSWERS, {'worker-z': {'gone': True}}, ['worker-z'], pr=PRS.get)
        joined = '\n'.join(lines)
        self.assertIn('item-p: [0] 03-14 10:00:01 選択「濃い色にする」', joined)
        self.assertIn('#201: merged (2015-03-13 10:00 に main へ)', joined)
        self.assertIn('タスク row-a: 開いている', joined)
        self.assertIn('タスク row-h: 閉じた', joined)
        self.assertIn('worker-z: セッションが無い', joined)
        self.assertTrue(cc.facts_block(lines).startswith('【今の記録'))
        self.assertEqual(cc.facts_block([]), '')

    def test_pr_state_is_cached_for_5_minutes(self):
        calls = []
        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(returncode=0, stdout=json.dumps(CH_203))
        with tempfile.TemporaryDirectory() as d, FakeLayers(codehost={'impl': CODEHOST}), mock.patch.object(cc, 'pr_repos', lambda: {'': 'org/app'}):
            self.assertEqual(cc.pr_state('203', d, 1000, run)['state'], 'open')
            cc.pr_state('203', d, 1200, run)
            cc.pr_state('203', d, 1400, run)
        self.assertEqual(len(calls), 2)


class SendAddsFacts(unittest.TestCase):
    def test_send_appends_and_prints_the_record(self):
        sent = []
        with tempfile.TemporaryDirectory() as d:
            paths = {'STATE': os.path.join(d, 's.json'), 'ANSWERS': os.path.join(d, 'a.json'), 'LIVE': os.path.join(d, 'l.json')}
            for k, obj in (('STATE', STATE), ('ANSWERS', ANSWERS), ('LIVE', {'children': {}})):
                with open(paths[k], 'w') as f:
                    json.dump(obj, f)
            patches = [mock.patch.object(coord, k, v) for k, v in paths.items()] + [
                mock.patch.object(coord, 'load_config', return_value={'children': {'worker-e': 'sid'}}),
                mock.patch.object(coord, 'deliver', side_effect=lambda c, f, t, interrupt=False, **kw: sent.append(t) or 0),
                mock.patch.object(cc, 'pr_state', side_effect=lambda n: PRS.get(n))]
            with contextlib.ExitStack() as st:
                for p in patches:
                    st.enter_context(p)
                out = io.StringIO()
                with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                    coord.send(argparse.Namespace(child='worker-e', text='item-p の答えを待っている', file=None, owner_words=None, added=None,
                                                  answer=None, area=None, off_area=None, interrupt=None, re=None, note_checked=None))
        self.assertIn('【今の記録', sent[0])
        self.assertIn('濃い色にする', sent[0])
        self.assertIn('濃い色にする', out.getvalue().strip().splitlines()[-1])  # 出力の末尾の行でも答えが読める


class AnswerAndPrToRows(unittest.TestCase):
    def test_answer_marks_linked_rows(self):
        st = json.loads(json.dumps(STATE))
        hit = cc.mark_close_candidates(st, 'item-p', 0, ANSWERS[0], '2015-03-14 10:01')
        self.assertEqual(hit, ['row-c'])
        self.assertIn('answers[0]', st['ledger']['unassigned'][2]['close_candidate'])

    def test_an_answer_that_picks_nothing_marks_no_row(self):
        for choices in ([], None, ['コメント'], ['差し戻し'], ['差し戻す: 図が小さい', 'コメント']):
            st = json.loads(json.dumps(STATE))
            self.assertEqual(cc.mark_close_candidates(st, 'item-p', 0, {**ANSWERS[0], 'choices': choices, 'note': 'これは何の色?'}, '2015-03-14 10:01'), [], choices)
            self.assertNotIn('close_candidate', json.dumps(st))
        for choices in (['濃い色にする', 'コメント'], ['コメント欄を下に置く']):  # 選択肢も選んでいれば、答え
            st = json.loads(json.dumps(STATE))
            self.assertEqual(cc.mark_close_candidates(st, 'item-p', 0, {**ANSWERS[0], 'choices': choices}, '2015-03-14 10:01'), ['row-c'], choices)

    def test_only_the_row_of_the_ticket_is_marked(self):
        rows = [{'id': 'row-own', 'what': 'item-p で色を決める', 'mover': {'kind': 'child', 'name': 'worker-e'}},
                {'id': 'row-wait', 'what': '答えの後に描く', 'mover': {'kind': 'owner', 'name': 'item-p'}},
                {'id': 'row-said', 'what': '別の図', 'status': 'item-p と同じ許可を待つ', 'mover': {'kind': 'child', 'name': 'worker-e'}},
                {'id': 'row-next', 'what': '別の図', 'blocked_by': [{'on': 'item-p'}], 'mover': {'kind': 'child', 'name': 'worker-e'}}]
        for place in ('todo', 'todo_waiting', 'questions'):
            st = {place: [{'id': 'item-p', 'task': 'row-own'}], 'ledger': {'found': json.loads(json.dumps(rows))}}
            self.assertEqual(cc.mark_close_candidates(st, 'item-p', 0, ANSWERS[0], '2015-03-14 10:01'), ['row-own', 'row-wait'], place)
        st = {'todo': [{'id': 'item-p', 'task': 'row-long'}], 'ledger': {'found': [{'id': 'row-long', 'what': '図を全部作る'}]}}
        self.assertEqual(cc.mark_close_candidates(st, 'item-p', 0, ANSWERS[0], '2015-03-14 10:01'), [])  # 何枚も聞きながら続く仕事

    def test_a_mark_can_be_taken_off(self):
        st = json.loads(json.dumps(STATE))
        cc.mark_close_candidates(st, 'item-p', 0, ANSWERS[0], '2015-03-14 10:01')
        before = json.loads(json.dumps(STATE))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.json')
            with open(path, 'w') as f:
                json.dump(st, f)
            out = io.StringIO()
            with mock.patch.object(coord, 'STATE', path), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                with mock.patch.object(sys, 'argv', ['coord.py', 'ledger', 'uncandidate', 'row-c', 'row-a']):
                    coord.main()
                with self.assertRaises(SystemExit), mock.patch.object(sys, 'argv', ['coord.py', 'ledger', 'uncandidate', 'row-zz']):
                    coord.main()
            with open(path) as f:
                left = json.load(f)['ledger']
        self.assertNotIn('close_candidate', json.dumps(left))
        self.assertEqual([r['id'] for r in left['unassigned']], [r['id'] for r in before['ledger']['unassigned']])  # タスクは残る
        self.assertIn('row-c: 閉じる候補から外した (answers[0]', out.getvalue())
        self.assertIn('row-a: 閉じる候補でない', out.getvalue())

    def test_merged_pr_closes_rows_but_not_release_waits_or_fixes(self):
        st = json.loads(json.dumps(STATE))
        done = cc.close_rows_on_merged_pr(st, '2015-03-14 10:02', pr=PRS.get)
        self.assertEqual([(i, c) for i, _, c in done], [('row-a', True), ('row-d', False)])
        left = {r['id']: r for r in st['ledger']['unassigned']}
        self.assertNotIn('row-a', left)
        self.assertIn('row-b', left)  # PR を待つ言い方でないタスク (配布待ち) は PR が入っても閉じない
        self.assertIn('row-e', left)  # 状態の文に PR の番号があるだけのタスクは閉じない
        self.assertIn('row-f', left)
        self.assertEqual([r['id'] for r in st['ledger']['human']], ['row-g'])  # human の区分のタスクは対象外
        self.assertTrue(left['row-d']['status'].startswith('PR 入り・確認待ち'))
        self.assertIn('窓口の監視のスクリプトが閉じた', st['ledger_done'][-1]['closed_note'])
        self.assertEqual(cc.close_rows_on_merged_pr(st, 'x', pr=PRS.get), [])  # 閉じた後にもう一度流しても、閉じるタスクは無い

    def test_sync_live_reads_prs_outside_the_lock_and_notifies(self):
        told = []
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 's.json')
            with open(path, 'w') as f:
                json.dump(STATE, f)
            with mock.patch.object(sync_live, 'STATE', path), mock.patch.dict(sync_live.PR_ROWS_SEEN, {'at': 0}), mock.patch.object(sync_live, 'PR_ROWS_TOLD', os.path.join(d, 'told.json')):
                done = sync_live.close_merged_pr_rows(time.time(), pr=PRS.get, notify=lambda s, b: told.append((s, b)))
                again = sync_live.close_merged_pr_rows(time.time() + 10, pr=PRS.get, notify=lambda s, b: told.append((s, b)))
            with open(path) as f:
                self.assertNotIn('row-a', json.dumps(json.load(f)['ledger']))
        self.assertEqual(len(done), 2)
        self.assertEqual(again, [])  # 10 分に 1 回
        self.assertTrue(told[0][0].startswith('ROWS-PR-MERGED 2'))

    def test_relayed_answer_goes_to_the_digest(self):
        with tempfile.TemporaryDirectory() as d:
            cc.digest_add('ANSWER-RELAYED q', '窓口のスクリプトが worker-e へ渡した', dash=d)
            with open(os.path.join(d, 'coord-digest.json')) as f:
                self.assertEqual(json.load(f)['items'][0]['subject'], 'ANSWER-RELAYED q')
        # 画面のサーバーが窓口のスクリプトに渡させた答えは、窓口のまとめに 1 行残る
        spec = importlib.util.spec_from_file_location('coord_server_q', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        item = {'id': 'q', 'kind': 'question', 'title': '影を付けるか', 'decide': '影を付けるか', 'how': '答えを担当に渡す', 'child': 'worker-e', 'work_stage': '下描き'}
        answer = {'question_id': 'q', 'choices': ['B 付けない'], 'note': '', 'at': '2015-03-14 10:00:03', 'processed_at': None}
        added = []
        with mock.patch.object(server, 'read_json', return_value={'todo': [item]}), mock.patch.object(server, 'load_config', return_value={'children': {'worker-e': 'sid'}}), \
                mock.patch.object(server, 'notify_coordinator') as notify, \
                mock.patch.object(server.subprocess, 'run', return_value=mock.Mock(stdout='{"relayed": true}', stderr='', returncode=0)), \
                mock.patch.object(server.coord_common, 'digest_add', side_effect=lambda s, b, **kw: added.append((s, b))), \
                contextlib.redirect_stdout(io.StringIO()):
            server.notify_answer(3, answer)
        notify.assert_not_called()
        self.assertEqual([s for s, _ in added], ['ANSWER-RELAYED q'])
        self.assertIn('worker-e へ渡した', added[0][1])


class LedgerPrField(test_movers.Base):
    """作業の記録の土台 (一時の作業の記録と窓口の設定) は test_movers の Base を使う"""
    def test_set_and_add_take_a_pr(self):
        self.run_cmd(coord.ledger_add, section='unassigned', id='row-x', what='x', from_='y', needs='z', status='新規', revisit=None, show_at=None, to='coord', pr='201')
        self.assertEqual(self.rows()['row-x']['pr'], '#201')
        self.run_cmd(coord.ledger_set, row_id='row-x', section=None, status=None, needs=None, what=None, revisit=None, show_at=None, to_section=None, pr='#203')
        self.assertEqual(cc.pr_wait_nums(self.rows()['row-x']), ['203'])


class Unverified(unittest.TestCase):
    def test_claims_without_basis(self):
        self.assertTrue(cc.unverified('色の数え違いが原因'))
        self.assertFalse(cc.unverified('色の数え違いが原因', ['/tmp/count.log']))
        self.assertFalse(cc.unverified('PR #201 が main に入った'))
        self.assertFalse(cc.unverified('色の数を一緒に決めたい'))  # 言い切りの語が無ければ付けない
        self.assertTrue(coord_report.unverified_claim('直った'))
        self.assertFalse(coord_report.unverified_claim('直った (commit 0123abc)'))

    def test_commit_ids_files_and_lines_count_as_basis(self):
        # 「commit」の語の無い id・ファイルの名前・相対の道と行を書いた報告を、根拠が無いと読んで推定にしていた
        for t in ('直した main 1a2b3c4d', '済み: notes/plan.md 81 行目から', '済み: words-trace.json の鍵と重なり 0'):
            self.assertFalse(coord_report.unverified_claim(t), t)
            self.assertFalse(cc.unverified(t), t)
        for t in ('済み: 20990101 に入れた', '済み: abcdefa', '通った 1,234 件'):  # 日付の数・英字だけの語・数だけは根拠にしない
            self.assertTrue(coord_report.unverified_claim(t), t)

    def test_child_item_gets_no_head_any_more(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'x.json')
            with open(path, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'why': '原因は棚の並べ違い'}}, f)
            with contextlib.redirect_stdout(io.StringIO()):
                item = coord.child_item_fields(path)
            # 頭は付けない (根拠の無い言い切りは止めない注意 unverified_claim_warnings が数える)
            self.assertEqual(item['why'], '原因は棚の並べ違い')
            with open(path, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'why': '原因は棚の並べ違い', 'evidence': ['/tmp/b.log']}}, f)
            self.assertEqual(coord.child_item_fields(path)['why'], '原因は棚の並べ違い')


    def test_claim_only_in_checked_adds_no_head_to_any_field(self):
        """言い切りが確認した欄にだけあっても、どの欄にも頭を付けない"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'x.json')
            with open(path, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'why': '2031/01/02 のあなたの答え「この形で」から', 'checked': 'ローカルの検査は通った'}}, f)
            with contextlib.redirect_stdout(io.StringIO()):
                item = coord.child_item_fields(path)
            self.assertFalse(item['why'].startswith(cc.UNVERIFIED_HEAD))
            self.assertFalse(item['checked'].startswith(cc.UNVERIFIED_HEAD))

if __name__ == '__main__':
    unittest.main()
