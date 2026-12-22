"""窓口の外のフックが窓口のフォルダから読み込む名前 (README の「前の版との互換」) が、同じ名前と引数で残っていること。
消すと外のフックは例外を受け止めて黙って何もしなくなるので、気づけない"""
import glob
import inspect
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, os.path.join(HERE, '..'))
import coord_common  # noqa: E402
import coord_report  # noqa: E402

EXPECTED = {
    coord_common: {'file_lock': ['path'], 'read_json': ['path', 'default'], 'write_json_atomic': ['path', 'obj']},
    coord_report: {'find_child': ['session_id', 'registry_paths']},
}


class ExternalNames(unittest.TestCase):
    def test_functions_keep_names_and_arguments(self):
        for mod, funcs in EXPECTED.items():
            for name, params in funcs.items():
                with self.subTest(f'{mod.__name__}.{name}'):
                    fn = getattr(mod, name, None)
                    self.assertTrue(callable(fn))
                    self.assertEqual(list(inspect.signature(fn).parameters), params)

    def test_registry_glob_finds_the_child(self):
        """外のフックの読み方 (glob.glob(coord_report.REGISTRY) を find_child に渡す) で、担当の窓口が見つかる。
        登録簿のファイル名の頭は決めない (アダプターが無いときの run id は local-<時刻>)"""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        reg, coord = os.path.join(tmp, 'reg'), os.path.join(tmp, 'coord')
        os.makedirs(reg)
        os.makedirs(coord)
        with open(os.path.join(coord, 'config.json'), 'w') as f:
            json.dump({'children': {'child-a': 'sid-a'}}, f)
        with open(os.path.join(reg, 'local-20150314090000.json'), 'w') as f:
            json.dump({'coord_dir': coord}, f)
        with open(os.path.join(reg, 'usage-cache.json'), 'w') as f:
            json.dump({'at': 1}, f)  # 窓口の登録でないファイル (find_child が飛ばす)
        with mock.patch.object(coord_report, 'REGISTRY', os.path.join(reg, '*.json')):
            found = coord_report.find_child('sid-a', glob.glob(coord_report.REGISTRY))
        self.assertEqual(found[2], 'child-a')

    def test_registry_follows_the_registry_dir(self):
        self.assertEqual(os.path.dirname(coord_report.REGISTRY), coord_report.layers.registry_dir())
        self.assertTrue(coord_report.REGISTRY.endswith('*.json'))


if __name__ == '__main__':
    unittest.main()
