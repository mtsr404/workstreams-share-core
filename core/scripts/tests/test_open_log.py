"""開くボタンの押された結果が記録に残り、失敗が窓口へ 1 時間に 1 度だけ知らされることを確認する。
記録の読み手は、壊れた行を飛ばして読めた行だけを返す"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_open  # noqa: E402


class FailureRows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def row(self, path, ok, t, error=None):
        return {'t': t, 'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t)), 'path': path, 'ok': ok, 'error': error}

    def test_log_round_trip_skips_broken_lines(self):
        coord_open.record_open(self.dir, self.row('/a', False, time.time(), 'x'))
        with open(os.path.join(self.dir, coord_open.OPEN_LOG), 'a') as f:
            f.write('{broken\n[1]\n{"path": "/b"}\n')
        self.assertEqual([r['path'] for r in coord_open.read_open_log(self.dir)], ['/a'])


class ServerRecordsResults(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        spec = importlib.util.spec_from_file_location('coord_server_open_log', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.notices = []
        for p in (mock.patch.object(self.server, 'DASH', self.dir),
                  mock.patch.object(self.server, 'notify_coordinator', side_effect=lambda s, b: self.notices.append((s, b)) or True)):
            p.start()
            self.addCleanup(p.stop)

    def handler(self):
        h = self.server.Handler.__new__(self.server.Handler)
        h.send_response = h.send_header = h.end_headers = lambda *a: None
        h.wfile = io.BytesIO()
        return h

    def log(self):
        return coord_open.read_open_log(self.dir)

    def join_new_threads(self, before):
        # 通知は別のスレッドで送られる。始まったスレッドが終わるまで、余裕を持って待つ
        for t in set(threading.enumerate()) - before:
            t.join(timeout=60)
            self.assertFalse(t.is_alive(), f'通知のスレッド {t.name} が 60 秒で終わらない')

    def test_failure_is_recorded_and_told_once_an_hour(self):
        before = set(threading.enumerate())
        for _ in range(2):
            h = self.handler()
            h._open_req = {'id': 'item-a', 'path': '/w/notes/plan-b.md', 'worktree': '/w'}
            h._json(500, {'ok': False, 'how': 'file', 'error': 'open_failed'})
        self.join_new_threads(before)
        rows = self.log()
        self.assertEqual([(r['id'], r['ok'], r['error']) for r in rows], [('item-a', False, 'open_failed')] * 2)
        self.assertEqual(len(self.notices), 1)
        self.assertIn('OPEN-FAILED item-a', self.notices[0][0])

    def press(self, *results, path='https://docs.example/a'):
        before = set(threading.enumerate())
        for r in results:
            h = self.handler()
            h._open_req = {'id': 'item-t', 'path': path, 'worktree': '/w'}
            h._json(200 if r == 'ok' else 500, {'ok': r == 'ok', 'lost': r == 'lost', 'error': None if r == 'ok' else r})
        self.join_new_threads(before)
        return [s.split()[0] for s, _ in self.notices]

    def test_a_page_closed_once_is_recorded_apart_and_not_told(self):
        self.assertEqual(self.press('lost', 'ok', 'lost'), [])
        self.assertEqual([(r['ok'], r.get('lost')) for r in self.log()], [(False, True), (True, None), (False, True)])

    def test_a_page_closed_twice_in_a_row_is_told_once(self):
        self.press('lost')
        self.assertEqual(self.press('lost', path='https://docs.example/b'), [])  # 別の開く先は数えない
        self.assertEqual(self.press('lost', 'lost', 'lost'), ['OPEN-PAGE-CLOSED'])

    def test_a_closed_page_does_not_swallow_a_real_failure_notice(self):
        self.assertEqual(self.press('lost', 'open_failed'), ['OPEN-FAILED'])

    def test_seconds_from_press_and_stages_are_recorded(self):
        # 本人の「開くボタンが開くまで遅い」を記録で測れるよう、押してから返すまでの秒と段階ごとの秒を残す
        h = self.handler()
        h._open_req, h._open_started = {'id': 'item-c', 'path': '/w/notes/plan-c.md', 'worktree': '/w'}, time.time() - 7
        h._json(200, {'ok': True, 'how': 'handoff', 'timing': {'handoff': 4.5, 'screen': 3.2, 'total': 6.9}})
        row = self.log()[-1]
        self.assertGreaterEqual(row['s'], 7)
        self.assertEqual(row['timing']['screen'], 3.2)

    def test_refusal_or_other_worktree_does_not_swallow_a_real_failure_notice(self):
        with mock.patch.object(self.server, 'resolve_worktree', side_effect=lambda v, cfg: f'/wt/{v}'), mock.patch.object(self.server, 'load_config', return_value={}):
            before = set(threading.enumerate())
            for req, code in (({'path': '/docs/y', 'worktree': 'wt-a'}, 403), ({'path': '/docs/y', 'worktree': 'wt-b'}, 500), ({'path': '/docs/y', 'worktree': 'wt-a'}, 500)):
                h = self.handler()
                h._open_req = {'id': 'item-b', **req}
                h._json(code, {'ok': False, 'error': 'y'})
            self.join_new_threads(before)
        self.assertEqual(len(self.notices), 2)  # wt-b の失敗と wt-a の失敗。断った 403 は数えない

    def test_video_failure_from_the_phone_is_recorded_and_told_once_an_hour(self):
        """スマホのアプリが一覧の動画を流せなかった通知 (/api/media-error) は、開けなかった記録に動画の指紋つきで残り、窓口に 1 時間に 1 度通知される
        (記録が無いと、本人が言うまで誰も流せなかったことに気づけない)"""
        video = os.path.join(self.dir, 'demo.mp4')
        with open(video, 'wb') as f:
            f.write(b'mp4')
        before = set(threading.enumerate())
        with mock.patch.object(self.server.Handler, '_listed_doc_paths', lambda h: {video}), \
                mock.patch.object(self.server, 'resolve_worktree', return_value='/w'), mock.patch.object(self.server, 'load_config', return_value={}):
            for _ in range(2):
                self.handler()._media_error({'id': 'q-video', 'path': video, 'where': 'phone', 'error': 'MEDIA_ERR_SRC_NOT_SUPPORTED'})
        self.join_new_threads(before)
        rows = self.log()
        self.assertEqual([(r['id'], r['how'], r['file']) for r in rows], [('q-video', 'phone-video', coord_open.file_print(video))] * 2)
        self.assertEqual(list(coord_open.video_failures(self.dir)), [video])
        self.assertEqual(len(self.notices), 1)
        self.assertIn('VIDEO-FAILED q-video', self.notices[0][0])
        self.assertIn('スマホのアプリで一覧の動画を流せなかった', self.notices[0][1])

    def test_remade_video_failure_is_told_within_the_hour(self):
        """同じパスで作り直した動画がまた流せなければ、1 時間以内でも別の失敗として通知する"""
        video = os.path.join(self.dir, 'demo.mp4')
        before = set(threading.enumerate())
        with mock.patch.object(self.server.Handler, '_listed_doc_paths', lambda h: {video}), \
                mock.patch.object(self.server, 'resolve_worktree', return_value='/w'), mock.patch.object(self.server, 'load_config', return_value={}):
            for data in (b'mp4', b'remade'):
                with open(video, 'wb') as f:
                    f.write(data)
                self.handler()._media_error({'id': 'q-video', 'path': video, 'where': 'phone', 'error': 'x'})
        self.join_new_threads(before)
        self.assertEqual(len(self.notices), 2)

    def test_open_video_without_kind_is_accepted(self):
        """一覧は kind の無い開く先の動画も動画として出すので、その失敗も受ける"""
        video = os.path.join(self.dir, 'plain.mp4')
        with open(video, 'wb') as f:
            f.write(b'mp4')
        before = set(threading.enumerate())
        with mock.patch.object(self.server, 'listed_items', return_value=[{'id': 'q', 'open': [{'path': video}]}]), \
                mock.patch.object(self.server, 'resolve_worktree', return_value='/w'), mock.patch.object(self.server, 'load_config', return_value={}):
            self.handler()._media_error({'id': 'q', 'path': video, 'where': 'relay', 'error': 'too big'})
        self.join_new_threads(before)
        self.assertEqual([(r['path'], r['how']) for r in self.log()], [(video, 'relay-video')])

    def test_open_video_without_kind_is_served(self):
        video, codes = os.path.join(self.dir, 'plain.mp4'), []
        with open(video, 'wb') as f:
            f.write(b'mp4')
        h = self.handler()
        h.path, h.headers, h.send_response = '/api/media?path=' + video, {}, lambda code, *a: codes.append(code)
        with mock.patch.object(self.server, 'listed_items', return_value=[{'id': 'q', 'open': [{'path': video}]}]):
            h._media()
        self.assertEqual((codes, h.wfile.getvalue()), ([200], b'mp4'))

    def test_video_not_in_the_list_is_refused(self):
        codes = []
        with mock.patch.object(self.server.Handler, '_listed_doc_paths', lambda h: set()):
            h = self.handler()
            h.send_response = lambda code, *a: codes.append(code)
            h._media_error({'id': 'x', 'path': '/etc/passwd.mp4', 'where': 'phone', 'error': 'x'})
        self.assertEqual(codes, [403])
        self.assertEqual(self.log(), [])

    def test_other_responses_are_not_recorded(self):
        h = self.handler()
        h._json(200, {'ok': True})
        self.assertEqual(self.log(), [])


class ButtonText(unittest.TestCase):
    """開くボタンの文。index.html の bindOpen をそのまま動かす"""
    def press(self, *answers):
        import layers
        with open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        fn = html[html.index('function bindOpen(root) {'):html.index('function openTitle(o) {')]
        js = ('const b = {textContent: "資料 A を開く", dataset: {path: "/a"}, closest: () => null}, out = [], coordExt = () => ({});\n'
              'const document = {querySelectorAll: () => [b]}; let alerts = 0; const alert = () => { alerts++; };\n'
              f'const answers = {json.dumps(answers)}; const fetch = async () => ({{json: async () => answers.shift()}});\n{fn}\n'
              'bindOpen("#x"); (async () => { while (answers.length) { await b.onclick(); out.push([b.textContent, b.disabled, alerts]); }'
              ' console.log(JSON.stringify(out)); })();')
        r = subprocess.run([os.environ.get('COORD_TOOL_NODE') or layers.tool('node'), '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_closed_page_changes_only_the_text_and_the_name_comes_back(self):
        self.assertEqual(self.press({'ok': False, 'lost': True, 'error': 'タブは閉じています'}, {'ok': True}),
                         [['タブは閉じています', False, 0], ['資料 A を開く', False, 0]])

    def test_a_real_failure_is_still_shown_as_a_failure(self):
        self.assertEqual(self.press({'ok': False, 'lost': False, 'error': 'x'}, {'ok': True}),
                         [['開けませんでした', False, 1], ['資料 A を開く', False, 1]])


if __name__ == '__main__':
    unittest.main()
