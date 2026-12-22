"""ダッシュボードの見た目の比べ (coord_visual.py) のテスト。ブラウザで撮る所は代わりに差し替え、絵の比べ方と通知の仕方を見る。
画面のコードを替えたときの見た目の崩れは目で見ないと分かりにくいので、基準の絵との差を数えて通知する"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_visual as cv  # noqa: E402


def write_png(path, w, h, color, box=None):
    rows = []
    for y in range(h):
        row = bytearray(bytes(color) * w)
        if box and box[1] <= y < box[3]:
            for x in range(box[0], box[2]):
                row[x * 3:x * 3 + 3] = b'\x00\x00\x00'
        rows.append(bytes(row))
    with open(path, 'wb') as f:
        f.write(cv.png_encode(w, h, rows))
    return path


class Visual(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = t.name
        p = mock.patch.object(cv.tempfile, 'gettempdir', return_value=t.name)  # 撮った絵も試しの一時ディレクトリへ書かせる
        p.start()
        self.addCleanup(p.stop)

    def p(self, name):
        return os.path.join(self.d, name)

    def test_png_round_trip(self):
        write_png(self.p('a.png'), 9, 4, (40, 80, 120), box=(2, 1, 4, 3))
        w, h, rows = cv.png_decode(self.p('a.png'))
        self.assertEqual((w, h), (9, 4))
        self.assertEqual(rows[0][:3], bytes((40, 80, 120)))
        self.assertEqual(rows[1][6:9], b'\x00\x00\x00')

    def test_diff_ratio(self):
        write_png(self.p('a.png'), 10, 10, (255, 255, 255))
        write_png(self.p('b.png'), 10, 10, (255, 255, 255), box=(0, 0, 5, 2))  # 10 画素が黒
        write_png(self.p('c.png'), 10, 10, (250, 250, 250))  # 揺れ (24 以下) は数えない
        write_png(self.p('d.png'), 10, 11, (255, 255, 255))
        self.assertEqual(cv.diff_ratio(self.p('a.png'), self.p('a.png')), 0)
        self.assertAlmostEqual(cv.diff_ratio(self.p('a.png'), self.p('b.png')), 0.1)
        self.assertEqual(cv.diff_ratio(self.p('a.png'), self.p('c.png')), 0)
        self.assertEqual(cv.diff_ratio(self.p('a.png'), self.p('d.png')), 1.0)

    def test_side_by_side_is_one_image(self):
        write_png(self.p('a.png'), 14, 5, (255, 255, 255))
        write_png(self.p('b.png'), 9, 7, (0, 0, 0))
        w, h, _ = cv.png_decode(cv.side_by_side(self.p('a.png'), self.p('b.png'), self.p('s.png')))
        self.assertEqual((w, h), (14 + 24 + 9, 7))

    def fake_snap(self, color, box=None):
        def snap(index_html, out_dir):
            os.makedirs(out_dir, exist_ok=True)
            return {w: write_png(os.path.join(out_dir, f'{w}.png'), 20, 20, color, box) for w in cv.widths()}
        return snap

    def test_check_finds_a_change_and_makes_the_comparison(self):
        base = self.p('base')
        with mock.patch.object(cv, 'snap', self.fake_snap((255, 255, 255))):
            cv.main(['accept', '/x/index.html', '--baseline', base])
        with mock.patch.object(cv, 'snap', self.fake_snap((255, 255, 255), box=(0, 0, 20, 2))):
            res = cv.check('/x/index.html', out_root=self.p('out'), baseline=base)
        self.assertEqual(res['changed'], list(cv.widths()))
        self.assertTrue(all(os.path.isfile(f) for f in res['compare']))
        subject, body = cv.notice(res, '/x/index.html')
        self.assertEqual(subject, 'VISUAL-CHANGED ダッシュボード')
        self.assertIn('止めてはいない', body)
        self.assertIn('accept', body)

    def test_same_look_is_quiet_and_notify_only_on_change(self):
        base = self.p('base')
        with mock.patch.object(cv, 'snap', self.fake_snap((255, 255, 255))):
            cv.main(['accept', '/x/index.html', '--baseline', base])
            res = cv.check('/x/index.html', out_root=self.p('out'), baseline=base)
            self.assertEqual(res['changed'], [])
            import coord_common
            with mock.patch.object(coord_common, 'notify_coordinator') as n:
                self.assertEqual(cv.main(['check', '/x/index.html', '--notify', '--baseline', base]), 0)
                n.assert_not_called()
        with mock.patch.object(cv, 'snap', self.fake_snap((0, 0, 0))), mock.patch('coord_common.notify_coordinator') as n, \
                mock.patch('sys.stdout'):
            self.assertEqual(cv.main(['check', '/x/index.html', '--notify', '--baseline', base]), 0)  # 差があっても止めない
            n.assert_called_once()

    def test_without_baseline_nothing_is_compared(self):
        with mock.patch.object(cv, 'snap', self.fake_snap((0, 0, 0))):
            res = cv.check('/x/index.html', out_root=self.p('out'), baseline=self.p('none'))
        self.assertEqual((res['changed'], res['ratios']), ([], {}))

    def test_fixture_has_card_kinds(self):
        todo = cv.fixture()['state']['todo']
        self.assertTrue(any(t.get('images') for t in todo))
        self.assertTrue(any(t.get('options') for t in todo))
        self.assertTrue(any(t.get('reply') for t in todo))
        self.assertIn('v-lowered', cv.fixture()['lowered'])


if __name__ == '__main__':
    unittest.main()
