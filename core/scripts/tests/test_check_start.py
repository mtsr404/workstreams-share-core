"""check start: 点検の結果をほかの所から受け取るまでの短い間だけ、点検を着手中として記録する。
長すぎる待ちと理由の無い待ちは断り、記録には待つ終わりの時刻と理由が残ることを確認する"""
import argparse
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402


class CheckStart(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'scheduled_checks': [{'id': 'chk-a', 'due': '2003-05-14 07:30', 'owner': 'rev-a', 'what': '凡例の色の確認', 'done': False}]}, f)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', tmp.name),
                  mock.patch.object(coord, 'die', side_effect=lambda msg: (_ for _ in ()).throw(SystemExit(msg)))):
            p.start()
            self.addCleanup(p.stop)

    def start(self, hours, note='外の採点の返りを待つ'):
        until = time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + hours * 3600))
        coord.check_start(argparse.Namespace(id='chk-a', until=until, note=note))
        return until

    def test_marks_until_and_refuses_long_or_silent_waits(self):
        with self.assertRaises(SystemExit):
            self.start(4)
        with self.assertRaises(SystemExit):
            self.start(1, note=' ')
        until = self.start(1)
        with open(self.state) as f:
            c = json.load(f)['scheduled_checks'][0]
        self.assertEqual((c['started_until'], c['started_note']), (until, '外の採点の返りを待つ'))


if __name__ == '__main__':
    unittest.main()
