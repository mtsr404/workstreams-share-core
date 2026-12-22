"""担当を立てたとき (セッションの id 付き)、resume を待たずに窓口の登録簿も書き直す。
立てたばかりの担当が coord-report・coord-checkpoint で窓口を見つけられず止まっていた"""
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
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402


class ChildAddRegisters(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.state, self.config = os.path.join(t.name, 'state.json'), os.path.join(t.name, 'config.json')
        with open(self.state, 'w') as f:
            json.dump({'children': []}, f)
        with open(self.config, 'w') as f:
            json.dump({'children': {}, 'coordinator_worktree': ''}, f)
        self.register = mock.Mock(return_value=(True, '登録簿: 書いた'))
        fake = FakeLayers()
        fake.__enter__()
        self.addCleanup(fake.__exit__, None, None, None)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', t.name),
                  mock.patch.object(coord, 'CONFIG', self.config), mock.patch.object(cc, 'CONFIG', self.config),
                  mock.patch.object(coord, 'done_pr_gate'), mock.patch.object(coord, 'tie_request'),
                  mock.patch.object(cc, 'ensure_parent', return_value=None), mock.patch.object(coord, 'register_coordinator', self.register)):
            p.start()
            self.addCleanup(p.stop)

    def add(self, session):
        a = argparse.Namespace(key='kid-a', title='棚の直し', repo='repo-a', tickets='', stage='着手', phase='working', badge='',
                               now='', next='', note='', session=session, area=None, checked=None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.child_add(a)
        return out.getvalue()

    def test_with_a_session_the_registry_is_written_now(self):
        out = self.add('sess-a')
        self.register.assert_called_once()
        self.assertIn('登録簿: 書いた', out)

    def test_without_a_session_nothing_to_register(self):
        self.add(None)
        self.register.assert_not_called()


if __name__ == '__main__':
    unittest.main()
