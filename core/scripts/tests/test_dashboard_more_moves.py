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
const ABOVE = 5000, location = { port: 1 }, kept = typeof before === 'undefined' ? {} : before;
const localStorage = { getItem: k => kept[k] || null, setItem: (k, v) => { kept[k] = v; } };
let scrollY = 4800, reduce = false, clock = 1000, frames = [];
const performance = { now: () => clock };
const requestAnimationFrame = f => { frames.push(f); };
const tick = (ms = 16) => { clock += ms; const fs = frames; frames = []; fs.forEach(f => f(clock)); };
const window = { scrollBy: (x, y) => { scrollY += y; }, matchMedia: () => ({ matches: reduce }) };
let live = null, onClick = null, hidden = false;
const mkCard = (content, imgs = []) => {
  const cls = new Set(['more-body', 'folded']);
  const body = { style: {}, content, imgs, classList: { toggle: (c, on) => { on ? cls.add(c) : cls.delete(c); }, contains: c => cls.has(c), remove: c => cls.delete(c) } };
  const height = () => body.style.height ? parseFloat(body.style.height) : cls.has('folded') ? Math.min(240, body.content) : body.content;
  Object.defineProperty(body, 'scrollHeight', { get: () => hidden ? 0 : body.content });
  Object.defineProperty(body, 'isConnected', { get: () => live === card });
  body.getBoundingClientRect = () => ({ top: ABOVE - scrollY, height: height() });
  body.getClientRects = () => hidden ? [] : [1];
  body.querySelectorAll = () => body.imgs;
  body.querySelector = () => body.imgs[0] || null;
  const btn = { dataset: { id: 'a' }, textContent: 'もっと見る', previousElementSibling: body, shown: false, classList: { contains: c => c === 'more', toggle: (_, on) => { btn.shown = on; } },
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

    def run_js(self, body, before=None):
        i = self.html.index('// 長いチケットは畳んで')
        js = (f'const before = {json.dumps(before)};\n' if before else '') + FAKE + self.html[i:self.html.index('// 開く先のボタンの題', i)] + body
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

    def test_fade_moves_only_while_a_card_is_opening_or_closing(self):
        """短いチケットも畳んだ形で描いてから高さを測るので、ぼかしがいつも少しずつ消えると、描き直すたびに本文が白くかすむ"""
        fades = [ln.strip() for ln in self.html.split('\n') if '.more-body' in ln and '::after' in ln and 'transition:opacity' in ln]
        self.assertEqual([ln.split(' {')[0] for ln in fades], ['.todo .more-body.moving::after'])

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
const mk = (src, complete, style = '') => { const i = { src, complete, naturalWidth: complete ? 10 : 0, alt: src, getAttribute: k => k === 'src' ? src : style }; i.replaceWith = o => { i.by = o; }; return i; };
const was = [mk('a', true), mk('b', false), mk('d', true, '--w:10;--h:20')], now = [mk('a', false), mk('b', false), mk('c', false), mk('d', false, '--w:10;--h:40')];
restoreMore(mkCard(4000, now), mkCard(4000, was));
console.log(JSON.stringify(now.map(i => !!i.by)));""")
        self.assertEqual(out, [True, False, False, False], '縦横が変わった図は読み直す')

    STATE = "const state = () => [live.btn.shown, live.btn.textContent, live.body.classList.contains('folded')];"

    def test_cards_with_images_start_open_and_long_text_starts_folded(self):
        """図の届く順番 (高さが低い間に見る) と、見えていないタブの間 (高さ 0) で変わらない"""
        out = self.run_js(self.STATE + """
const see = (h, imgs, first) => { itemOpen.clear(); live = mkCard(h, imgs); restoreMore(live); first(); markOverflow(); return state(); };
const now = () => {}, away = () => { hidden = true; markOverflow(); hidden = false; }, late = () => { live.body.content = 100; markOverflow(); live.body.content = 4000; };
console.log(JSON.stringify({ image: [now, away, late].map(f => see(4000, [{}], f)), text: [now, away].map(f => see(4000, [], f)), short: see(200, [], now) }));""")
        self.assertEqual(out['image'], [[True, '閉じる', False]] * 3)
        self.assertEqual(out['text'], [[True, 'もっと見る', True]] * 2)
        self.assertEqual(out['short'], [False, 'もっと見る', False])

    def test_the_first_press_always_moves(self):
        out = self.run_js("""
const moved = imgs => { itemOpen.clear(); live = mkCard(4000, imgs); restoreMore(live); markOverflow(); const was = live.height(); press(); run(30, () => 0); return [was, live.height()]; };
console.log(JSON.stringify([moved([{}]), moved([])]));""")
        self.assertEqual(out, [[4000, 240], [240, 4000]])

    def test_what_the_owner_pressed_stays_after_a_redraw_and_another_view(self):
        out = self.run_js(self.STATE + """
const img = () => ({ getAttribute: () => 'a' });
live = mkCard(4000, [img()]); restoreMore(live); markOverflow(); press(); run(30, () => 0);
const next = mkCard(4000, [img()]); restoreMore(next, live); live = next;
hidden = true; markOverflow(); hidden = false; markOverflow();
console.log(JSON.stringify(state()));""")
        self.assertEqual(out, [True, 'もっと見る', True])
        self.assertIn("if (v === 'todo') markOverflow();", self.html)

    def test_what_the_owner_pressed_stays_after_the_page_is_read_again(self):
        """図のあるチケットは初めから開くので、残さないと、閉じた物が読み直しで開く"""
        show = "live = mkCard(4000, [{}]); restoreMore(live); markOverflow();"
        kept = self.run_js(show + "press(); run(30, () => 0); console.log(JSON.stringify(kept));")
        self.assertEqual(self.run_js(self.STATE + show + "console.log(JSON.stringify(state()));", kept), [True, 'もっと見る', True])
        self.assertEqual(self.run_js(self.STATE + show + "console.log(JSON.stringify(state()));", {k: '壊れた' for k in kept}), [True, '閉じる', False])
        self.assertIn('if (itemOpen.delete(id)) saveItemOpen();', self.html[self.html.index('function clearDraft('):][:120])  # 答えたチケットの分は、書きかけと一緒に消す

    def test_opens_at_once_while_images_are_still_coming(self):
        """待つと、押しても反応しないように見える"""
        out = self.run_js("""
live = mkCard(900, [{ complete: false }]); itemOpen.set('a', false); press(); tick(); tick(48);
const soon = live.height(); live.body.content = 1500; run(30, () => 0);
console.log(JSON.stringify({ soon, last: live.height() }));""")
        self.assertGreater(out['soon'], 240)
        self.assertEqual(out['last'], 1500)

    def test_sized_images_take_their_place_before_they_come(self):
        self.assertIn('class="sized" style="--w:${+im.w};--h:${+im.h}"', self.html)
        self.assertRegex(self.html, r"img\.sized \{[^}]*aspect-ratio:var\(--w\) / var\(--h\)")

    def test_reduced_motion_changes_at_once_and_keeps_the_place(self):
        out = self.run_js("""
reduce = true; live = mkCard(4000); press(); const open = [bodyTop(), live.height()];
scrollY = 8500; const was = btnTop(); press();
console.log(JSON.stringify({ open, held: btnTop() === was, closed: live.height() }));""")
        self.assertEqual(out, {'open': [200, 4000], 'held': True, 'closed': 240})

    def test_margins_change_only_on_cards_opened_by_a_press(self):
        """全部のチケットに当てると、押していない一覧のカードが下へずれる"""
        import re
        self.assertEqual(re.findall(r'(\S+) \{[^}]*flow-root', self.html), ['.more-body.opened'])
        out = self.run_js("""
live = mkCard(4000); const has = () => live.body.classList.contains('opened'), was = has();
press(); run(30, () => 0); const open = has(); press(); run(30, () => 0);
console.log(JSON.stringify([was, open, has()]));""")
        self.assertEqual(out, [False, True, False])

    def test_card_html_does_not_carry_the_state(self):
        """入れると、開閉した次の描き直しでカードを作り直す"""
        i = self.html.index('function itemCard(')
        self.assertNotRegex(self.html[i:self.html.index('\n}\n', i)], 'itemOpen|isOpen')
        for root in ('#th-open .th-q', '#held'):  # 丸ごと書く画面は、書いた後に状態を当てる
            self.assertIn(f"document.querySelectorAll('{root}').forEach(el => restoreMore(el));", self.html)


if __name__ == '__main__':
    unittest.main()
