"""一覧のチケットの開くボタンのうち、URL の開く先の横にリンクをコピーするボタンを出す (本人がリンクを人に渡せるように)。
ファイルの開く先には出さない。コピーのボタンを押しても、開く・フォルダで表示するの処理は動かさない"""
import json
import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import layers  # noqa: E402

INDEX = os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html')


class CopyLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(INDEX, encoding='utf-8') as f:
            cls.html = f.read()

    def link_of(self, opens):
        line = re.search(r'^const linkOf = .*$', self.html, re.M).group(0)
        js = line + f"\nconsole.log(JSON.stringify({json.dumps(opens)}.map(linkOf)));"
        node = os.environ.get('COORD_TOOL_NODE') or layers.tool('node')
        r = subprocess.run([node, '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_only_url_opens_get_a_link(self):
        got = self.link_of([{'kind': 'url', 'url': 'https://pr-1.example.test/a?b=1'}, {'kind': 'browser', 'path': 'https://example.test/x'},
                            {'kind': 'file', 'path': '/tmp/a.html'}])
        self.assertEqual(got, ['https://pr-1.example.test/a?b=1', 'https://example.test/x', ''])

    def test_copy_button_does_not_run_open_or_reveal(self):
        self.assertIn('button.reveal:not(.copylink)', self.html, 'フォルダで表示する処理をコピーのボタンに付けない')
        self.assertRegex(self.html, r'class="open reveal copylink"', '開く処理 (button.open:not(.reveal)) から外す')
        self.assertIn("closest('button.copylink')", self.html)

    def test_phone_width_is_tappable(self):
        self.assertRegex(self.html, r'@media \(max-width:600px\) \{ \.open-pair button\.copylink \{ min-width:44px; min-height:40px; \} \}')


if __name__ == '__main__':
    unittest.main()
