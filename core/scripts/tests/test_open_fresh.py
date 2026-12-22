"""開くボタンを押したとき、本人の画面に前から開いていたページが古い内容のまま残らないようにする。
ダッシュボードはファイルの更新時刻を付けた URL を作って実行環境のインターフェースへ渡し、開き直せなかったら記録に残す
(開いているページの探し方と開き直し方は実行環境のアダプターが持つ。ここでは試しのアダプターを使う)"""
import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
from fakes import FakeLayers  # noqa: E402

RUNTIME = '''
CALLS = []
HOW = {'how': 'reload'}


def open_url_view(cfg, wt, path, direct, handoff=None, url=None):
    CALLS.append((wt, path, url))
    return {'ok': True, 'how': HOW['how'], 'url': url, 'error': None, 'moved': 'activate', 'sel': 'path:' + wt,
            'reload_error': 'no page' if HOW['how'] == 'switch-stale' else None}
'''


class Fresh(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.wt = t.name
        self.html = os.path.join(self.wt, 'summary-a.html')
        with open(self.html, 'w') as f:
            f.write('<p>版 3</p>')
        os.utime(self.html, (1430000000, 1430000000))
        self.layers = FakeLayers(runtime={'impl': RUNTIME})
        self.layers.__enter__()
        self.addCleanup(self.layers.__exit__)
        spec = importlib.util.spec_from_file_location('coord_server_fresh', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.h = self.server.Handler.__new__(self.server.Handler)
        self.sent, self.logs = {}, []
        self.h._json = lambda code, body: self.sent.update(code=code, body=body)
        for name, value in (('log_line', self.logs.append), ('opens_without_login', lambda p: True), ('load_config', lambda: {})):
            p = mock.patch.object(self.server, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_local_file_is_opened_with_its_time(self):
        self.h._open_browser_view(self.wt, self.html)
        self.assertEqual(self.layers.module('runtime').CALLS, [(self.wt, self.html, f'file://{self.html}?v=1430000000')])
        self.assertEqual(self.sent['body']['how'], 'reload')

    def test_handoff_spec_is_not_part_of_the_fresh_url(self):
        self.assertEqual(self.server.Handler._fresh_url('https://pr-a.example.test/app/page-a|as=main|tenant='), 'https://pr-a.example.test/app/page-a')

    def test_failed_reopen_is_logged_and_still_ok(self):
        self.layers.module('runtime').HOW['how'] = 'switch-stale'
        self.h._open_browser_view(self.wt, self.html)
        self.assertTrue(self.sent['body']['ok'])
        self.assertEqual(self.sent['body']['how'], 'switch-stale')
        self.assertTrue(any(x.startswith('開き直せなかった ') and x.endswith(': no page') for x in self.logs))

    def test_http_urls_and_missing_files(self):
        self.assertEqual(self.server.Handler._fresh_url('http://localhost:18086/doc.html?path=/notes-a.md'), 'http://localhost:18086/doc.html?path=/notes-a.md')
        self.assertEqual(self.server.Handler._fresh_url('/no/summary-z.html'), 'file:///no/summary-z.html')


if __name__ == '__main__':
    unittest.main()
