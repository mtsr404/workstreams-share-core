"""一覧のチケットの写す操作 (kind が copy) に、写す文そのものを添えて画面へ渡すテスト。
ボタンを押して貼り付けるまで内容が分からない、という形にしないため"""
import importlib.util
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
spec = importlib.util.spec_from_file_location('dash_server', os.path.join(HERE, '..', 'coord-template', 'dashboard', 'server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class CopyText(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'mail.txt')
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write('倉庫係のみなさま\n\n来週の点検の件です。\n脚立を 2 台出しておいてください。')

    def test_copy_act_carries_the_text_with_line_breaks_and_others_are_untouched(self):
        items = [{'id': 'a', 'acts': [{'kind': 'copy', 'label': '倉庫係への文', 'path': self.path}, {'kind': 'tell', 'label': '貼った'}]},
                 {'id': 'b', 'title': '文を持たないチケット'}]
        out = server.with_copy_texts(items)
        self.assertEqual(out[0]['acts'][0]['text'], '倉庫係のみなさま\n\n来週の点検の件です。\n脚立を 2 台出しておいてください。')
        self.assertFalse(out[0]['acts'][0]['text_cut'])
        self.assertNotIn('text', out[0]['acts'][1])
        self.assertIs(out[1], items[1])
        self.assertNotIn('text', items[0]['acts'][0])  # 元の state は書き換えない

    def test_missing_file_says_so_and_long_text_is_cut(self):
        out = server.with_copy_texts([{'id': 'a', 'acts': [{'kind': 'copy', 'label': 'x', 'path': '/nonexistent/mail.txt'}]}])
        self.assertIsNone(out[0]['acts'][0]['text'])
        self.assertIn('ファイルが無い', out[0]['acts'][0]['text_error'])
        with open(self.path, 'w', encoding='utf-8') as f:
            f.write('あ' * (server.COPY_TEXT_MAX + 5))
        a = server.with_copy_texts([{'id': 'a', 'acts': [{'kind': 'copy', 'label': 'x', 'path': self.path}]}])[0]['acts'][0]
        self.assertEqual((len(a['text']), a['text_cut']), (server.COPY_TEXT_MAX, True))


if __name__ == '__main__':
    unittest.main()
