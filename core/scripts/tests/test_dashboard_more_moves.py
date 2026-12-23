"""チケットの「もっと見る」「閉じる」で、読んでいた場所を見失わない。
原因: 高さを一度に変えていたので、長いチケットを閉じるとボタンが画面の外へ飛んだ。開閉の状態をカードの html に入れていたので、
開閉した次の描き直しでカードを作り直し、画像も読み直していた。
直し: 高さを少しずつ変え、開くときは本文の上端、閉じるときは押したボタンを画面の同じ位置に残す。画面の関数を node で動かし、
高さと位置だけを持つ作り物のページで確認する"""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import layers  # noqa: E402

INDEX = os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html')

# 作り物のページ: 本文の上に ABOVE px、本文、その下にボタン。scrollY だけ上へずれて見える
FAKE = r"""
const ABOVE = 5000;
let scrollY = 4800, reduce = false, clock = 1000, frames = [];
const performance = { now: () => clock };
const requestAnimationFrame = f => { frames.push(f); };
const tick = (ms = 16) => { clock += ms; const fs = frames; frames = []; fs.forEach(f => f(clock)); };
const window = { scrollBy: (x, y) => { scrollY += y; }, matchMedia: () => ({ matches: reduce }) };
let live = null, onClick = null;
const mkCard = (content, imgs = []) => {
  const cls = new Set(['more-body', 'folded']);
  const body = { style: {}, content, imgs, classList: { toggle: (c, on) => { on ? cls.add(c) : cls.delete(c); }, contains: c => cls.has(c), remove: c => cls.delete(c) } };
  const height = () => body.style.height ? parseFloat(body.style.height) : cls.has('folded') ? Math.min(240, body.content) : body.content;
  Object.defineProperty(body, 'scrollHeight', { get: () => body.content });
  Object.defineProperty(body, 'isConnected', { get: () => live === card });
  body.getBoundingClientRect = () => ({ top: ABOVE - scrollY, height: height() });
  body.getClientRects = () => [1];
  body.querySelectorAll = () => body.imgs;
  const btn = { dataset: { id: 'a' }, textContent: 'もっと見る', previousElementSibling: body, classList: { contains: c => c === 'more', toggle() {} },
    getBoundingClientRect: () => ({ top: ABOVE + height() - scrollY }) };
  body.nextElementSibling = btn;
  const card = { body, btn, height, querySelectorAll: q => q === '.more-body' ? [body] : body.imgs };
  return card;
};
const document = { documentElement: { style: {} }, querySelectorAll: () => live ? [live.body] : [], addEventListener: (_, f) => { onClick = f; } };
const press = () => onClick({ target: { closest: () => live.btn } });
const run = (n, see) => { const out = []; for (let i = 0; i < n; i++) { tick(); out.push(see()); } return out; };
const bodyTop = () => live.body.getBoundingClientRect().top, btnTop = () => live.btn.getBoundingClientRect().top;
"""


