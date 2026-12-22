"""点検を済みにしたとき、その点検の id を「次」の欄に残している担当のカードがあれば、注意を出す (済みにする処理は止めない)。
カードを直さないと、済んだ点検を指したまま、見回りで繰り返し知らされるため"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402


class CheckDoneCardNext(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'scheduled_checks': [{'id': 'chk-a', 'due': '2015-01-08 09:00', 'done': False}],
                       'children': [{'key': 'child-a', 'next': 'chk-a の結果を見て直す'}, {'key': 'child-b', 'next': '画面 A を作る'}]}, f)
        p = mock.patch.object(coord, 'STATE', self.state)
        p.start()
        self.addCleanup(p.stop)

    def done(self, check_id):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            coord.check_done(argparse.Namespace(id=check_id, note=None))
        return out.getvalue(), err.getvalue()

    def test_check_done_warns_about_the_card_pointing_at_it(self):
        out, err = self.done('chk-a')
        self.assertIn('chk-a を済みにした', out)
        self.assertIn('child-a', err)
        self.assertIn('child edit child-a --field next', err)
        self.assertNotIn('child-b', err)
        with open(self.state) as f:
            self.assertTrue(json.load(f)['scheduled_checks'][0]['done'])

    def test_no_card_pointing_at_it_has_no_warning(self):
        with open(self.state, 'w') as f:
            json.dump({'scheduled_checks': [{'id': 'chk-a', 'due': '2015-01-08 09:00', 'done': False}],
                       'children': [{'key': 'child-b', 'next': '画面 A を作る'}]}, f)
        self.assertEqual(self.done('chk-a')[1], '')


if __name__ == '__main__':
    unittest.main()
