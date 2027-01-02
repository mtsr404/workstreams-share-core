"""読み手・検査への「当たらない」の返しを、本人の画面に出ない欄 reader_reply へ移す (coord_common.split_reader_reply) と、検査がその欄も読むことのテスト"""
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from test_publish import ItemCommands  # noqa: E402
import coord  # noqa: E402
import coord_common  # noqa: E402
import coord_item_checks  # noqa: E402
import item_reader  # noqa: E402

split = coord_common.split_reader_reply


class Split(unittest.TestCase):
    def test_whole_lines_and_line_tails_are_moved(self):
        got = split({'checked': '- 全文を読んだ\n- 読み手の指摘は当たらない: 決めることは 1 つ\n件数は読んでいない。決めることを絞る指摘は当たらない: 1 つに絞った\n本番は読んでいない'})
        self.assertEqual(got['checked'], '- 全文を読んだ\n件数は読んでいない。\n本番は読んでいない')
        self.assertEqual(got['reader_reply'], '読み手の指摘は当たらない: 決めることは 1 つ\n決めることを絞る指摘は当たらない: 1 つに絞った')

    def test_any_not_applicable_reply_and_send_phrase_are_moved(self):
        got = split({'checked': '図を直した。人に送る文ではない: 窓口の作業\n見た目の差し戻しは当たらない: 別の画面'})
        self.assertEqual(got['checked'], '図を直した。')
        self.assertEqual(got['reader_reply'].count('\n'), 1)

    def test_only_replies_drop_checked_and_keep_earlier_replies(self):
        got = split({'checked': '出どころは当たらない: 続いている話', 'reader_reply': '読みの指摘は当たらない: 前の版'})
        self.assertNotIn('checked', got)
        self.assertEqual(got['reader_reply'], '読みの指摘は当たらない: 前の版\n出どころは当たらない: 続いている話')

    def test_plain_checked_is_untouched(self):
        self.assertEqual(split({'checked': '全文を読んだ。本番には当たらないと確認した'}), {'checked': '全文を読んだ。本番には当たらないと確認した'})


class ChecksReadReaderReply(unittest.TestCase):
    """publish の段階の検査 (READING・ORIGIN・OUTGOING と読み手) は、checked から移した返しを reader_reply で読む"""

    def test_reading(self):
        item = {'kind': 'question', 'title': '題', 'decide': '決めること', 'why': '凡例の帯を置く'}
        run = mock.Mock(return_value='{"problems": [{"quote": "凡例の帯", "fix": "何の帯か"}]}')
        self.assertTrue(coord_item_checks.reading_errors(item, enabled=True, run=run))
        self.assertEqual(coord_item_checks.reading_errors({**item, 'reader_reply': '読みの指摘は当たらない: 前のチケットの続き'}, enabled=True, run=run), [])

    def test_origin(self):
        item = {'kind': 'question', 'title': '題', 'decide': '決めること', 'why': '凡例の帯を置くか'}
        self.assertTrue(coord_item_checks.origin_missing_errors(item))
        self.assertEqual(coord_item_checks.origin_missing_errors({**item, 'reader_reply': '出どころは当たらない: 続いている話'}), [])

    def test_outgoing(self):
        item = {'kind': 'action', 'title': '文を貼る', 'acts': [{'kind': 'copy', 'text': 'x'}]}
        self.assertTrue(coord_common.is_outgoing(item))
        self.assertFalse(coord_common.is_outgoing({**item, 'reader_reply': '人に送る文ではない: 窓口の作業メモ'}))

    def test_reader_and_length(self):
        item = {'why': '帯の話。' * 300, 'reader_reply': '読み手の指摘は当たらない: 凡例をそのまま引いた'}
        self.assertEqual(item_reader.length_errors(item), [])
        self.assertTrue(item_reader.read(item)['overridden'])


class CoordAddEditPublish(ItemCommands, unittest.TestCase):
    """窓口が自分で書く todo add・todo edit でも移り、todo publish の後の一覧のチケットに reader_reply が残る"""

    def test_add_publish_edit(self):
        code, out = self.add(checked='縮尺を 3 つ変えて地図を見た\n読み手の指摘は当たらない: 凡例は原典のまま')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.publish()[0], 0)
        t = self.read()['todo'][0]
        self.assertEqual((t['checked'], t['reader_reply']), ('縮尺を 3 つ変えて地図を見た', '読み手の指摘は当たらない: 凡例は原典のまま'))
        code, out = self.edit('checked', '縮尺を 4 つ変えて地図を見た\n出どころは当たらない: 3/27 の続き')
        self.assertEqual(code, 0, out)
        t = self.read()['todo'][0]
        self.assertEqual(t['checked'], '縮尺を 4 つ変えて地図を見た')
        self.assertEqual(t['reader_reply'], '読み手の指摘は当たらない: 凡例は原典のまま\n出どころは当たらない: 3/27 の続き')

    def test_editing_only_checked_keeps_the_owner_fold(self):
        """確認したことだけの書き換え (返しを reader_reply へ移すなど) では、本人が下げた畳みを外さず、直した印も付けない"""
        self.assertEqual(self.add()[0], 0)
        self.assertEqual(self.publish()[0], 0)
        lowered = os.path.join(os.path.dirname(self.state), 'lowered.json')
        with open(lowered, 'w') as f:
            json.dump({'q1': {'at': '2030-01-02 03:04:05'}}, f)
        with mock.patch.object(coord, 'LOWERED', lowered):
            code, out = self.edit('checked', '縮尺を 3 つ変えて地図を見た\n読み手の指摘は当たらない: 凡例は原典のまま')
            self.assertEqual(code, 0, out)
            with open(lowered) as f:
                self.assertIn('q1', json.load(f))
            t = self.read()['todo'][0]
            self.assertNotIn('revised_at', t)
            self.assertEqual(t['reader_reply'], '読み手の指摘は当たらない: 凡例は原典のまま')
            for field, value in (('child', 'child-a'), ('task', 'F-kou-2031')):  # 担当とタスクの結び付けは、カードの文を変えない
                self.assertEqual(self.edit(field, value)[0], 0)
                with open(lowered) as f:
                    self.assertIn('q1', json.load(f), field)
                self.assertNotIn('revised_at', self.read()['todo'][0], field)
            self.assertEqual(self.edit('why', '3/27 のあなたの「凡例が欲しい」から。今出す理由: 説明を直した')[0], 0)  # 本人に描く欄なら今どおり見せ直す
            self.assertIn('revised_at', self.read()['todo'][0])


if __name__ == '__main__':
    unittest.main()
