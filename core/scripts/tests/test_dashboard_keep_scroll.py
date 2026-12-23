"""本人の一覧を描き直しても、見ている位置と開いた欄を崩さない。
原因: 担当の様子の自動取得 (live.checked_at) が変わるたびに、チケットが同じでも一覧を innerHTML で丸ごと作り直していた。
図の読み直しで高さが 0 に戻り、開いた「外す基準」が閉じ、見ているチケットが上へ 1000px ほどずれた。
直し: patchKeyed で、内容が同じなら手を付けず、変わったチケットだけ差し替える。画面の関数を node で動かし、作り物の DOM で確認する"""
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

# patchKeyed が使う所だけの作り物の DOM。子の html は「<li>鍵:内容</li>」の形だけを読む
FAKE_DOM = r"""
let scrolled = 0, reduce = true;
const timers = [];
const restoreMore = () => {};  // 開閉の引き継ぎは test_dashboard_more_moves.py で見る
const setTimeout = (f) => timers.push(f);
const window = { scrollBy: (x, y) => { scrolled += y; }, matchMedia: () => ({ matches: reduce }) };
const box = { kids: [], writes: 0 };
const mk = h => {
  const el = { h, style: {}, offsetHeight: 40, querySelectorAll: () => [], getBoundingClientRect: () => ({ top: 0, height: 1, bottom: 1 }) };
  Object.defineProperty(el, 'isConnected', { get: () => box.kids.includes(el) });
  Object.defineProperty(el, 'parentNode', { get: () => (box.kids.includes(el) ? box : null) });
  Object.defineProperty(el, 'nextElementSibling', { get: () => box.kids[box.kids.indexOf(el) + 1] || null });
  el.remove = () => { const i = box.kids.indexOf(el); if (i >= 0) box.kids.splice(i, 1); };
  return el;
};
const parse = html => (html.match(/<li>[^<]*<\/li>/g) || []).map(mk);
Object.defineProperties(box, {
  children: { get() { return this.kids; } },
  firstElementChild: { get() { return this.kids[0] || null; } },
  innerHTML: { set(h) { this.writes++; this.kids = parse(h); } },
});
box.appendChild = el => { box.kids.push(el); };
box.insertBefore = (el, ref) => { const i = box.kids.indexOf(el); if (i >= 0) box.kids.splice(i, 1); const j = ref ? box.kids.indexOf(ref) : -1; if (j >= 0) box.kids.splice(j, 0, el); else box.kids.push(el); };
const document = {
  querySelectorAll: () => [],
  createElement: () => { const t = { content: {} }; Object.defineProperty(t, 'innerHTML', { set(h) { t.content.firstElementChild = parse(h)[0]; } }); return t; },
};
const rows = xs => xs.map(([k, v]) => [k, `<li>${k}:${v}</li>`]);
"""


def part(html, start, end):
    i = html.index(start)
    return html[i:html.index(end, i)]


