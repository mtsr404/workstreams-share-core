"""本人の言葉を黙って切らない: 1 件を開く表示は全文、一覧・検索・通知で切るときは残りの字数と全文を読むコマンドを付ける"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(os.path.dirname(HERE), 'coord-template')
sys.path.insert(0, TEMPLATE)

import coord_brief  # noqa: E402
import coord_cut  # noqa: E402
import coord_decisions as cd  # noqa: E402
import coord_owner_words as ow  # noqa: E402
import sync_live  # noqa: E402

LAST = '一番重い指摘はここ'
LONG = '一つ目の指摘。\n' + 'あ' * 500 + '\n' + LAST


def row(idx=7, child='child-a', note=LONG, **more):
    return {'id': f'd{idx}-{child}', 'child': child, 'answer_idx': idx, 'question_id': f'item-{idx}', 'title': '画面の案', 'choices': [], 'note': note,
            'answered_at': '2015-04-22 10:00:00', 'mark': None, **more}


class Cut(unittest.TestCase):
    def test_marks_what_is_left(self):
        out = coord_cut.cut('あ' * 200, 60, 'コマンド')
        self.assertEqual(out, 'あ' * 60 + '…(残り 140 字。全文: コマンド)')
        self.assertEqual(coord_cut.cut('短い\n文', 60, 'コマンド'), '短い 文')

    def test_a_little_over_is_shown_whole(self):
        self.assertEqual(coord_cut.cut('あ' * 65, 60, 'コマンド'), 'あ' * 65)

    def test_keeps_lines_when_asked(self):
        self.assertIn('\n', coord_cut.cut('あ\n' * 100, 60, 'コマンド', lines=True))


class Decisions(unittest.TestCase):
    def test_list_line_says_how_to_read_the_rest(self):
        line = cd.row_line(row())
        self.assertNotIn(LAST, line)
        self.assertRegex(line, r'…\(残り \d+ 字。全文: coord-decision find d7\)$')
        self.assertIn('coord.py decisions show d7', cd.row_line(row(), cd.coord_how))

    def test_chat_decision_uses_its_whole_id(self):
        self.assertIn('find c201504221000-child-a)', cd.row_line(row(id='c201504221000-child-a', answer_idx=None)))

    def test_search_by_number_shows_everything(self):
        rows = [row(), row(8, note='前の d7 と同じ。' + LONG)]
        out = {x.split(' ')[2]: x for x in cd.search(rows, ['d7'], rest=True)}
        self.assertIn(LAST, out['d7-child-a'])
        self.assertIn('残り', out['d8-child-a'])

    def test_search_with_one_hit_shows_everything_and_many_are_cut(self):
        self.assertIn(LAST, cd.search([row()], ['指摘'], rest=True)[0])
        for line in cd.search([row(), row(8)], ['指摘'], rest=True):
            self.assertRegex(line, r'残り \d+ 字。全文: coord-decision find d[78]\)')

    def test_reminder_says_how_to_read_the_rest(self):
        self.assertIn('全文: coord-decision find d7)', cd.unmarked_reminder_text([row()]))

    def test_whole_text_before_mark_only_when_the_list_cuts_it(self):
        self.assertIn(LAST, cd.text_before_mark(row(), {'kind': 'in'}))
        self.assertIn(LAST, cd.text_before_mark(row(), {'kind': 'plan'}))
        self.assertIsNone(cd.text_before_mark(row(note='短い指摘'), {'kind': 'in'}))
        self.assertIsNone(cd.text_before_mark(row(), {'kind': 'none'}))
        self.assertIsNone(cd.text_before_mark(None, {'kind': 'in'}))

    def test_find_rows_by_id_number_and_item(self):
        rows = [row(), row(child='child-b'), row(8)]
        for key in ('d7', 'd7-child-a', 'item-7'):
            self.assertEqual([r['answer_idx'] for r in cd.find_rows(rows, key)], [7])
        self.assertEqual(cd.find_rows(rows, 'd'), [])


class Notices(unittest.TestCase):
    def test_resend_carries_the_whole_text(self):
        groups = ow.stuck_resend_groups({'w-1': {'state': 'stuck', 'ref': 'child-a'}}, {'w-1': LONG}, {'child-a': 's'}, {})
        self.assertIn(LAST, ow.resend_text(groups['child-a']))

    def test_brief_names_the_answer_number(self):
        text = coord_brief.brief_text({}, [], [{'id': 'w-1', 'at': '2015-04-22 10:00:00', 'text': LONG}],
                                      [{'question_id': 'x', 'at': '2015-04-22 09:00:00', 'note': '短い'}, {'question_id': 'item-7', 'at': '2015-04-22 10:00:00', 'note': LONG}],
                                      [row()], {}, now_s=1429660800)
        for how in ('coord.py words show w-1', 'coord.py answers show 1', 'coord.py decisions show d7'):
            self.assertIn(how, text)

    def test_direct_digest_says_what_was_left_out(self):
        texts = ['い' * 1500, 'ろ' * 1500, 'は' * 1500]
        body = sync_live.direct_body('child-a', texts)
        self.assertTrue(body.startswith('(古い 1 件はここに入れていない。全文: coord-transcript child-a'))
        self.assertTrue(body.endswith('は' * 1500) and 'い' not in body.split('\n\n', 1)[1])
        self.assertEqual(sync_live.direct_body('child-a', texts[:2]), '\n\n'.join(texts[:2]))

    def test_long_word_is_read_from_its_source(self):
        note = 'あ' * 4000 + LAST
        a = {'question_id': 'item-7', 'at': '2015-04-22 10:00:00', 'choices': ['案 A'], 'note': note}
        w = {'id': 'w-1', 'item': 'item-7', 'at': a['at'], 'text': ow.answer_text(a)[:ow.WORD_MAX]}
        self.assertTrue(ow.full_text(w, [a]).endswith(LAST))
        self.assertIn('続きは元の会話にある', ow.full_text(w, []))
        self.assertEqual(ow.full_text({'text': '短い'}), '短い')


if __name__ == '__main__':
    unittest.main()
