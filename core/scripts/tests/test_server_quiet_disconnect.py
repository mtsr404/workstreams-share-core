"""ダッシュボードの server.py は、画面の側が接続を切ったとき (BrokenPipe・ConnectionReset) は記録に書かず、それ以外の誤りは書く。
この切断のスタックトレースで記録が埋まると、本当の誤りが見つけにくくなる"""
import importlib.util
import io
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
spec = importlib.util.spec_from_file_location('dash_server', os.path.join(HERE, '..', 'coord-template', 'dashboard', 'server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


class QuietDisconnect(unittest.TestCase):
    def report(self, exc):
        srv = server.QuietDisconnectServer.__new__(server.QuietDisconnectServer)  # サーバーを立てずに handle_error だけを呼ぶ
        err = io.StringIO()
        with mock.patch.object(sys, 'stderr', err):
            try:
                raise exc
            except Exception:
                srv.handle_error(None, ('127.0.0.1', 40001))
        return err.getvalue()

    def test_client_disconnects_are_not_logged(self):
        self.assertEqual(self.report(BrokenPipeError(32, 'Broken pipe')), '')
        self.assertEqual(self.report(ConnectionResetError(54, 'reset')), '')

    def test_other_errors_keep_their_traceback(self):
        out = self.report(ValueError('棚の表の読み込みに失敗'))
        self.assertIn('ValueError', out)
        self.assertIn('棚の表の読み込みに失敗', out)


if __name__ == '__main__':
    unittest.main()
