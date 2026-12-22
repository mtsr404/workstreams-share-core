"""フックの言い方の置き換え (_hook.reword) のテスト: レイヤーの値 [[一般の言い方, レイヤーの言い方], ...] を順に当て、値が無ければそのまま返す。
流し方: スキルの根から python3 layers/agent/hooks/tests/test_reword.py"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HOOKS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HOOKS)
import _hook  # noqa: E402

_hook.setup()


class RewordTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        old = os.environ.get('COORD_LAYERS_DIR')
        os.environ['COORD_LAYERS_DIR'] = self.root
        self.addCleanup(lambda: os.environ.pop('COORD_LAYERS_DIR') if old is None else os.environ.__setitem__('COORD_LAYERS_DIR', old))

    def put(self, kind, values):
        os.makedirs(os.path.join(self.root, kind, 'values.d'), exist_ok=True)
        with open(os.path.join(self.root, kind, 'values.d', 'hooks.json'), 'w', encoding='utf-8') as f:
            json.dump(values, f, ensure_ascii=False)

    def test_no_layer_keeps_text(self):
        self.assertEqual(_hook.reword('ほかの人の確認を待つ', 'stop_words'), 'ほかの人の確認を待つ')

    def test_layers_apply_in_order(self):
        self.put('runtime', {'ask_ui_words': [['子の会話に', '子の画面Aに']]})
        self.put('personal', {'ask_ui_words': [['画面A', 'タブ'], [' (理由)', '']]})
        self.assertEqual(_hook.reword('窓口の子の会話に選択肢のウィンドウは出さない (理由)。', 'ask_ui_words'), '窓口の子のタブに選択肢のウィンドウは出さない。')

    def test_bad_values_are_skipped(self):
        self.put('project', {'stop_words': [['', 'x'], 'ほかの人', ['ほかの人', '社内の人 B']]})
        self.assertEqual(_hook.reword('ほかの人の確認', 'stop_words'), '社内の人 Bの確認')


if __name__ == '__main__':
    unittest.main()
