"""update-coord.sh がテンプレートから無くなったファイルを、restart.sh all が全部を止めた後に控えへ移す"""
import os
import subprocess
import sys
import tempfile
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)


class RetireGone(unittest.TestCase):
    def test_restart_moves_files_listed_by_update_after_stopping(self):
        with open(os.path.join(TEMPLATE, 'restart.sh'), encoding='utf-8') as f:
            src = f.read()
        body = src[src.index('retire_gone() {'):]
        body = body[:body.index('\n}\n') + 3]
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, 'old_mod.py'), 'w').close()
            backup = os.path.join(d, 'bk')
            with open(os.path.join(d, '.coord-gone'), 'w') as f:
                f.write(f'{backup}\nold_mod.py\n')
            subprocess.run(['bash', '-c', f'HERE={d}\n{body}\nretire_gone'], check=True)
            self.assertFalse(os.path.exists(os.path.join(d, 'old_mod.py')))
            self.assertTrue(os.path.exists(os.path.join(backup, 'old_mod.py')))
            self.assertFalse(os.path.exists(os.path.join(d, '.coord-gone')))
        # 全部を止めた後・再開させる前に流す
        line = next(x for x in src.splitlines() if x.strip().startswith('all)'))
        self.assertLess(line.index('stop_layer_services'), line.index('retire_gone'))
        self.assertLess(line.index('renew_server'), line.index('retire_gone'))  # サーバーは新しいコードに入れ替わった後
        self.assertLess(line.index('retire_gone'), line.index('start_sync'))


if __name__ == '__main__':
    unittest.main()
