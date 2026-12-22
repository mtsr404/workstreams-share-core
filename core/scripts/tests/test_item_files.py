"""人に頼むチケットのファイルの扱い (添付・写す文・古い版)。どれも止める検査にはせず、スクリプトが画面に出すか担当へ通知する。
1. 本文に名前が出るファイルと attachments・evidence のファイルを、チケットの中のファイルの一覧にボタンと絵 (PDF は 1 枚目) で並べる。見つからない名前は注意を出す
   (本人がファイルをダッシュボードの外で探さずに済むように)
2. 絵の下の白い余白を切り落とす。スレッドに出す今の質問にも、写す文の内容を添える
3. 本人が「済んだ」を押したら、同じ担当の同じ件でまだ開いているほかのチケットは古い版かもしれないと、担当へ通知する (済んだ件の古い版を残さないため)"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

try:
    from PIL import Image  # Pillow (README の「要るもの」の「入っていれば使うもの」。絵を作るテストだけが使う)
except ImportError:
    Image = None

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# 試しの PC: PDF の 1 枚目の代わりに、上に黒い帯があり下が白い縦長のページ (600x800 の比) を幅 width の PNG に書く
# (本物の PDF の絵にするやり方は PC のアダプターのテスト)
FAKE_MACHINE = '''
def pdf_to_png(path, out, width):
    from PIL import Image
    page = Image.new('RGB', (width, width * 800 // 600), 'white')
    page.paste(Image.new('RGB', (width * 500 // 600, width * 200 // 600), 'black'), (width * 50 // 600, width * 50 // 600))
    page.save(out, 'PNG')
    return True
'''

spec = importlib.util.spec_from_file_location('coord_server_files', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


@unittest.skipUnless(Image, 'Pillow が入っていない (入っていれば使うもの)')
class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.guide = os.path.join(self.dir, 'guide')
        os.makedirs(self.guide)
        self.pdf = os.path.join(self.guide, '棚卸し表-第2倉庫.pdf')
        self.key = os.path.join(self.guide, 'shelf-a.csv')
        page = Image.new('RGB', (600, 800), 'white')
        page.paste(Image.new('RGB', (500, 200), 'black'), (50, 50))
        page.save(self.pdf, 'PDF')
        with open(self.key, 'w') as f:
            f.write('a,b')
        self.copy = os.path.join(self.guide, 'message.txt')
        with open(self.copy, 'w') as f:
            f.write('添付: 点検票.pdf と shelf-a.csv を送ります')


class ItemFiles(Base):
    def test_attachments_and_names_in_text_become_files(self):
        item = {'id': 'stock', 'why': '倉庫係へ 棚卸し表-第2倉庫.pdf を送る', 'attachments': [self.key],
                'acts': [{'kind': 'copy', 'path': self.copy, 'label': '文を写す'}]}
        files, missing = cc.item_files(item)
        self.assertEqual(sorted(f['name'] for f in files), ['shelf-a.csv', '棚卸し表-第2倉庫.pdf'])
        self.assertTrue(next(f for f in files if f['ext'] == 'pdf')['thumb'])
        self.assertEqual(missing, ['点検票.pdf'])  # 写す文に名前があるのに、ファイルが無い

    def test_images_are_not_repeated_and_absolute_paths_count(self):
        item = {'id': 'x', 'why': f'全文は {self.pdf} にある', 'images': [{'path': self.pdf}]}
        self.assertEqual(cc.item_files(item), ([], []))
        item = {'id': 'x', 'why': f'全文は {self.pdf} にある'}
        self.assertEqual([f['path'] for f in cc.item_files(item)[0]], [self.pdf])

    def test_missing_names_are_a_warning_not_a_block(self):
        errs = cc.missing_file_errors({'id': 'x', 'title': 't', 'why': '点検票.pdf を見て', 'attachments': [self.key]})
        self.assertEqual(len(errs), 1)
        self.assertIn('点検票.pdf', errs[0])
        errs = cc.coord_findings.tag('missing_file_errors', errs)
        block, warn = cc.split_gate(errs)
        self.assertEqual((block, warn), ([], errs))
        self.assertEqual(cc.missing_file_errors({'id': 'x', 'why': '地図の色の話だけ'}), [])

    def test_child_draft_check_runs_it(self):
        sys.path.insert(0, os.path.join(TEMPLATE, '..'))
        import coord_checkpoint  # 担当の側は coord_item_checks.publish_errors (PUBLISH_ERRORS の登録) を流す
        import coord_item_checks
        self.assertIn('missing_file_errors', coord_item_checks.PUBLISH_ERRORS)
        errs = coord_checkpoint.item_errors(cc, {'id': 'x', 'task': 't', 'title': 't', 'why': '点検票.pdf を見て', 'attachments': [self.key]})
        self.assertTrue(any('点検票.pdf' in e for e in errs), errs)


class UrlOpens(Base):
    """開く先に URL だけの欄 (kind url・path なし) があっても、coord-checkpoint の検査が落ちない (道の無い欄をファイルとして読まない)"""

    def test_url_only_open_and_image_without_path(self):
        item = {'id': 'x', 'why': '棚卸し表-第2倉庫.pdf と message.txt を見る', 'attachments': [self.key],
                'open': [{'kind': 'url', 'url': 'http://127.0.0.1:18080/page.html', 'label': 'ページ'}, {'url': 'https://example.com'},
                         {'kind': 'url', 'path': None, 'url': 'http://x'}, {'path': self.pdf}],
                'images': [{'title': '道の無い絵'}, {'path': None}]}
        files, missing = cc.item_files(item)
        self.assertEqual(sorted(f['name'] for f in files), sorted(['shelf-a.csv', 'message.txt', '棚卸し表-第2倉庫.pdf']))
        self.assertTrue(next(f for f in files if f['name'] == '棚卸し表-第2倉庫.pdf')['opened'])
        self.assertEqual(missing, [])
        self.assertEqual(cc.missing_file_errors(item), [])

    def test_only_url_opens(self):
        self.assertEqual(cc.item_files({'id': 'y', 'why': 'なし.png を見る', 'open': [{'kind': 'url', 'url': 'http://x'}]}), ([], ['なし.png']))


class Thumbs(Base):
    def test_pdf_first_page_at_owner_screen_twice_with_bottom_white_cut(self):
        with FakeLayers(machine={'impl': FAKE_MACHINE}, personal={'layer.json': {'owner_screen_px': 500}}):
            out = cc.render_thumb(self.pdf, os.path.join(self.dir, 'thumbs'))
            with Image.open(out) as im:
                self.assertEqual(im.width, 1000)  # 本人の画面の幅 (レイヤーの値 owner_screen_px) の 2 倍
                self.assertLess(im.height, 1000 * 800 / 600 * 0.5)  # 下の白い余白 (ページの下の三分の二) を切った
            self.assertEqual(cc.render_thumb(self.pdf, os.path.join(self.dir, 'thumbs')), out)  # 作り直さない

    def test_no_pdf_picture_without_a_machine_layer(self):
        with FakeLayers():
            self.assertIsNone(cc.render_thumb(self.pdf, os.path.join(self.dir, 'thumbs')))  # この PC では PDF を絵にできない
            self.assertEqual(cc.owner_screen_px(), 800)

    def test_trim_keeps_images_without_a_white_bottom(self):
        full = Image.new('RGB', (100, 100), 'black')
        self.assertEqual(cc.trim_bottom_white(full).size, (100, 100))
        half = Image.new('RGB', (100, 100), 'white')
        half.paste(Image.new('RGB', (100, 40), 'black'), (0, 0))
        self.assertEqual(cc.trim_bottom_white(half).size, (100, 40 + 16))


class ServerAddsFiles(Base):
    def test_state_items_get_files_and_unlisted_paths_are_refused(self):
        items = server.with_item_files([{'id': 'a', 'attachments': [self.pdf]}, {'id': 'b'}])
        self.assertEqual(items[0]['files'][0]['path'], self.pdf)
        self.assertNotIn('files', items[1])
        with mock.patch.object(server, 'listed_items', return_value=[{'id': 'a', 'attachments': [self.pdf]}]), \
                mock.patch.object(server, 'read_json', return_value={}):
            self.assertIn(self.pdf, server.listed_item_files())
            self.assertNotIn(self.key, server.listed_item_files())

    def test_thread_current_gets_copy_texts(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'server.py'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn("'current': with_item_files(with_copy_texts(th['current']))", src)


class Stale(unittest.TestCase):
    STATE = {'todo': [{'id': 'shelves-count-3', 'child': 'child-k', 'title': '第2倉庫の表 第 3 版'},
                      {'id': 'shelves-lamp', 'child': 'child-k', 'title': '照明の点検票'},
                      {'id': 'menu-color', 'child': 'child-k', 'title': 'メニューの色'},
                      {'id': 'shelves-count-4', 'child': 'child-z', 'title': '別の担当'}],
             'questions': [{'id': 'shelves-count-2', 'child': 'child-k', 'title': '第2倉庫の表 第 2 版'}]}

    def test_same_child_same_case_open_items(self):
        got = cc.stale_siblings(self.STATE, 'shelves-count-2')
        self.assertEqual([i for i, _ in got], ['shelves-count-3', 'shelves-lamp'])

    def test_thread_mapping_also_counts(self):
        got = cc.stale_siblings(self.STATE, 'shelves-count-2', thread_of=lambda i: 'th-9' if i in ('shelves-count-2', 'menu-color') else None)
        self.assertIn('menu-color', [i for i, _ in got])

    def test_server_tells_the_child_only_on_done(self):
        sent = []
        with mock.patch.object(server, 'read_json', return_value=self.STATE), mock.patch.object(server, 'load_config', return_value={}), \
                mock.patch.object(server.coord_threads, 'thread_of_item', return_value=None), \
                mock.patch.object(server.subprocess, 'run', side_effect=lambda cmd, **kw: sent.append(cmd) or mock.Mock(stdout='', stderr='')), \
                mock.patch.object(server, 'log_line'):
            self.assertIsNone(server.tell_stale_siblings({'question_id': 'shelves-count-2', 'choices': ['A']}))
            got = server.tell_stale_siblings({'question_id': 'shelves-count-2', 'choices': ['済んだ']})
        self.assertEqual(len(got), 2)
        self.assertEqual(sent[0][2:4], ['send', 'child-k'])
        self.assertIn('古いかもしれない', sent[0][-1])
        self.assertIn('本人の一覧からは消していない', sent[0][-1])


if __name__ == '__main__':
    unittest.main()
