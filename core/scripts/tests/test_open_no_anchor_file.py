"""ダッシュボードで開くを押したとき、チケットの開く先だけを開き、 worktree の決まりの文書を一緒に開かない。
画面を worktree へ移すやり方 (実行環境の CLI の打ち方) は実行環境のアダプターが持ち、そのテストは実行環境のアダプターのテストにある。
ここでは、ダッシュボードが移すことを実行環境の口に任せ、移せなかったことを窓口へ通知、 worktree へ移るためにチケットでないファイルを開かないことを確認する"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, HERE)
sys.path.insert(0, TEMPLATE)

spec = importlib.util.spec_from_file_location('coord_server_anchor', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

class MoveView(unittest.TestCase):
    def test_failed_activate_is_told_to_coordinator(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'server.py'), encoding='utf-8') as f:
            src = f.read()
        block = src[src.index('def _open_browser_view('):src.index('def _thread_say(')]
        self.assertIn("if res['moved'] != 'activate':", block)
        self.assertIn('OPEN-NOT-MOVED', block)
        # 開く先を前に出す前に worktree へ移ることは、実行環境のアダプターのテストで見る

    def test_anchor_path_is_gone_from_server(self):
        with open(os.path.join(TEMPLATE, 'dashboard', 'server.py'), encoding='utf-8') as f:
            src = f.read()
        # kind: file でチケットのファイルを開く経路は残る。 worktree へ移る目的で決まりの文書 (<名前>.md の組) を開く経路は無い
        self.assertNotRegex(src, r"\('[A-Z]+\.md', '[A-Z]+\.md'\)")
        self.assertNotIn('anchor', src)
        self.assertNotIn('def active_worktree_path', src)


if __name__ == '__main__':
    unittest.main()
