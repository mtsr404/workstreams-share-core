"""「窓口とのやりとり」のタブ: 本人の文と窓口の返事の組を並べる。画面の関数を node で動かして、出る HTML を見る"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_chat  # noqa: E402
import layers  # noqa: E402

INDEX = os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html')


def part(html, start, end):
    i = html.index(start)
    return html[i:html.index(end, i)]


class ChatList(unittest.TestCase):
    def draw(self, pairs, shown=30, opened=False):
        with open(INDEX, encoding='utf-8') as f:
            html = f.read()
        head = re.search(r'^(?:const|function) headingMatch.*$', html, re.M)
        js = '\n'.join(['const window = {};', part(html, 'const esc = ', '\n'), head.group(0), part(html, 'const mdLite = ', 'function answerBox'),
                        part(html, 'const FLAG_KINDS', 'async function sendFlag'), part(html, 'const CHAT_PAGE', 'const drawChat')])
        js += f"""
const pairs = {json.dumps(pairs)};
let out = chatHtml(pairs, {shown}, pairs.length);
if ({json.dumps(opened)}) {{ const k = out.match(/data-k="([^"]*)"/)[1]; chatOpen.add(k); out = chatHtml(pairs, {shown}, pairs.length); }}
console.log(JSON.stringify(out));"""
        node = os.environ.get('COORD_TOOL_NODE') or layers.tool('node')
        r = subprocess.run([node, '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def pair(self, n=0, said='これを見て', reply='見ました'):
        return {'at': f'2015-04-{20 - n:02d} 10:00:00', 'said': said, 'reply': reply, 'reply_at': None}

    def test_said_comes_before_reply_and_waiting_is_shown(self):
        out = self.draw([self.pair(0, '【携帯から (本人)】\n新しい文', None), self.pair(1, '前の文', '前の返事')])
        order = [out.index(x) for x in ('04/20', '新しい文', '返事を待っています', '04/19', '前の文', '前の返事')]
        self.assertEqual(order, sorted(order))
        self.assertNotIn('携帯から', out)

    def test_flag_buttons_waiting_pair_now_and_reply_pair_when_open(self):
        # 返事を押し返すボタンを出す時: 返事を待つ組は開かずに「返事が無い」、返事の付いた組は開いた時だけ 2 つ (閉じている時は出さない)
        waiting = self.draw([self.pair(0, '新しい文', None)])
        self.assertIn('data-cf="no_reply"', waiting)
        folded, opened = self.draw([self.pair()]), self.draw([self.pair()], opened=True)
        self.assertNotIn('data-cf=', folded)
        self.assertIn('data-cf="not_answer"', opened)
        self.assertIn('data-cf="wrong"', opened)
        self.assertNotIn('data-cf="no_reply"', opened)

    def test_wide_table_carries_heads_for_narrow_screens(self):
        # 3 列以上の表は、狭い幅で 1 行ずつ縦に並べる。見出しの行を隠すので、各セルが列の見出しを持つ。2 列の表は表のまま
        wide = self.draw([self.pair(reply='前置き\n\n| 項目 | **前** "x" | 後 |\n|---|---|---|\n| 速さ | 遅い | 速い |')], opened=True)
        self.assertIn('<table class="wide gap">', wide)
        for cell in ('<td data-h="項目">速さ</td>', '<td data-h="前 &quot;x&quot;">遅い</td>', '<td data-h="後">速い</td>'):
            self.assertIn(cell, wide)
        two = self.draw([self.pair(reply='| 項目 | 値 |\n|---|---|\n| 速さ | 速い |')], opened=True)
        self.assertIn('<table><tr>', two)

    def test_table_cells_do_not_shrink_to_one_letter(self):
        with open(INDEX, encoding='utf-8') as f:
            html = f.read()
        self.assertRegex(html, r'#chat-list\) th, :is\(\.todo \.md, #chat-list\) td \{ overflow-wrap:break-word; \}')

    def test_marks_are_dropped_when_folded_and_drawn_when_open(self):
        reply = '**大事**な話\n\n- 一つ目\n- 二つ目\n\n`cmd` を打つ <script>'
        folded, opened = self.draw([self.pair(reply=reply)]), self.draw([self.pair(reply=reply)], opened=True)
        self.assertNotIn('**', folded)
        self.assertIn('大事な話 ・一つ目 ・二つ目', folded)
        for x in ('<b>大事</b>な話', '<li>一つ目</li>', '<code>cmd</code>', 'aria-expanded="true"'):
            self.assertIn(x, opened)
        self.assertNotIn('<script>', folded + opened)

    def test_older_pairs_are_behind_a_button(self):
        pairs = [self.pair(i, f'文{i}') for i in range(5)]
        out = self.draw(pairs, shown=3)
        self.assertEqual(len(re.findall(r'data-k=', out)), 3)
        self.assertIn('全 5 組', out)
        self.assertNotIn('data-more', self.draw(pairs, shown=5))


    def test_limit_returns_only_the_newest_pairs_with_the_total(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'chat.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'events': [[f'2015-04-{n:02d} 10:00:00', 'owner', f'文{n}'] for n in range(1, 6)]}, f)
            some, every = coord_chat.view(path, limit=2), coord_chat.view(path)
        self.assertEqual(([p['said'] for p in some['pairs']], some['total']), (['文5', '文4'], 5))
        self.assertEqual((len(every['pairs']), every['total']), (5, 5))


if __name__ == '__main__':
    unittest.main()
