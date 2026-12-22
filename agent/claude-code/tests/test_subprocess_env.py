"""常駐の仕組み (監視) から claude -p を呼ぶときの環境 (インターフェース agent.subprocess_env)。監視の環境に設定の保存先の環境変数が無いと、
既定のフォルダのログインが切れたまま claude -p が毎回落ちる。実行環境が今使っているアカウントのフォルダを入れ、元からあれば替えない"""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import agent  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('agent')


class SubprocessEnv(unittest.TestCase):
    def setUp(self):
        self.key = impl._v().get('config_dir_env') or 'CLAUDE_CONFIG_DIR'
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        os.makedirs(os.path.join(self.d, 'acc-1', 'home'))
        p = mock.patch.multiple(impl, _profiles=mock.Mock(return_value={'homes': [os.path.join(self.d, '*', 'home')], 'id_pattern': 'x'}),
                                _v=mock.Mock(return_value={**impl._v(), 'config_dir_env': self.key}))
        p.start()
        self.addCleanup(p.stop)

    def test_active_account_home_is_set(self):
        self.assertEqual(agent.subprocess_env({'PATH': '/bin'}, active='acc-1')[self.key], os.path.join(self.d, 'acc-1', 'home'))

    def test_missing_home_keeps_env(self):
        self.assertNotIn(self.key, agent.subprocess_env({'PATH': '/bin'}, active='none'))

    def test_existing_value_is_kept(self):
        self.assertEqual(agent.subprocess_env({self.key: '/x'}, active='acc-1')[self.key], '/x')

    def test_active_from_runtime(self):
        with mock.patch.object(impl.runtime, 'accounts', return_value=({'active': 'acc-1', 'accounts': []}, None)):
            self.assertEqual(agent.subprocess_env({'PATH': '/bin'})[self.key], os.path.join(self.d, 'acc-1', 'home'))

    def test_unreadable_runtime_keeps_env(self):
        with mock.patch.object(impl.runtime, 'accounts', return_value=(None, 'x')):
            self.assertEqual(agent.subprocess_env({'PATH': '/bin'}), {'PATH': '/bin'})

    def test_ask_passes_env(self):
        with mock.patch.object(impl, 'subprocess_env', return_value={'K': 'v'}), \
                mock.patch.object(impl.subprocess, 'run', return_value=mock.Mock(stdout='{"result": "ok"}')) as run:
            self.assertEqual(impl.ask('p', 'm', 5, 's'), 'ok')
        self.assertEqual(run.call_args.kwargs['env'], {'K': 'v'})



class ValuesReadWhenUsed(unittest.TestCase):
    """アダプターの値は使う時に読む (試しや組み立てでレイヤーの値を替えても効く。実行環境のアダプターと同じ)"""

    def test_constants_follow_the_layer_values(self):
        import layers
        vals = {'name': '試しのエージェント', 'models': {'strong': 'model-x'}, 'ask_ui_tool': 'AskTool', 'other_session_prefixes': ['[From-other']}
        with mock.patch.object(layers, 'values', lambda kind: vals if kind == 'agent' else {}):
            self.assertEqual((impl.NAME, impl.ASK_UI_TOOL, impl.model_of('strong')), ('試しのエージェント', 'AskTool', 'model-x'))
            self.assertIn('[From-other', impl.CHAT_PREFIXES['other'])
        self.assertNotEqual(impl.NAME, '試しのエージェント')


if __name__ == '__main__':
    unittest.main()
