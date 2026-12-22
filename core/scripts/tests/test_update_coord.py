"""窓口のスクリプトをテンプレートの版に揃えるスクリプト (update-coord.sh) のテスト。
新しく足したモジュールが名前の一覧に無く写らないと、窓口の coord.py が読み込みで止まる"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
TEMPLATE = os.path.join(SCRIPTS, 'coord-template')
NO_VISUAL = {**os.environ, 'COORD_VISUAL_SKIP': '1'}  # 画面を替えると裏でブラウザを立ち上げて見た目を比べるので、試しでは飛ばす


class UpdateCoord(unittest.TestCase):
    def test_every_template_file_is_copied_including_new_ones(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'dashboard'))
            with open(os.path.join(d, 'config.json'), 'w') as f:
                json.dump({'ledger_sections': {}}, f)
            shutil.copy(os.path.join(TEMPLATE, 'coord.py'), os.path.join(d, 'coord.py'))  # 古いフォルダの形: coord.py の 1 本だけがある
            r = subprocess.run(['bash', os.path.join(SCRIPTS, 'update-coord.sh'), d, '--apply'], capture_output=True, text=True, timeout=600, env=NO_VISUAL)
            self.assertEqual(r.returncode, 0, r.stderr)
            missing = [f for f in os.listdir(TEMPLATE) if f.endswith('.py') and not os.path.exists(os.path.join(d, f))]
            self.assertEqual(missing, [])
            self.assertTrue(os.path.exists(os.path.join(d, 'coord_common.py')))
            self.assertTrue(os.path.exists(os.path.join(d, 'dashboard', 'index.html')))
            # 画面が読む js があれば写す
            scripts = [f for f in os.listdir(os.path.join(TEMPLATE, 'dashboard')) if f.endswith('.js')]
            self.assertEqual([f for f in scripts if not os.path.exists(os.path.join(d, 'dashboard', f))], [])
            self.assertFalse(os.path.exists(os.path.join(d, 'dashboard', 'gate-compare.jsonl')))  # 動かした結果の .jsonl は写す物に入らない
            r = subprocess.run(['python3', '-c', 'import coord, coord_common'], cwd=d, capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_keep_list_is_respected(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'dashboard'))
            with open(os.path.join(d, 'config.json'), 'w') as f:
                json.dump({'ledger_sections': {}}, f)
            with open(os.path.join(d, 'dashboard', 'index.html'), 'w') as f:
                f.write('このフォルダで直した画面 (版 7)')
            with open(os.path.join(d, '.coord-keep'), 'w') as f:
                f.write('dashboard/index.html\n')
            subprocess.run(['bash', os.path.join(SCRIPTS, 'update-coord.sh'), d, '--apply'], capture_output=True, text=True, timeout=600)
            with open(os.path.join(d, 'dashboard', 'index.html')) as f:
                self.assertEqual(f.read(), 'このフォルダで直した画面 (版 7)')

    def test_visual_check_starts_only_when_the_page_changes(self):
        """コピーした中で dashboard/index.html が変わったときだけ、見た目の比べ (coord_visual.py check) を裏で始める。結果は通知するだけでコピーは止めない"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'dashboard'))
            with open(os.path.join(d, 'config.json'), 'w') as f:
                json.dump({'ledger_sections': {}}, f)
            marker = os.path.join(d, 'visual-ran')
            with open(os.path.join(d, 'coord_visual.py'), 'w') as f:  # ブラウザを使わずに済むよう、呼ばれた引数を書き出すだけの代わりを置く
                f.write(f"import sys\nopen({marker!r}, 'w').write(' '.join(sys.argv[1:]))\n")
            with open(os.path.join(d, '.coord-keep'), 'w') as f:
                f.write('coord_visual.py\n')
            r = subprocess.run(['bash', os.path.join(SCRIPTS, 'update-coord.sh'), d, '--apply'], capture_output=True, text=True, timeout=600,
                               env={k: v for k, v in os.environ.items() if k != 'COORD_VISUAL_SKIP'})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('見た目を基準と比べている', r.stdout)
            deadline = time.monotonic() + 60  # 比べは裏で始まるので、代わりが書き出すまで条件を見て待つ
            while not os.path.exists(marker) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertTrue(os.path.exists(marker), '見た目の比べの代わりが 60 秒のうちに呼ばれなかった: ' + r.stdout + r.stderr)
            with open(marker) as f:
                self.assertEqual(f.read(), f"check {os.path.join(d, 'dashboard', 'index.html')} --notify")
            # index.html が前と同じなら、比べは始まらない
            os.remove(marker)
            with open(os.path.join(d, 'coord.py'), 'w') as f:
                f.write('# フォルダに残っていた前のコピー')
            r = subprocess.run(['bash', os.path.join(SCRIPTS, 'update-coord.sh'), d, '--apply'], capture_output=True, text=True, timeout=600,
                               env={k: v for k, v in os.environ.items() if k != 'COORD_VISUAL_SKIP'})
            self.assertNotIn('見た目を基準と比べている', r.stdout)
            self.assertFalse(os.path.exists(marker))
