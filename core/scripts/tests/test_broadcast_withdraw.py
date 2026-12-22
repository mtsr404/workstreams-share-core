"""broadcast で配った決まりの一覧と取り下げ (coord.py broadcast --list / --withdraw)"""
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

RULES = [{'id': 'rule-a', 'text': '\n余白は 8px にそろえる\n2 行目', 'at': '2015-03-28 09:00', 'targets': ['kid-a', 'kid-b'], 'delivered': ['kid-a']},
         {'id': 'rule-b', 'text': '別の決まり', 'at': '2015-03-28 10:00', 'targets': ['kid-b'], 'delivered': []}]


class Withdraw(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'state.json')
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'pending_rules': RULES}, f)

    def cli(self, *args):
        out = io.StringIO()
        with mock.patch.object(coord, 'STATE', self.path), mock.patch.object(coord, 'DASH', os.path.dirname(self.path)), \
                mock.patch.object(sys, 'argv', ['coord.py', 'broadcast', *args]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.main()
                code = 0
            except SystemExit as e:
                code = e.code or 0
        with open(self.path, encoding='utf-8') as f:
            return code, out.getvalue() + (code if isinstance(code, str) else ''), json.load(f)

    def test_withdrawn_rule_is_not_attached_and_keeps_who_got_it(self):
        code, out, state = self.cli('--withdraw', 'rule-a', '--why', '14px に決め直した')
        self.assertEqual(code, 0, out)
        self.assertEqual([r['id'] for r in coord.coord_common.pending_rules_for(state, 'kid-b')], ['rule-b'])
        done, = state['rules_done']
        self.assertEqual((done['withdrawn'], done['targets'], done['delivered'], bool(done['closed_at'])), ('14px に決め直した', ['kid-a', 'kid-b'], ['kid-a'], True))
        self.assertIn('kid-a', out)  # もう届いた担当には訂正が要る
        self.assertNotIn('kid-b', out)

    def test_no_reason_or_unknown_id_changes_nothing(self):
        for args, why in ((('--withdraw', 'rule-a'), '--why'), (('--withdraw', 'rule-x', '--why', '古い'), 'rule-b')):
            code, out, state = self.cli(*args)
            self.assertNotEqual(code, 0)
            self.assertIn(why, out)
            self.assertEqual((state['pending_rules'], state.get('rules_done')), (RULES, None))

    def test_list_shows_who_is_left(self):
        code, out, state = self.cli('--list')
        self.assertEqual((code, state['pending_rules']), (0, RULES))
        self.assertIn('rule-a  2015-03-28 09:00  まだ 1 人 / 2 人 (kid-b)\n  余白は 8px にそろえる', out)


if __name__ == '__main__':
    unittest.main()
