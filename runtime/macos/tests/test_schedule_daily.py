"""PC のアダプター macOS: 毎日決まった時刻に流すコマンド (インターフェース machine.schedule_daily) を launchd の StartCalendarInterval で載せ、外せる。
launchctl は偽物にし、~/Library/LaunchAgents は偽のホームの中に書く"""
import os
import plistlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402


class Done:
    def __init__(self, rc):
        self.returncode = rc


class ScheduleDaily(unittest.TestCase):
    def test_plist_runs_daily_and_can_be_removed(self):
        impl = layers.impl('machine')
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return Done(0)

        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'HOME': home}):
            where = impl.schedule_daily('local.test.update', ['/usr/bin/python3', '/x/install.py', 'update', '--apply'], 8, 30, '/x/update.log', run=run)
            self.assertEqual(where, os.path.join(home, 'Library', 'LaunchAgents', 'local.test.update.plist'))
            with open(where, 'rb') as f:
                p = plistlib.load(f)
            self.assertEqual(p['StartCalendarInterval'], {'Hour': 8, 'Minute': 30})
            self.assertEqual(p['ProgramArguments'][-2:], ['update', '--apply'])
            self.assertFalse(p['RunAtLoad'])
            self.assertEqual([c[1] for c in calls], ['bootout', 'bootstrap'])
            self.assertTrue(impl.unschedule_daily('local.test.update', run=run))
            self.assertFalse(os.path.exists(where))
            self.assertFalse(impl.unschedule_daily('local.test.update', run=run))

    def test_returns_none_when_launchd_refuses(self):
        impl = layers.impl('machine')
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {'HOME': home}):
            self.assertIsNone(impl.schedule_daily('local.test.update', ['true'], 1, 2, '/x/log', run=lambda cmd, **kw: Done(1)))


if __name__ == '__main__':
    unittest.main()