class KeepScroll(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(INDEX, encoding='utf-8') as f:
            cls.html = f.read()

    def run_js(self, body):
        js = FAKE_DOM + part(self.html, 'function scrollAnchor', '// チケットのカードのボタン') + body
        node = os.environ.get('COORD_TOOL_NODE') or layers.tool('node')
        r = subprocess.run([node, '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_same_rows_touch_nothing(self):
        out = self.run_js("""
patchKeyed(box, rows([['a', 1], ['b', 1]]), '<li>空</li>');
const before = [...box.kids];
const changed = patchKeyed(box, rows([['a', 1], ['b', 1]]), '<li>空</li>');
console.log(JSON.stringify({ changed, same: box.kids.length === 2 && box.kids.every((k, i) => k === before[i]) }));""")
        self.assertEqual(out, {'changed': False, 'same': True})

    def test_only_the_changed_row_is_replaced(self):
        out = self.run_js("""
patchKeyed(box, rows([['a', 1], ['b', 1], ['c', 1]]), '');
const [a, b, c] = box.kids;
patchKeyed(box, rows([['a', 1], ['b', 2], ['c', 1]]), '');
console.log(JSON.stringify({ a: box.kids[0] === a, b: box.kids[1] === b, c: box.kids[2] === c, text: box.kids.map(k => k.h) }));""")
        self.assertEqual(out, {'a': True, 'b': False, 'c': True, 'text': ['<li>a:1</li>', '<li>b:2</li>', '<li>c:1</li>']})

    def test_removed_and_reordered_rows(self):
        out = self.run_js("""
patchKeyed(box, rows([['a', 1], ['b', 1], ['c', 1]]), '');
const c = box.kids[2];
patchKeyed(box, rows([['c', 1], ['a', 1]]), '');
const one = box.kids.map(k => k.h), cKept = box.kids[0] === c;
patchKeyed(box, [], '<li>空:0</li>');
console.log(JSON.stringify({ one, cKept, empty: box.kids.map(k => k.h) }));""")
        self.assertEqual(out, {'one': ['<li>c:1</li>', '<li>a:1</li>'], 'cKept': True, 'empty': ['<li>空:0</li>']})

    def test_closed_row_shrinks_before_it_goes(self):
        """閉じたチケットは、高さ・余白・不透明度を縮めてから外す。縮めている間も、ほかの子の並びはその場で直す"""
        out = self.run_js("""
reduce = false;
patchKeyed(box, rows([['a', 1], ['b', 1], ['c', 1]]), '');
const b = box.kids[1];
patchKeyed(box, rows([['a', 1], ['c', 1], ['d', 1]]), '');
const during = box.kids.map(k => k.h), style = { height: b.style.height, opacity: b.style.opacity, margin: b.style.marginTop };
timers.forEach(f => f());
console.log(JSON.stringify({ during, style, after: box.kids.map(k => k.h) }));""")
        self.assertEqual(out['during'], ['<li>a:1</li>', '<li>b:1</li>', '<li>c:1</li>', '<li>d:1</li>'])
        self.assertEqual(out['style'], {'height': '0px', 'opacity': '0', 'margin': '0px'})
        self.assertEqual(out['after'], ['<li>a:1</li>', '<li>c:1</li>', '<li>d:1</li>'])

    def test_last_row_shrinks_and_empty_line_comes(self):
        out = self.run_js("""
reduce = false;
patchKeyed(box, rows([['a', 1]]), '<li>空:0</li>');
patchKeyed(box, [], '<li>空:0</li>');
const during = box.kids.map(k => k.h);
timers.forEach(f => f());
patchKeyed(box, rows([['a', 2]]), '<li>空:0</li>');
const back = box.kids.map(k => k.h);
timers.forEach(f => f());
console.log(JSON.stringify({ during, back, after: box.kids.map(k => k.h) }));""")
        self.assertEqual(out, {'during': ['<li>a:1</li>', '<li>空:0</li>'], 'back': ['<li>空:0</li>', '<li>a:2</li>'], 'after': ['<li>a:2</li>']})

    def test_reduced_motion_removes_at_once(self):
        out = self.run_js("""
patchKeyed(box, rows([['a', 1], ['b', 1]]), '');
patchKeyed(box, rows([['b', 1]]), '');
console.log(JSON.stringify({ now: box.kids.map(k => k.h), timers: timers.length }));""")
        self.assertEqual(out, {'now': ['<li>b:1</li>'], 'timers': 0})

    def test_list_and_cards_are_not_rebuilt_with_innerHTML(self):
        """一覧と担当のカードを innerHTML で丸ごと書く形に戻さない"""
        for target in ("getElementById('todo').innerHTML", "getElementById('children').innerHTML"):
            self.assertNotIn(target, self.html)
        self.assertRegex(self.html, r"patchKeyed\(document\.getElementById\('todo'\)")
        self.assertRegex(self.html, r"patchKeyed\(document\.getElementById\('children'\)")
        self.assertTrue(re.search(r'data-key="\$\{esc\(c\.key\)\}"', self.html), '担当のカードに鍵を付ける')


if __name__ == '__main__':
    unittest.main()
