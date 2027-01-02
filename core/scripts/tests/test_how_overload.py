"""灰色の小さい字の欄 (how と選択肢の説明) に説明を詰め込んだ項目を止める検査 (coord_item_checks.how_overload_errors) のテスト。
how は「選ぶと AI が次に何をするか」の 1 文、選択肢の説明は 1 行・2 文までで、線は値 gray_text_limits で替えられる。
窓口の todo add・publish・edit (how か選択肢を書き換えたときだけ)・担当の coord-checkpoint の全部で止まる"""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, os.path.join(HERE, '..'))
from fakes import FakeLayers  # noqa: E402
from test_publish import ItemCommands  # noqa: E402
import coord  # noqa: E402
import coord_checkpoint  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_findings  # noqa: E402
import coord_item_checks as ic  # noqa: E402

SHORT_HOW = '選ぶと AI が凡例を足す PR を作る'
LONG_HOW = '選ぶと AI が凡例を足す PR を作る。凡例は右上に置き、色は 4 色に減らし、縮尺ごとに文字の大きさを変え、印刷のときは下に回す'
LIST_HOW = '画面:\n- 凡例を右上に置く\n- 色を 4 色に減らす'
GOOD_OPTIONS = [{'label': '右上に置く', 'description': '良: 地図の上で探さずに読める。悪: 北東の端の道が隠れる'},
                {'label': '置かない', 'description': '今のまま'}]


def errs(**kw):
    return ic.how_overload_errors({'how': SHORT_HOW, 'options': GOOD_OPTIONS, **kw})


class HowOverload(unittest.TestCase):
    def test_one_short_sentence_and_a_good_and_bad_pair_pass(self):
        self.assertEqual(errs(), [])
        self.assertEqual(errs(how=''), [])  # 空の how は見ない (仕組みの項目の注意は mechanism_how_errors)
        self.assertEqual(errs(how=None, options=None), [])
        self.assertEqual(errs(how=SHORT_HOW + '。'), [])  # 文の終わりの「。」は 1 文のまま

    def test_long_or_many_sentences_or_lines_in_how_are_stopped(self):
        for how in (LONG_HOW, LIST_HOW, '選ぶと作る。次に測る', 'あ' * 61):
            e = errs(how=how)
            self.assertEqual(len(e), 1, how)
            self.assertTrue(e[0].startswith(ic.HOW_OVERLOAD_MARK), e)
            self.assertIn('本文の HTML (開く先 open) か図 (images) へ移す', e[0])
        self.assertIn('箇条書き', errs(how=LIST_HOW)[0])
        self.assertEqual(errs(how='あ' * 60), [])  # 線ちょうどは通す

    def test_brackets_and_urls_do_not_count_as_sentences(self):
        self.assertEqual(errs(how='選ぶと「どこ?」の問いを凡例に足す'), [])
        self.assertEqual(errs(how='選ぶと https://example.com/a?b=1 を開く'), [])

    def test_option_descriptions_over_the_line_are_stopped_per_option(self):
        three = '棚は 3 段にする。今月は空きがあり、来月は 5 段が要る。並べ替えに気づくのが遅れる'  # 短くても 3 文は詰め込み
        opts = [{'label': '右上に置く', 'description': three}, {'label': '左下', 'description': 'い' * 61},
                {'label': '置かない', 'description': '良: 速い\n悪: 狭い'}, {'label': '後で', 'description': '今のまま'}]
        e = errs(options=opts)
        self.assertEqual(len(e), 3, e)
        self.assertTrue(all(x.startswith(ic.OPTION_DESC_MARK) for x in e))
        self.assertIn('「右上に置く」', e[0])
        self.assertIn('3 文', e[0])

    def test_many_choice_tickets_keep_the_whole_story_in_the_option(self):
        long = [{'label': n, 'description': '起きること: ' + 'い' * 90 + '\n直すと: 残る。次も残る。その次も残る'} for n in ('凡例を右上に置く (おすすめ)', '縮尺を左下に置く', '方位を消す')]
        self.assertEqual(errs(options=long, multi=True), [])
        self.assertEqual(len(errs(options=long)), 3)
        table = '| 直す物 | 起きること |\n|---|---|\n| 地図の凡例を右上に置く | 隠れる |\n| 縮尺を左下に置く | 読めない |'
        for body in ({'why': table}, {'why': '- 凡例を右上に置く: 隠れる\n- 縮尺を左下に置く: 読めない'},
                     {'images': [{'path': '/a.png', 'title': '凡例を右上に置く'}, {'path': '/b.png', 'caption': '縮尺を左下に置く'}]}):
            e = errs(options=long, multi=True, **body)
            self.assertEqual(len(e), 1, body)
            self.assertTrue(e[0].startswith(ic.OPTION_SPLIT_MARK))
            self.assertIn('の 2 件', e[0])
        self.assertEqual(errs(options=long, multi=True, why='- 凡例を右上に置く: 隠れる\n- 紙の大きさは変えない'), [])  # 1 つだけなら止めない
        self.assertEqual(errs(why=table, options=[{**o, 'description': '今のまま'} for o in long]), [])

    def test_pictures_in_options_are_seen_by_picture_checks(self):
        item = {'kind': 'question', 'options': [{'label': '右上', 'description': '良い', 'image': '/none/a.png'}]}
        self.assertTrue(any('/none/a.png' in e for e in ic.item_errors(item)))
        self.assertNotIn('images', item)
        self.assertNotEqual(ic.item_body_hash(item), ic.item_body_hash({**item, 'options': [{**item['options'][0], 'image': '/none/b.png'}]}))

    def test_lines_are_values(self):
        with FakeLayers(personal={'values.d/limits.json': {'gray_text_limits': {'how_chars': 120, 'how_sentences': 2}}}):
            self.assertEqual(errs(how=LONG_HOW), [])
        with FakeLayers():
            self.assertTrue(errs(how=LONG_HOW))

    def test_old_tail_of_how_is_not_counted(self):
        with FakeLayers(project={'values.d/limits.json': {'how_old_tail_heads': ['前の版の要約:']}}):
            self.assertEqual(errs(how=SHORT_HOW + '\n前の版の要約:\n- a\n- b'), [])

    def test_it_blocks_and_is_registered_where_items_are_made(self):
        item = {'id': 'q1', 'kind': 'question', 'task': 'kid', 'title': '凡例', 'decide': '凡例を付けるか', 'why': '説明',
                'options': GOOD_OPTIONS, 'how': LONG_HOW}
        block, _ = cc.split_gate(cc.item_errors(item))
        self.assertTrue(any(getattr(e, 'check', '') == 'how_overload_errors' for e in block))
        block, _ = cc.split_gate(coord_checkpoint.item_errors(cc, item))  # 担当が送る前の確かめ
        self.assertTrue(any(getattr(e, 'check', '') == 'how_overload_errors' for e in block))
        self.assertEqual(coord_findings.CHECK_LEVELS['how_overload_errors'], 'block')
        self.assertIn(('HOW_OVERLOAD_MARK', 'how-overload'), ic.CHECK_MARKS)  # 止めた回数を publish-blocks に数える

    def test_it_does_not_slow_the_coordinator(self):
        item = {'how': SHORT_HOW, 'options': GOOD_OPTIONS * 2}
        ic.how_overload_errors(item)
        t = time.process_time()  # 実時間だと、ほかの作業で機械が混んでいるだけで落ちる
        for _ in range(200):
            ic.how_overload_errors(item)
        self.assertLess((time.process_time() - t) / 200, 0.005)  # 1 件 5ms 未満 (ローカルでは 0.3ms ほど)


