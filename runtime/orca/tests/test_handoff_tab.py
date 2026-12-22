"""実行環境のアダプター Orca: 確認した欄に Orca のタブで開いたと書きながら、開くボタン (open) を持たないチケットに注意を出す
(pattern('handed_to_owner'))。
コアの tests/test_handoff_without_open.py は試しの実行環境で同じ振る舞いを見る"""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_common  # noqa: E402


class OrcaTabWithoutOpen(unittest.TestCase):
    def test_orca_tab_only_is_warned(self):
        self.assertTrue(coord_common.handoff_without_open_warnings({'checked': '帳票の下書きと印刷の見本を Orca のタブで開いた', 'open': None}))
        self.assertTrue(coord_common.handoff_without_open_warnings({'checked': '設定の画面をタブに出した', 'open': None}))

    def test_with_open_passes(self):
        self.assertEqual(coord_common.handoff_without_open_warnings({'checked': '帳票の下書きと印刷の見本を Orca のタブで開いた',
                                                                      'open': [{'kind': 'url', 'path': '/reports/draft'}]}), [])


if __name__ == '__main__':
    unittest.main()
