"""一覧のチケットの open に書いた worktree の名前を、絶対パスに直して持つことのテスト (名前のままでは /api/open が場所を引けず、開けない)"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, 'coord-main')
        self.child = os.path.join(tmp.name, 'child-a')
        os.makedirs(self.root)
        os.makedirs(self.child)
        self.config = {'coordinator_worktree': self.root + '/', 'port': 18080, 'children': {'child-a': 'sid-0001'}}


class Resolve(Base):
    def test_names_absolute_and_empty(self):
        self.assertEqual(cc.resolve_worktree('child-a', self.config), self.child)
        self.assertEqual(cc.resolve_worktree('coord-main', self.config), self.root)
        self.assertEqual(cc.resolve_worktree(self.child, self.config), self.child)
        self.assertEqual(cc.resolve_worktree(None, self.config), self.root)
        self.assertEqual(cc.resolve_worktree('', self.config), self.root)
        self.assertIsNone(cc.resolve_worktree('child-missing', self.config))


class TodoEditOpen(Base):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.root, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'todo_drafts': [{'id': 'item-a', 'title': '棚の動画'}]}, f)
        # 動画が再生できるかの検査は外し、架空の /w/shelf.mp4 で worktree の名前の直しだけを見る
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'load_config', return_value=self.config),
                  mock.patch.object(coord.coord_common, 'video_playable_errors', return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def edit(self, opens):
        args = argparse.Namespace(id='item-a', field='open', value=json.dumps(opens), json=True, show=False, points_from=None)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                coord.todo_edit(args)
                code = 0
            except SystemExit as e:
                code = e.code
        with open(self.state) as f:
            return code, err.getvalue(), json.load(f)['todo_drafts'][0].get('open')

    def test_name_is_stored_as_absolute_path(self):
        code, _, opens = self.edit([{'kind': 'file', 'label': '棚の動画', 'path': '/w/shelf.mp4', 'worktree': 'child-a'}, {'kind': 'file', 'label': '段階の表', 'path': '/w/rows.md'}])
        self.assertEqual(code, 0)
        self.assertEqual([o['worktree'] for o in opens], [self.child, self.root])

    def test_unknown_name_stops(self):
        code, err, opens = self.edit([{'kind': 'file', 'label': '棚の動画', 'path': '/w/shelf.mp4', 'worktree': 'child-missing'}])
        self.assertEqual(code, 1)
        self.assertIn("'child-missing' が見つからない", err)
        self.assertIsNone(opens)


class ServerOpen(Base):
    """担当の worktree を書いたチケットのファイルを押すと、本人の画面が担当の worktree へ移り、チケットの画面から離れた"""
    def press(self, name, data=b'x', kind='file', worktree='child-a', folder=None):
        spec = importlib.util.spec_from_file_location('coord_server_open', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        h = server.Handler.__new__(server.Handler)
        sent = {}
        path = os.path.join(folder or self.child, name)
        with open(path, 'wb') as f:
            f.write(data)
        h._json = lambda code, body: sent.update(code=code, body=body)
        h._open_browser_view = lambda wt, view: sent.update(code=200, wt=wt, view=view)
        h._listed_open_targets = lambda: {path}
        with mock.patch.object(server, 'load_config', return_value=self.config), mock.patch.object(server, 'listed_item_files', return_value={path}), \
                mock.patch.object(server.runtime, 'open_file_view', side_effect=lambda cfg, wt, view: sent.update(native=wt) or (True, '')):
            h._open_view({'worktree': worktree, 'path': path, 'kind': kind})
        self.assertEqual(sent['code'], 200, sent)
        return sent, path

    def test_page_video_and_document_of_a_child_open_in_the_coordinator_worktree(self):
        for kind in ('file', 'item-file', 'path'):
            sent, path = self.press('shelf.html', kind=kind)
            self.assertEqual((sent['wt'], sent['view']), (self.root, path), kind)
        for name in ('shelf.mp4', 'rows.md'):
            sent, _ = self.press(name)
            self.assertEqual(sent['wt'], self.root)
            self.assertIn('doc.html?path=', sent['view'])

    def test_page_opens_even_when_the_child_worktree_is_gone(self):
        sent, _ = self.press('shelf.html', worktree='child-missing')
        self.assertEqual(sent['wt'], self.root)

    def test_document_of_the_coordinator_opens_as_its_file(self):
        self.assertEqual(self.press('rows.md', folder=self.root)[0]['native'], self.root)

    def test_binary_file_the_viewer_cannot_show_opens_in_the_pc_app(self):
        with FakeLayers(machine={'impl': 'def open_file(path):\n    return True, ""\n'}):
            sent, _ = self.press('table.xlsx', b'a\x00b')
        self.assertEqual(sent['body']['how'], 'app')
        self.assertNotIn('native', sent)

    def test_listed_document_is_readable_by_the_viewer_whatever_its_kind(self):
        spec = importlib.util.spec_from_file_location('coord_server_open3', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        items = [{'open': [{'kind': 'path', 'path': '/w/rows.md'}, {'kind': 'url', 'url': 'https://mock.example.com/a'}]}]
        with mock.patch.object(server, 'listed_items', return_value=items):
            self.assertIn('/w/rows.md', server.Handler._listed_doc_paths(None))


class ServerOpensWebAndOsSettings(Base):
    """/api/open は https・url の欄・システム設定の URL を断らずに開く (断ると、一覧に載せた https の見本の画面も OS の設定の画面も開けない)"""
    def handler(self):
        spec = importlib.util.spec_from_file_location('coord_server_open2', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        h = server.Handler.__new__(server.Handler)
        self.sent = {}
        h._json = lambda code, body: self.sent.update(code=code, body=body)
        h._open_browser_view = lambda wt, path: self.sent.update(code=200, wt=wt, path=path)
        h._listed_open_targets = lambda: {'https://mock.example.com/shelf/a', 'https://code.example/org/app/pull/123',
                                          'file:///etc/passwd'}
        return server, h

    def test_https_opens_even_without_worktree(self):
        server, h = self.handler()
        with mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'child-missing', 'path': 'https://mock.example.com/shelf/a'})
        self.assertEqual((self.sent['code'], self.sent['wt'], self.sent['path']), (200, self.root, 'https://mock.example.com/shelf/a'))

    def test_link_of_a_child_opens_in_the_coordinator_worktree(self):
        # チケットの worktree の書き方に頼らず、サーバーが決める
        server, h = self.handler()
        h._open_browser_view = lambda wt, path, login_from=None: self.sent.update(code=200, wt=wt, login_from=login_from)
        for name, login in (('child-a', self.child), (self.child, self.child), ('coord-main', None), ('', None)):
            for url in ('https://mock.example.com/shelf/a', 'https://code.example/org/app/pull/123'):
                with mock.patch.object(server, 'load_config', return_value=self.config):
                    h._open_view({'worktree': name, 'path': url, 'kind': 'url'})
                self.assertEqual((self.sent['wt'], self.sent['login_from']), (self.root, login), (name, url))

    def test_url_field_is_used(self):
        server, h = self.handler()
        with mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'coord-main', 'url': 'https://code.example/org/app/pull/123'})
        self.assertEqual(self.sent['path'], 'https://code.example/org/app/pull/123')

    def test_os_settings_open_with_the_pc_default_app(self):
        # OS の設定の画面の URL (PC のアダプターの OS_SCHEMES の頭) は、本人の画面の中でなく PC の既定の開き方で開く。頭と開き方は試しの PC
        server, h = self.handler()
        url = 'x-settings:privacy'
        h._listed_open_targets = lambda: {url}
        fake = "OS_SCHEMES = ('x-settings:',)\nOPENED = []\ndef open_file(path):\n    OPENED.append(path)\n    return True, ''\n"
        with FakeLayers(machine={'impl': fake}) as fl, mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'coord-main', 'path': url})
            self.assertEqual(fl.module('machine').OPENED, [url])
        self.assertEqual((self.sent['code'], self.sent['body']['how']), (200, 'app'))
        self.assertNotIn('wt', self.sent)

    def test_unlisted_url_is_refused(self):
        server, h = self.handler()
        with mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'coord-main', 'path': 'https://attacker.example/'})
        self.assertEqual(self.sent['code'], 403)

    def test_unlisted_local_file_is_refused_and_spaces_are_trimmed(self):
        server, h = self.handler()
        page = os.path.join(self.root, 'other.html')
        open(page, 'w').close()
        with mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'coord-main', 'path': page})
        self.assertEqual(self.sent['code'], 403)
        with mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'coord-main', 'path': 'https://mock.example.com/shelf/a  '})
        self.assertEqual(self.sent['code'], 200)

    def test_other_schemes_are_refused(self):
        server, h = self.handler()
        with mock.patch.object(server, 'load_config', return_value=self.config):
            h._open_view({'worktree': 'coord-main', 'path': 'file:///etc/passwd'})
        self.assertEqual(self.sent['code'], 400)


class ServerImgVideo(Base):
    """images の mp4 を /api/img が生のバイトの image として返さない (返すと動画が壊れて見える)"""
    def get(self, items, path):
        spec = importlib.util.spec_from_file_location('coord_server_img', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        h = server.Handler.__new__(server.Handler)
        h.path = '/api/img?path=' + path
        sent = {}
        h._json = lambda code, body: sent.update(code=code, body=body)
        h.send_response = lambda code: sent.update(code=code)
        h.send_header = lambda k, v: sent.setdefault('headers', {}).update({k: v})
        h.end_headers = lambda: None
        h.wfile = io.BytesIO()
        with mock.patch.object(server, 'listed_items', return_value=items), mock.patch.object(server, 'video_gif', return_value=b'GIF89a'):
            h.do_GET()
        return sent, h.wfile.getvalue()

    def test_video_in_images_is_gif(self):
        mp4 = os.path.join(self.child, 'shelf.mp4')
        open(mp4, 'wb').write(b'\x00\x00\x00 ftypisom')
        sent, body = self.get([{'id': 'item-v', 'images': [{'path': mp4}]}], mp4)
        self.assertEqual((sent['code'], sent['headers']['Content-Type'], body), (200, 'image/gif', b'GIF89a'))

    def test_png_in_images_is_raw(self):
        png = os.path.join(self.child, 'shot.png')
        open(png, 'wb').write(b'PNG')
        sent, body = self.get([{'id': 'item-p', 'images': [{'path': png}]}], png)
        self.assertEqual((sent['code'], sent['headers']['Content-Type'], body), (200, 'image/png', b'PNG'))

    def test_unlisted_video_is_refused(self):
        mp4 = os.path.join(self.child, 'other.mp4')
        open(mp4, 'wb').close()
        sent, _ = self.get([{'id': 'item-p', 'images': []}], mp4)
        self.assertEqual(sent['code'], 403)


if __name__ == '__main__':
    unittest.main()
