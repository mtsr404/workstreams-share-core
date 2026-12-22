"""coord-style-diff が、ページで測った見た目の値 (style-snapshot.js の戻りの形) を 2 つ比べて差を出し、終わりの値で通知することを確認する"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import coord_style_diff as diff

ROOT = {'backgroundColor': 'rgba(0, 0, 0, 0)', 'fontSize': '14px', 'width': '360px'}
SNAP = {'selector': '.legend-panel', 'root': ROOT, 'surfaces': ['rgb(250, 250, 250)'], 'title': {'fontSize': '20px'}}


class StyleDiffTest(unittest.TestCase):
    def run_tool(self, new, reference, *args):
        with tempfile.TemporaryDirectory() as d:
            paths = [os.path.join(d, 'a.json'), os.path.join(d, 'b.json')]
            for path, value in zip(paths, (new, reference)):
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump(value, f)
            tool = os.path.join(os.path.dirname(__file__), '..', 'coord-style-diff')
            return subprocess.run([tool, *paths, *args], capture_output=True, text=True)

    def test_inner_surface_color_difference_is_found(self):
        # 外枠が透明なら、差は中の面の背景色にしか出ない。それも差として拾う
        out = self.run_tool({**SNAP, 'surfaces': ['rgb(232, 236, 240)']}, SNAP)
        self.assertEqual(out.returncode, 1)
        self.assertIn('面の背景色', out.stdout)

    def test_same_values_pass_and_string_payload_is_read(self):
        self.assertEqual(self.run_tool(SNAP, SNAP).returncode, 0)
        self.assertEqual(self.run_tool(json.dumps(SNAP), SNAP).returncode, 0)  # 測った戻りが JSON の文字列のまま保存されていても読む

    def test_ignored_property_and_missing_panel(self):
        wider = {**SNAP, 'root': {**ROOT, 'width': '720px'}}
        self.assertEqual(self.run_tool(wider, SNAP).returncode, 1)
        self.assertEqual(self.run_tool(wider, SNAP, '--ignore', 'width').returncode, 0)
        self.assertEqual(self.run_tool({'error': 'セレクタに合う要素が無い'}, SNAP).returncode, 2)
        self.assertEqual(len(diff.differences(wider, SNAP)), 1)


if __name__ == '__main__':
    unittest.main()
