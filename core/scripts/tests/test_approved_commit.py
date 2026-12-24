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
        g.write_json_atomic(self.path(ca.SINCE), {'at': '2015-04-10 00:00:00'})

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
        self.assertIsNone(self.why(B, item, {'sha': B, 'compared': '選んだ案の 4px と差分が同じ'}))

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
        self.assertIn('--answer', self.why(A, plan, {'sha': A}))
        self.assertIsNotNone(self.why(A, plan, {'sha': A, 'compared': '承認した計画と同じ', 'answer': 7}))

    def test_tickets_from_before_the_record_pass_by_the_table(self):
        old = self.item(published_at='2015-04-09 09:00:00')
        self.assertIsNone(self.why(A, old, {'sha': A}))
        self.assertIsNotNone(self.why(B, old, {'sha': A}))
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

    def test_it_is_read_once_for_each_showing(self):
        shown = self.item(**self.heads(A))
        self.assertEqual(self.record([shown], lambda n: B), ([], {'q': {'11': A}}))
        self.assertEqual(self.record([{**shown, 'reply_at': '2015-04-13 09:00:00'}], lambda n: B)[1], {'q': {'11': B}})  # コメントに答えて見せ直した
        self.assertEqual(self.record([self.item()], lambda n: None)[0], [])  # 読めなければ次の回

    def test_a_draft_cannot_write_the_record(self):
        import coord_common
        self.assertNotIn('pr_head', coord_common.draft_content({'title': 'x', 'pr_head': {'heads': {'11': B}}}))


if __name__ == '__main__':
    unittest.main()
