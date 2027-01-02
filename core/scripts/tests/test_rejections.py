"""本人のコメントを、差し戻しかどうか・何を・なぜ、で分けて統計のページに出す"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_rejections as R  # noqa: E402
import judge_transcript_fixture as jt  # noqa: E402
import sync_live  # noqa: E402

ANSWERS = [{'question_id': 'item-g', 'note': '凡例の色の名前も添えて。', 'choices': [], 'at': '2015-02-20 10:00:01'},
           {'question_id': 'item-g', 'note': '', 'choices': ['B'], 'at': '2015-02-20 10:00:02'},
           {'question_id': 'item-h', 'note': '2と4', 'choices': [], 'at': '2015-02-20 10:00:04'},
           {'question_id': 'item-h', 'note': '誰がいつ読むかを考えて並べて。', 'choices': [], 'at': '2015-02-20 10:00:03'}]
STATE = {'questions': [{'id': 'item-g', 'title': '目盛りを対数にしてよいか', 'child': 'child-g'},
                       {'id': 'item-h', 'title': '印刷の向きを選ぶ欄のフォルダ', 'child': 'child-h'}]}


class Rejections(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        files = {'ANSWERS': ANSWERS, 'STATE': STATE}
        for name, value in files.items():
            path = os.path.join(tmp.name, name.lower() + '.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(value, f, ensure_ascii=False)
            p = mock.patch.object(R, name, path)
            p.start()
            self.addCleanup(p.stop)
        for name, value in (('REJECTIONS', os.path.join(tmp.name, 'rejections.json')), ('BATCH_DIR', os.path.join(tmp.name, 'batches'))):
            p = mock.patch.object(R, name, value)
            p.start()
            self.addCleanup(p.stop)
        jt.use_roots(self, tmp.name)

    def batch_file(self):
        return R.read()['pending'][-1]['file']

    def test_request_lists_only_comments_with_titles(self):
        text = R.make_request()
        self.assertIn(f'コメント 3 件は次のファイルにある', text)
        with open(self.batch_file(), encoding='utf-8') as f:
            batch = f.read()
        self.assertIn('[0] チケット「目盛りを対数にしてよいか」', batch)
        self.assertNotIn('[1]', batch)  # 選択肢を選んだだけでコメントの無い答えはまとめに入れない
        self.assertIn('[3] チケット「印刷の向きを選ぶ欄のフォルダ」', batch)
        self.assertIsNone(R.make_request())  # 頼んだまとめは 2 度頼まない

    def test_batch_file_changed_after_request_is_refused(self):
        text = R.make_request()
        with open(self.batch_file(), 'a', encoding='utf-8') as f:
            f.write('[0] チケット「x」\n    コメント: 後から足した行\n')
        n, errors = R.record(jt.make_transcript(self.tmp, text, '0: 差し戻しでない\n2: 差し戻しでない\n3: 差し戻しでない'))
        self.assertEqual(n, 0)
        self.assertIn('まとめのファイル', errors[0])

    def test_record_from_the_judge_conversation(self):
        text = R.make_request()
        reply = '0: 差し戻し / 何: 図・見本 / 理由: 言葉が分からない\n2: 差し戻しでない\n3: 差し戻し / 何: 作り方・設計 / 理由: 使う場面を考えていない、あなたの手間が増える'
        n, errors = R.record(jt.make_transcript(self.tmp, text, reply))
        self.assertEqual((n, errors), (3, []))
        s = R.summary()
        self.assertEqual((s['comments'], s['classified'], s['unclassified']), (3, 3, 0))
        self.assertEqual([(r['item'], r['what'], r['reasons']) for r in s['rows']],
                         [('item-g', '図・見本', ['言葉が分からない']), ('item-h', '作り方・設計', ['使う場面を考えていない', 'あなたの手間が増える'])])
        self.assertEqual(s['rows'][1]['child'], 'child-h')

    def test_only_the_step_line_at_the_top_is_left_out_of_the_comparison(self):
        text, reply = R.make_request(), '0: 差し戻しでない\n2: 差し戻しでない\n3: 差し戻しでない'
        for asked in (f'急いで\n{text}', f'step: s-1\n急いで\n{text}', f'step: s-1\n{text}\nstep: s-2', f'step: s-1 {text}'):
            self.assertEqual(R.record(jt.make_transcript(self.tmp, asked, reply))[0], 0, asked[:20])
        self.assertEqual(R.record(jt.make_transcript(self.tmp, f'step: s-1\n\n{text}', reply)), (3, []))

    def test_unknown_labels_fall_back_and_missing_lines_refuse(self):
        text = R.make_request()
        n, errors = R.record(jt.make_transcript(self.tmp, text, '0: 差し戻し / 何: 謎 / 理由: 謎\n3: 差し戻しでない'))
        self.assertEqual(n, 0)
        self.assertIn('番号 2', errors[0])
        n, errors = R.record(jt.make_transcript(self.tmp, text, '0: 差し戻し / 何: 謎 / 理由: 謎\n2: 差し戻しでない\n3: 差し戻しでない'))
        self.assertEqual(n, 3)
        self.assertEqual(R.summary()['rows'][0]['reasons'], ['その他'])
        self.assertEqual(R.summary()['rows'][0]['what'], 'その他')


    def test_due_notice_when_many_left(self):
        notified = {}
        self.assertIsNone(sync_live.rejections_notification(30, notified, 1000.0))  # 30 件以下なら通知しない
        self.assertTrue(sync_live.rejections_notification(31, notified, 1000.0)[0].startswith('REJECTIONS-DUE 31'))
        self.assertIsNone(sync_live.rejections_notification(31, notified, 2000.0))  # 3 時間に 1 回


if __name__ == '__main__':
    unittest.main()
