"""画像に判定を付けるページのテスト。付けた判定が失われず、消されず、一覧に無い画像は返さないことを確認する"""
import importlib.machinery, importlib.util, json, os, tempfile, threading, unittest, urllib.error, urllib.request
from http.server import ThreadingHTTPServer
P = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'judge-page')
_l = importlib.machinery.SourceFileLoader('judge_page', P)
j = importlib.util.module_from_spec(importlib.util.spec_from_loader('judge_page', _l)); _l.exec_module(j)


class JudgePage(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = t.name
        open(os.path.join(self.d, 'shot-a.png'), 'wb').write(b'img-bytes')
        self.f = os.path.join(self.d, 'list.json')
        json.dump({'title': '<i>', 'items': [{'id': 'p-1', 'image': 'shot-a.png'}, {'id': 'p/2', 'image': 'shot-a.png'}]}, open(self.f, 'w'))
        self.data = os.path.join(self.d, 'marks')

    def test_partial_and_old_sends_do_not_erase(self):
        ids = {'p-1', 'p-2'}
        j.save_marks(self.data, {'p-1': {'on': True, 'why': '影が濃い', 'at': 50}}, ids)
        j.save_marks(self.data, {'p-2': {'on': True, 'at': 60}}, ids)
        j.save_marks(self.data, {}, ids)
        j.save_marks(self.data, {'p-1': {'on': False, 'why': '', 'at': 40}, 'p-9': {'on': True, 'at': 90}}, ids)
        m = j.read_marks(self.data)
        self.assertEqual((m['p-1']['why'], m['p-1']['on'], sorted(m)), ('影が濃い', True, ['p-1', 'p-2']))

    def test_only_sent_fields_change(self):
        j.save_marks(self.data, {'p-1': {'on': True, 'at': 10}}, {'p-1'})
        j.save_marks(self.data, {'p-1': {'why': '縁の線が太い', 'at': 20}}, {'p-1'})
        self.assertEqual(j.read_marks(self.data)['p-1'], {'on': True, 'why': '縁の線が太い', 'at': 20.0})

    def test_overwritten_reason_stays_in_history(self):
        for why, at in (('文字が欠ける', 10), ('', 20)):
            j.save_marks(self.data, {'p-1': {'why': why, 'at': at}}, {'p-1'})
        self.assertIn('文字が欠ける', open(os.path.join(self.data, 'marks-history.jsonl')).read())

    def test_bad_lists_fail(self):
        for items in ([], [{'id': 'p-1', 'image': 'missing.png'}], [{'id': 'p-1', 'image': 'shot-a.png'}] * 2, [{'id': 'p-1', 'image': 'list.json'}]):
            json.dump({'items': items}, open(self.f, 'w'))
            with self.assertRaises(SystemExit):
                j.load(self.f)

    def test_server(self):
        s = ThreadingHTTPServer(('127.0.0.1', 0), j.make_handler(j.load(self.f), '合わない', self.data))
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        u = f'http://127.0.0.1:{s.server_port}'
        with urllib.request.urlopen(u + '/') as r:
            self.assertIn('&lt;i&gt;', r.read().decode())
        with urllib.request.urlopen(u + '/img/p%2F2') as r:
            self.assertEqual(r.read(), b'img-bytes')
        for path, hdr, body, code in (('/list.json', {}, None, 404), ('/img/..%2Flist.json', {}, None, 404), ('/marks', {}, b'{}', 403), ('/marks', {'X-Judge': '1'}, b'[', 400), ('/marks', {'X-Judge': '1'}, b'[]', 400)):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(u + path, data=body, headers=hdr))
            self.assertEqual(e.exception.code, code, (path, body)); e.exception.close()


if __name__ == '__main__':
    unittest.main()
