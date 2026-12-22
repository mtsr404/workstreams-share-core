"""担当の質問を窓口の手を通さずに一覧へ出す: 担当がその場で出す (coord_route.submit)・inbox を 20 秒ごとに読む (intake_inbox)。"""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_route as r  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402
import sync_notices as sn  # noqa: E402

RUNTIME = '''
def session_handle(sid):
    return 'sess:' + sid
'''


class Submit(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = t.name
        self.draft = os.path.join(t.name, 'legend.json')
        with open(self.draft, 'w', encoding='utf-8') as f:
            json.dump({'item': {'title': '凡例の置き場所'}}, f, ensure_ascii=False)
        fl = FakeLayers(runtime={'impl': RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        self.calls, self.marked, self.errors = [], [], []
        for target, name, value in ((r, 'SHADOW', os.path.join(t.name, 'shadow.jsonl')), (r, 'STATE', os.path.join(t.name, 'state.json')),
                                    (r, 'HOLDS', os.path.join(t.name, 'holds.json')), (r, 'load_config', lambda: {'children': {'child-a': 'a'}}),
                                    (r, '_publish_check', lambda item: self.errors),
                                    (cc, 'mark_child_asks', lambda ids, via, **kw: self.marked.append((ids, via)))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def submit(self, messages=(), marks=None):
        def run(args):
            self.calls.append(args[:2])
            return 0, ''
        return r.submit('child-a', self.draft, run=run, messages=list(messages), marks=marks or {})

    def msg(self, mid='m-1', at='2015-04-15T10:00:01Z'):
        return {'id': mid, 'from_handle': 'sess:a', 'subject': '', 'body': f'チケット: {self.draft}', 'created_at': at}

    def test_passing_draft_is_published_and_nothing_is_sent(self):
        row, told = self.submit([self.msg()])
        self.assertEqual((row['acted'], self.calls), ('published', [['todo', 'add'], ['todo', 'publish']]))
        self.assertIn('一覧に出した', told[0])
        self.assertEqual((r.on_list(row), r.left_to_coordinator(row)), (True, ''))
        self.assertEqual(self.marked, [(['m-1'], 'superseded')])  # 同じ下書きで前に送った質問は窓口の待ちから外す
        with open(r.SHADOW, encoding='utf-8') as f:
            self.assertTrue(json.loads(f.read())['direct'])

    def test_failing_draft_goes_back_to_the_child(self):
        self.errors = ['題が長い']
        row, told = self.submit()
        self.assertEqual((row['acted'], self.calls, r.left_to_coordinator(row)), ('back', [], ''))
        self.assertIn('題が長い', told[0])

    def test_coordinator_decides_when_it_holds_the_child_or_settled_the_draft(self):
        # 窓口が片付けた後に下書きを書き直していなければ、もう一度出しても一覧には出さない
        os.utime(self.draft, (0, 0))
        row, _ = self.submit([self.msg()], {'m-1': {'at': '2015-04-13 06:00:01', 'via': 'done', 'note': 'まだ出さない'}})
        self.assertIn('まだ出さない', r.left_to_coordinator(row))
        with open(r.HOLDS, 'w', encoding='utf-8') as f:
            json.dump({'child-a': {'reason': '色を決め直している'}}, f, ensure_ascii=False)
        row, _ = self.submit()
        self.assertIn('色を決め直している', r.left_to_coordinator(row))
        self.assertEqual(self.calls, [])

    def test_unreadable_inbox_is_left_to_the_coordinator(self):
        with mock.patch.object(cc, 'inbox_messages', return_value=(None, '読めない')):
            row, _ = r.submit('child-a', self.draft, run=lambda a: self.calls.append(a) or (0, ''), marks={})
        self.assertEqual(self.calls, [])
        self.assertTrue(r.left_to_coordinator(row))


class Intake(unittest.TestCase):
    def setUp(self):
        self.added, self.routed = [], []
        for target, name, value in ((sync_live, 'load_config', lambda: {'run_id': 'r1', 'route': 'live'}), (sn, 'child_handles', lambda c: {}),
                                    (sn.coord_flow, 'coordinator_handle', lambda run: 'sess:coord'),
                                    (sn.coord_flow, 'record_inbox', lambda ms, *a, **k: self.added.extend(m['id'] for m in ms) or [m['id'] for m in ms]),
                                    (sn, '_shadow_routes', lambda n, now: self.routed.append(now))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_only_new_messages_are_recorded_and_routed_at_once(self):
        to, seen = runtime.run_handle('r1'), set()
        box = [{'id': 'm-1', 'to_handle': to}, {'id': 'm-2', 'to_handle': 'ほかの宛先'}]
        read = lambda *a: (box, None)  # noqa: E731
        self.assertEqual(sync_live.intake_inbox(seen, read, 5), 1)
        self.assertEqual(sync_live.intake_inbox(seen, read, 6), 0)  # 同じ連絡で記録を読み直さない
        box.append({'id': 'm-3', 'to_handle': to})
        sync_live.intake_inbox(seen, read, 7)
        self.assertEqual((self.added, self.routed), (['m-1', 'm-3'], [5, 7]))

    def test_unreadable_inbox_is_read_again_next_time(self):
        seen = set()
        self.assertEqual(sync_live.intake_inbox(seen, lambda *a: (None, '読めない'), 5), 0)
        with mock.patch.object(sn.coord_flow, 'record_inbox', side_effect=OSError):
            with self.assertRaises(OSError):
                sync_live.intake_inbox(seen, lambda *a: ([{'id': 'm-1', 'to_handle': runtime.run_handle('r1')}], None), 5)
        self.assertEqual(seen, set())  # 写せなかった連絡は見たことにしない

    def test_routing_never_runs_twice_at_once(self):
        with sn.ROUTE_LOCK:
            t = threading.Thread(target=lambda: sn.shadow_routes({}, 1))
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive())  # 監視の 1 周は待たずに飛ばす
        self.assertEqual(self.routed, [])
        sn.shadow_routes({}, 2)
        self.assertEqual(self.routed, [2])


if __name__ == '__main__':
    unittest.main()
