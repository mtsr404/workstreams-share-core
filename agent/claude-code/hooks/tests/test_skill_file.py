"""フックを別の場所へコピーしたとき、隣の workstreams-skill に書いたスキルのフォルダを見つけること"""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HOOKS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(path):
    spec = importlib.util.spec_from_file_location('hook_under_test', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SkillFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copy(os.path.join(HOOKS, '_hook.py'), self.tmp)
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop('WORKSTREAMS_SKILL', None)

    def test_line_beside_the_hook_is_the_skill(self):
        with open(os.path.join(self.tmp, 'workstreams-skill'), 'w') as f:
            f.write('/some/skill\n')
        self.assertEqual(load(os.path.join(self.tmp, '_hook.py')).skill_dir(), '/some/skill')

    def test_environment_wins(self):
        with open(os.path.join(self.tmp, 'workstreams-skill'), 'w') as f:
            f.write('/some/skill\n')
        os.environ['WORKSTREAMS_SKILL'] = '/env/skill'
        self.assertEqual(load(os.path.join(self.tmp, '_hook.py')).skill_dir(), '/env/skill')

    def test_without_either_it_is_three_folders_up(self):
        self.assertEqual(load(os.path.join(self.tmp, '_hook.py')).skill_dir(),
                         os.path.normpath(os.path.join(self.tmp, '..', '..', '..')))


if __name__ == '__main__':
    unittest.main()
