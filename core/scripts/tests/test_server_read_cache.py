"""/api/state の記録の読み方 (server.read_json_unchanged) のテスト。
記録のファイルは大きくなりうるので、要求ごとに読み直すと負荷の高い時にサーバーが詰まる。ファイルが変わらない間は前に読んだ物を使い、
書き手が一時ファイルを入れ替えて書いたら読み直す。前に読んだ物を使い回すので、/api/state の組み立てが state と answers を書き換えないことも確認する"""
import copy
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, os.path.join(TEMPLATE, 'dashboard'))
import coord_common  # noqa: E402
import server  # noqa: E402


class ReadUnchanged(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(__import__('shutil').rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, 'state.json')
        server._READ_CACHE.clear()

    def write(self, obj):
        coord_common.write_json_atomic(self.path, obj)

    def test_same_file_is_read_once_and_a_rewrite_is_read_again(self):
        self.write({'todo': [{'id': 'a'}]})
        first = server.read_json_unchanged(self.path, {})
        self.assertIs(server.read_json_unchanged(self.path, {}), first)  # 変わらない間は前に読んだ物
        self.write({'todo': [{'id': 'b'}]})  # 書き手は一時ファイルを入れ替えて書く
        self.assertEqual(server.read_json_unchanged(self.path, {}), {'todo': [{'id': 'b'}]})

    def test_missing_file_gives_the_default(self):
        self.assertEqual(server.read_json_unchanged(os.path.join(self.dir, 'none.json'), []), [])

    def test_building_the_view_does_not_change_state_or_answers(self):
        state = {'todo': [{'id': 'a', 'title': '棚の配置', 'why': '重い本文', 'acts': [{'kind': 'copy', 'path': '/nonexistent'}]}],
                 'todo_waiting': [{'id': 'w', 'title': '値ラベルの色', 'waiting_reason': '作り直し'}],
                 'questions': [{'id': 'h', 'title': '保留の件', 'held': {'at': '2015-03-08 10:00', 'said': '保留で'}}],
                 'children': [{'key': 'worker-a', 'stage': '実装'}], 'ledger': {'working': [{'id': 'F-1', 'what': '直す'}]}}
        answers = [{'question_id': 'a', 'choices': [], 'note': 'もう少し細く', 'at': '2015-03-08 10:00:01'}]
        before = copy.deepcopy((state, answers))
        view, shown_answers, _, _ = server.state_view(state, answers)
        shown = coord_common.replace_owner_names({'state': view, 'answers': shown_answers})
        for k in ('todo', 'questions'):
            if k in shown['state']:
                shown['state'][k] = server.with_item_files(server.with_copy_texts(shown['state'][k]))
                for t in shown['state'][k]:
                    t['origin'] = 'x'  # /api/state は組み立てた物に出どころを書く
        self.assertEqual((state, answers), before)


if __name__ == '__main__':
    unittest.main()