class OnItemCommands(ItemCommands, unittest.TestCase):
    def test_add_stops_long_how(self):
        code, out = self.add(how=LONG_HOW)
        self.assertNotEqual(code, 0)
        self.assertIn(ic.HOW_OVERLOAD_MARK, out)
        self.assertEqual(self.add(how=SHORT_HOW)[0], 0)

    def test_add_stops_long_option_description(self):
        code, out = self.add(option=['A|' + 'う' * 70, 'B|y'])
        self.assertNotEqual(code, 0)
        self.assertIn(ic.OPTION_DESC_MARK, out)

    def test_edit_stops_only_when_how_or_options_are_rewritten(self):
        self.assertEqual(self.add(how=SHORT_HOW)[0], 0)
        self.assertEqual(self.publish()[0], 0)
        # 前から長い how の項目 (この検査より前に出た項目) は、ほかの欄を直すだけなら止めない
        s = self.read()
        s['todo'][0]['how'] = LONG_HOW
        with open(self.state, 'w') as f:
            import json
            json.dump(s, f)
        code, out = self.edit('why', '3/27 のあなたの「凡例が欲しい」から。今出す理由: 説明を直した')
        self.assertEqual(code, 0, out)
        code, out = self.edit('how', LONG_HOW + 'さらに足す')
        self.assertNotEqual(code, 0)
        self.assertIn(ic.HOW_OVERLOAD_MARK, out)
        code, out = self.edit('how', SHORT_HOW)
        self.assertEqual(code, 0, out)

    def test_publish_stops_a_draft_edited_to_be_long(self):
        self.assertEqual(self.add(how=SHORT_HOW)[0], 0)
        s = self.read()
        s['todo_drafts'][0]['how'] = LONG_HOW
        with open(self.state, 'w') as f:
            import json
            json.dump(s, f)
        code, out = self.publish()
        self.assertNotEqual(code, 0)
        self.assertIn(ic.HOW_OVERLOAD_MARK, out)
        self.assertEqual(self.read()['todo'], [])


if __name__ == '__main__':
    unittest.main()
