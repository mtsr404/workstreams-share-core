"""PR を入れる直前に、入れるコミットが本人の承認の答えが指すコミットかを見る (coord_approved)"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_approved as ca  # noqa: E402
import coord_ask_gates as g  # noqa: E402

A, B, C = 'a' * 40, 'b' * 40, 'c' * 40
VALUES = {'ordered_approvals': ['print'], 'ordered_item_words': ['印刷に回す'], 'merge_approval_words': ['印刷に回す(?!前)'], 'ordered_refusal_words': ['回さない']}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        fl = FakeLayers(project={'layer.json': VALUES})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        for m, name, value in ((g, 'DASH', self.dir), (ca, 'DASH', self.dir), (g, 'STATE', self.path('state.json'))):
            p = mock.patch.object(m, name, value)
            p.start()
            self.addCleanup(p.stop)

    def path(self, name):
        return os.path.join(self.dir, name)

    def item(self, **kw):
        return {'id': 'q', 'pr': '#11', 'approval': 'print', 'title': '棚の札', 'published_at': '2015-04-12 09:00:00', **kw}

    def heads(self, sha, at='2015-04-12 09:00:00'):
        return {'pr_head': {'shown_at': at, 'heads': {'11': sha}}}

    def why(self, sha, item=None, row=None, choices=('印刷に回す',), at='2015-04-12 10:00:00', answers=None, head=lambda n: C):
        items = [item] if item else []
        answers = [{'question_id': 'q', 'choices': list(choices), 'at': at}] if answers is None else answers
        return ca.refusal('11', sha, {'pr': '11', **(row or {})}, {'questions': items}, answers, self.dir, head)


class Refusal(Base):
    def test_only_the_commit_the_answer_points_to_goes_in(self):
        item = self.item(**self.heads(A))
        self.assertIsNone(self.why(A, item))
        said = self.why(B, item)  # 担当が、答えの後に作ったコミットを「承認された」と渡した
        self.assertIn(A[:9], said)
        self.assertIn('担当が書いたコミットは証拠にならない', said)
        self.assertIsNotNone(self.why(B, item, {'sha': B}))  # 比べた文の無い表のコミットは通さない
        self.assertIn('差がある', self.why(B, item, {'sha': B, 'compared': '選んだ案の 4px と差分が同じ'}))  # 比べた文だけでは通さない
        self.assertIsNone(self.why(B, item, {'sha': B, 'compared': '選んだ案の 4px と差分が同じ', 'carried': A}))
        self.assertIsNotNone(self.why(B, item, {'sha': B, 'compared': '選んだ案の 4px と差分が同じ', 'carried': C}))  # 引き継いだ元が、見せたコミットでない

    def test_one_by_one_answer_lets_in_only_the_pr_of_the_picked_option(self):
        item = self.item(pr='#11、#12', multi=True, pick=['印刷に回す', '直す'], pr_head={'shown_at': '2015-04-12 09:00:00', 'heads': {'11': A, '12': B}},
                         options=[{'label': '棚の札', 'description': 'x', 'commit': A}, {'label': '箱の札', 'description': 'x', 'commit': B}])
        mixed = [{'question_id': 'q', 'choices': ['棚の札: 印刷に回す', '箱の札: 直す'], 'at': '2015-04-12 10:00:00'}]
        ask = lambda pr, at, answers, **row: ca.refusal(pr, at, {'pr': pr, **row}, {'questions': [item]}, answers, self.dir, lambda n: C)  # noqa: E731
        shown = {'sha': A, 'compared': '見せた差分と、今の差分が同じ', 'answer': 0}
        self.assertIsNone(ask('11', A, mixed, **shown))
        self.assertIsNotNone(ask('12', B, mixed))
        self.assertIsNone(ask('12', B, [{**mixed[0], 'choices': ['箱の札: 印刷に回す']}]))
        self.assertIsNotNone(ask('12', B, mixed, sha=B, compared='箱の札の差分は、見せた物と同じ', answer=0))  # 窓口が書いても、「直す」は通さない
        self.assertIsNotNone(ask('12', B, [{**mixed[0], 'choices': ['棚の札: 印刷に回す']}]))  # まだ決めていない
        merged = {'sha': C, 'answer': 0, 'carried': A}  # 入れる先を取り込んで進んだコミット
        self.assertIsNone(ask('13', C, mixed, compared='棚の札のコミットに、入れる先を取り込んだだけ', **merged))
        self.assertIsNotNone(ask('13', C, mixed, compared='どれかのコミットに、入れる先を取り込んだだけ', **merged))
        self.assertEqual(g.asking_prs([{'pr': '11'}, {'pr': '12'}], {'questions': [item]}, mixed), {'12'})

    def test_a_command_without_a_commit_is_seen_as_the_present_head(self):
        item = self.item(**self.heads(A))
        self.assertIsNone(self.why('', item, head=lambda n: A))
        self.assertIsNotNone(self.why('', item, head=lambda n: B))
        self.assertIn('読めない', self.why('', item, head=lambda n: None))

    def test_an_old_answer_does_not_cover_a_ticket_shown_again(self):
        item = self.item(**self.heads(B, '2015-04-13 09:00:00'))
        self.assertIsNotNone(self.why(B, item))

    def test_an_approval_of_the_design_alone_never_puts_it_in(self):
        design = self.item(approval='design', title='棚の札の形', how='印刷に回す前にもう一度聞く', **self.heads(A))
        row = {'sha': A, 'compared': '承認した形と差分が同じ', 'answer': 0}
        self.assertIn('入れることまで', self.why(A, design, row, choices=('この形で作る',)))
        plan = self.item(approval='design', title='棚の札の形', how='作って印刷に回す', pr=None)
        self.assertIn('記録が無い', self.why(A, plan, row, choices=('この形で作る',)))
        plan['checked'] = f'聞くコミット: {A}'
        self.assertIsNone(self.why(A, plan, row, choices=('この形で作る',)))
        self.assertIsNotNone(self.why(A, plan, row, choices=('印刷に回さない',)))

    def test_a_later_answer_about_something_else_does_not_hide_the_approval(self):
        items = [self.item(**self.heads(A)), {**self.item(approval='design', title='印刷に回す札の色'), 'id': 'color', 'how': ''}]
        answers = [{'question_id': i, 'choices': [c], 'at': '2015-04-12 10:00:00'} for i, c in (('q', '印刷に回す'), ('color', '青'))]
        with mock.patch.object(ca, 'covers_merge', lambda t, a: t['id'] == 'q'):
            self.assertIsNone(ca.refusal('11', A, {}, {'questions': items}, answers, self.dir))

    def test_a_plan_without_a_pr_number_needs_the_number_of_the_answer(self):
        plan = self.item(pr=None, how='作って印刷に回す')
        self.assertIn('--answer', self.why(A, plan, {'sha': A, 'compared': '承認した計画と同じ'}))
        self.assertIn('merge-order --sha', self.why(A, plan, {'sha': A}))
        self.assertIsNotNone(self.why(A, plan, {'sha': A, 'compared': '承認した計画と同じ', 'answer': 7}))

    def test_a_ticket_without_a_shown_commit_never_passes(self):
        old = self.item(published_at='2015-04-09 09:00:00')
        self.assertIsNotNone(self.why(A, old, {'sha': A}))
        self.assertIn('記録が無い', self.why(A, old, {'sha': A, 'compared': '承認した計画と同じ', 'answer': 0}))
        self.assertIsNotNone(self.why(A, self.item(), {'sha': A}))  # 記録を始めた後のチケットなのに頭が無い

    def test_nothing_is_seen_without_the_value(self):
        with FakeLayers(project={'layer.json': {}}):
            self.assertIsNone(self.why(B, self.item(**self.heads(A))))


class Gate(Base):
    def put(self, rows, item, told=None):
        g.write_json_atomic(self.path(g.ORDER), {'rows': rows})
        g.write_json_atomic(self.path('state.json'), {'questions': item})
        g.write_json_atomic(self.path('answers.json'), [{'question_id': t['id'], 'choices': ['印刷に回す'], 'at': '2015-04-12 10:00:00'} for t in item])
        g.write_json_atomic(self.path(g.TURN_TOLD), told or {})

    def test_a_told_pr_is_checked_too(self):
        self.put([{'pr': '11', 'state': 'go', 'sha': A}], [self.item(**self.heads(A))], {'turn:11': 'x'})
        self.assertIsNone(g.turn_refusal(f'11 {A}', self.dir, lambda p: False))
        self.assertIsNone(g.turn_refusal(f'11" "{A}', self.dir, lambda p: False))
        self.assertIn(B[:9], g.turn_refusal(f'11 {B}', self.dir, lambda p: False))

    def test_every_pr_of_a_batch_is_checked(self):
        second = {**self.item(**self.heads(B)), 'id': 'r', 'pr': '12', 'pr_head': {'shown_at': '', 'heads': {'12': B}}}
        self.put([{'pr': '11', 'state': 'go', 'sha': A}, {'pr': '12', 'state': 'go', 'sha': C}], [self.item(**self.heads(A)), second])
        with mock.patch.object(g, 'batch_running', return_value=set()):
            for sha, ok in ((B, True), (C, False)):
                g.write_json_atomic(self.path(g.BATCH), {'prs': [{'pr': '11', 'sha': A}, {'pr': '12', 'sha': sha}]})
                self.assertEqual(g.turn_refusal(f'11:{A} 12:{sha}', self.dir, lambda p: False) is None, ok)


class Table(Base):
    def test_the_words_of_the_comparison_go_with_the_commit(self):
        g.set_order(['11'])
        g.set_order(pr='11', sha=A, compared='選んだ案と同じ', answer=3)
        self.assertEqual((g.order_rows()[0]['compared'], g.order_rows()[0]['answer']), ('選んだ案と同じ', 3))
        g.set_order(pr='11', note='x')
        self.assertIn('compared', g.order_rows()[0])
        g.set_order(pr='11', sha=B)
        self.assertNotIn('compared', g.order_rows()[0])
        g.set_order(pr='11', sha=A, compared='選んだ案と同じ', answer=3)
        g.set_order(pr='11', state='ask')
        self.assertFalse({'sha', 'compared', 'answer'} & set(g.order_rows()[0]))

    def write(self, sha, item, judge, answer=0):
        return ca.table_commit('11', sha, answer, '選んだ案と同じ', {'questions': [item]}, [{'question_id': 'q', 'choices': ['印刷に回す'], 'at': '2015-04-12 10:00:00'}], judge)

    def test_a_commit_the_owner_did_not_see_is_judged_when_it_is_written(self):
        asked = []
        judge = lambda ok: lambda *x: asked.append(x) or ok  # noqa: E731
        item = self.item(**self.heads(A))
        self.assertEqual(self.write(A, item, judge(False)), (A, None))
        self.assertEqual(asked, [])  # 同じコミットは比べない
        self.assertEqual(self.write(B, item, judge(True)), (A, None))
        self.assertEqual(asked, [('11', A, B)])
        self.assertIn('聞き直す', self.write(B, item, judge(False))[1])
        self.assertIn('もう一度流す', self.write(B, item, judge(None))[1])
        self.assertIn('聞き直す', self.write(B, item, None)[1])  # 判定の無いプロジェクトでは、同じコミットだけ
        self.assertIn('記録が無い', self.write(B, self.item(), judge(True))[1])
        self.assertIn('--answer', self.write(A, item, judge(True), answer=5)[1])

    def test_the_shown_commit_is_read_from_the_ticket(self):
        before = self.item(pr=None, how='作って印刷に回す')
        for text in (f'聞くコミット: {A} (PR はまだ無い)', f'**承認するコミット:** {A[:9]}1'.replace('a1', 'a'), f'手元の {"a1" * 20} で確認した'):
            sha = A if 'コミット' in text else 'a1' * 20
            self.assertIsNone(self.write(sha, {**before, 'checked': text}, None)[1], text)
        two = f'{"a1" * 20} と {"b2" * 20} を確認した'
        self.assertIn('記録が無い', self.write('a1' * 20, {**before, 'checked': two}, None)[1])  # どれを見せたか分からない
        late = {**before, 'checked': f'聞くコミット: {A}', 'replaced_at': '2015-04-13 06:00:01'}
        self.assertIn('記録が無い', self.write(A, late, None)[1])  # 答えの後に書き替えた

    def test_tests_and_docs_alone_pass_without_a_shown_commit(self):
        plan, seen = self.item(pr=None, how='作って印刷に回す'), []
        put = lambda item, ok: ca.table_commit('11', B, 0, '承認した文と同じ', {'questions': [item]}, [{'question_id': 'q', 'choices': ['印刷に回す'], 'at': '2015-04-12 10:00:00'}],  # noqa: E731
                                               lambda *x: False, lambda pr, sha, item: seen.append(sha) or ok)
        self.assertEqual(put(plan, True), (ca.DOCS, None))
        for ok in (False, None):
            self.assertIn('記録が無い', put(plan, ok)[1])
        self.assertEqual(seen, [B] * 3)
        for kept in ({**plan, 'checked': f'聞くコミット: {A}'}, {**plan, 'pr_commits': {'11': A}}, {**plan, 'replaced_at': '2015-04-13 06:00:01'}):
            self.assertIsNone(put(kept, True)[0])  # コミットの記録があれば、それと比べる
        self.assertEqual(seen, [B] * 3)
        row = {'sha': B, 'compared': '承認した文と同じ', 'answer': 0}
        self.assertIsNone(self.why(B, plan, {**row, 'carried': ca.DOCS}))
        self.assertIsNotNone(self.why(B, plan, row))

    def test_the_command_needs_the_comparison(self):
        for text in (None, '', '同じ', '承認した計画の <文> と同じだった'):
            self.assertIn('--compared', ca.compared_error(text) or '')
        self.assertIsNone(ca.compared_error('選んだ案の 4px と、差分の 1 行が同じ'))
        r = subprocess.run([sys.executable, os.path.join(HERE, '..', 'coord-template', 'coord.py'), 'merge-order', '--pr', '11', '--sha', A], capture_output=True, text=True)
        self.assertEqual((r.returncode != 0, '--compared' in r.stderr), (True, True))


class Heads(Base):
    def record(self, items, head):
        g.write_json_atomic(self.path('state.json'), {'todo': items})
        done = ca.record_heads(self.path('state.json'), head)
        with open(self.path('state.json'), encoding='utf-8') as f:
            return done, {t['id']: (t.get('pr_head') or {}).get('heads') for t in json.load(f)['todo']}

    def test_the_head_is_kept_when_the_ticket_is_shown(self):
        done, heads = self.record([self.item(), self.item(id='look', approval='design'), self.item(id='two', pr='#11・#12', pr_commits={'12': C})], lambda n: A)
        self.assertEqual((done, heads), (['q', 'two'], {'q': {'11': A}, 'look': None, 'two': {'11': A, '12': C}}))

    def test_every_pr_of_a_list_gets_its_head(self):
        heads_of = {'11': A, '12': B, '13': C}
        want = {'many': heads_of, 'one': {'11': A}, 'words': {'11': A, '12': B}}
        items = [self.item(id='many', pr=[11, 12, 13]), self.item(id='one', pr=[11]), self.item(id='words', pr=['#11', '#12'])]
        self.assertEqual(self.record(items, heads_of.get), (['many', 'one', 'words'], want))

    def test_it_is_read_once_for_each_showing(self):
        shown = self.item(**self.heads(A))
        self.assertEqual(self.record([shown], lambda n: B), ([], {'q': {'11': A}}))
        self.assertEqual(self.record([{**shown, 'reply_at': '2015-04-13 09:00:00'}], lambda n: B)[1], {'q': {'11': B}})  # コメントに答えて見せ直した
        self.assertEqual(self.record([self.item()], lambda n: None)[0], [])  # 読めなければ次の回

    def test_a_replaced_ticket_points_to_the_head_of_the_new_content(self):
        '''差し替えの前の頭が残ると、新しい内容への承認で古い頭が通り、新しい頭は断られる'''
        first = self.item(published_at='2015-04-12 09:00:00', **self.heads(A))
        self.assertEqual(ca.wanted(first), [])
        again = {**first, 'replaced_at': '2015-04-12 09:00:01'}
        self.assertEqual(len(ca.wanted(again)), 1)
        self.assertIsNotNone(self.why(B, self.item(**self.heads(B, '2015-04-13 06:00:01'))))  # 差し替えの前の答えは、新しい頭を指さない

    def shown_again(self, item, head, **kw):
        g.write_json_atomic(self.path('state.json'), {'todo': [{**item, **kw}]})
        ca.record_heads(self.path('state.json'), head)
        with open(self.path('state.json'), encoding='utf-8') as f:
            return json.load(f)['todo'][0]

    def test_a_push_after_the_replacement_is_not_what_was_shown(self):
        first = self.item(**self.heads(A))
        shown = self.shown_again(first, lambda n: B, replaced_at='2015-04-12 09:00:01')
        shown = self.shown_again(shown, lambda n: C)  # 差し替えの後に担当が push した
        self.assertEqual([self.why(s, shown) is None for s in (A, B, C)], [False, True, False])
        # 頭を記録する前に答えたときは、前の内容の頭も通さない
        self.assertIsNotNone(self.why(A, {**first, 'replaced_at': '2015-04-12 09:00:01'}))

    def test_a_replacement_after_the_answer_does_not_move_the_approval(self):
        late = {'replaced_at': '2015-04-13 06:00:01'}
        first = self.item(**self.heads(A))
        self.assertIsNone(self.why(A, {**first, **late}))  # 差し替えてから頭を記録するまでの間
        shown = self.shown_again(first, lambda n: B, **late)
        shown = self.shown_again(shown, lambda n: C, replaced_at='2015-04-13 07:00:01')  # 2 回続けて差し替えた
        self.assertEqual([self.why(s, shown) is None for s in (A, B, C)], [True, False, False])
        yes = {'question_id': 'q', 'choices': ['印刷に回す'], 'at': '2015-04-12 10:00:00'}
        no = {'question_id': 'q', 'choices': ['コメント'], 'note': '回さない', 'at': '2015-04-13 08:00:01'}
        self.assertIsNotNone(self.why(A, shown, answers=[yes, no]))  # 差し替えた物を見て断ったら、前の承認でも入れない

    def test_an_old_approval_does_not_pass_after_a_reply(self):
        shown = self.shown_again(self.item(**self.heads(A)), lambda n: B, reply_at='2015-04-13 06:00:01')
        self.assertEqual([self.why(s, shown) is None for s in (A, B)], [False, False])

    def test_a_draft_cannot_write_the_record(self):
        import coord_common
        self.assertNotIn('pr_head', coord_common.draft_content({'title': 'x', 'pr_head': {'heads': {'11': B}}}))


if __name__ == '__main__':
    unittest.main()
