"""窓口から担当へ送る本文には、窓口の頭書きを 1 回だけ付ける。頭書きがあれば、担当は窓口の文と本人の指示を分けて読める"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# 試しの実行環境: どのセッションも開いているとし、送った本文を控える (送り方は実行環境のアダプターのテストで確認する)
FAKE_RUNTIME = '''
SENT = []
def read_open_session_keys(cli_path=None):
    return {'sess-01'}
def send_to_session(cfg, sid, body, queue=True, tmp_dir=None):
    SENT.append({'sid': sid, 'body': body, 'queue': queue})
    return 0, ''
'''


class WithCoordHeader(unittest.TestCase):
    def test_header_is_added(self):
        self.assertTrue(coord_common.with_coord_header('色を塗って').startswith('窓口からです。\n'))

    def test_existing_header_is_not_doubled(self):
        for text in ('窓口からです。影を消して', '窓口から一言。', '  窓口からです。', coord_common.AUTO_HEADER + '\nAUDIT-DUE'):
            with self.subTest(text=text):
                self.assertEqual(coord_common.with_coord_header(text), text)


class Deliver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        for name, value in (('DASH', self.dash),):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'load_config', return_value={'children': {'worker-d': 'sess-01'}})
        p.start()
        self.addCleanup(p.stop)

    def run_deliver(self, file=None, text=None):
        with FakeLayers(runtime={'impl': FAKE_RUNTIME}) as fl:
            self.assertEqual(coord.deliver('worker-d', file, text, False), 0)
            sent = fl.module('runtime').SENT
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]['sid'], sent[0]['queue']), ('sess-01', True))
        return sent[0]

    def test_text_goes_out_with_header_and_is_recorded_with_it(self):
        sent = self.run_deliver(text='地図に色を塗って')
        self.assertEqual(sent['body'], '窓口からです。\n地図に色を塗って')
        with open(os.path.join(self.dash, 'sent-by-coord.json')) as f:
            self.assertEqual(json.load(f)['worker-d'], ['窓口からです。 地図に色を塗って'])

    def test_file_body_also_gets_header(self):
        path = os.path.join(self.dash, 'body.txt')
        with open(path, 'w', encoding='utf-8') as f:
            f.write('書き物の内容')
        sent = self.run_deliver(file=path)
        self.assertEqual(sent['body'], '窓口からです。\n書き物の内容')

    def test_long_body_is_sent_whole(self):
        """長い本文も切らずに実行環境へ渡す (コマンドの行に載せない渡し方は実行環境のアダプターのテスト)"""
        sent = self.run_deliver(text='い' * 400_000)
        self.assertEqual(sent['body'], '窓口からです。\n' + 'い' * 400_000)

    def test_relay_text_gets_header_before_owner_words(self):
        body = coord_common.with_coord_header(coord_common.relay_text('item-a', {'choices': ['案 B']}, None))
        self.assertTrue(body.startswith('窓口からです。\n【本人の答え'))


if __name__ == '__main__':
    unittest.main()
