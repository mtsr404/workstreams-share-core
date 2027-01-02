"""やめると本人が答えていない件を、閉じさせない判定 (coord_no_drop)"""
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import coord  # noqa: E402
import coord_ledger_cmd  # noqa: E402
import coord_no_drop as nd  # noqa: E402
import coord_item_checks  # noqa: E402
import coord_report  # noqa: E402
import ledger_central  # noqa: E402
import sync_live  # noqa: E402,F401
import sync_notices  # noqa: E402

ITEM = {'id': 'shelf-label', 'title': '棚のラベル', 'child': 'worker-a', 'published_at': '2015-04-07 09:00:00',
        'options': [{'label': '貼り替える (おすすめ)'}, {'label': '今のまま'}]}
AS_IS = {**ITEM, 'options': [{'label': '貼り替える'}, {'label': '今のまま (おすすめ)'}]}
STATE = {'todo': [ITEM, {'id': 'shelf-label-2', 'child': 'worker-a'}], 'ledger': {'found': [{'id': 'F-shelf', 'mover': {'kind': 'child', 'name': 'worker-a'}}]}}


def answer(note, at='2015-04-07 10:00:00', qid='shelf-label', choices=()):
    return {'question_id': qid, 'note': note, 'at': at, 'choices': list(choices)}


class Words(unittest.TestCase):
    def test_stop_words(self):
        for x in ('もうやめて', 'これはいらない', 'それでいいよ', 'やらなくていい', '不要。', 'スルーで', 'もうやめる', '要らねー', '要らねー', 'いらねえ', '要らねえわ', 'いらん'):
            self.assertTrue(nd.says_stop(x), x)

    def test_questions_and_redo_are_not_stop(self):
        for x in ('なんでこんなに手間をかけてるの', '何の話か分からない', '必要ないんじゃないの?', 'この書き方をやめて作り直して', 'やめないで', '頼み方によるだろ',
                  '縦に並べるのはやめて、横の方がいい', '色の名前はいらんが、棚の番号はいる', '', 'いらない。' + 'ほかの棚は番号を付けて並べ、色もそろえておく。' * 2):
            self.assertFalse(nd.says_stop(x), x)


