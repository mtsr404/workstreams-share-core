"""本人の一覧の見た目のテスト: チケットごとに 4 辺の枠と影を持つ独立したカードにし、一覧を包むパネルには枠を付けない。
理由: チケットは 1 つずつ答える単位なので、境目がはっきり見えるほうが読み違えにくい。外側にも枠があると枠が二重になり、チケットどうしが 1 つのまとまりに見える"""
import os
import re
import unittest

HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template', 'dashboard', 'index.html')


def rule(css, selector):
    """selector の { } の内側を返す。拾うのは空白 2 つで始まる行 (広い画面の規則) だけで、空白 4 つの行 (@media の中) と @ で始まる 1 行の @media は拾わない"""
    m = re.search(r'(?m)^  ' + re.escape(selector) + r' \{([^}]*)\}', css)
    return m.group(1) if m else None


class ItemCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = open(HTML, encoding='utf-8').read()
        cls.css = cls.src.split('</style>', 1)[0]

    def test_each_item_is_a_separate_card(self):
        li = rule(self.css, 'ol.todo > li')
        self.assertIsNotNone(li)
        self.assertRegex(li, r'border:\s*1px solid', '1 件ずつ四方を線で囲む')
        self.assertIn('box-shadow', li, '1 件ずつ影を落とす')
        self.assertRegex(li, r'margin:[^;]*\b1[0-9]px', '項目のあいだに余白を取る')
        self.assertNotIn('border-top', li, '上の辺だけの線でチケットを区切らない')
        self.assertIsNone(rule(self.css, 'ol.todo > li:first-child'), '先頭のチケットだけ枠の線を消す規則を置かない')

    def test_panel_around_the_list_has_no_frame(self):
        self.assertRegex(self.src, r'<section class="todo-panel"><h2>あなたがやること')
        panel = rule(self.css, 'section.todo-panel')
        self.assertIsNotNone(panel)
        self.assertRegex(panel, r'border:\s*0', '外側のパネルに枠を付けない (項目の枠と重ねない)')
        self.assertIn('background:transparent', panel)
        self.assertIn('box-shadow:none', panel, 'ほかの板の影を外す (残すと透明な囲みの周りに線が出る)')
        self.assertRegex(panel, r'border-radius:\s*0', '角の丸みも外す')

    def test_empty_row_is_not_a_card(self):
        empty = rule(self.css, 'ol.todo > li.empty')
        self.assertIn('box-shadow:none', empty)
        self.assertIn('border:0', empty)


if __name__ == '__main__':
    unittest.main()
