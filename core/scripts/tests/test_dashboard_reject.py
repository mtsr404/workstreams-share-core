"""一覧のチケットの差し戻し: 差し戻しのボタンで理由の行の一覧を開き、理由を押すとその理由で差し戻す (2 回押し)。
差し戻しは選択の無いコメントとして送る (choices ['コメント']、本文は「差し戻し: <理由>」) ので、窓口は今のコメントと同じ流れで拾う。
理由の並びはレイヤーの値 reject_presets (サーバーが meta で渡す)。無ければボタンを出さない。丸いボタンの並び (チップ) にしない"""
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


class Reject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(INDEX, encoding='utf-8') as f:
            cls.html = f.read()

    def run_js(self, expr, presets=('棚が低い', '値ラベルが読めない', '頼んだ色と違う')):
        start = self.html.index('const rejectReasons')
        end = self.html.index('const rejectOpen')
        js = (f"const META = {json.dumps({'reject_presets': list(presets)} if presets is not None else {})};\n"
              "const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;');\n"
              "const UNDO_MS = 6000;\nconst window = { __meta: META };\n" + self.html[start:end]
              + re.search(r'^const rejectNote = .*$', self.html, re.M).group(0)
              + f"\nconsole.log(JSON.stringify({expr}));")
        node = os.environ.get('COORD_TOOL_NODE') or layers.tool('node')
        r = subprocess.run([node, '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_reasons_come_from_the_layer_value(self):
        self.assertEqual(self.run_js('rejectReasons()'), ['棚が低い', '値ラベルが読めない', '頼んだ色と違う'])
        self.assertEqual(self.run_js('rejectBox()', presets=None), '', '値が無ければ差し戻しのボタンを出さない')
        self.assertEqual(self.run_js('rejectBox()', presets=[]), '')
        server = open(os.path.join(os.path.dirname(INDEX), 'server.py'), encoding='utf-8').read()
        self.assertIn("'reject_presets': layers.value('reject_presets', [])", server)

    def test_list_is_closed_until_the_toggle_is_pressed(self):
        box = self.run_js('rejectBox()')
        self.assertIn('class="rj-toggle" aria-expanded="false">↩ 差し戻す</button>', box)
        self.assertIn('<div class="rj" hidden>', box, '1 回目では送らず、理由の一覧を開くだけ')
        self.assertIn('理由を押すと差し戻す (6 秒は取り消せる)', box)
        rows = re.findall(r'<button type="button" class="(rj-row[^"]*)"[^>]*>([^<]*)</button>', box)
        self.assertEqual([t for _, t in rows], ['棚が低い', '値ラベルが読めない', '頼んだ色と違う', '書いて差し戻す…'])
        self.assertEqual(rows[0][0], 'rj-row top', '本人が押したいことのほとんど (先頭) だけ目立たせる')
        self.assertNotIn('chip', box)

    def test_note_carries_the_reason_and_the_written_text(self):
        self.assertEqual(self.run_js("[rejectNote('棚が低い', ''), rejectNote('頼んだ色と違う', '  青にして \\n')]"),
                         ['差し戻し: 棚が低い', '差し戻し: 頼んだ色と違う\n青にして'])

    def test_sent_as_a_comment_with_undo(self):
        bind = self.html[self.html.index("button.rj-row`).forEach"):]
        bind = bind[:bind.index('\n  });')]
        self.assertIn("choices:['コメント']", bind, '選択の無いコメントとして送る (窓口が今のコメントと同じ流れで拾う)')
        self.assertIn('deferAnswer(id,', bind, 'ほかの答えと同じく 6 秒は取り消せる')

    def test_reject_buttons_are_not_send_buttons(self):
        sel = re.search(r"document\.querySelectorAll\(`\$\{root\} button:not\(\.open\)[^`]*`\)", self.html).group(0)
        self.assertIn(':not(.rj-toggle)', sel)
        self.assertIn(':not(.rj-row)', sel)

    def test_every_answer_box_has_reject(self):
        box = self.html[self.html.index('function answerBox'):self.html.index('const rejectReasons')]
        self.assertEqual(box.count('${rejectBox()}'), 2, '選ぶチケットにも、やることのチケットにも出す')


if __name__ == '__main__':
    unittest.main()
