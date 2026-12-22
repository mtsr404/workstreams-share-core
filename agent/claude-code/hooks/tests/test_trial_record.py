"""試しのフックの記録 (_hook が 1 回ごとに止め方とかかった時間を coord_trials へ渡す)"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _base import TEMPLATE  # noqa: E402,F401  コアを読める道を足す

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import _hook  # noqa: E402
import coord_trials  # noqa: E402


class TrialRecord(unittest.TestCase):
    def setUp(self):
        _hook._FIRED.clear()
        self.addCleanup(_hook._FIRED.clear)

    def test_decision_of_each_answer(self):
        self.assertEqual(_hook._decision({'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'だめ'}}), ('deny', 'だめ'))
        self.assertEqual(_hook._decision({'decision': 'block', 'reason': '続ける'}), ('block', '続ける'))
        self.assertEqual(_hook._decision({'hookSpecificOutput': {'additionalContext': '添える'}}), ('context', '添える'))
        self.assertEqual(_hook._decision({}), (None, ''))

    def test_run_is_recorded_with_the_last_answer(self):
        with mock.patch('builtins.print'):
            _hook.block('続ける件がある')
        with mock.patch.object(coord_trials, 'record_hook') as rec, mock.patch.object(coord_trials, 'tracked', return_value=True), \
                mock.patch.object(sys, 'argv', ['/x/coord-queue-stop.py']):
            _hook._record_run()
        name, decision, ms, sample = rec.call_args.args
        self.assertEqual((name, decision, sample), ('coord-queue-stop', 'block', '続ける件がある'))
        self.assertIsInstance(ms, int)

    def test_overdue_hook_adds_text_instead_of_stopping(self):
        with mock.patch.object(coord_trials, 'overdue', return_value=True), mock.patch.object(sys, 'argv', ['/x/coord-no-ask-ui.py']):
            denied = _hook._eased({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': 'だめ'}})
            stopped = _hook._eased({'decision': 'block', 'reason': '続ける'})
        self.assertEqual(_hook._decision(denied)[0], 'context')
        self.assertIn('だめ', denied['hookSpecificOutput']['additionalContext'])
        self.assertEqual(_hook._decision(stopped), ('context', '(試しの期限を過ぎて答え待ちのため止めない) 続ける'))
        with mock.patch.object(coord_trials, 'overdue', return_value=False):
            self.assertEqual(_hook._eased({'decision': 'block', 'reason': 'x'}), {'decision': 'block', 'reason': 'x'})

    def test_quiet_run_is_recorded_as_none(self):
        with mock.patch.object(coord_trials, 'record_hook') as rec, mock.patch.object(coord_trials, 'tracked', return_value=True), \
                mock.patch.object(sys, 'argv', ['/x/coord-no-ask-ui.py']):
            _hook._record_run()
        self.assertEqual(rec.call_args.args[1], None)


if __name__ == '__main__':
    unittest.main()
