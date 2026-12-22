"""中央のコードが変わったら、次に頼むときに中央を起動し直す (古いコードの中央が動き続けると、新しい列が記録されない)。
起動し直しても記録は残る。コードが同じなら起動し直さない"""
import json
import os
import shutil
import signal
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import ledger_central as lc  # noqa: E402


def pid_of(home):
    return json.load(open(os.path.join(home, 'daemon.json')))['pid']


class RestartOnCodeChange(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='coord-test-restart-')
        self.proc = lc.start_central(self.home, port='0', exit_with_parent=True)

        def stop():
            try:
                last = pid_of(self.home)
            except (OSError, ValueError, KeyError):
                last = 0
            # 起動し直した中央は親と切れたセッションで動く。30 秒で止まらなければ強く止める (片付けの後に残さない)
            if not lc._stop(self.home, wait_s=30) and last > 0:
                try:
                    os.kill(last, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(30)
            shutil.rmtree(self.home, True)
        self.addCleanup(stop)
        # 起動し直す中央も空いているポートで動かす (既定のポートは、この PC で動いている中央が使っていることがある)
        p = mock.patch.dict(os.environ, {'COORD_LEDGER_HOME': self.home, 'COORD_LEDGER_PORT': '0'})
        p.start()
        self.addCleanup(p.stop)

    def test_records_fingerprint_on_start(self):
        self.assertEqual(open(os.path.join(self.home, lc.CODE_FILE)).read(), lc.code_fingerprint(lc.central_root()))

    def test_same_code_keeps_the_process(self):
        before = pid_of(self.home)
        lc.connection({})
        self.assertEqual(pid_of(self.home), before)

    def test_changed_code_restarts_and_keeps_rows(self):
        before = pid_of(self.home)
        dash = tempfile.mkdtemp(dir=self.home)
        path = os.path.join(dash, 'state.json')
        with open(path, 'w') as f:
            json.dump({'ledger': {}}, f)
        lc.write_state(path, {'ledger': {'unassigned': [{'id': 'R-1', 'what': '甲', 'from': 'x', 'needs': '乙', 'status': '着手'}]}},
                       'テスト', cc.write_json_atomic, cc.read_json)
        with open(os.path.join(self.home, lc.CODE_FILE), 'w') as f:
            f.write('古いコード')
        lc.connection({})
        # 古い中央が止まらないと connection は古い中央を使い続け、pid が変わらない
        self.assertNotEqual(pid_of(self.home), before, '古いコードの中央が止まらず、起動し直されなかった (daemon.log を見る)')
        self.assertEqual(open(os.path.join(self.home, lc.CODE_FILE)).read(), lc.code_fingerprint(lc.central_root()))
        self.assertTrue(lc._alive(lc._connection(self.home)))
        self.assertIn('R-1', json.dumps(lc.rows(dash, {}), ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()
