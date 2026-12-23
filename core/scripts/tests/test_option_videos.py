"""動画の付いた選択肢を、動画の無い選択肢と同じ見た目と押し方で出す。
原因: 動画のある案だけを 1 本ずつ送る別の画面に入れていたので、1 つを選ぶ質問でも全部の案を見渡せず、動画の無い案と押し方が分かれた。
直し: 全部の案を上から順に並べ、動画はその案の下に置く。1 本ずつ送る画面は、案が多くて残す・外すを決める質問だけに残す。画面の関数を node で動かす"""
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


def part(html, start, end):
    i = html.index(start)
    return html[i:html.index(end, i)]


class OptionVideos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(INDEX, encoding='utf-8') as f:
            cls.html = f.read()

    def run_js(self, js):
        r = subprocess.run([os.environ.get('COORD_TOOL_NODE') or layers.tool('node'), '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def box(self, videos, plain=0, **item):
        """videos 本の動画つきの案の後に、動画の無い案を plain 個並べた質問の html"""
        opts = [{'label': f'棚 {i}', 'description': '説明', 'video': f'/v/{i}.mp4'} for i in range(videos)] + [{'label': f'箱 {i}', 'description': '説明'} for i in range(plain)]
        js = ("const IN_APP = false, appGif = s => s, rejectBox = () => '';\n" + part(self.html, 'const esc = ', '\n') + '\n'
              + part(self.html, 'const VCAR_MIN', '// 差し戻し') + f"\nconsole.log(JSON.stringify(answerBox({json.dumps({'id': 'a', 'kind': 'question', 'options': opts, **item})}, false)));")
        return self.run_js(js)

    def test_every_option_has_the_same_row_in_the_given_order(self):
        for videos, plain in ((5, 0), (1, 1), (0, 3)):
            got = self.box(videos, plain)
            self.assertNotIn('vcar', got)
            self.assertEqual(re.findall(r'<label class="opt"><input type="radio" name="a" value="([^"]+)">', got), [f'棚 {i}' for i in range(videos)] + [f'箱 {i}' for i in range(plain)])
            self.assertEqual(got.count('<video '), videos)

    def test_video_is_outside_the_label(self):
        """中に置くと、動画を押しただけで選んだことになる"""
        for label in re.findall(r'<label.*?</label>', self.box(3)):
            self.assertNotIn('<video', label)
        self.assertRegex(self.box(1), r'</label><video [^>]*src="/api/media\?path=%2Fv%2F0\.mp4#t=0\.5"|</label><video src="/api/media\?path=%2Fv%2F0\.mp4#t=0\.5"')
        self.assertNotIn('autoplay', self.box(3))

    def test_one_by_one_only_for_many_and_multi(self):
        self.assertNotIn('vcar', self.box(9, multi=True))
        self.assertIn('type="checkbox"', self.box(4, multi=True))
        self.assertNotIn('vcar', self.box(12))
        many = self.box(10, 1, multi=True)
        self.assertIn('class="vcar"', many)
        self.assertEqual(len(re.findall(r'<input type="checkbox" name="a"', many)), 11)
        self.assertNotIn('optv', many)

    PLAY = r"""
const innerHeight = 900, on = {}; let raf = null;
const requestAnimationFrame = f => { raf = f; };
const mk = top => { const v = { top, h: 400, playing: false, dataset: {}, closest: () => true, getBoundingClientRect: () => ({ top: v.top, bottom: v.top + v.h, height: v.h }),
  play: () => { v.playing = true; on.play({ target: v }); return { catch() {} }; }, pause: () => { if (v.playing) { v.playing = false; late.push(v); } } }; return v; };
const late = [];  // 止めた知らせは、実際の画面と同じく後から届く
const vs = [mk(100), mk(600), mk(1100)];
const document = { body: {}, querySelectorAll: () => vs, addEventListener: (n, f) => { on[n] = f; } };
const window = { addEventListener: (n, f) => { on[n] = f; } };
class IntersectionObserver { observe() {} } class MutationObserver { observe() {} }
const scroll = d => { vs.forEach(v => { v.top -= d; }); on.scroll(); raf(); while (late.length) on.pause({ target: late.shift() }); return vs.map(v => v.playing); };
"""

    def test_only_one_visible_video_plays(self):
        code = part(self.html, 'let optVideo = null', "document.addEventListener('click'")
        out = self.run_js(self.PLAY + code + """
const first = scroll(0), next = scroll(500), none = scroll(5000), back = scroll(-5500);
console.log(JSON.stringify({ first, next, none, back }));""")
        self.assertEqual(out, {'first': [True, False, False], 'next': [False, True, False], 'none': [False] * 3, 'back': [True, False, False]})

    def test_hand_played_and_stopped_videos_are_left_alone_while_seen(self):
        code = part(self.html, 'let optVideo = null', "document.addEventListener('click'")
        out = self.run_js(self.PLAY + code + """
scroll(0); vs[1].top = 500; vs[1].play(); const hand = scroll(10);
vs[1].pause(); const stopped = scroll(10), away = scroll(900);
console.log(JSON.stringify({ hand, stopped, away: away.filter(Boolean).length }));""")
        self.assertEqual(out['hand'], [False, True, False])
        self.assertEqual(out['stopped'], [False] * 3)
        self.assertLessEqual(out['away'], 1)

    def test_old_choices_are_not_carried_into_the_list(self):
        """前の画面の選びかけは外し、書きかけの文は残す。1 本ずつ送る画面のチケットと、動画の無いチケットの下書きはそのまま"""
        code = part(self.html, "const VDEC_KEY", 'const vcarOf') + 'const vPos = {};\n' + part(self.html, 'const DRAFT_KEY', "document.addEventListener('input'")
        out = self.run_js("""
const store = { 'coord-vdecided': JSON.stringify({ old: { X: true }, many: { X: true } }), 'coord-drafts:1': JSON.stringify({ old: { note: '文', checked: ['X'] }, many: { note: '', checked: ['X'] }, plain: { note: '', checked: ['X'] } }) };
const localStorage = { getItem: k => store[k] || null, setItem: (k, v) => { store[k] = v; } }, location = { port: 1 };
const li = (id, car) => { const ta = { value: '' }, input = { value: 'X', checked: false }; return { id, ta, input, dataset: { id }, classList: { contains: () => false }, querySelector: q => q === '.vcar' ? (car ? {} : null) : ta, querySelectorAll: () => [input] }; };
const lis = [li('old'), li('many', true), li('plain')], document = { querySelectorAll: () => lis };
""" + code + """
restoreDrafts(); restoreDrafts();
const seen = lis.map(l => [l.ta.value, l.input.checked]);
clearDraft('many');
console.log(JSON.stringify({ seen, left: JSON.parse(store['coord-vdecided']) }));""")
        self.assertEqual(out, {'seen': [['文', False], ['', True], ['', True]], 'left': {}})


if __name__ == '__main__':
    unittest.main()
