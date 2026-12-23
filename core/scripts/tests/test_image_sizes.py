"""チケットの図の幅と高さを、ファイルの頭から読んで一覧に添える (server.image_size・with_image_sizes)。
画面は図が届く前からその分の場所を取り、「もっと見る」を待たずに開いても、後から届いた図で下の文が動かない"""
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, os.path.join(TEMPLATE, 'dashboard'))
import coord_visual  # noqa: E402
import server  # noqa: E402

seg = lambda mark, body: bytes([0xff, mark]) + struct.pack('>H', len(body) + 2) + body  # noqa: E731
frame = lambda w, h: seg(0xc2, b'\x08' + struct.pack('>HH', h, w) + b'\x03')  # noqa: E731


class ImageSizes(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        server._IMAGE_SIZES.clear()

    def file(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def test_reads_each_form(self):
        png = coord_visual.png_bytes(37, 21)
        self.assertEqual(server.image_size(self.file('a.png', png)), (37, 21))
        self.assertEqual(server.image_size(self.file('a.gif', b'GIF89a' + struct.pack('<HH', 37, 21) + bytes(20))), (37, 21))
        self.assertEqual(server.image_size(self.file('a.jpg', b'\xff\xd8' + seg(0xe0, bytes(14)) + seg(0xc4, bytes(9)) + frame(37, 21))), (37, 21))

    def test_unknown_is_none(self):
        for name, data in (('t.png', b'text'), ('cut.jpg', b'\xff\xd8' + seg(0xe0, bytes(14))), ('bad.jpg', b'\xff\xd8\xff\xe0\x00\x00'),
                           ('turned.jpg', b'\xff\xd8' + seg(0xe1, exif(6)) + frame(37, 21)), ('zero.gif', b'GIF89a' + bytes(20))):
            self.assertIsNone(server.image_size(self.file(name, data)), name)
        self.assertIsNone(server.image_size(os.path.join(self.dir, 'none.png')))
        self.assertIsNone(server.image_size(None))

    def test_exif_without_a_turn_is_read(self):
        for order in ('<', '>'):
            self.assertEqual(server.image_size(self.file('e.jpg', b'\xff\xd8' + seg(0xe1, exif(1, order)) + frame(37, 21))), (37, 21))

    def test_same_file_is_read_once_and_a_new_one_again(self):
        path = self.file('a.png', coord_visual.png_bytes(37, 21))
        with mock.patch.object(server, 'read_image_size', wraps=server.read_image_size) as read:
            server.image_size(path)
            server.image_size(path)
            self.assertEqual(read.call_count, 1)
            self.file('a.png', coord_visual.png_bytes(40, 55))
            self.assertEqual(server.image_size(path), (40, 55))

    def test_added_to_the_item_without_touching_the_record(self):
        path = self.file('a.png', coord_visual.png_bytes(37, 21))
        item = {'id': 'a', 'images': [{'path': path, 'title': '図'}, {'path': '/nonexistent.png'}]}
        got = server.with_item_files([item])[0]['images']
        self.assertEqual(got, [{'path': path, 'title': '図', 'w': 37, 'h': 21}, {'path': '/nonexistent.png'}])
        self.assertNotIn('w', item['images'][0])


def exif(turn, order='<'):
    """向き (Orientation) だけを持つ Exif"""
    return b'Exif\x00\x00' + (b'II' if order == '<' else b'MM') + struct.pack(order + 'HIH', 42, 8, 1) + struct.pack(order + 'HHIHH', 0x0112, 3, 1, turn, 0)


if __name__ == '__main__':
    unittest.main()
