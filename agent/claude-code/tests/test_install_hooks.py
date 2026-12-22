"""エージェントのアダプター Claude Code: install_hooks (インターフェース agent.install_hooks) は、設定に無いフックだけを足し、書く前の設定を控え、
apply が偽なら書かない。フックのフォルダは絶対パス、python は python3 にする"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402

HOOKS = os.path.join(os.path.abspath(ROOT), 'layers', 'agent', 'hooks')


class InstallHooks(unittest.TestCase):
    def test_adds_only_missing_and_keeps_backup(self):
        impl = layers.impl('agent')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'settings.json')
            mine = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'python3 /my/hooks/coord-queue-stop.py'}]}]}, 'model': 'x'}
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(mine, f)
            dry = impl.install_hooks(HOOKS, apply=False, settings_files=[path])
            self.assertTrue(dry[0]['added'])
            self.assertFalse(any('coord-queue-stop.py' in a for a in dry[0]['added']))
            self.assertIn('Stop coord-owner-reply-gate.py', dry[0]['added'])  # 同じまとまりの、まだ無い方だけを足す
            self.assertEqual(sum('coord-answers-context.py' in a for a in dry[0]['added']), 2)  # 2 つの場面の両方
            with open(path, encoding='utf-8') as f:
                self.assertEqual(json.load(f), mine)
            res = impl.install_hooks(HOOKS, apply=True, settings_files=[path])
            self.assertEqual(res[0]['added'], dry[0]['added'])
            with open(res[0]['backup'], encoding='utf-8') as f:
                self.assertEqual(json.load(f), mine)
            with open(path, encoding='utf-8') as f:
                text = f.read()
            self.assertIn(json.dumps(os.path.join(os.path.abspath(HOOKS), 'coord-step-guard.py'))[1:-1], text)
            self.assertNotIn('WORKSTREAMS_', text)
            self.assertEqual(json.loads(text)['model'], 'x')
            again = impl.install_hooks(HOOKS, apply=True, settings_files=[path])
            self.assertEqual((again[0]['added'], again[0]['backup']), ([], None))


if __name__ == '__main__':
    unittest.main()
