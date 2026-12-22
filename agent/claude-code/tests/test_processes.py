"""Claude Code のプロセスの見分け (アダプターの processes: プロセスの環境変数からアカウントのフォルダとセッション) を、
インターフェース agent.processes を通して見る。プロセスの一覧と環境変数はインターフェース machine の関数を試しの値に替え、
アカウントのフォルダの形は試しの値 (実行環境のアダプターの値は、実行環境のテストで見る)"""
import os
import re
import sys
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import agent  # noqa: E402
import layers  # noqa: E402
import machine  # noqa: E402
import runtime  # noqa: E402

impl = layers.impl('agent')


class AgentProcesses(unittest.TestCase):
    ACC = 'q2'

    def test_reads_profile_and_session_from_the_environment(self):
        session_env = runtime.session_env() or 'COORD_SESSION_ID'
        env = (f'/opt/agent/bin/claude --print CLAUDE_CONFIG_DIR=/home/u/acc-{self.ACC}/conf '
               f'{session_env}=sess-a HOME=/home/u')
        listed = [('101', '/opt/agent/bin/claude --print'), ('102', '/usr/bin/less'), ('103', '/usr/local/bin/claude')]
        asked = []

        def environ(run, pid):
            asked.append(pid)
            return env if pid == '101' else ''
        with mock.patch.object(machine, 'process_commands', lambda run: listed), mock.patch.object(machine, 'process_environ', environ), \
                mock.patch.object(impl, '_process_commands', return_value=('/opt/agent/bin/claude ',)), \
                mock.patch.object(impl, '_profile_pattern', return_value=re.escape('CLAUDE_CONFIG_DIR') + r'=.*?/acc-(\w+)/'):
            self.assertEqual(agent.processes(None, runtime.session_env()), [{'pid': '101', 'profile': self.ACC, 'session': 'sess-a'}])
        self.assertEqual(asked, ['101', '103'])  # コマンドの頭か終わり (/claude) が claude のものだけ環境変数を読む

    def test_profile_pattern_is_built_from_the_runtime(self):
        """アカウントの id の形は実行環境のアダプター (インターフェース runtime.agent_profiles) から。設定の保存先の環境変数はこのアダプターの config_dir_env"""
        profiles = runtime.agent_profiles(impl.ACCOUNTS_KEY)
        if profiles and profiles.get('id_pattern'):
            self.assertEqual(impl._profile_pattern(), re.escape(layers.values('agent')['config_dir_env']) + '=.*?' + profiles['id_pattern'])
            self.assertTrue(all(os.path.join(h, 'projects') in impl.TRANSCRIPT_ROOTS for h in profiles['homes']))
        else:
            self.assertIsNone(re.search(impl._profile_pattern(), 'CLAUDE_CONFIG_DIR=/home/u'))
        self.assertEqual(impl._process_commands(), (layers.tool('claude') + ' ',))

    def test_runtime_and_tool_values_are_read_when_used(self):
        """実行環境の値とコマンド claude の場所は、読み込みの後に替えても効く (使う時に読む)"""
        fake = {'homes': ['/home/u/acc-*/conf'], 'id_pattern': r'/acc-(\w+)/'}
        with mock.patch.object(impl, '_v', mock.Mock(return_value={**impl._v(), 'accounts_key': 'k'})), mock.patch.object(runtime, 'agent_profiles', return_value=fake), \
                mock.patch.dict(os.environ, {'COORD_TOOL_CLAUDE': '/opt/other/claude'}):
            self.assertIn('/home/u/acc-*/conf/projects', impl.TRANSCRIPT_ROOTS)
            self.assertEqual(impl._process_commands(), ('/opt/other/claude ',))
            if layers.values('agent').get('config_dir_env'):
                self.assertTrue(impl._profile_pattern().endswith(fake['id_pattern']))


if __name__ == '__main__':
    unittest.main()
