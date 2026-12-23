"""開くのにサインインが不要なページかどうかの判定 (coord_common.opens_without_login) のテスト"""
import http.server
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/console'):
            self.send_response(302); self.send_header('Location', '/signin'); self.end_headers(); return
        if self.path.startswith('/private'):
            self.send_response(401); self.end_headers(); return
        self.send_response(200); self.end_headers(); self.wfile.write(b'page')

    def log_message(self, *a):
        pass


class OpensWithoutLogin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f'http://localhost:{cls.server.server_address[1]}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_static_page(self):
        self.assertTrue(coord_common.opens_without_login(f'{self.base}/page.html?q=3#b=2'))

    def test_redirect_to_login_and_basic_auth(self):
        self.assertFalse(coord_common.opens_without_login(f'{self.base}/console/home'))
        self.assertFalse(coord_common.opens_without_login(f'{self.base}/private'))

    def test_remote_and_closed_port(self):
        # 引き渡しでログインするサイト (値 login_urls) が決まっていなければ、外のサイトは引き渡しを通す
        from unittest import mock
        with mock.patch.object(coord_common.layers, 'value', side_effect=lambda k, d=None: d):
            self.assertFalse(coord_common.opens_without_login('https://review-7.preview.example.org/'))
            self.assertFalse(coord_common.opens_without_login('http://localhost:1/y'))

    def test_outside_site_read_in_the_view_skips_the_handoff(self):
        # 実行環境の画面で読む外のサイト (値 view_urls) は引き渡しを通さない (開くまで 5〜30 秒の待ちが増えていた)。引き渡しの要る形 (handoff_urls) は通す
        from unittest import mock
        vals = {'view_urls': r'^https://code\.example\.org/', 'handoff_urls': r'^https://code\.example\.org/review-'}
        with mock.patch.object(coord_common.layers, 'value', side_effect=lambda k, d=None: vals.get(k, d)):
            self.assertTrue(coord_common.opens_without_login('https://code.example.org/team-a/repo-a/pull/7'))
            self.assertFalse(coord_common.opens_without_login('https://code.example.org/review-3/x'))
            self.assertFalse(coord_common.opens_without_login('https://other.example.org/x'))

    def test_only_sites_with_a_handoff_login_go_through_the_handoff(self):
        # 値 login_urls があれば、当たらない外のサイトは直に開く。PR 環境 (handoff_urls)・ログインするサイト・localhost は引き渡しを通す
        from unittest import mock
        vals = {'login_urls': r'^https?://([^/?#]+\.)?app\.example(:[0-9]+)?([/?#]|$)', 'handoff_urls': r'^https://review-[0-9]+\.env\.example/'}
        with mock.patch.object(coord_common.layers, 'value', side_effect=lambda k, d=None: vals.get(k, d)):
            for url in ('https://docs.other.example/pricing', 'https://docs.other.example/a|expect=x', 'https://notapp.example/x',
                        'https://other.example/?next=https://app.example/'):
                self.assertTrue(coord_common.opens_without_login(url), url)
            for url in ('https://app.example/main', 'https://sub.app.example', 'https://review-7.env.example/x|as=main', 'http://localhost:1/y',
                        'http://127.0.0.1:1/y', 'https://[bad/x', 'mailto:a@b.example'):
                self.assertFalse(coord_common.opens_without_login(url), url)

    def test_local_html_file(self):
        with tempfile.NamedTemporaryFile(suffix='.html') as f:
            self.assertTrue(coord_common.opens_without_login(f.name))
        self.assertFalse(coord_common.opens_without_login('/no/such/dir/b.html'))
        self.assertFalse(coord_common.opens_without_login(os.path.abspath(__file__)))


if __name__ == '__main__':
    unittest.main()
