"""担当の下書きを一覧へ取り込むとき (coord_route)、窓口が手で足した同じ名前のチケット (task にタスクの id だけ、担当の欄が空) を差し替える。
前は担当の欄で絞っていたので当たらず、同じ下書きを -2 の付いた別のチケットで足し、本人が片方に答えても片方が残った"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_route as cr  # noqa: E402

DRAFT = '/w/map-kid/.scratch/coord-points/{}.json'


class SameItem(unittest.TestCase):
    def test_hand_added_item_with_a_task_id_is_replaced_not_duplicated(self):
        # 窓口が手で足した形: 担当の欄が空、task はタスクの id (閉じたタスクのこともある)
        for task in ('T-map-card', 'T-closed-ask'):
            state = {'todo': [{'id': 'map-shape-e', 'task': task, 'title': '地図の凡例の形', 'status': 'open'}]}
            hit = cr.replace_target(DRAFT.format('map-shape-e'), {'title': '地図の凡例の形 (撮り直した)'}, 'map-kid', state)
            self.assertEqual(hit and hit[1]['id'], 'map-shape-e', task)

    def test_items_of_another_child_are_not_taken(self):
        state = {'todo': [{'id': 'map-shape-e', 'child': 'other-kid', 'task': 'other-kid', 'title': 'x', 'status': 'open'}]}
        self.assertIsNone(cr.replace_target(DRAFT.format('map-shape-e'), {'title': 'y'}, 'map-kid', state))

    def test_task_of_the_child_counts_as_the_childs_item(self):
        state = {'ledger': {'found': [{'id': 'T-guide', 'mover': {'kind': 'child', 'name': 'monitor-kid'}}]},
                 'todo_waiting': [{'id': 'guide-a', 'task': 'T-guide', 'title': '止まったときの案内', 'status': 'open'}]}
        self.assertTrue(cc.belongs_to_child(state['todo_waiting'][0], 'monitor-kid', state=state))
        hit = cr.replace_target(DRAFT.format('guide-b'), {'title': '止まったときの案内'}, 'monitor-kid', state)
        self.assertEqual(hit and hit[1]['id'], 'guide-a')  # 題が同じ担当のチケット

    def test_a_suffixed_id_tells_the_coordinator_and_keeps_the_drafts_task(self):
        import json
        import tempfile
        sent, calls = [], []

        def run(args):
            calls.append(args)
            return 1, '止めた'
        with tempfile.TemporaryDirectory() as d:
            draft = os.path.join(d, 'map-shape-e.json')
            with open(draft, 'w') as f:
                json.dump({'item': {'title': 't', 'task': 'T-map-card'}}, f)
            state = {'questions': [{'id': 'map-shape-e', 'child': 'other-kid', 'status': 'closed'}], 'todo': []}
            with mock.patch.object(cc, 'notify_coordinator', side_effect=lambda s_, b_: sent.append(s_)), \
                    mock.patch.object(cr, 'HOLDS', os.path.join(d, 'holds.json')):
                cr.act({'route': 'list', 'draft': draft, 'child': 'map-kid'}, state, run=run)
        self.assertEqual(sent, ['ITEM-SUFFIX map-shape-e-2'])
        self.assertIn(['todo', 'add', '--id', 'map-shape-e-2', '--task', 'T-map-card', '--from-child', draft], calls)

if __name__ == '__main__':
    unittest.main()