class Ways(unittest.TestCase):
    def ways(self, item=ITEM, answers=(), words=(), pr=lambda p: None, **opts):
        return nd.ways(opts, item['id'], STATE, list(answers), list(words), pr, item)

    def test_nothing_written(self):
        self.assertEqual(self.ways(), (None, []))

    def test_replaced_has_to_be_open(self):
        for x in ('shelf-label-2', 'F-shelf'):
            self.assertEqual(self.ways(replaced=x)[0]['by'], x)
        for x in ('shelf-label', 'none'):
            self.assertIn('開いている', self.ways(replaced=x)[1][0])

    def test_pr_has_to_be_merged(self):
        self.assertTrue(self.ways(merged='#12', pr=lambda p: {'state': 'merged'})[0])
        self.assertTrue(self.ways(merged='#12', pr=lambda p: {'state': 'open'})[1])

    def test_owner_words_have_to_exist_and_mean_stop(self):
        ok = dict(owner='いらない', left='古いラベルが残る')
        self.assertEqual(self.ways(answers=[answer('もういらない')], **ok)[0]['source'], 'answers[0]')
        self.assertIn('無い', self.ways(answers=[answer('もういらない', qid='other')], **ok)[1][0])
        self.assertIn('無い', self.ways(answers=[answer('もういらない', at='2015-04-07 08:12:34')], **ok)[1][0])
        self.assertIn('やめるという答えではない', self.ways(answers=[answer('いらないってどういう意味?')], **ok)[1][0])
        self.assertIn('--left', self.ways(answers=[answer('もういらない')], owner='いらない')[1][0])
        self.assertEqual(self.ways(words=[{'id': 'w-1', 'at': '2015-04-07 11:12:34', 'text': 'shelf-label はいらない'}], **ok)[0]['source'], 'w-1')

    def test_unasked_only_when_nothing_was_said_and_as_is_is_recommended(self):
        ok = dict(unasked='費用に見合わない', left='古いラベルが残る')
        self.assertTrue(self.ways(AS_IS, **ok)[0])
        self.assertTrue(self.ways(ITEM, **ok)[1])
        self.assertTrue(self.ways(AS_IS, answers=[answer('何の話?')], **ok)[1])

    def test_decided_by_another_answer(self):
        rows = [answer('', qid='other', choices=['貼らない']), answer('何の話?', qid='other'), answer('もういらない', qid='other')]
        for x in ('answers[0]', '答え 2', 'd0-worker-a'):
            self.assertTrue(self.ways(answers=rows, decided=x)[0], x)
        for x in ('answers[1]', 'answers[9]', 'other'):
            self.assertTrue(self.ways(answers=rows, decided=x)[1], x)

    def test_what_a_finished_row_points_at(self):
        rows = [answer('', qid='other', choices=['貼らない'])]
        merged = lambda p: {'state': 'merged'}  # noqa: E731
        self.assertEqual(nd.made('棚 B を見た', rows, merged), [])
        self.assertEqual(nd.made('#12 が入った', rows, merged), ['#12'])
        self.assertEqual(nd.made('#12 はまだ', rows, lambda p: {'state': 'open'}), [])
        self.assertTrue(nd.made(f'{__file__} に書いた', rows, merged))
        self.assertTrue(nd.made('答え 0 で決まった', rows, merged))
        for x in ('直さずに閉じた', '今は変えない', '見合わずやめた', '何も作らずに終える'):
            self.assertTrue(nd.NOT_BUILT.search(x), x)
        self.assertFalse(nd.NOT_BUILT.search('ラベルを貼った'))

    def test_only_one_way(self):
        self.assertIn('1 つだけ', self.ways(replaced='F-shelf', merged='#12')[1][0])


DAY = '2015-04-07'
TASKS = {'ledger': {'found': [{'id': 'F-shelf'}]}}


def row(rid, how='unclear', why='棚を見た', day=DAY, by='棚の写真', **more):
    return {'at': f'{day} 10:11:12', 'id': rid, 'what': f'{rid} のラベル', 'why': why, 'how': how, 'by': by, **more}


