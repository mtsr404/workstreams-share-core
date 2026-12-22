"""窓口から担当への送りは、既定で待ち (queue=True。担当の手が空いてから届く) にする。
割り込み (queue=False) になるのは、呼ぶ側が明示したときと、coord.py send に理由 (--interrupt) を付けたときだけ。
作業中の担当に割り込むと、担当が始めかけた操作が止まるため。
送りは実行環境のインターフェース runtime.send_to_session を通る (実行環境ごとの待ちの付け方はアダプターのテストが確認する)"""
import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402

CFG = {'children': {'kid-n': 'sess-n'}}


class SendWaitsByDefault(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (('DASH', tmp.name), ('STATE', os.path.join(tmp.name, 'state.json'))):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'load_config', return_value=CFG)
        p.start()
        self.addCleanup(p.stop)

    def run_send(self, fn):
        """送りのインターフェースが受け取った queue の値"""
        with mock.patch.object(coord.runtime, 'send_to_session', return_value=(0, '')) as send, \
                mock.patch.object(coord.coord_common, 'read_open_session_keys', return_value=None), \
                mock.patch.object(coord.coord_events, 'add'), contextlib.redirect_stdout(io.StringIO()):
            fn()
        return send.call_args.kwargs['queue']

    def test_chat_send_queues_unless_asked_to_interrupt(self):
        self.assertTrue(self.run_send(lambda: coord.chat_send(CFG, 'sess-n', '凡例を見て')))
        self.assertFalse(self.run_send(lambda: coord.chat_send(CFG, 'sess-n', '凡例を見て', queue=False)))

    def test_chat_send_returns_the_runtime_code(self):
        # 成否は送りのインターフェースの終わりの値だけで決まる (標準出力の内容は読まない)
        with mock.patch.object(coord.runtime, 'send_to_session', return_value=(0, '')), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(coord.chat_send(CFG, 'sess-n', '凡例を見て'), 0)
        with mock.patch.object(coord.runtime, 'send_to_session', return_value=(9, '答えが無い')), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(coord.chat_send(CFG, 'sess-n', '凡例を見て'), 9)
        self.assertIn('答えが無い', out.getvalue())

    def test_deliver_and_relays_queue(self):
        self.assertTrue(self.run_send(lambda: coord.deliver('kid-n', None, '凡例を見て')))
        self.assertTrue(self.run_send(lambda: coord.deliver('kid-n', None, '凡例を見て', False)))  # 答えを自動で渡すとき・タスクを渡すときの呼び方
        self.assertFalse(self.run_send(lambda: coord.deliver('kid-n', None, '凡例を見て', interrupt=True)))

    def test_send_interrupts_only_with_a_reason(self):
        def send(interrupt):
            ns = argparse.Namespace(child='kid-n', text='表の幅を詰めて', file=None, owner_words=None, added=None, answer=None, re=None, area=None, off_area=None,
                                    note_checked=None, queue=False, interrupt=interrupt)
            with mock.patch.object(coord.coord_common, 'send_area_errors', return_value=[]):
                try:
                    coord.send(ns)
                except SystemExit:
                    pass
        self.assertTrue(self.run_send(lambda: send(None)))
        self.assertFalse(self.run_send(lambda: send('一覧を消す前に止める')))


if __name__ == '__main__':
    unittest.main()
