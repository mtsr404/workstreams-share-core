"""本人に聞かずに入れてよい変更のルール (coord_no_ask) と、順番の表での名前のチェック"""
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from test_approved_commit import A, Base  # noqa: E402
import coord_approved as ca  # noqa: E402
import coord_ask_gates as g  # noqa: E402
import coord_no_ask as na  # noqa: E402

LABELS = {'name': '札だけの変更', 'what': '札の文字', 'not': '棚の形', 'answer': 0, 'stop_when': '1 枚でも貼り直したら'}
TICKET = {'id': 'labels', 'title': '札だけの変更は、聞かずに印刷に回してよいか', 'approval': ['none'], 'published_at': '2015-04-11 09:00:00', 'why': '札の話'}
ANSWERS = [{'question_id': 'labels', 'choices': ['聞かずに回す'], 'note': '一覧で見たい', 'at': '2015-04-12 10:00:00'}, {'question_id': 'labels', 'choices': ['回さない'], 'at': '2015-04-10 10:00:00'}]


class NoAsk(Base):
    def setUp(self):
        super().setUp()
        for m, name, value in ((na, 'DASH', self.dir), (g, 'ANSWERS', self.path('answers.json'))):
            p = mock.patch.object(m, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.put('answers.json', ANSWERS)
        self.put('state.json', {'todo_waiting': [TICKET]})
        self.rules(LABELS)

    def put(self, name, value):
        with open(self.path(name), 'w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False)

    def rules(self, *rows):
        self.put(na.RULES, {'rules': list(rows)})

    def refuse(self, **row):
        return ca.refusal('11', A, {'pr': '11', 'sha': A, 'compared': '変わったのは札の文字だけ', **row}, {'todo_waiting': [TICKET]}, ANSWERS, self.dir, lambda n: A)

    def test_only_a_named_rule_lets_a_change_in_without_asking(self):
        self.assertIsNone(self.refuse(rule='札だけの変更', answer=0))
        self.assertIn('ルールに無い', self.refuse(rule='棚の変更', answer=0))
        self.assertIn('--rule', self.refuse(answer=0))  # もとの答えの番号だけでは通さない
        self.rules({**LABELS, 'revoked': {'at': '2015-04-13 10:00:00', 'why': '貼り直した'}})
        self.assertIn('ルールに無い', self.refuse(rule='札だけの変更', answer=0))
        self.assertIn('--rule', self.refuse(answer=0))

    def test_an_answer_that_names_no_change_needs_a_rule_even_without_the_file(self):
        os.unlink(self.path(na.RULES))
        self.assertIn('--rule', self.refuse(answer=0))

    def test_broken_rules_let_nothing_in(self):
        for bad in ({**LABELS, 'stop_when': ''}, {**LABELS, 'answer': 1}, {**LABELS, 'answer': 9}, {**LABELS, 'answer': True}):
            self.rules(bad)
            self.assertIsNotNone(self.refuse(rule='札だけの変更', answer=bad['answer']), bad)
            self.assertTrue(na.view(self.dir)['rules'][0]['error'])
        with open(self.path(na.RULES), 'w', encoding='utf-8') as f:
            f.write('{')
        self.assertIsNotNone(self.refuse(rule='札だけの変更', answer=0))
        self.assertEqual((len(na.view(self.dir)['errors']), na.view(self.dir)['note']), (1, ''))
        self.put(na.RULES, {'rules': [LABELS], 'note': '札は 3 枚貼り直した'})
        self.assertEqual(na.view(self.dir)['note'], '札は 3 枚貼り直した')

    def test_the_table_keeps_the_name_and_the_page_lists_what_went_in(self):
        self.put(g.ORDER, {'rows': [{'pr': '11', 'state': 'wait'}, {'pr': '12', 'state': 'done'}]})
        g.set_order(pr='11', sha=A, compared='変わったのは札の文字だけ', answer=0, rule='札だけの変更', title='札の字を直す')
        self.assertEqual(na.view(self.dir)['rules'][0]['went'], [])  # まだ入っていない
        g.set_order(pr='11', state='done')
        self.rules({**LABELS, 'prs': ['10', '11'], 'reverted': [{'pr': '10', 'at': '2015-04-12', 'why': '字が違った'}]})
        self.put('state.json', {'todo_waiting': [TICKET, {'id': 'shelf', 'title': '棚の札を貼り替えるか', 'pr': '#10'}, {'id': 'noise', 'title': '札の糊が遅い', 'pr': '#10'}]})
        with mock.patch('coord_checkpoints.moments_of', lambda t: t['id'] == 'shelf'):
            r = na.view(self.dir)['rules'][0]
        self.assertEqual(sorted((x['pr'], x['title']) for x in r['went']), [('#10', '棚の札を貼り替えるか'), ('#11', '札の字を直す')])
        self.assertEqual((len(r['reverted']), r['allowed']['note'], r['allowed']['why']), (1, '一覧で見たい', '札の話'))
        g.set_order(pr='11', sha='b' * 40, compared='札の字を直した後のコミット')
        self.assertNotIn('rule', g.order_rows()[0])  # 新しいコミットに、前の許可を残さない


if __name__ == '__main__':
    unittest.main()
