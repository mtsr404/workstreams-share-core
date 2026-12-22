"""PC のアダプター macOS: 画面を撮るとき、Chrome の画面の最小の幅 (500) に丸めず、渡した幅で撮る
(DevTools の命令で画面の幅を上書きする。コアの側は tests/test_visual.py などが試しのアダプターで確認する)。
本物の Chrome の代わりに、--remote-debugging-pipe の形 (fd 3 で受け fd 4 で返す、NUL で区切った JSON) で答える作り物のブラウザを立てる"""
import base64
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import machine  # noqa: E402

PNG = b'\x89PNG\r\n\x1a\n' + b'example-shot'

FAKE = r'''#!/usr/bin/env python3
import base64, json, os, sys
log, mode = os.environ['FAKE_CDP_LOG'], os.environ.get('FAKE_CDP_MODE', 'ok')
calls = {'argv': sys.argv[1:], 'msgs': []}
def save():
    with open(log, 'w') as f:
        json.dump(calls, f)
def send(m):
    os.write(4, json.dumps(m).encode() + b'\0')
save()
if mode == 'quit':
    sys.exit(1)
buf = b''
while True:
    d = os.read(3, 65536)
    if not d:
        break
    buf += d
    while b'\0' in buf:
        raw, buf = buf.split(b'\0', 1)
        m = json.loads(raw)
        calls['msgs'].append(m)
        save()
        meth, res, after = m['method'], {}, None
        if meth == 'Target.getTargets':
            res = {'targetInfos': [{'type': 'browser', 'targetId': 'B'}, {'type': 'page', 'targetId': 'P'}]}
        elif meth == 'Target.attachToTarget':
            res = {'sessionId': 'S'}
        elif meth == 'Page.navigate':
            after = 'Page.loadEventFired'
        elif meth == 'Emulation.setVirtualTimePolicy':
            after = 'Emulation.virtualTimeBudgetExpired'
        elif meth == 'Page.captureScreenshot':
            res = {'data': os.environ['FAKE_CDP_PNG']}
        send({'id': m['id'], 'result': res, **({'sessionId': m['sessionId']} if 'sessionId' in m else {})})
        if after:
            send({'method': after, 'params': {}, 'sessionId': 'S'})
        if meth == 'Browser.close':
            sys.exit(0)
'''


class Screenshot(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='coord-shot-')
        self.addCleanup(__import__('shutil').rmtree, self.d, True)
        self.fake = os.path.join(self.d, 'browser')
        with open(self.fake, 'w') as f:
            f.write(FAKE)
        os.chmod(self.fake, os.stat(self.fake).st_mode | stat.S_IXUSR)
        self.log = os.path.join(self.d, 'calls.json')
        self.out = os.path.join(self.d, '390.png')
        pc = machine._pc()
        patches = [mock.patch.object(pc, 'SCREENSHOT_BROWSER', self.fake),
                   mock.patch.dict(os.environ, {'FAKE_CDP_LOG': self.log, 'FAKE_CDP_PNG': base64.b64encode(PNG).decode()})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def calls(self):
        with open(self.log) as f:
            return json.load(f)

    def test_narrow_width_is_set_by_devtools_not_rounded(self):
        self.assertTrue(machine.screenshot('http://127.0.0.1:1/', self.out, 390, 1500, os.path.join(self.d, 'profile')))
        with open(self.out, 'rb') as f:
            self.assertEqual(f.read(), PNG)
        c = self.calls()
        self.assertIn('--remote-debugging-pipe', c['argv'])
        self.assertIn('--headless=new', c['argv'])
        self.assertIn('--use-mock-keychain', c['argv'])  # 本物のキーチェーンを読まない
        self.assertIn('--password-store=basic', c['argv'])
        self.assertFalse([a for a in c['argv'] if a.startswith('--screenshot')])  # 幅を 500 に丸める撮り方は使わない
        by = {m['method']: m for m in c['msgs']}
        self.assertEqual(by['Target.attachToTarget']['params']['targetId'], 'P')  # ブラウザでなくページにつなぐ
        metrics = by['Emulation.setDeviceMetricsOverride']
        self.assertEqual((metrics['params']['width'], metrics['params']['height'], metrics['params']['deviceScaleFactor']), (390, 1500, 1))
        self.assertEqual(metrics['sessionId'], 'S')
        order = [m['method'] for m in c['msgs']]
        # 幅を決めてから開き、読み込みと仮の時計の待ちの後に撮り、閉じる
        self.assertLess(order.index('Emulation.setDeviceMetricsOverride'), order.index('Page.navigate'))
        self.assertEqual(by['Page.navigate']['params']['url'], 'http://127.0.0.1:1/')
        self.assertLess(order.index('Emulation.setVirtualTimePolicy'), order.index('Page.captureScreenshot'))
        self.assertEqual(order[-1], 'Browser.close')

    def test_browser_that_quits_returns_false_without_waiting(self):
        with mock.patch.dict(os.environ, {'FAKE_CDP_MODE': 'quit'}):
            self.assertFalse(machine.screenshot('http://127.0.0.1:1/', self.out, 390, 1500, os.path.join(self.d, 'profile')))
        self.assertFalse(os.path.exists(self.out))

    def test_missing_browser_returns_false(self):
        with mock.patch.object(machine._pc(), 'SCREENSHOT_BROWSER', os.path.join(self.d, 'nothing')):
            self.assertFalse(machine.screenshot('http://127.0.0.1:1/', self.out, 390, 1500, os.path.join(self.d, 'profile')))


if __name__ == '__main__':
    unittest.main()
