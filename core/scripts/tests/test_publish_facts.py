"""todo publish でも、チケットに出る PR・行・担当の今の記録を窓口へ出す (チケットには足さない)。
窓口が本人へ「マージ済み」「CI 成功」と言い切る前に、担当の報告でなくコードホストの記録で確認できるようにする"""
import argparse
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
from test_publish import ItemCommands  # noqa: E402

FACTS = '今の記録: #7 はマージ済み (試し)'


class PublishShowsFacts(ItemCommands, unittest.TestCase):
    def publish_apart(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(coord, 'current_facts', return_value=FACTS) as facts, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            coord.todo_publish(argparse.Namespace(id='q1', at=None))
        return facts, out.getvalue(), err.getvalue()

    def test_publish_calls_current_facts(self):
        self.assertEqual(self.add(why='3/27 のあなたの「凡例が欲しい」から。今出す理由: #7 はマージした。棚の段階を 4 つにするかの説明')[0], 0)
        facts, _, _ = self.publish_apart()
        self.assertIn('#7', facts.call_args.args[0])  # チケットの文を渡す

    def test_facts_go_to_stderr_not_item(self):
        self.assertEqual(self.add()[0], 0)
        _, out, err = self.publish_apart()
        self.assertIn(FACTS, err)
        self.assertNotIn(FACTS, out)
        self.assertNotIn(FACTS, self.read()['todo'][0]['why'])  # 本人に見えるチケットには足さない


if __name__ == '__main__':
    unittest.main()
