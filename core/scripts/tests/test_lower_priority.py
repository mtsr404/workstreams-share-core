"""本人の一覧のチケットを後回しにする操作: 画面の API が答えとは別の記録に残し、一覧の末尾へ回し、朝まで下げたものは朝に戻す。
窓口の見回りには下げたチケットと下げてからの時間が出ることを確認する"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord  # noqa: E402
import coord_common  # noqa: E402

spec = importlib.util.spec_from_file_location('dashboard_server', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class LowerApi(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.answers, self.lowered = (os.path.join(tmp.name, f) for f in ('state.json', 'answers.json', 'lowered.json'))
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-a', 'title': '凡例の案を配る'}, {'id': 'item-b', 'title': '赤か青か'}]}, f)
        with open(self.answers, 'w') as f:
            json.dump([], f)
        for name, value in (('STATE', self.state), ('ANSWERS', self.answers), ('LOWERED', self.lowered), ('LIVE', os.path.join(tmp.name, 'live.json'))):
            p = mock.patch.object(server, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(server, 'load_config', return_value={'title': 't'})
        p.start()
        self.addCleanup(p.stop)
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'

    def post(self, body):
        req = urllib.request.Request(self.base + '/api/lower', data=json.dumps(body).encode(), method='POST',
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def state_view(self):
        with urllib.request.urlopen(self.base + '/api/state', timeout=30) as r:
            return json.load(r)

    def test_lowering_is_kept_apart_from_answers_and_shown_in_state(self):
        self.assertEqual(self.post({'id': 'item-a', 'lowered': True}), 200)
        view = self.state_view()
        self.assertIn('item-a', view['lowered'])
        self.assertEqual(view['answers'], [])  # 答えの記録には入れない (窓口へ答えとして届かない)

    def test_owner_can_put_it_back(self):
        self.post({'id': 'item-a', 'lowered': True})
        self.assertEqual(self.post({'id': 'item-a', 'lowered': False}), 200)
        self.assertEqual(self.state_view()['lowered'], {})

    def test_until_morning_is_stored_only_when_chosen(self):
        self.post({'id': 'item-a', 'lowered': True, 'until': 'morning'})
        self.post({'id': 'item-b', 'lowered': True})
        rows = self.state_view()['lowered']
        self.assertRegex(rows['item-a']['until'], rf'^\d{{4}}-\d{{2}}-\d{{2}} {morning_hour_text()}$')
        self.assertNotIn('until', rows['item-b'])

    def test_item_not_on_the_list_is_refused(self):
        self.assertEqual(self.post({'id': 'nope', 'lowered': True}), 403)
        self.assertFalse(os.path.exists(self.lowered))

    def test_audit_shows_lowered_items_to_coordinator(self):
        self.post({'id': 'item-a', 'lowered': True})
        out = io.StringIO()
        with mock.patch.object(coord, 'LOWERED', self.lowered), mock.patch.object(coord, 'STATE', self.state), \
                contextlib.redirect_stdout(out):
            coord.lowered_report()
        self.assertIn('1 件', out.getvalue())
        self.assertIn('item-a: 凡例の案を配る', out.getvalue())

    def test_closed_item_drops_out_of_audit(self):
        with open(self.lowered, 'w') as f:
            json.dump({'gone': {'at': '2015-03-21 10:00:01'}}, f)
        out = io.StringIO()
        with mock.patch.object(coord, 'LOWERED', self.lowered), mock.patch.object(coord, 'STATE', self.state), \
                contextlib.redirect_stdout(out):
            coord.lowered_report()
        self.assertIn('0 件', out.getvalue())


def morning_hour_text():
    """次の朝の時刻 (時:分:秒)。コアの朝の始まりの時 morning_hour のちょうど"""
    return f'{coord_common.morning_hour():02d}:00:00'


class Morning(unittest.TestCase):
    def at(self, text):
        return time.strptime(text, '%Y-%m-%d %H:%M')

    def test_next_morning(self):
        self.assertEqual(coord_common.morning_hour(), 9)  # 既定は 9 時
        nine = morning_hour_text()
        self.assertEqual(coord_common.next_morning(self.at('2015-03-21 18:40')), f'2015-03-22 {nine}')
        self.assertEqual(coord_common.next_morning(self.at('2015-03-22 04:15')), f'2015-03-22 {nine}')
        self.assertEqual(coord_common.next_morning(self.at('2015-03-22 09:00')), f'2015-03-23 {nine}')
        self.assertEqual(coord_common.next_morning(self.at('2015-03-31 23:10')), f'2015-04-01 {nine}')

    def test_rows_drop_expired_morning_and_count_hours(self):
        titles = {'a': '配る', 'b': '測る'}
        lowered = {'a': {'at': '2015-03-21 22:10:00', 'until': f'2015-03-22 {morning_hour_text()}'}, 'b': {'at': '2015-03-20 17:40:00'}}
        now = time.mktime(self.at('2015-03-21 23:40'))
        rows = coord_common.lowered_rows(lowered, titles, now)
        self.assertEqual([(r[1], int(r[3])) for r in rows], [('b', 30), ('a', 1)])
        later = time.mktime(self.at('2015-03-22 10:20'))
        self.assertEqual([r[1] for r in coord_common.lowered_rows(lowered, titles, later)], ['b'])

    def test_broken_row_does_not_stop_audit(self):
        rows = coord_common.lowered_rows({'a': {}, 'b': {'at': 'こわれた'}}, {'a': '配る', 'b': '測る'}, time.time())
        self.assertEqual([r[1] for r in rows], ['a', 'b'])

    def test_audit_marks_long_lowered_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            st, lo = os.path.join(tmp, 's.json'), os.path.join(tmp, 'l.json')
            json.dump({'todo': [{'id': 'b', 'title': '測る'}]}, open(st, 'w'))
            json.dump({'b': {'at': '2015-03-20 17:40:00'}}, open(lo, 'w'))
            out = io.StringIO()
            with mock.patch.object(coord, 'LOWERED', lo), mock.patch.object(coord, 'STATE', st), contextlib.redirect_stdout(out):
                coord.lowered_report(time.mktime(self.at('2015-03-21 23:40')))
            self.assertIn('下げて 30 時間・下げたまま 1 日以上', out.getvalue())


class PageOrder(unittest.TestCase):
    def test_page_puts_lowered_items_last_and_keeps_answer_buttons_apart(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8') as f:
            page = f.read()
        self.assertIn("const open = [...shown.filter(t => !lowered[t.id]), ...shown.filter(t => lowered[t.id])];", page)
        # 後回しのボタンは答えのボタンに数えず、押しても答えを送らない
        self.assertIn("renderTodo(state, answers, window.__lowered);", page)
        self.assertIn('data-until="morning" title="朝まで下げる" aria-label="朝まで下げる">${ICON_MOON}</button>', page)
        self.assertIn("!v.until || v.until > nowStr", page)
        # 押したチケットが画面の上端なら、描き直しでスクロールを合わせない (合わせると押したチケットに付いて一覧の下まで降りる)
        self.assertIn("scrollAnchor.moved = { id: b.dataset.id, at: Date.now() };", page)
        self.assertIn("return moved && el.dataset.id === moved ? null :", page)
        self.assertIn("ol.todo { overflow-anchor:none; }", page)
        # 答えは通知が出ている間は送らず、取り消せる。ページを閉じるときは待っている答えを送る
        self.assertIn("const UNDO_MS = 6000;", page)
        # 送り口は 3 つ (役のボタン・答えのボタン・差し戻しの理由)。どれも通知の間は取り消せる
        self.assertEqual(page.count("await deferAnswer("), 3)
        self.assertIn("window.addEventListener('pagehide', () => { for (const e of [...pendingSend.values()]) e.send(); });", page)
        self.assertIn("&& !pendingSend.has(t.id));", page)
        # 優先の段階 (高・中・低) のボタンは答えのボタンに数えない。押した段階は 2 分覚えて重ねる
        self.assertIn(":not(.clear):not(.lower):not(.prio-btn):not(.item-origin):not(.vcar button):not(.rj-toggle):not(.rj-row)`).forEach(btn => btn.onclick", page)
        self.assertIn("path: '/api/priority', kind: 'prio'", page)  # 送れなければ控えて送り直す (coord_press)
        self.assertIn("Date.now() - v.t < 120000", page)
        # 高・中・低は頭の行に入れ、別の行にしない (スマホでは番号の行の空きに置く)。押せる大きさは 24px 四方を下限に保つ
        head = page[page.index('function itemCard('):]
        head = head[:head.index('</div>')]
        self.assertIn("${held ? '' : priorityBar(t)}", head)
        self.assertEqual(page.count('priorityBar(t)}'), 1)
        self.assertIn('min-width:24px; min-height:24px;', page)
        # カードの中のボタンに付く上の余白を外す (付くと枠が 34px になり、選んだ段階の黒い四角が下に寄る)
        self.assertIn('.todo .prio-btn { display:inline-flex; align-items:center; justify-content:center; margin:0;', page)
        self.assertIn('main .todo button.prio-btn { min-height:24px;', page)
        self.assertIn('.todo .prio { margin:0 6px 4px 0; }', page)  # 並び順はカードの外。高中低はタスクの id の後ろに続ける
        # 並び順はカードの外に置くが、一覧の左に余白を足さない (足すとカードの左端が右へずれ、左の余白が増える)。
        # 置き場は main の左の余白 (24px) の中。余白の狭い画面ではカードの頭の行の先頭に入れる
        self.assertIn('ol.todo { list-style:none; margin:0; padding:0; counter-reset:t; }', page)
        self.assertIn('ol.todo > li::before { content:counter(t); position:absolute; left:-22px;', page)
        self.assertIn('@media (max-width:700px) { ol.todo > li::before { position:static; float:left;', page)
        self.assertNotIn('ol.todo { padding-left', page)
        # 選んだ段階は黒く塗らない (重く見える)。白く浮かせ、縁で見分ける
        self.assertNotIn('.todo .prio-btn.on { background:var(--ink)', page)
        self.assertIn('.todo .prio-btn.on { background:#fff; color:var(--ink);', page)
        # 押した段階は、一覧の描き直しを待たずにすぐ点ける
        self.assertIn("x.classList.toggle('on', x === b)", page)


class MediaAllowedWebmSibling(unittest.TestCase):
    """一覧にある動画と、拡張子だけが違う同じ名前の webm は配る (動画の画面は webm を先に試す)。ほかのファイルは配らない"""

    def test_listed_video_and_its_webm_sibling_only(self):
        listed = {'/data-a/clip-a.mp4'}
        self.assertTrue(server.media_allowed('/data-a/clip-a.mp4', listed))
        self.assertTrue(server.media_allowed('/data-a/clip-a.webm', listed))
        self.assertFalse(server.media_allowed('/data-a/clip-b.webm', listed))
        self.assertFalse(server.media_allowed('/data-a/clip-b.mp4', listed))
        self.assertFalse(server.media_allowed('/etc/passwd', listed))


if __name__ == '__main__':
    unittest.main()
