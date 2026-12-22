"""PC のアダプター macOS: 本人がログインしている Chrome のプロフィールで URL を開くこと、システム設定の URL を open で開くこと
(コアの側は試しのアダプターで tests/test_open_browser.py・test_open_worktree.py が確認する)"""
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import machine  # noqa: E402

LOGIN = 'https://shelf.example.com/sign-in'


class OpenUrl(unittest.TestCase):
    def test_chrome_opens_in_the_profile_even_when_closed(self):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0, stderr='')) as run:
            self.assertEqual(machine.open_url(LOGIN, 'Profile 7'), (True, ''))
        self.assertEqual(run.call_args.args[0], ['open', '-na', 'Google Chrome', '--args', '--profile-directory=Profile 7', LOGIN])

    def test_default_profile(self):
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0, stderr='')) as run:
            machine.open_url(LOGIN)
        self.assertIn('--profile-directory=Default', run.call_args.args[0])

    def test_old_chrome_kind_is_browser(self):
        self.assertEqual(machine.kind_of({'kind': 'chrome'}), 'browser')


class SystemSettings(unittest.TestCase):
    def test_system_settings_open_with_mac_open(self):
        url = 'x-apple.systempreferences:com.apple.Displays-Settings.extension'
        self.assertTrue(url.startswith(machine.os_schemes()))
        with mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0, stderr='')) as run:
            self.assertEqual(machine.open_file(url), (True, ''))
        self.assertEqual(run.call_args.args[0], ['open', url])


if __name__ == '__main__':
    unittest.main()
