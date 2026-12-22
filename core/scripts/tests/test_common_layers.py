"""coord_common がレイヤーに任せる所: 本人に見える本文の直しの登録 (OWNER_TEXT_FIXES)・PR が入っても閉じないタスクの登録 (ROW_KEEPS_WAITING)・レイヤーが決める値"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coord_common as cc  # noqa: E402
from fakes import FakeLayers  # noqa: E402


class OwnerTextFixes(unittest.TestCase):
    def test_registered_fixes_run_over_listed_waiting_and_draft_items(self):
        seen = []

        def fix(t):
            seen.append(t['id'])
            t['title'] = t['title'].replace('内輪', '外')
            return [f"{t['id']}.title"], []
        state = {'todo': [{'id': 'a', 'title': '内輪の語'}], 'todo_waiting': [{'id': 'b', 'title': 'x'}],
                 'todo_drafts': [{'id': 'c', 'title': 'y'}], 'questions': [{'id': 'd', 'title': '内輪'}]}
        with mock.patch.object(cc, '_layer_hooks', return_value=[fix]):
            changes, warns = cc.plain_owner_items(state)
        self.assertEqual(seen, ['a', 'b', 'c'])  # 閉じた形の質問は触らない
        self.assertEqual(state['todo'][0]['title'], '外の語')
        self.assertEqual((len(changes), warns), (3, []))

    def test_no_registration_changes_nothing(self):
        state = {'todo': [{'id': 'a', 'title': '内輪'}]}
        with mock.patch.object(cc, '_layer_hooks', return_value=[]):
            self.assertEqual(cc.plain_owner_items(state), ([], []))


class RowsKeptWaiting(unittest.TestCase):
    """PR が入ったタスクを閉じるとき、レイヤーの登録 ROW_KEEPS_WAITING が真を返すタスクは閉じない"""
    ROW = {'ledger': {'unassigned': [{'id': 'R1', 'status': '#202 のマージ待ち。次の段階を待つ'}]}}

    def close(self):
        import copy
        return [d[0] for d in cc.close_rows_on_merged_pr(copy.deepcopy(self.ROW), '2015-04-23 07:15', pr=lambda n: {'state': 'merged', 'base': 'x'})]

    def test_without_layers_the_merged_row_closes(self):
        with FakeLayers():
            self.assertEqual(self.close(), ['R1'])

    def test_registered_keep_waiting_keeps_the_row(self):
        with FakeLayers(project={'impl': "ROW_KEEPS_WAITING = (lambda status, states: '次の段階' in status,)"}):
            self.assertEqual(self.close(), [])

    def test_layer_values_fall_back_to_the_default(self):
        with FakeLayers():
            self.assertEqual(cc.layer_value('SHARED_BRANCHES', ()), ())
        with FakeLayers(project={'impl': "SHARED_BRANCHES = ('shared-a', 'shared-b')"}, personal={'impl': "SHARED_BRANCHES = ('mine',)"}):
            self.assertEqual(cc.layer_value('SHARED_BRANCHES', ()), ('mine',))  # 後のレイヤーが勝つ


class CommonEntry(unittest.TestCase):
    """coord_common は窓口のスクリプトの共通の入口: ほかのモジュールの名前も coord_common.<名前> で引ける。無い名前は引けない"""
    def test_names_of_other_modules_are_read_through_the_entry_and_unknown_names_fail(self):
        import coord_child_msgs
        self.assertIs(cc.read_reports, coord_child_msgs.read_reports)
        self.assertFalse(hasattr(cc, 'no_such_name_anywhere'))


if __name__ == '__main__':
    unittest.main()
