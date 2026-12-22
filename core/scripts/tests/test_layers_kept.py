"""レイヤーの値は、ファイルが替わったときだけ読み直す (毎回開くと、1 回の書き込みで何万回も JSON を開いて秒単位で遅くなる)"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import layers  # noqa: E402


class LayersKept(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = os.path.join(tmp.name, 'personal', 'values.d')
        os.makedirs(self.d)
        self.write('a.json', {'k': 1, 'list': [1]})
        env = mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def write(self, name, obj):
        with open(os.path.join(self.d, name), 'w', encoding='utf-8') as f:
            json.dump(obj, f)

    def test_reads_files_once_however_often_it_is_asked(self):
        with mock.patch.object(layers, '_read', wraps=layers._read) as read:
            for _ in range(500):
                self.assertEqual(layers.value('k'), 1)
        self.assertEqual(read.call_count, 1)

    def test_changed_added_and_removed_files_are_seen(self):
        self.assertEqual(layers.value('k'), 1)
        self.write('a.json', {'k': 1000})
        self.assertEqual(layers.value('k'), 1000)
        self.write('b.json', {'k': 3})
        self.assertEqual(layers.value('k'), 3)
        os.remove(os.path.join(self.d, 'b.json'))
        self.assertEqual(layers.value('k'), 1000)

    def test_caller_cannot_change_the_kept_value(self):
        layers.value('list').append(2)
        layers.values('personal')['list'].append(3)
        self.assertEqual(layers.value('list'), [1])


if __name__ == '__main__':
    unittest.main()
