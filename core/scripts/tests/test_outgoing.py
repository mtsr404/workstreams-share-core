"""人に送る文を本人の一覧に出す前の検査のテスト: 相手とのやりとりを原文で読んだ範囲、事実ひとつずつに出典を付けた表、経緯を知らない読み手による突き合わせの 3 つがそろうまで出さない。
推測を事実のように書いた文や、原文を読まずに作った文は、版を重ねるうちに相手の状況の書き方がぶれるため。"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import layers  # noqa: E402


def h():
    """見出しの頭の文字列 (値 heading_mark。組み立てと試しのレイヤーで替わるので使う時に読む)"""
    return layers.heading_mark()

TABLE = """| 事実 | 出典 | 確かさ |
|---|---|---|
| Eさんは下見の候補の日を 2 つ挙げた | 掲示板の #site-visit にある先週のEさんの書き込み | 確か |
| 倉庫の鍵の受け取りは決まっている | Eさんの同じ書き込みから読んだ | 推測 |
"""
TEXT = 'Eさん\n下見の候補をありがとうございます。2 つ目の日でお願いします。倉庫の鍵の受け取りは決まっていますか。'


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.text_path = self.write('text.md', TEXT)
        self.table_path = self.write('facts.md', TABLE)

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(body)
        return path

    def item(self, **kw):
        base = {'kind': 'action', 'title': '会場: Eさんに下見の日を返事する', 'decide': 'この返事を送るか', 'why': '■ x',
                'acts': [{'kind': 'copy', 'label': '文を写す', 'path': self.text_path}],
                'sources_read': [{'where': '掲示板の #site-visit', 'range': '先週の頭からの全件'}],
                'facts_table': self.table_path}
        base.update(kw)
        return base

    def crosscheck(self, item, mismatches=()):
        out = os.path.join(self.dir, 'cc.json')
        result = cc.cross_check_outgoing(item, out, run=lambda prompt: json.dumps({'mismatches': list(mismatches)}, ensure_ascii=False))
        return out, result


class WhichItems(Base):
    def test_copy_button_or_sending_title_with_a_person(self):
        self.assertTrue(cc.is_outgoing({'acts': [{'kind': 'copy', 'path': 'x'}]}))
        self.assertTrue(cc.is_outgoing({'title': '下見の件で Gさん宛ての文', 'decide': 'この案で出すか'}))
        self.assertFalse(cc.is_outgoing({'title': 'ブランチを統合するか', 'decide': '統合を進めるか'}))
        self.assertFalse(cc.is_outgoing({'title': 'ローカルのメモに貼って見返す', 'decide': 'x'}))
        self.assertFalse(cc.is_outgoing({'acts': [{'kind': 'copy'}], 'checked': '人に送る文ではない: 自分の下書きに残すだけ'}))


class Gate(Base):
    def test_missing_reads_table_and_crosscheck_are_named(self):
        errs = cc.outgoing_text_errors(self.item(sources_read=None, facts_table=None))
        self.assertTrue(errs and cc.OUTGOING_MARK in errs[0])
        for word in ('(1)', '(2)'):
            self.assertIn(word, errs[0])
        errs = cc.outgoing_text_errors(self.item())
        self.assertIn('(3)', errs[0])
        self.assertNotIn('(1)', errs[0])

    def test_table_needs_sources_and_known_certainty(self):
        bad = self.write('bad.md', '| 事実 | 出典 | 確かさ |\n|---|---|---|\n| 倉庫の鍵はもう管理人から受け取った |  | 多分そう |\n')
        self.assertIn('出典が空か', cc.outgoing_text_errors(self.item(facts_table=bad))[0])
        nohead = self.write('nohead.md', '| 何 | どこ |\n|---|---|\n| a | b |\n')
        self.assertIn('見出し', cc.outgoing_text_errors(self.item(facts_table=nohead))[0])

    def test_clean_crosscheck_passes_and_a_later_text_change_needs_a_new_one(self):
        item = self.item()
        out, _ = self.crosscheck(item)
        item['cross_check'] = out
        self.assertEqual(cc.outgoing_text_errors(item), [])
        self.write('text.md', TEXT + '\n当日は集合の 10 分前に着きます。')
        self.assertIn('変わった', cc.outgoing_text_errors(item)[0])

    def test_mismatches_stop_it(self):
        item = self.item()
        out, result = self.crosscheck(item, [{'kind': '確かさの格上げ', 'quote': '倉庫の鍵の受け取りは決まっている', 'why': '推測の行を言い切った'},
                                             {'kind': '表に無い', 'quote': '雨天の時の集合場所', 'why': 'どちらにも無いので落とす'}])
        self.assertEqual(len(result['mismatches']), 1)
        item['cross_check'] = out
        self.assertIn('食い違いが 1 件', cc.outgoing_text_errors(item)[0])

    def test_second_version_needs_what_was_wrong_on_the_first_line(self):
        item = self.item()
        out, _ = self.crosscheck(item)
        item['cross_check'] = out
        self.write('text.md', TEXT + '\n(見せる前の手直し)')
        self.crosscheck(item)
        self.assertEqual(cc.outgoing_text_errors(item), [])  # 本人に見せる前にやり直した突き合わせは、版の数に入れない
        cc.mark_outgoing_shown(item)  # 本人に見せた
        self.write('text.md', TEXT + '\n(二つ目の版)')
        _, result = self.crosscheck(item)
        self.assertEqual(len(result['versions']), 3)
        self.assertIn('前の案の誤り', cc.outgoing_text_errors(item)[0])
        item['why'] = h() + ' 決めること: Eさんに返すか\n\n前の案の誤り: 1 回目の案は掲示板の書き込みを読まずに、候補の日が 1 つだと書いていた'
        self.assertEqual(cc.outgoing_text_errors(item), [])  # 頭の見出しの行 (publish が足す) を除いた最初の行を見る
        item['why'] = h() + ' 決めること: Eさんに返すか\n\n前の版の誤り: 第 1 版は掲示板の書き込みを読まずに、候補の日が 1 つだと書いていた'  # 前の書き方の下書きも受ける
        self.assertEqual(cc.outgoing_text_errors(item), [])  # 頭の見出しの行 (publish が足す) を除いた最初の行を見る
        item['why'] = '前の版からは言い回しだけ: 結びの一文を短くした'
        self.assertEqual(cc.outgoing_text_errors(item), [])

    def test_not_outgoing_items_are_untouched(self):
        self.assertEqual(cc.outgoing_text_errors({'kind': 'question', 'title': '表の列の数', 'decide': 'x'}), [])


class Counts(Base):
    def test_rejections_on_outgoing_items_before_and_after_the_gate(self):
        # 人に送る文のチケット (item-a・item-b) だけを数え、gate より前と後に分ける。item-c は送る文でないので差し戻しも数えない
        items = {'item-a': {'title': 'Hさんに下見の返事を送る', 'decide': 'x', 'published_at': '2015-03-16 10:00:01'},
                 'item-b': {'acts': [{'kind': 'copy'}], 'checked': '人に送る文ではない: x', 'published_at': '2015-03-17 10:00:01'},
                 'item-c': {'title': '凡例の色', 'decide': 'x', 'published_at': '2015-03-16 10:00:02'}}
        answers = [{'question_id': 'item-a', 'at': '2015-03-16 12:00:01'}, {'question_id': 'item-c', 'at': '2015-03-16 12:00:02'},
                   {'question_id': 'item-b', 'at': '2015-03-17 11:00:01'}, {'question_id': 'item-a', 'at': '2015-03-16 12:00:03'}]
        classified = {'0': {'rejection': True}, '1': {'rejection': True}, '2': {'rejection': True}, '3': {'rejection': False}}
        r = cc.outgoing_rejection_counts(items, answers, classified, '2015-03-16 23:00')
        self.assertEqual(r['days'], [('2015-03-16', 1, 1), ('2015-03-17', 1, 1)])
        self.assertEqual((r['before']['items'], r['before']['rejections'], r['after']['items'], r['after']['rejections']), (1, 1, 1, 1))


if __name__ == '__main__':
    unittest.main()
