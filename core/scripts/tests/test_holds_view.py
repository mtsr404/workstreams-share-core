"""保留のタスクが持つ開く先と絵は、ダッシュボードの開ける先・見せられる絵の一覧にも入る。
保留の画面から内容を開けないと、タスクの題だけでは何が止まっているのか判断しにくいため"""
import importlib.util
import json
import os
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')


class HoldsListed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        spec = importlib.util.spec_from_file_location('coord_server_holds', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-a', 'open': [{'path': '/p/notes.txt'}]}], 'questions': [], 'ledger': {'on_hold': [
                {'id': 'hold-a', 'what': '凡例の色', 'open': [{'label': '色の表', 'path': '/q/colors.md', 'kind': 'file'}, {'label': 'PR', 'url': 'https://code.example/team/repo/pull/7'}],
                 'image': '/q/legend.png'},
                {'id': 'hold-b', 'what': '開く先も絵も無い行'}]}}, f)
        p = mock.patch.object(self.server, 'STATE', self.state)
        p.start()
        self.addCleanup(p.stop)

    def test_hold_open_targets_and_image_are_listed(self):
        items = self.server.listed_items()
        opens = {o.get('path') or o.get('url') for t in items for o in (t.get('open') or [])}
        imgs = {im.get('path') for t in items for im in (t.get('images') or [])}
        self.assertEqual(opens, {'/p/notes.txt', '/q/colors.md', 'https://code.example/team/repo/pull/7'})
        self.assertEqual(imgs, {'/q/legend.png'})

    def test_hold_without_open_or_image_adds_nothing(self):
        held = [t for t in self.server.listed_items() if t.get('id') == 'hold-b']
        self.assertEqual(held, [{'id': 'hold-b', 'open': [], 'images': []}])


if __name__ == '__main__':
    unittest.main()
