"""PC のアダプター macOS: 常駐の仕組み launchd と PC の起動の時刻 (sysctl)。コアの側は試しのアダプターで tests/test_crash_notice_and_answers.py が確認する"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
TEMPLATE = os.path.join(ROOT, 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_common as cc  # noqa: E402


class Service(unittest.TestCase):
    def test_restart_sh_tells_the_process_its_launchd_label(self):
        with open(os.path.join(TEMPLATE, 'layers', 'machine', 'impl.sh'), encoding='utf-8') as f:  # restart.sh が読む常駐の仕組みのアダプター
            self.assertIn('impl.d/write_plist.py', f.read())  # plist はアダプターの付属の write_plist.py が書く
        with open(os.path.join(TEMPLATE, 'layers', 'machine', 'impl.d', 'write_plist.py'), encoding='utf-8') as f:
            self.assertIn("COORD_SERVICE_LABEL={shlex.quote(label)}", f.read())  # plist の ProgramArguments に書く

    def test_crash_and_reboot_notices_name_launchd(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cc, 'boot_time_s', return_value=1):
            _, body = cc.note_boot('server', dash=d, notify=lambda s, b: None, launched_by_service=True, last_exit=-15, tail=[])
            self.assertIn('launchd が再起動した', body)
        with tempfile.TemporaryDirectory() as d:
            now = 1_800_000_000
            r = cc.note_boot('server', now_s=now, dash=d, notify=lambda s, b: None, launched_by_service=True, boot_s=now - 120, tail=[])
            self.assertIn('Mac が', r[1])
            self.assertIn('ログインで launchd が ダッシュボード (server.py) を立ち上げた', r[1])


class BootTime(unittest.TestCase):
    def test_mac_boot_s_reads_sysctl(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return mock.Mock(stdout='{ sec = 1425376801, usec = 123 } Tue Mar  3 10:00:01 2015\n')
        self.assertEqual(cc.boot_time_s(run=run), 1425376801)
        self.assertEqual(calls[0], ['sysctl', '-n', 'kern.boottime'])
        self.assertIsNone(cc.boot_time_s(run=lambda *a, **k: mock.Mock(stdout='')))


if __name__ == '__main__':
    unittest.main()
