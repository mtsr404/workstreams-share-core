"""やめると本人が答えていない件を、閉じさせない判定 (coord_no_drop)"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import coord_no_drop as nd  # noqa: E402
import coord_report  # noqa: E402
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
        for x in ('もうやめて', 'これはいらない', 'それでいいよ', 'やらなくていい', '不要。', 'スルーで', 'もうやめる'):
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


class Daily(unittest.TestCase):
    def test_one_sheet_of_the_day_before(self):
        with tempfile.TemporaryDirectory() as d:
            nd.log(d, id='shelf-label', what='棚のラベル', why='費用に見合わない', how='unasked', by='今のまま', left='古い|ラベルが残る')
            nd.log(d, id='shelf-b', what='棚 B', why='重なり', how='replaced', by='F-shelf')
            day = time.strftime('%Y-%m-%d')
            item = nd.daily_item(nd.rows_of(d, day), day, '')
            self.assertIn('棚のラベル | 費用に見合わない | 古い/ラベルが残る | 聞かずに決めた', item['why'])
            self.assertNotIn('棚 B', item['why'])
            self.assertIn('閉じた物が 1 件', item['why'])
            told, now = {}, time.time() + 86400
            now += (12 - time.localtime(now).tm_hour) * 3600
            self.assertIn('1 件', sync_notices.not_built_notification(told, now, d)[0])
            self.assertIsNone(sync_notices.not_built_notification(told, now, d))
            self.assertIsNone(sync_notices.not_built_notification({}, now + 5 * 86400, d))
        self.assertIsNone(nd.daily_item([{'how': 'replaced'}], '2015-04-07', ''))

    def test_child_report_that_ends_without_building(self):
        with tempfile.TemporaryDirectory() as d:
            stop = lambda t: bool(coord_report.done_without_building(d, t))  # noqa: E731
            self.assertTrue(stop('F-shelf-1 済み: 測ったら 0 件だったので直さない'))
            self.assertFalse(stop('F-shelf-1 済み: #12 が入った。棚 B は変えない'))
            self.assertFalse(stop('F-shelf-1 済み: ラベルを貼った'))
            self.assertFalse(stop('F-shelf-1 続ける: まだ直さない'))


if __name__ == '__main__':
    unittest.main()
