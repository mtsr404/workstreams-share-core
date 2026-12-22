"""実行環境のアダプター Orca: ローカルの URL (localhost) を出すチケットで、本人の Orca のタブで開いたと確認したこと (checked) に書いてあれば通す
(pattern('owner_view_checked'))。コアの側は試しの実行環境で tests/test_publish.py が確かめる。
引き渡しのスクリプトの合図での確認は、そのスクリプトを足すレイヤーの値 (layer.json の handoff) なので、そのレイヤーの側のテストで見る"""
import os
import re
import sys
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_common  # noqa: E402
import layers  # noqa: E402

impl = layers.impl('runtime')
ITEM = {'why': '試作を触る\\n製品: http://localhost:18000/app/page-a\\n押す所: 棒', 'checked': 'ローカルのブラウザで操作して確認した'}


class LocalUrlChecked(unittest.TestCase):
    def test_owner_orca_tab_passes(self):
        for checked in ('本人の Orca のタブで押して凡例の色を数えた', '本人のタブで開き、目盛りの幅を測った'):
            self.assertEqual(coord_common.local_url_unchecked_errors({**ITEM, 'checked': checked}), [], checked)

    def test_own_browser_is_refused_and_names_the_owner_tab(self):
        errs = coord_common.local_url_unchecked_errors(ITEM)
        self.assertTrue(errs and impl.WORDS['owner_view'] in errs[0], errs)


class HandoffValues(unittest.TestCase):
    """引き渡しのスクリプトの書き方と合図は、このアダプターの layer.json に持たない (使うなら別のレイヤーが足す)"""

    def value_with(self, handoff):
        """レイヤーの値 handoff だけを試しの値に替えた layers.value"""
        real = layers.value
        return mock.patch.object(layers, 'value', side_effect=lambda key, *a, **k: handoff if key == 'handoff' else real(key, *a, **k))

    def test_layer_json_has_no_handoff_tool_words(self):
        v = layers.values('runtime')
        self.assertNotIn('handoff_ok', v.get('words') or {})
        self.assertNotIn('handoff', v.get('commands') or {})

    def test_patterns_are_the_layer_json_ones_without_a_handoff_value(self):
        base = layers.values('runtime')['patterns']
        with self.value_with(None):
            patterns, words, commands = impl.PATTERNS, impl.WORDS, impl.COMMANDS
        for key in ('handed_to_owner', 'owner_view_checked'):
            self.assertEqual(patterns[key], base[key], key)
        self.assertNotIn('handoff_ok', words)
        self.assertNotIn('handoff', commands)

    def test_handoff_value_adds_its_own_marks_in_front(self):
        base = layers.values('runtime')['patterns']
        with self.value_with({'usage': 'try-open <URL>', 'ok': 'TEST_OK', 'marks': ['t-mark']}):
            patterns, words, commands = impl.PATTERNS, impl.WORDS, impl.COMMANDS
        self.assertEqual(patterns['owner_view_checked'], 'TEST_OK|' + base['owner_view_checked'])  # 確かめた跡に数えるのは終わりの合図だけ
        self.assertEqual(patterns['handed_to_owner'], re.escape('t-mark') + '|' + base['handed_to_owner'])
        self.assertEqual((words['handoff_ok'], commands['handoff']), ('TEST_OK', 'try-open <URL>'))

class ReplyToCoord(unittest.TestCase):
    """窓口から担当への文の頭に足す返し方 (commands の reply_to_coord) は、そのまま流せる send の形 (宛先と件名が要る)"""

    def test_reply_to_coord_names_the_run_and_a_subject(self):
        how = impl.cmd('reply_to_coord', run='run-a')
        self.assertTrue(how.startswith('orca orchestration send --to run:run-a '), how)
        self.assertIn('--subject', how)
        self.assertIn('--body-file', how)


class AgentProfiles(unittest.TestCase):
    """エージェントのアカウントごとの設定の保存先 (インターフェース runtime.agent_profiles)。Orca は claude-profiles/<アカウントの id>/home に分ける"""

    def test_claude_profiles(self):
        import re
        import runtime
        import machine
        from unittest import mock
        with mock.patch.object(machine, 'app_support_dir', return_value='/x/app-data') as support:
            p = runtime.agent_profiles('claude')
        self.assertEqual(p['homes'], ['/x/app-data/claude-profiles/*/home'])  # 根は PC のアダプターのフォルダ (インターフェース machine.app_support_dir)
        self.assertEqual(support.call_args.args, (layers.values('runtime')['app_support_name'],))
        with mock.patch.object(machine, 'app_support_dir', return_value=''):
            self.assertEqual(runtime.agent_profiles('claude')['homes'], [])  # PC のアダプターがフォルダを持たなければ使わない
        uid = '22222222-2222-4222-8222-222222222222'
        m = re.search(p['id_pattern'], f'/home/a/orca/claude-profiles/{uid}/home')
        self.assertEqual(m.group(1), uid)
        self.assertIsNone(runtime.agent_profiles('other-agent'))


if __name__ == '__main__':
    unittest.main()