class Sheet(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root, self.dash = t.name, os.path.join(t.name, 'dashboard')
        os.makedirs(self.dash)
        self.noon = time.mktime((2015, 4, 8, 12, 0, 0, 0, 0, -1))
        self.night = self.noon + 10 * 3600

    def write(self, *rows):
        with open(os.path.join(self.dash, nd.LOG), 'a', encoding='utf-8') as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)

    def sort(self, now=None, state=TASKS, day=DAY):
        return nd.sort_rows(self.dash, day, state, now or self.noon, 9)

    def ids(self, got):
        return {k: [r['id'] for r in got[k]] for k in ('shown', 'out', 'wait')}

    def mark(self, r, verdict, **more):
        nd.add_mark(self.dash, row=[r['at'], r['id']], verdict=verdict, evidence='棚の写真で確認した', **more)

    def tell(self, now, told=None, state=TASKS):
        return sync_notices.not_built_notification({} if told is None else told, now, self.dash, state)

    def test_only_unreadable_rows_wait_for_the_coordinator(self):
        self.write(row('a', 'owner'), row('b', 'decided'), row('c', 'unasked'), row('d'), row('e', 'step'), row('f', 'replaced'), row('g', 'merged'))
        got = self.sort()
        self.assertEqual(self.ids(got), {'shown': ['a', 'b', 'c'], 'out': [], 'wait': ['d', 'e']})
        self.assertEqual(got['same'], 2)

    def test_rows_left_for_twelve_hours_go_on_the_sheet(self):
        self.write(row('d'))
        end = time.mktime((2015, 4, 8, 21, 0, 0, 0, 0, -1))
        self.assertEqual(self.ids(self.sort(end - 1))['wait'], ['d'])
        self.assertEqual(self.ids(self.sort(end))['shown'], ['d'])

    def test_continued_rows_need_an_open_task(self):
        r = row('d', why='続きは F-shelf が持つ')
        self.write(r)
        self.mark(r, 'continues', next=['F-shelf'])
        self.assertEqual(self.ids(self.sort())['out'], ['d'])
        got = self.sort(state={'ledger': {'found': []}})
        self.assertEqual(self.ids(got)['shown'], ['d'])
        self.assertIn('F-shelf', got['shown'][0]['left'])
        self.mark(r, 'continues', next=['F-shelf', 'F-shelf-9'])
        got = self.sort()
        self.assertEqual(self.ids(got)['shown'], ['d'])
        self.assertTrue(got['shown'][0]['left'].endswith(': F-shelf-9'))

    def test_marks_need_grounds(self):
        bad = lambda v, e, r=row('d'), pr=lambda p: {'state': 'open'}: bool(nd.mark_errors(v, e, r, {'F-shelf': {}, 'F-shelf-2': {}}, pr))  # noqa: E731
        self.assertTrue(bad('done', ''))
        self.assertTrue(bad('done', '#12 が入った'))
        self.assertFalse(bad('done', '#12 が入った', pr=lambda p: {'state': 'merged'}))
        self.assertFalse(bad('done', '棚の写真で貼ってあるのを見た'))
        self.assertTrue(bad('continues', 'F-shelf が持つ'))
        self.assertFalse(bad('continues', 'F-shelf が持つ', row('d', why='続きはF-shelfが持つ')))
        self.assertTrue(bad('continues', 'F-shelf が持つ', row('d', why='続きは F-shelf-2 が持つ')))
        self.assertTrue(bad('dropped', '無し'))

    def test_next_task_has_to_be_the_same_work(self):
        r, ok = row('F-a.1', 'step'), lambda what='', parent='', p='': nd.next_tasks(r, {'F-a.2': {'what': what, 'parent': parent}}, '続きは F-a.2', p)  # noqa: E731
        self.assertEqual(ok(), [])
        self.assertEqual(ok(parent='F-b', p='F-a'), [])
        self.assertEqual(ok(parent='F-a', p='F-a'), ['F-a.2'])
        self.assertEqual(ok(what='F-a.1 の置き換え'), ['F-a.2'])
        self.assertEqual(ok(what='F-a.12 の置き換え'), [])
        self.assertEqual(nd.next_tasks(r, {'F-a.2': {'parent': 'F-a'}}, '続きは F-a.3', 'F-a'), [])
        self.assertEqual(nd.parent_of('F-c', {'ledger_done': [{'id': 'F-c', 'parent': 'F-b'}]}), 'F-b')

    def test_step_marked_by_command_counts_while_it_is_open(self):
        r, state = row('F-a.1', 'step'), os.path.join(self.dash, 'state.json')
        self.write(r)
        with open(state, 'w', encoding='utf-8') as f:
            json.dump({'todo': [], **TASKS}, f)
        both = [{'id': 'F-a.1', 'parent': 'F-a', 'state': 'dropped', 'what': '棚'}, {'id': 'F-a.2', 'parent': 'F-a', 'state': 'open', 'what': '棚'}]
        read = lambda dash, ids: [x for x in both if x['id'] in ids]  # noqa: E731
        a = argparse.Namespace(day=DAY, draft=False, mark='F-a.1', verdict='continues', evidence='F-a.2 が開いている')
        with mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord, 'STATE', state), mock.patch.object(ledger_central, 'steps_list', side_effect=read), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertRaises(SystemExit, coord.not_built, argparse.Namespace(**{**vars(a), 'evidence': 'F-shelf が開いている'}))
            coord.not_built(a)
            a.mark = None
            coord.not_built(a)
            self.assertIn('窓口が外した 1 件', out.getvalue())
            both[1]['state'] = 'done'
            coord.not_built(a)
            self.assertIn('もう閉じている: F-a.2', out.getvalue())

    def test_nothing_taken_off_disappears(self):
        d, e = row('d'), row('e', day='2015-04-08')
        self.write(d, {**e, 'how': 'owner'})
        self.mark(d, 'done')
        self.assertIsNone(nd.daily_item(self.sort(), DAY, ''))
        got = self.sort(day='2015-04-08')
        item = nd.daily_item(got, '2015-04-08', '', '/x/page.html')
        self.assertIn('外した物が 1 件', item['why'])
        self.assertEqual(item['open'][0]['path'], '/x/page.html')
        page = nd.sheet_html(got, '2015-04-08')
        for x in ('d のラベル', '棚を見た', '済んでいる', '棚の写真で確認した', 'e のラベル'):
            self.assertIn(x, page)

    def test_row_found_dropped_after_the_sheet_comes_back(self):
        d = row('d')
        self.write(d)
        self.mark(d, 'done')
        with open(os.path.join(self.dash, nd.MARKS), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': '2015-04-08 12:34:56', 'sheet': DAY, 'item': 'not-built-x'}) + '\n')
        draft = {**TASKS, 'questions': [{'id': 'not-built-x', 'status': 'closed'}]}
        self.assertEqual(self.ids(self.sort(day='2015-04-08', state=draft))['out'], ['d'])
        sent = {**TASKS, 'questions': [{'id': 'not-built-x', 'published_at': '2015-04-08 12:35:07'}]}
        self.assertEqual(self.ids(self.sort(day='2015-04-08', state=sent)), {'shown': [], 'out': [], 'wait': []})
        self.mark(d, 'dropped')
        got = self.sort(day='2015-04-08', state=sent)
        self.assertEqual((self.ids(got)['shown'], got['back']), (['d'], 1))

    def test_table_cells(self):
        self.write(row('shelf', 'unasked', why='費用に見合わない', by='今のまま', left='古い|ラベルが残る'), row('b', 'replaced'))
        item = nd.daily_item(self.sort(), DAY, '')
        self.assertIn('shelf のラベル | 費用に見合わない | 古い/ラベルが残る | 聞かずに決めた', item['why'])
        self.assertNotIn('b のラベル', item['why'])
        self.assertIn('閉じた物が 1 件', item['why'])

    def test_notices(self):
        told = {}
        self.assertIsNone(self.tell(self.noon))
        self.write(row('d'))
        self.assertIsNone(self.tell(self.noon - 4 * 3600))
        title, body = self.tell(self.noon, told)
        self.assertIn('1 件を分ける', title)
        self.assertIn('d のラベル', body)
        self.assertIsNone(self.tell(self.noon, told))
        self.assertIn('作らずに終えた 1 件', self.tell(self.night, told)[0])
        self.assertIsNone(self.tell(self.night, told))
        nd.add_mark(self.dash, sheet=DAY, item='not-built-x')
        self.assertIsNone(self.tell(self.night, state={**TASKS, 'todo_drafts': [{'id': 'not-built-x'}]}))
        self.assertIsNone(self.tell(self.night, state={**TASKS, 'todo': [{'id': 'not-built-x', 'published_at': '2015-04-08 12:35:07'}]}))
        self.assertIn('1 件', self.tell(self.night)[0])

    def test_command_only_writes_when_asked(self):
        state = os.path.join(self.dash, 'state.json')
        d = row('d')
        self.write(row('a', 'owner'), d)
        with open(state, 'w', encoding='utf-8') as f:
            json.dump({'todo': [], 'todo_drafts': [], **TASKS}, f)

        def run(stop=False, **k):
            a, out = argparse.Namespace(**{'day': DAY, 'draft': False, 'mark': None, 'verdict': None, 'evidence': None, **k}), io.StringIO()
            with mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord, 'STATE', state), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                if stop:
                    self.assertRaises(SystemExit, coord.not_built, a)
                else:
                    coord.not_built(a)
            return out.getvalue()

        def read():
            with open(state, encoding='utf-8') as f:
                return f.read()

        drafts = lambda: [x['id'] for x in json.loads(read())['todo_drafts']]  # noqa: E731
        before = sorted(os.listdir(self.dash)), read()
        self.assertIn('見るだけ', run())
        self.assertEqual(before, (sorted(os.listdir(self.dash)), read()))
        run(stop=True, draft=True, day=time.strftime('%Y-%m-%d'))
        with mock.patch.object(nd, 'deadline', return_value=float('inf')):
            self.assertIn('まだ分けていない', run(stop=True, draft=True))
            self.assertEqual(drafts(), [])
            run(stop=True, mark='none', verdict='done', evidence='棚の写真で確認した')
            run(stop=True, mark='d', verdict='continues', evidence='F-shelf が持つ')
            run(mark='d', verdict='done', evidence='棚の写真で確認した')
            run(draft=True)
        self.assertEqual(drafts(), [f'not-built-{DAY}'])
        made = json.loads(read())
        self.assertIn(made['todo_drafts'][0]['task'], nd.open_tasks(made))
        self.assertEqual(coord_item_checks.item_shape_errors(made['todo_drafts'][0]), [])
        with open(os.path.join(self.root, 'kept', f'not-built-{DAY}.html'), encoding='utf-8') as f:
            self.assertIn('棚の写真で確認した', f.read())
        made['questions'] = [{**made['todo_drafts'].pop(), 'status': 'closed', 'title': '途中で閉じた 1 枚'}]
        with open(state, 'w', encoding='utf-8') as f:
            json.dump(made, f)
        self.assertIn(f'not-built-{DAY}-again1', run(draft=True))
        self.assertEqual(drafts(), [f'not-built-{DAY}-again1'])


    def test_closing_a_row_says_what_can_be_read(self):
        state, out = os.path.join(self.dash, 'state.json'), io.StringIO()

        def close(verified):
            with open(state, 'w', encoding='utf-8') as f:
                json.dump({'todo': [], 'ledger': {coord.LEDGER_SECTIONS[0]: [{'id': 'F-shelf', 'what': '棚', 'from': '窓口'}]}}, f)
            a = argparse.Namespace(row_id='F-shelf', note='棚を見た', verified=verified, owner_ok=None, **{k: None for k in nd.FLAGS})
            with mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord, 'STATE', state), mock.patch.object(coord, 'ANSWERS', state + '.none'), \
                    mock.patch.object(coord_ledger_cmd, 'close_plan'), mock.patch.object(coord_ledger_cmd, 'close_requests'), mock.patch.object(coord_ledger_cmd, 'close_row'), \
                    mock.patch.object(coord_ledger_cmd, 'next_rows', return_value=[]), mock.patch.object(coord_ledger_cmd, 'refuse_open_children'), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                coord.ledger_done(a)
        self.assertRaises(SystemExit, close, None)
        self.assertEqual(out.getvalue().count(nd.READABLE), 1)
        close('自分で見た')
        self.assertEqual(out.getvalue().count(nd.READABLE), 2)
        self.assertEqual(self.ids(self.sort(time.time(), day=time.strftime('%Y-%m-%d')))['wait'], ['F-shelf'])
        close(f'{__file__} に書いた')
        self.assertEqual(out.getvalue().count(nd.READABLE), 2)


class Report(unittest.TestCase):
    def test_child_report_that_ends_without_building(self):
        with tempfile.TemporaryDirectory() as d:
            stop = lambda t: bool(coord_report.done_without_building(d, t))  # noqa: E731
            self.assertTrue(stop('F-shelf-1 済み: 測ったら 0 件だったので直さない'))
            self.assertFalse(stop('F-shelf-1 済み: #12 が入った。棚 B は変えない'))
            self.assertFalse(stop('F-shelf-1 済み: ラベルを貼った'))
            self.assertFalse(stop('F-shelf-1 続ける: まだ直さない'))


if __name__ == '__main__':
    unittest.main()
