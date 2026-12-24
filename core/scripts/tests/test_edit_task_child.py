"""todo edit --field task でチケットの担当を替えると、child の欄も同じ担当に替わる。
child の欄は止まる前の検査と答えの届け先が先に読む欄なので、古い名前が残るとチケットは前の担当のものとして扱われる"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
from fakes import FakeLayers  # noqa: E402


class TaskChild(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.state = os.path.join(t.name, 'state.json')
        fl = FakeLayers()  # メッセージの id の形は実行環境のアダプターが決める。無ければどの id も受ける
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        with open(self.state, 'w') as f:
            json.dump({'children': [{'key': 'child-a'}, {'key': 'child-b'}],
                       'todo': [{'id': 'item-a', 'kind': 'question', 'title': 't', 'task': 'child-a', 'child': 'child-a'}]}, f)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'ANSWERS', os.path.join(t.name, 'a.json')),
                  mock.patch.object(coord, 'item_errors', return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def set_reply_to(self, msg):
        with open(self.state) as f:
            st = json.load(f)
        st['todo'][0]['reply_to'] = msg
        with open(self.state, 'w') as f:
            json.dump(st, f)

    def edit(self, field, value):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.todo_edit(argparse.Namespace(id='item-a', field=field, value=value, json=False, show=True, set_file=None))
        with open(self.state) as f:
            return json.load(f)['todo'][0], out.getvalue()

    def test_child_follows_the_new_task(self):
        t, out = self.edit('task', 'child-b')
        self.assertEqual((t['task'], t['child']), ('child-b', 'child-b'))
        self.assertIn('child も child-a → child-b に替えた (task と揃える)', out)

    def test_reply_to_the_old_childs_question_is_dropped(self):
        self.set_reply_to('m-0001')
        with mock.patch.object(coord.coord_events, 'load', return_value={'ev-1': {'msg_id': 'm-0001', 'child': 'child-a'}}):
            t, out = self.edit('task', 'child-b')
        self.assertNotIn('reply_to', t)
        self.assertIn('reply_to の m-0001 は child-a の質問なので外した (答えは child-b へ送る)', out)

    def test_reply_to_the_new_childs_question_is_kept(self):
        self.set_reply_to('m-0002')
        with mock.patch.object(coord.coord_events, 'load', return_value={'ev-1': {'msg_id': 'm-0002', 'child': 'child-b'}}):
            t, _ = self.edit('task', 'child-b')
        self.assertEqual(t['reply_to'], 'm-0002')

    def test_task_that_is_not_a_child_drops_the_old_child(self):
        t, out = self.edit('task', 'person-task')
        self.assertNotIn('child', t)
        self.assertIn('child の child-a を外した (task の person-task は担当でない)', out)

    def test_linking_to_an_open_task_keeps_the_child(self):
        """担当の名前だった task を開いたタスクに結ぶと、答えの届け先の担当が外れた"""
        with open(self.state) as f:
            st = json.load(f)
        st['ledger'] = {'found': [{'id': 'T-map', 'mover': {'kind': 'coord'}}]}
        with open(self.state, 'w') as f:
            json.dump(st, f)
        t, _ = self.edit('task', 'T-map')
        self.assertEqual((t['task'], t['child']), ('T-map', 'child-a'))

    def test_child_edited_directly_is_kept(self):
        t, _ = self.edit('child', 'child-b')
        self.assertEqual((t['task'], t['child']), ('child-a', 'child-b'))


if __name__ == '__main__':
    unittest.main()
