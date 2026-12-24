"""PC の空きとコンテナの仕組みの通知 (sync_live.host_alerts) のテスト。python3 test_sync_live_host.py
コンテナの仕組みのコマンドは PC のレイヤー (machine) のアダプターが持つので、ここでは試しのアダプターを差す"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import sync_live  # noqa: E402

# 試しの PC のレイヤー: コンテナの仕組みのサーバーの応答を聞くコマンドだけを持つ
MACHINE = '''
def container_cmd(kind, *args):
    return ['box-cli', kind] if kind == 'status' else None
'''

NOW = 2_000_000.0
GB = sync_live.GIB
# 通知の記録の鍵の頭 (PC のアダプターの言葉 container_alert。アダプターが無ければ container)
C = sync_live.container_alert()
PLENTY = 180 * GB


def keys(free=PLENTY, container='ok', notified=None, now=NOW):
    return [a[0] for a in sync_live.host_alerts(free, container, {} if notified is None else notified, now)]


class DiskAlerts(unittest.TestCase):
    @mock.patch.object(sync_live.layers, 'value', new=lambda k, d=None: d)  # 目安はレイヤーの値で替わるので、既定で試す
    def test_thresholds(self):
        self.assertEqual(keys(free=30 * GB), [])
        self.assertEqual(keys(free=26 * GB), ['disk_low'])
        self.assertEqual(keys(free=8 * GB), ['disk_critical'])

    def test_renotify_intervals(self):
        self.assertEqual(keys(free=17 * GB, notified={'disk_low': NOW - 2 * 3600}), [])
        self.assertEqual(keys(free=17 * GB, notified={'disk_low': NOW - 4 * 3600}), ['disk_low'])
        self.assertEqual(keys(free=3 * GB, notified={'disk_critical': NOW - 1900}), ['disk_critical'])

    def test_getting_worse_notifies_at_once(self):
        self.assertEqual(keys(free=3 * GB, notified={'disk_low': NOW - 90}), ['disk_critical'])

    def test_recovery_clears_record(self):
        notified = {'disk_low': NOW - 90, 'disk_critical': NOW - 90}
        keys(notified=notified)
        self.assertNotIn('disk_low', notified)
        self.assertEqual(keys(free=17 * GB, notified=notified), ['disk_low'])


class ContainerAlerts(unittest.TestCase):
    def test_never_seen_container_is_quiet(self):
        self.assertEqual(keys(container='down', notified={f'{C}_down_since': NOW - 5400}), [])

    def test_short_outage_is_quiet_then_notifies(self):
        notified = {f'{C}_seen': True}
        self.assertEqual(keys(container='timeout', notified=notified), [])
        self.assertEqual(keys(container='timeout', notified=notified, now=NOW + 599), [])
        self.assertEqual(keys(container='timeout', notified=notified, now=NOW + 600), [f'{C}_down'])

    def test_renotify_and_recovery(self):
        notified = {f'{C}_seen': True, f'{C}_down_since': NOW - 5400, f'{C}_down': NOW - 90}
        self.assertEqual(keys(container='down', notified=notified), [])
        keys(container='ok', notified=notified)
        self.assertNotIn(f'{C}_down_since', notified)
        self.assertNotIn(f'{C}_down', notified)

    def test_down_subject_is_urgent(self):
        """件名は記録の鍵と同じ名前の <大文字>-DOWN で、急ぎ (まとめを待たずに送る) に入っている"""
        notified = {f'{C}_seen': True, f'{C}_down_since': NOW - 5400}
        (_, subject, _), = sync_live.host_alerts(PLENTY, 'down', notified, NOW)
        self.assertTrue(subject.startswith(f'{C.upper()}-DOWN '), subject)
        self.assertTrue(subject.startswith(sync_live.urgent_subjects()))

    def test_status_distinguishes_hang_from_down(self):
        with FakeLayers(machine={'impl': MACHINE}):
            with mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('box-cli', 20)):
                self.assertEqual(sync_live.container_status(), 'timeout')
            with mock.patch('subprocess.run', side_effect=FileNotFoundError):
                self.assertEqual(sync_live.container_status(), 'down')
            with mock.patch('subprocess.run', return_value=mock.Mock(returncode=1)):
                self.assertEqual(sync_live.container_status(), 'down')
            with mock.patch('subprocess.run', return_value=mock.Mock(returncode=0)) as run:
                self.assertEqual(sync_live.container_status(), 'ok')
            self.assertEqual(run.call_args.args[0], ['box-cli', 'status'])

    def test_pc_without_a_container_tool_is_none(self):
        with FakeLayers(), mock.patch('subprocess.run') as run:
            self.assertEqual(sync_live.container_status(), 'none')
        run.assert_not_called()


class NotifyHost(unittest.TestCase):
    def test_failed_send_is_retried_next_minute(self):
        saved = {}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(sync_live, 'HOST_NOTIFIED', os.path.join(tmp.name, 'host-notified.json')), \
                mock.patch.object(sync_live, 'read_json', return_value={}), mock.patch.object(sync_live, 'container_status', return_value='ok'), \
                mock.patch('shutil.disk_usage', return_value=mock.Mock(free=3 * GB)), mock.patch.object(sync_live, 'notify_coordinator', return_value=False), \
                mock.patch.object(sync_live, 'write_json_atomic', side_effect=lambda _, v: saved.update(v)):
            sync_live.notify_host()
        self.assertNotIn('disk_critical', saved)


if __name__ == '__main__':
    unittest.main()
