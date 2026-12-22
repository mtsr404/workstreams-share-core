"""PC のアダプター macOS: Docker が応答しないときの通知 (コアの sync_live.host_alerts) の件名と記録の鍵。
PC 全体の通知の記録は同じ PC の窓口どうしで共有するので、前の版の窓口と同じ DOCKER-DOWN・docker_* にする"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import sync_live  # noqa: E402

NOW = 2_000_000.0


class ContainerAlertName(unittest.TestCase):
    def test_subject_and_keys_are_docker(self):
        notified = {'docker_seen': True, 'docker_down_since': NOW - 5400}
        alerts = sync_live.host_alerts(180 * sync_live.GIB, 'timeout', notified, NOW)
        self.assertEqual([(k, s.split()[0]) for k, s, _ in alerts], [('docker_down', 'DOCKER-DOWN')])
        self.assertTrue(alerts[0][2].startswith('Docker 応答しません'))
        self.assertIn('DOCKER-DOWN', sync_live.urgent_subjects())

    def test_recovery_clears_docker_keys(self):
        notified = {'docker_seen': True, 'docker_down_since': NOW - 5400, 'docker_down': NOW - 90}
        sync_live.host_alerts(180 * sync_live.GIB, 'ok', notified, NOW)
        self.assertEqual(notified, {'docker_seen': True})


if __name__ == '__main__':
    unittest.main()
