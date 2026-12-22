"""PC のアダプター macOS: PDF の 1 枚目を sips で幅 width の PNG にする (コアの側は試しのアダプターで tests/test_item_files.py が確認する)"""
import os
import sys
import tempfile
import unittest

try:
    from PIL import Image
except ImportError:  # Pillow は入っていれば使うもの (README の「要るもの」)
    Image = None

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import machine  # noqa: E402


@unittest.skipIf(Image is None, 'Pillow が無い')
class PdfToPng(unittest.TestCase):
    def test_first_page_at_the_width(self):
        with tempfile.TemporaryDirectory() as d:
            pdf, out = os.path.join(d, 'a.pdf'), os.path.join(d, 'a.png')
            page = Image.new('RGB', (600, 800), 'white')
            page.paste(Image.new('RGB', (500, 200), 'black'), (50, 50))
            page.save(pdf, 'PDF')
            self.assertTrue(machine.pdf_to_png(pdf, out, 1200))
            with Image.open(out) as im:
                self.assertEqual(im.width, 1200)
                self.assertGreater(im.height, 1500)  # 縦長の 1 枚目そのまま (余白を切るのはコア)


if __name__ == '__main__':
    unittest.main()
