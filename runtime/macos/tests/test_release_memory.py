"""PC のアダプター macOS: 使い終わって溜めた空きのメモリを OS へ返す (インターフェース machine.release_free_memory。
窓口の監視と画面が 1 周ごとに呼ぶ)。返せないとき・アダプターが落ちたときも、呼んだ側を止めない"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import machine  # noqa: E402


class ReleaseFreeMemory(unittest.TestCase):
    def test_adapter_returns_bytes_released(self):
        pc = machine._pc()
        if not pc or not hasattr(pc, 'release_free_memory') or sys.platform != 'darwin':
            self.skipTest('macOS のアダプターが入っていない')
        self.assertIsInstance(pc.release_free_memory(), int)

    def test_no_adapter_does_nothing(self):
        with mock.patch.object(machine, '_pc', return_value=None):
            self.assertIsNone(machine.release_free_memory())

    def test_adapter_failure_does_not_stop_the_caller(self):
        broken = mock.Mock(release_free_memory=mock.Mock(side_effect=OSError('libSystem が無い')))
        with mock.patch.object(machine, '_pc', return_value=broken):
            self.assertIsNone(machine.release_free_memory())
        broken.release_free_memory.assert_called_once()


if __name__ == '__main__':
    unittest.main()
