"""窓口のフォルダが登録簿 (layers.registry_dir()) に載った窓口かを見分ける (coord_common.registered_coord)。
コピー・試験のフォルダは登録簿に載らないので、PC 全体で共有する記録を書く前にこれで見分ける"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


class RegisteredCoord(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = t.name
        self.coord_dir = os.path.join(self.root, 'coord')
        self.copy_dir = os.path.join(self.root, 'copy', 'coord')
        self.reg = os.path.join(self.root, 'reg')
        os.makedirs(self.reg)
        with open(os.path.join(self.reg, 'run-a.json'), 'w') as f:
            json.dump({'run_id': 'run-a', 'coord_dir': self.coord_dir}, f)
        with open(os.path.join(self.reg, 'usage.json'), 'w') as f:
            json.dump({'run_id': 'x'}, f)  # coord_dir の無いものは窓口の登録でない

    def test_with_registry_glob(self):
        glob = os.path.join(self.reg, '*.json')
        self.assertTrue(cc.registered_coord(self.coord_dir, glob))
        self.assertFalse(cc.registered_coord(self.copy_dir, glob))

    def test_reads_the_registry_dir_of_the_layers(self):
        with mock.patch.dict(os.environ, {'COORD_REGISTRY_DIR': self.reg}):
            self.assertTrue(cc.registered_coord(self.coord_dir))
            self.assertFalse(cc.registered_coord(self.copy_dir))

    def test_same_place_through_a_link_counts(self):
        link = os.path.join(self.root, 'link')
        os.makedirs(self.coord_dir)
        os.symlink(self.coord_dir, link)
        self.assertTrue(cc.registered_coord(link, os.path.join(self.reg, '*.json')))

    def test_default_is_this_template(self):
        with mock.patch.dict(os.environ, {'COORD_REGISTRY_DIR': self.reg}):
            self.assertFalse(cc.registered_coord())
            with open(os.path.join(self.reg, 'run-b.json'), 'w') as f:
                json.dump({'run_id': 'run-b', 'coord_dir': cc.HERE}, f)
            self.assertTrue(cc.registered_coord())


if __name__ == '__main__':
    unittest.main()
