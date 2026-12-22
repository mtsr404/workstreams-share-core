"""一覧のチケットの PDF を、開くボタンでなくチケットの中にページの絵で並べて読ませるテスト。
PDF を表示できないブラウザ (埋め込みの画面) では、開くボタンの先でも PDF が出ないのに開けたと返っていた。
サーバーは絵にできるページの数 pages を開く先と添付に添え、1 ページずつ PNG で返す。開くボタンで押された PDF は PC の既定のアプリで開く"""
import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
from fakes import FakeLayers  # noqa: E402
import machine  # noqa: E402

# 試しの PC: 3 ページの PDF を、ページの番号を書いた PNG の内容にする。開いたファイルを控える
FAKE_MACHINE = '''
OPENED = []
def pdf_pages(path):
    return 3
def pdf_to_png(path, out, width, page=1):
    with open(out, 'wb') as f:
        f.write(b'PNG-%d-%d' % (page, width))
    return True
def open_file(path):
    OPENED.append(path)
    return True, ''
'''
# 1 枚目しか絵にできない前の形のアダプター (引数 3 つ)
FIRST_PAGE_ONLY = '''
def pdf_to_png(path, out, width):
    with open(out, 'wb') as f:
        f.write(b'PNG-1')
    return True
'''


def load_server():
    spec = importlib.util.spec_from_file_location('coord_server_pdf', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    return server


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.pdf = os.path.join(self.dir, '手引き-倉庫a.pdf')  # 日本語のファイル名も通す
        with open(self.pdf, 'wb') as f:
            f.write(b'%PDF-1.4 fake')
        self.pdf2 = os.path.join(self.dir, '手引き-倉庫b.pdf')
        with open(self.pdf2, 'wb') as f:
            f.write(b'%PDF-1.4 fake')
        self.other = os.path.join(self.dir, 'notes.md')
        with open(self.other, 'w') as f:
            f.write('a')
        self.server = load_server()
        self.server._PDF_PAGES.clear()
        self.server._PDF_PNG.clear()


class MachinePages(unittest.TestCase):
    def test_pages_from_the_adapter_or_first_page_only_or_none(self):
        with FakeLayers(machine={'impl': FAKE_MACHINE}):
            self.assertEqual(machine.pdf_pages('/x.pdf'), 3)
        out = os.path.join(tempfile.mkdtemp(), 'p.png')
        with FakeLayers(machine={'impl': FIRST_PAGE_ONLY}):
            self.assertEqual(machine.pdf_pages('/x.pdf'), 1)
            self.assertTrue(machine.pdf_to_png('/x.pdf', out, 100))  # 1 枚目は引数 3 つのまま呼ぶ
        with FakeLayers():
            self.assertEqual(machine.pdf_pages('/x.pdf'), 0)


class ItemsGetPages(Base):
    def test_open_file_pdf_and_attached_pdf_get_pages_and_others_do_not(self):
        items = [{'id': 'a', 'open': [{'kind': 'file', 'path': self.pdf}, {'kind': 'file', 'path': self.other},
                                      {'kind': 'browser', 'url': 'https://app.example.test/a.pdf'}],
                  'attachments': [self.pdf2]}]
        with FakeLayers(machine={'impl': FAKE_MACHINE}):
            t = self.server.with_item_files(items)[0]
        self.assertEqual([o.get('pages') for o in t['open']], [3, None, None])
        self.assertEqual([f.get('pages') for f in t['files'] if f['path'] == self.pdf2], [3])

    def test_a_file_in_open_is_not_listed_again_as_an_attachment(self):
        # 開く先の PDF と同じ道を本文・添付・証拠に書いても、チケットに PDF は 1 つだけ (開く先の欄) 出る
        items = [{'id': 'a', 'open': [{'kind': 'file', 'path': self.pdf}], 'why': f'作った: {self.pdf}', 'checked': f'- {self.pdf} を見た',
                  'attachments': [self.pdf, self.pdf2], 'evidence': [self.pdf]}]
        with FakeLayers(machine={'impl': FAKE_MACHINE}):
            t = self.server.with_item_files(items)[0]
        self.assertEqual([o['path'] for o in t['open']], [self.pdf])
        self.assertEqual([f['path'] for f in t['files']], [self.pdf2])
        only_open = self.server.with_item_files([{'id': 'b', 'open': [{'kind': 'file', 'path': self.pdf}], 'why': f'作った: {self.pdf}'}])[0]
        self.assertNotIn('files', only_open)

    def test_no_pages_when_the_pc_cannot_draw_pdf(self):
        with FakeLayers():
            t = self.server.with_item_files([{'id': 'a', 'open': [{'kind': 'file', 'path': self.pdf}]}])[0]
        self.assertNotIn('pages', t['open'][0])


class PdfPage(Base):
    def get(self, path, page, items):
        from urllib.parse import quote
        h = self.server.Handler.__new__(self.server.Handler)
        h.path = f'/api/pdf?path={quote(path)}&page={page}'
        sent = {'headers': {}, 'body': b''}
        h._json = lambda code, body: sent.update(code=code, json=body)
        h.send_response = lambda code: sent.update(code=code)
        h.send_header = lambda k, v: sent['headers'].update({k: v})
        h.end_headers = lambda: None
        h.wfile = mock.Mock(write=lambda b: sent.update(body=sent['body'] + b))
        with FakeLayers(machine={'impl': FAKE_MACHINE}), mock.patch.object(self.server, 'listed_items', return_value=items), \
                mock.patch.object(self.server, 'listed_item_files', return_value=set()):
            h._pdf_page()
        return sent

    def test_listed_pdf_page_is_a_png_and_others_are_refused(self):
        items = [{'id': 'a', 'open': [{'kind': 'file', 'path': self.pdf}]}]
        ok = self.get(self.pdf, 2, items)
        self.assertEqual((ok['code'], ok['headers']['Content-Type'], ok['body']), (200, 'image/png', b'PNG-2-%d' % self.server.PDF_PAGE_WIDTH))
        self.assertEqual(self.get(self.pdf, 4, items)['code'], 404)  # 3 ページまで
        self.assertEqual(self.get(self.pdf, 1, [])['code'], 403)  # 一覧に載っていない
        self.assertEqual(self.get(self.other, 1, [{'id': 'a', 'open': [{'kind': 'file', 'path': self.other}]}])['code'], 403)  # PDF でない


    def test_open_pdf_does_not_build_the_heavy_attachment_list(self):
        # 添付の一覧は閉じたチケットが多いと 1 回に時間がかかり、1 ページごとに作ると返らなくなる
        from urllib.parse import quote
        h = self.server.Handler.__new__(self.server.Handler)
        h.path = f'/api/pdf?path={quote(self.pdf)}&page=1'
        sent = {}
        h._json = lambda code, body: sent.update(code=code)
        h.send_response = lambda code: sent.update(code=code)
        h.send_header = lambda k, v: None
        h.end_headers = lambda: None
        h.wfile = mock.Mock()
        with FakeLayers(machine={'impl': FAKE_MACHINE}), mock.patch.object(self.server, 'listed_items', return_value=[{'id': 'a', 'open': [{'kind': 'file', 'path': self.pdf}]}]), \
                mock.patch.object(self.server, 'listed_item_files', side_effect=AssertionError('添付の一覧を作った')):
            h._pdf_page()
        self.assertEqual(sent['code'], 200)

    def test_attachment_list_is_kept_until_the_state_changes(self):
        state = os.path.join(self.dir, 'state.json')
        with open(state, 'w') as f:
            f.write('{}')
        calls = []
        with mock.patch.object(self.server, 'STATE', state), \
                mock.patch.object(self.server, 'listed_items', side_effect=lambda: calls.append(1) or []):
            self.server._ITEM_FILES.clear()
            self.server.listed_item_files()
            self.server.listed_item_files()
            self.assertEqual(len(calls), 1)
            with open(state, 'w') as f:
                f.write('{"todo": []}')
            self.server.listed_item_files()
            self.assertEqual(len(calls), 2)


class OpenButtonOpensPdfInTheApp(Base):
    def test_pressed_pdf_opens_in_the_pc_app_not_in_the_browser_view(self):
        # 前は実行環境のファイルの表示か文書ビューアに回り、PDF が出ないのに ok が返った
        wt = os.path.join(self.dir, 'wt')
        os.makedirs(wt)
        h = self.server.Handler.__new__(self.server.Handler)
        sent = {}
        h._json = lambda code, body: sent.update(code=code, body=body)
        h._open_browser_view = lambda w, p: sent.update(code=200, view=p)
        items = [{'id': 'a', 'open': [{'kind': 'file', 'path': self.pdf}]}]
        with FakeLayers(machine={'impl': FAKE_MACHINE}) as fl, mock.patch.object(self.server, 'listed_items', return_value=items), \
                mock.patch.object(self.server, 'load_config', return_value={'port': 18080, 'children': {}}), \
                mock.patch.object(self.server, 'resolve_worktree', return_value=wt):
            h._open_view({'kind': 'file', 'path': self.pdf, 'worktree': wt})
            opened = list(fl.module('machine').OPENED)
        self.assertEqual((sent.get('code'), sent.get('body', {}).get('how'), opened), (200, 'app', [self.pdf]))
        self.assertNotIn('view', sent)


class PageShowsPdfInsideTheItem(unittest.TestCase):
    def test_pdf_with_pages_is_drawn_in_the_item_and_has_no_open_button(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8') as f:
            src = f.read()
        self.assertIn('(t.open || []).filter(isPdf).map(o => pdfBlock(o, openTitle(o)))', src)
        self.assertIn('(t.open || []).filter(o => !isVideo(o) && !isPdf(o)).map(', src)
        self.assertIn('fs.map(f => isPdf(f) ? pdfBlock(f, f.name)', src)
        self.assertIn('/api/pdf?path=${encodeURIComponent(o.path)}&page=${i}', src)
        # チケットの中のボタンは、除外に無いと答えを送るボタンとして扱われる (選択肢に印があれば「全ページを読む」で答えが送られる)
        self.assertRegex(src, r'button:not\(\.open\):not\(\.more\):not\(\.pdf-more\)')


if __name__ == '__main__':
    unittest.main()