class MoreMoves(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(INDEX, encoding='utf-8') as f:
            cls.html = f.read()

    def run_js(self, body):
        i = self.html.index('// 長いチケットは畳んで')
        js = FAKE + self.html[i:self.html.index('// 開く先のボタンの題', i)] + body
        r = subprocess.run([os.environ.get('COORD_TOOL_NODE') or layers.tool('node'), '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_open_grows_step_by_step_and_keeps_the_text(self):
        out = self.run_js("""
live = mkCard(4000); press();
const f = run(30, () => [bodyTop(), live.height()]);
console.log(JSON.stringify({ tops: [...new Set(f.map(x => x[0]))], hs: f.map(x => x[1]), style: live.body.style.height, word: live.btn.textContent, moving: live.body.classList.contains('moving') }));""")
        self.assertEqual(out['tops'], [200])
        self.assertEqual(out['hs'], sorted(out['hs']))
        self.assertGreater(len(set(out['hs'])), 10, '一度に変えない')
        self.assertEqual((out['hs'][-1], out['style'], out['word'], out['moving']), (4000, '', '閉じる', False))

    def test_close_keeps_the_pressed_button_in_place(self):
        out = self.run_js("""
live = mkCard(4000); press(); run(30, () => 0);
scrollY = 8500; const was = btnTop(); press();
const f = run(30, () => [btnTop(), live.height()]);
console.log(JSON.stringify({ was, tops: [...new Set(f.map(x => x[0]))], last: f.at(-1)[1], steps: new Set(f.map(x => x[1])).size, word: live.btn.textContent }));""")
        self.assertEqual(out['tops'], [out['was']])
        self.assertEqual((out['last'], out['word']), (240, 'もっと見る'))
        self.assertGreater(out['steps'], 10)

    def test_pressed_again_goes_back_from_the_height_on_the_way(self):
        out = self.run_js("""
live = mkCard(4000); press(); run(8, () => 0); const mid = live.height(); press();
const f = run(30, () => live.height());
console.log(JSON.stringify({ mid, first: f[0], max: Math.max(...f), last: f.at(-1), left: frames.length }));""")
        self.assertTrue(240 < out['mid'] < 4000)
        self.assertEqual((out['first'], out['max'], out['last'], out['left']), (out['mid'], out['mid'], 240, 0))

    def test_redrawn_card_goes_on_from_the_height_on_the_way(self):
        out = self.run_js("""
live = mkCard(4000); press(); run(8, () => 0); const mid = live.height();
const next = mkCard(4000); restoreMore(next, live); live = next; const after = live.height();
const f = run(30, () => live.height());
console.log(JSON.stringify({ mid, after, up: f.every((h, i) => !i || h >= f[i - 1]), last: f.at(-1), word: live.btn.textContent }));""")
        self.assertEqual(out['after'], out['mid'])
        self.assertEqual((out['up'], out['last'], out['word']), (True, 4000, '閉じる'))

    def test_redrawn_card_keeps_loaded_images(self):
        out = self.run_js("""
const mk = (src, complete) => { const i = { src, complete, naturalWidth: complete ? 10 : 0, alt: src, getAttribute: () => src }; i.replaceWith = o => { i.by = o; }; return i; };
const was = [mk('a', true), mk('b', false)], now = [mk('a', false), mk('b', false), mk('c', false)];
restoreMore(mkCard(4000, now), mkCard(4000, was));
console.log(JSON.stringify(now.map(i => i.by === was[0])));""")
        self.assertEqual(out, [True, False, False])

    def test_waits_for_images_only_for_a_while(self):
        out = self.run_js("""
const img = { complete: false }; live = mkCard(900, [img]); press();
run(5, () => 0); const waiting = live.height(); live.body.content = 1500; img.complete = true; run(30, () => 0); const loaded = live.height();
expandedItems.clear(); live = mkCard(900, [{ complete: false }]); press(); run(120, () => 0);
console.log(JSON.stringify({ waiting, loaded, never: live.height() }));""")
        self.assertEqual(out, {'waiting': 240, 'loaded': 1500, 'never': 900})

    def test_reduced_motion_changes_at_once_and_keeps_the_place(self):
        out = self.run_js("""
reduce = true; live = mkCard(4000); press(); const open = [bodyTop(), live.height()];
scrollY = 8500; const was = btnTop(); press();
console.log(JSON.stringify({ open, held: btnTop() === was, closed: live.height() }));""")
        self.assertEqual(out, {'open': [200, 4000], 'held': True, 'closed': 240})

    def test_card_html_does_not_carry_the_state(self):
        """入れると、開閉した次の描き直しでカードを作り直す"""
        i = self.html.index('function itemCard(')
        self.assertNotIn('expandedItems', self.html[i:self.html.index('\n}\n', i)])
        for root in ('#th-open .th-q', '#held'):  # 丸ごと書く画面は、書いた後に状態を当てる
            self.assertIn(f"document.querySelectorAll('{root}').forEach(el => restoreMore(el));", self.html)


if __name__ == '__main__':
    unittest.main()
