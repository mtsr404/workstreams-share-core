"""窓口のモジュールは、どれを先に読み込んでも読み込める (coord_child_msgs を先に読んでも、共通の入口 coord_common と読み合って止まらない)"""
import os
import subprocess
import sys
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
MODULES = ('coord_item_checks', 'coord_child_msgs', 'coord_ledger_cmd', 'coord_todo_cmd', 'coord_relay_cmd', 'sync_notices', 'sync_watches',
         'coord_common', 'coord', 'sync_live', 'runtime', 'agent', 'layers')


class ImportFirst(unittest.TestCase):
    def test_each_module_imports_first_in_a_fresh_process(self):
        for m in MODULES:
            with self.subTest(m):
                r = subprocess.run([sys.executable, '-c', f'import {m}'], cwd=TEMPLATE, capture_output=True, text=True, timeout=120,
                                   env={**os.environ, 'COORD_DASH_DIR': os.path.join(TEMPLATE, 'dashboard')})
                self.assertEqual(r.returncode, 0, r.stderr[-1500:])


if __name__ == '__main__':
    unittest.main()
