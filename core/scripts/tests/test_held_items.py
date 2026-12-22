"""本人が保留にしたチケットを、保留の画面にチケットのまま出す (coord_hold)"""
import json
import os
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord_hold  # noqa: E402
import coord_requests  # noqa: E402
from fakes import FakeLayers  # noqa: E402
from server_harness import LocalServer  # noqa: E402

HOLD = '棚のラベルは保留で'


class Declared(unittest.TestCase):
    def setUp(self):
        layers = FakeLayers()
        layers.__enter__()
        self.addCleanup(layers.__exit__, None, None, None)

    def test_words_that_put_on_hold(self):
        for note in (HOLD, '棚のラベルは保留', 'ラベルの色がまだなので保留にする。', 'ラベルは保留にしておいて\n看板の話は後で'):
            self.assertTrue(coord_hold.note_declares(note), note)

    def test_words_that_only_mention_hold(self):
        for note in ('保留の並びが見づらい', 'ラベルは保留にする？', 'なぜラベルを保留', '> ラベルは保留で\nこの行の意味は', '「ラベルは保留で」とはどれ', '看板を直して。ラベルは保留で。', ''):
            self.assertFalse(coord_hold.note_declares(note), note)

    def test_a_picked_choice_decides(self):
        for choices, note, want in ((['棚卸しまで保留のまま'], '', True), (['保留を解く'], '', False), (['案 1'], 'ラベルは保留で', False),
                                    (['案 1', '保留にする'], '', False), (['コメント'], HOLD, True)):
            self.assertEqual(coord_hold.declared({'choices': choices, 'note': note}), want, (choices, note))


class Places(unittest.TestCase):
    def test_row_of_a_held_item_is_not_shown_twice(self):
        st = {'questions': [{'id': 'ask-a', 'coldread': {}, 'ledger_rows': ['row-a'], 'held': {'at': '2015-04-07 13:13', 'rows': ['row-b']}}, {'id': 'ask-shut'}],
              'ledger': {'on_hold': [{'id': 'row-a'}, {'id': 'row-b'}, {'id': 'row-c'}]}}
        v = coord_hold.view(st, [{'question_id': 'ask-a'}, {'question_id': 'ask-shut'}])
        self.assertEqual(([t['id'] for t in v['items']], [r['id'] for r in v['rows']], len(v['answers'])), (['ask-a'], ['row-c'], 1))
        self.assertNotIn('coldread', v['items'][0])

    def test_row_waiting_on_a_held_item_is_not_woken(self):
        st = {'questions': [{'id': 'ask-a', 'held': {'at': 'x'}}], 'ledger': {'found': [{'id': 'row-a', 'mover': {'kind': 'owner', 'name': 'ask-a'}}]}}
        self.assertEqual(coord_requests.waits_on_closed(st), [])

    def test_pictures_are_kept_and_dead_links_dropped(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(coord_hold, 'HELD_FILES', os.path.join(d, 'held')), \
                mock.patch.object(coord_hold, 'ARCHIVE', os.path.join(d, 'arc')), mock.patch.object(coord_hold, 'HOMES', '/homes/'):
            os.makedirs(os.path.join(d, 'arc', 'wt'))
            for p in ('a.png', 'arc/wt/b.png'):
                open(os.path.join(d, p), 'w').close()
            t = {'id': 'ask-a', 'images': [{'path': os.path.join(d, 'a.png')}, {'path': '/homes/x/wt/.scratch/b.png'}, {'path': '/homes/x/c.png'}],
                 'open': [{'path': '/homes/x/z.md'}, {'url': 'https://example.com'}, {'path': '/shelf'}]}
            coord_hold.hold({'todo': [t]}, 'ask-a', '2015-04-07 13:13:13')
            self.assertEqual([im['path'].startswith(os.path.join(d, 'held', 'ask-a')) for im in t['images']], [True, True, False])
            self.assertEqual(t['open'], [{'url': 'https://example.com'}, {'path': '/shelf'}])


class OnServer(LocalServer):
    def setUp(self):
        with open(os.path.join(self.dash, 'state.json'), 'w') as f:
            json.dump({'todo': [{'id': 'ask-a', 'kind': 'question', 'title': '棚のラベル', 'why': 'ラベルの色', 'options': [{'label': '案 1'}], 'child': 'child-a'}], 'children': [{'key': 'child-a'}]}, f)
        with open(os.path.join(self.dash, 'answers.json'), 'w') as f:
            json.dump([], f)

    def state(self):
        with open(os.path.join(self.dash, 'state.json')) as f:
            return json.load(f)

    def get(self, path):
        return json.loads(urllib.request.urlopen(f'http://127.0.0.1:{self.port}{path}', timeout=30).read())

    def back(self):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/lower', data=json.dumps({'id': 'ask-a', 'back': True}).encode(), headers={'Content-Type': 'application/json'})
        return urllib.request.urlopen(req, timeout=30).read()

    def hold(self):
        self.post({'question_id': 'ask-a', 'choices': [], 'note': HOLD})

    def told(self, needle):
        path, end = os.path.join(self.tmp, 'calls.jsonl'), time.monotonic() + 30
        while time.monotonic() < end:
            if os.path.exists(path):
                with open(path, encoding='utf-8') as f:
                    if needle in f.read():
                        return True
            time.sleep(0.1)
        return False

    def test_the_whole_item_moves_to_the_hold_view_and_back(self):
        self.hold()
        d = self.get('/api/holds')
        self.assertEqual((d['items'][0]['why'], d['answers'][0]['note'], self.state()['todo']), ('ラベルの色', HOLD, []))
        self.assertTrue(self.told('保留の画面へ移した'))
        self.back()
        self.assertEqual((self.get('/api/holds')['items'], self.state()['todo'][0]['status']), ([], 'open'))
        self.assertTrue(self.told('HOLD-BACK ask-a'))
        with self.assertRaises(urllib.error.HTTPError):
            self.back()

    def test_answer_on_a_held_item_flows_as_usual(self):
        self.hold()
        self.post({'question_id': 'ask-a', 'choices': ['案 1'], 'note': ''})
        self.assertEqual([t['id'] for t in self.state()['todo']], ['ask-a'])

    def test_plain_comment_is_not_held(self):
        self.post({'question_id': 'ask-a', 'choices': [], 'note': '保留の並びが見づらい'})
        self.assertEqual(self.get('/api/holds')['items'], [])


if __name__ == '__main__':
    unittest.main()
