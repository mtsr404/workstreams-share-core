"""選択肢の欄の名前の間違い (説明を desc と書くなど) と、説明の無い選択肢を止める。
画面が読む欄は label・description・video だけなので、ほかの名前で書いた説明は空のまま本人に出る。
担当の下書きの check・窓口が出すとき・選択肢を差し替えるときの 3 か所で同じに止める"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from test_publish import ItemCommands, coord_common  # noqa: E402
import coord_checkpoint  # noqa: E402
import coord_findings  # noqa: E402
import coord_item_checks as ic  # noqa: E402

GOOD = [{'label': '凡例を付ける', 'description': '色の意味が地図だけで分かる'}, {'label': '付けない', 'description': '地図が広く使える'}]
WRONG = [{'label': '凡例を付ける', 'desc': '色の意味が地図だけで分かる'}, GOOD[1]]


class OptionFields(unittest.TestCase):
    def errors(self, options):
        return ic.option_field_errors({'options': options})

    def test_known_fields_pass(self):
        for options in (GOOD, [{**GOOD[0], 'video': '/x/plain.mp4'}], [], None):
            self.assertEqual(self.errors(options), [], options)

    def test_wrong_name_names_the_right_field_once(self):
        for wrong in ('desc', 'detail', 'effect'):
            (e,) = self.errors([{'label': '凡例を付ける', wrong: '色の意味が分かる'}])
            self.assertIn(f'「凡例を付ける」の {wrong} は知らない欄で、画面に出ない。説明なら description に書く', e)
            self.assertNotIn('説明 (description) が無い', e)  # 同じ間違いを 2 回言わない
            self.assertIn('書ける欄は label (選択肢の名前)・description (説明)・video (その案の動画のパス)・image (その案の画像のパス)・commit (その変更の聞くコミット (40 桁)) だけ', e)

    def test_unknown_field_next_to_a_description_is_stopped_too(self):
        (e,) = self.errors([{**GOOD[0], 'recommended': True, 'key': 'a', 'note': '補足'}])
        self.assertIn('おすすめは label の終わりに「(おすすめ)」と書く', e)
        self.assertIn('key は知らない欄で、画面に出ない。消す', e)
        self.assertIn('要る内容は description に書いて、この欄は消す', e)

    def test_missing_description(self):
        for o in ({'label': '付けない'}, {'label': '付けない', 'description': ' '}, {'label': '付けない', 'key': 'b'}):
            self.assertIn('「付けない」に説明 (description) が無い', self.errors([GOOD[0], o])[0], o)
        self.assertIn('2 番目が {"label": …, "description": …} の形でない', self.errors([GOOD[0], '付けない'])[0])


class StoppedEverywhere(ItemCommands, unittest.TestCase):
    def test_child_check_stops(self):
        item = {'kind': 'question', 'title': '凡例', 'decide': '付けるか'}
        found = lambda o: [e for e in coord_checkpoint.item_errors(coord_common, {**item, 'options': o}) if ic.OPTION_FIELD_MARK in e]  # noqa: E731
        self.assertEqual(found(GOOD), [])
        self.assertEqual([coord_findings.level(e) for e in found(WRONG)], ['block'])

    def test_publish_stops_an_option_without_a_description(self):
        self.assertEqual(self.add()[0], 0)
        s = self.read()
        s['todo_drafts'][0]['options'][0] = {'label': 'A'}  # 担当の下書きのファイルから来た形
        with open(self.state, 'w') as f:
            json.dump(s, f)
        code, out = self.publish()
        self.assertNotEqual(code, 0)
        self.assertIn('「A」に説明 (description) が無い', out)
        self.assertEqual(self.read()['todo'], [])

    def test_replacing_options_stops_and_keeps_the_old_ones(self):
        self.assertEqual(self.add()[0], 0)
        self.assertEqual(self.publish()[0], 0)
        before = self.read()['todo'][0]['options']
        code, out = self.edit('options', json.dumps(WRONG, ensure_ascii=False), as_json=True)
        self.assertNotEqual(code, 0)
        self.assertIn('desc は知らない欄', out)
        self.assertEqual(self.read()['todo'][0]['options'], before)
        self.assertEqual(self.edit('options', json.dumps(GOOD, ensure_ascii=False), as_json=True)[0], 0)

    def test_listed_item_with_the_old_mistake(self):
        """もう一覧にある間違いは、選択肢に触らない書き換えなら止めず、選択肢を同じ間違いで差し替えたら止める"""
        self.assertEqual(self.add()[0], 0)
        self.assertEqual(self.publish()[0], 0)
        s = self.read()
        s['todo'][0]['options'] = WRONG
        with open(self.state, 'w') as f:
            json.dump(s, f)
        self.assertEqual(self.edit('why', '3/27 のあなたの「凡例が欲しい」から。今出す理由: 説明を直した')[0], 0)
        self.assertNotEqual(self.edit('options', json.dumps(WRONG, ensure_ascii=False), as_json=True)[0], 0)


if __name__ == '__main__':
    unittest.main()
