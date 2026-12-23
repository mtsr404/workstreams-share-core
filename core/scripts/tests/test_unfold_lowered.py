"""本人が優先を下げて畳んだチケットの畳みを外す場面と、畳まれたまま残ったチケットの監視。
畳みを外すのは、下げた後に本人がそのチケットに答え・コメントしたとき。本人が触っていなければ、窓口や担当が書き直しても下げたまま残す (窓口が明示したときは外す)。
畳まれたチケットは本人の目に入らないので、本人の答えを待つチケットが畳まれたままだと、それを待つ担当の作業も進まない。
そこで監視は、畳まれたまま答えを待つチケットと、それで止まっている作業を窓口へ通知する (通知するだけで止めはしない)"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_publish import RemakeAfterComment, coord, coord_common  # noqa: E402
from test_lower_priority import LowerApi, server  # noqa: E402
import sync_live  # noqa: E402

FIXED = 'あなたの「' + RemakeAfterComment.NOTE.rstrip('?？') + '」に答えて: 印刷で見分けられるのは 6 色まで'  # 本人のコメント (RemakeAfterComment.NOTE) をかぎ括弧で引いて答える


class EditUnfolds(unittest.TestCase):
    # RemakeAfterComment の準備と edit だけを使う。あちらのテストはここでは流さない
    NOTE = RemakeAfterComment.NOTE
    edit = RemakeAfterComment.edit
    base_setup = RemakeAfterComment.setUp

    def setUp(self):
        self.base_setup()
        self.lowered = os.path.join(os.path.dirname(self.state), 'lowered.json')
        self.write_lowered({'q1': {'at': '2015-03-29 08:00:01'}})  # 本人のコメント (03-30) より前に下げた
        p = mock.patch.object(coord, 'LOWERED', self.lowered)
        p.start()
        self.addCleanup(p.stop)

    def write_lowered(self, rows):
        with open(self.lowered, 'w') as f:
            json.dump(rows, f)

    def low(self):
        with open(self.lowered) as f:
            return json.load(f)

    def test_bringing_back_from_waiting_unfolds_and_says_so(self):
        self.assertEqual(self.edit('why', FIXED)[0], 0)
        code, out = self.edit('reply', '直した')
        self.assertEqual(code, 0)
        self.assertIn('q1 を待ちから一覧へ戻した', out)
        self.assertIn('q1 は本人が 03-29 08:00 に下げて畳まれていたので、畳みを外した', out)
        self.assertEqual(self.low(), {})
        with open(os.path.join(os.path.dirname(self.state), 'lowered-unfolded.jsonl')) as f:
            row = json.loads(f.readline())
        self.assertEqual((row['id'], row['lowered']['at']), ('q1', '2015-03-29 08:00:01'))

    def listed_then_lowered(self, mark):
        """コメントに答えて一覧へ戻した後に、本人が下げたチケット"""
        self.write_lowered({})
        self.assertEqual(self.edit('why', FIXED)[0], 0)
        self.assertEqual(self.edit('reply', '直した')[0], 0)
        self.write_lowered(mark)

    # 下げ方の 2 つ。until があるものは「朝まで下げる」(戻る時刻はまだ来ていない)
    AFTER_COMMENT = ({'at': '2030-04-18 09:00:01'}, {'at': '2030-04-18 09:00:01', 'until': '2099-04-19 09:00:00'})
    BEFORE_COMMENT = ({'at': '2015-03-29 08:00:01'}, {'at': '2015-03-29 08:00:01', 'until': '2099-04-19 09:00:00'})

    def test_rewriting_keeps_the_item_lowered_when_the_owner_did_nothing(self):
        self.listed_then_lowered({})
        n = 0
        for row in self.AFTER_COMMENT:
            for env in ({}, {'COORD_ROUTE_SEND': '1'}):  # 窓口の書き直しと、担当の下書きをスクリプトが当てる書き直し
                n += 1
                with self.subTest(row=row, env=env), mock.patch.dict(os.environ, env):
                    self.write_lowered({'q1': row})
                    code, out = self.edit('why', FIXED + f'。図を {n} 枚足した')
                    self.assertEqual(code, 0, out)
                    self.assertIn('q1 は本人が 04-18 09:00 に下げ、その後に答えもコメントもしていないので、下げたままにした', out)
                    self.assertEqual(self.low(), {'q1': row})
                    with open(self.state) as f:  # 文は替わっている
                        self.assertIn(f'図を {n} 枚足した', json.load(f)['todo'][0]['why'])
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.state), 'lowered-unfolded.jsonl')))

    def test_coordinator_can_ask_to_unfold(self):
        self.listed_then_lowered({})
        for n, (field, row) in enumerate((f, r) for f in ('why', 'checked') for r in self.AFTER_COMMENT):  # checked は本人に見せ直さない欄
            with self.subTest(field=field, row=row):
                self.write_lowered({'q1': row})
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    coord.todo_edit(argparse.Namespace(id='q1', field=field, value=FIXED + f'。図を {n} 枚足した', json=False, show=False, unfold=True))
                self.assertIn('畳みを外した', out.getvalue())
                self.assertEqual(self.low(), {})

    def test_reply_to_a_comment_older_than_the_lowering_keeps_it_lowered(self):
        mark = {'q1': {'at': '2030-04-18 09:00:01'}}
        self.write_lowered(mark)
        self.assertEqual(self.edit('why', FIXED)[0], 0)
        code, out = self.edit('reply', '直した')
        self.assertEqual(code, 0, out)
        self.assertIn('q1 を待ちから一覧へ戻した', out)
        self.assertIn('下げたままにした', out)
        self.assertEqual(self.low(), mark)

    def test_rewriting_unfolds_when_the_owner_commented_after_lowering(self):
        self.listed_then_lowered({})
        for n, row in enumerate(self.BEFORE_COMMENT):
            with self.subTest(row=row):
                self.write_lowered({'q1': row})
                code, out = self.edit('why', FIXED + f'。図を {n} 枚足した')
                self.assertEqual(code, 0, out)
                self.assertIn('畳みを外した', out)
                self.assertEqual(self.low(), {})

    def test_mark_past_its_morning_says_nothing(self):
        self.listed_then_lowered({'q1': {'at': '2015-04-18 21:00:01', 'until': '2015-04-19 09:00:00'}})
        code, out = self.edit('why', FIXED + '。色見本の図も足した')
        self.assertEqual(code, 0, out)
        self.assertNotIn('下げたまま', out)
        self.assertNotIn('畳みを外した', out)

    def test_edit_that_does_not_reshow_says_owner_cannot_see_it(self):
        self.assertEqual(self.edit('why', FIXED)[0], 0)
        self.edit('reply', '直した')
        with open(self.answers, 'w') as f:  # 選択肢の答えがもうあるチケットは、書き直しても本人に出し直さない
            json.dump([{'question_id': 'q1', 'choices': ['A'], 'note': '', 'at': '2015-04-18 09:00:02'}], f)
        self.write_lowered({'q1': {'at': '2015-04-18 10:00:01'}})
        code, out = self.edit('why', FIXED + '。語順だけ替えた')
        self.assertEqual(code, 0)
        self.assertIn('q1 は本人が下げて畳まれたまま: 本人には見えない', out)
        self.assertIn('q1', self.low())

    def test_move_unfolds(self):
        self.assertEqual(self.edit('why', FIXED)[0], 0)
        self.edit('reply', '直した')
        self.write_lowered({'q1': {'at': '2015-04-18 09:00:01'}})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.todo_move(argparse.Namespace(id='q1', at=1))
        self.assertIn('畳みを外した', out.getvalue())
        self.assertEqual(self.low(), {})


class CommentUnfolds(unittest.TestCase):
    # LowerApi が立てる server と post・state_view だけを使う。あちらのテストはここでは流さない
    setUp, post, state_view = LowerApi.setUp, LowerApi.post, LowerApi.state_view

    def answer(self, body):
        req = urllib.request.Request(self.base + '/api/answer', data=json.dumps(body).encode(), method='POST', headers={'Content-Type': 'application/json'})
        with mock.patch.object(server, 'notify_answer'), urllib.request.urlopen(req, timeout=30) as r:  # 混んだ PC でも答えを待てる長さ
            return r.status

    def test_comment_on_lowered_item_unfolds(self):
        with open(self.state) as f:  # チケットは LowerApi が一覧に書いた 2 つ
            commented, other = [t['id'] for t in json.load(f)['todo']][:2]
        self.assertEqual(self.post({'id': commented, 'lowered': True}), 200)
        self.assertEqual(self.post({'id': other, 'lowered': True}), 200)
        self.assertEqual(self.answer({'question_id': commented, 'choices': [], 'note': '凡例のチケットが見当たらない'}), 200)
        self.assertEqual(list(self.state_view()['lowered']), [other])  # 畳みが外れるのは、コメントの付いたチケットだけ


class Watch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.lowered = os.path.join(tmp.name, 'lowered.json')
        self.seen = os.path.join(tmp.name, 'seen.json')
        self.state = {'todo': [{'id': 'legend-ask', 'title': '凡例の色を聞く', 'child': 'child-a'}, {'id': 'fresh', 'title': '新しい'}],
                      'ledger': {'unassigned': [{'id': 'W-print-proof', 'status': '刷り見本の受け取り', 'mover': {'kind': 'owner', 'name': 'legend-ask'}}]},
                      'children': [{'key': 'child-a', 'stage': 'PR', 'next': '本人の答え待ち: 一覧 legend-ask'}, {'key': 'child-b', 'next': 'legend-ask-2 を待つ'}],
                      'scheduled_checks': [{'id': 'chk-legend', 'due': '2015-04-19 07:45', 'what': 'legend-ask の答えで色見本を頼む'}]}

    def t(self, stamp):
        return time.mktime(time.strptime(stamp, '%Y-%m-%d %H:%M'))

    def write(self, rows):
        with open(self.lowered, 'w') as f:
            json.dump(rows, f)

    def run_watch(self, now, answers=()):
        sent = []
        got = sync_live.watch_folded(self.t(now), lambda s, b: sent.append((s, b)), self.seen, self.state, list(answers), self.lowered)
        return got, sent

    def test_work_waiting_on_item(self):
        work = coord_common.work_waiting_on_item(self.state, 'legend-ask')
        self.assertEqual(len(work), 3)
        self.assertIn('タスク [unassigned] W-print-proof (動かす人 owner:legend-ask)', work[0])
        self.assertIn('担当 child-a のカード', work[1])
        self.assertIn('点検 chk-legend', work[2])  # 名前の頭が同じだけの legend-ask-2 は数えない

    def test_folded_6_hours_is_told_with_blocked_work_every_6_hours(self):
        self.write({'legend-ask': {'at': '2015-04-18 08:00:01'}, 'fresh': {'at': '2015-04-18 12:00:01'}, 'item-old': {'at': '2015-03-22 06:00:01'}})
        self.assertEqual(self.run_watch('2015-04-18 13:55'), (([], []), []))  # 畳んでから 5 時間 55 分。6 時間に届かない
        (unfolded, ids), sent = self.run_watch('2015-04-18 14:05')
        self.assertEqual(ids, ['legend-ask'])
        self.assertTrue(sent[0][0].startswith('FOLDED-WAITING 本人の答え待ちなのに畳まれて 6 時間を超えたチケット 1 件'))
        self.assertIn('止まっている作業: タスク [unassigned] W-print-proof', sent[0][1])
        self.assertIn('本人には一覧の下に畳まれて見えていない', sent[0][1])
        self.assertEqual(self.run_watch('2015-04-18 16:00')[1], [])  # 同じチケットは 6 時間ごと
        self.assertEqual(len(self.run_watch('2015-04-18 20:10')[1]), 1)

    def test_morning_until_passed_is_not_folded(self):
        self.write({'legend-ask': {'at': '2015-04-18 02:00:01', 'until': '2015-04-18 07:40:03'}})
        self.assertEqual(self.run_watch('2015-04-18 13:00')[1], [])

    def test_comment_after_lowering_unfolds_even_without_the_server(self):
        self.write({'legend-ask': {'at': '2015-04-18 08:00:01'}, 'fresh': {'at': '2015-04-18 12:00:01'}})
        answers = [{'question_id': 'legend-ask', 'note': '凡例のチケットが見当たらない', 'at': '2015-04-18 14:00:05'},
                   {'question_id': 'fresh', 'note': '前のコメント', 'at': '2015-04-18 11:00:01'}]  # 畳む前に付けたコメントでは、畳みは外れない
        (unfolded, ids), sent = self.run_watch('2015-04-18 14:30', answers)
        self.assertEqual(unfolded, ['legend-ask'])
        self.assertEqual(ids, [])
        with open(self.lowered) as f:
            self.assertEqual(list(json.load(f)), ['fresh'])


class Audit(unittest.TestCase):
    def test_audit_lists_folded_waiting_as_a_problem(self):
        with tempfile.TemporaryDirectory() as d:
            st, lo = os.path.join(d, 'state.json'), os.path.join(d, 'lowered.json')
            with open(st, 'w') as f:
                json.dump({'todo': [{'id': 'legend-ask', 'title': '凡例の色を聞く'}], 'children': [{'key': 'child-c', 'next': '本人の答え待ち: legend-ask'}]}, f)
            with open(lo, 'w') as f:
                json.dump({'legend-ask': {'at': '2015-04-18 08:00:01'}}, f)
            out = io.StringIO()
            with mock.patch.object(coord, 'LOWERED', lo), mock.patch.object(coord, 'STATE', st), contextlib.redirect_stdout(out):
                problems = coord.lowered_report(now_s=time.mktime(time.strptime('2015-04-18 15:40', '%Y-%m-%d %H:%M')))
        self.assertEqual(problems, ['畳まれた本人の答え待ち 1 件 (legend-ask)'])
        self.assertIn('legend-ask は本人の答え待ちなのに畳まれて 7 時間。本人には見えていない', out.getvalue())
        self.assertIn('止まっている作業: 担当 child-c のカード', out.getvalue())


del RemakeAfterComment, LowerApi  # import したクラスの名前を残すと unittest がそのテストもここで流すので消す

if __name__ == '__main__':
    unittest.main()
