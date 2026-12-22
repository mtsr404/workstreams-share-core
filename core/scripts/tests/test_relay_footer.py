"""本人の答えを担当へ渡すとき、担当の質問への返事 (reply) で渡す道にも、決定の id と記録の付け方を添える。
返事の道に添えないと、担当が記録を付けずに決定がたまる"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402


class RelayFooter(unittest.TestCase):
    def carry(self, reply_to):
        sent = {}
        with mock.patch.object(coord.coord_common, 'is_message_id', side_effect=lambda v: str(v).startswith('msg_')), \
                mock.patch.object(coord, 'load_config', return_value={'children': {'kid-a': 'sess-a'}}), \
                mock.patch.object(coord, 'hold_if_gone', return_value=False), \
                mock.patch.object(coord, 'reply_to_child', side_effect=lambda mid, text: sent.update(reply=text) or 0), \
                mock.patch.object(coord, 'deliver', side_effect=lambda child, s, text, q, **kw: sent.update(send=text) or 0):
            self.assertEqual(coord.carry({'reply_to': reply_to}, '答えの文', 41, 'kid-a'), 0)
        return sent

    def test_reply_carries_the_decision_id(self):
        sent = self.carry('msg_abc123')
        self.assertIn('答えの文', sent['reply'])
        self.assertIn(coord.coord_decisions.row_id(41, 'kid-a'), sent['reply'])
        self.assertIn('mark', sent['reply'])

    def test_send_still_carries_it_once(self):
        sent = self.carry('kid-a')
        self.assertEqual(sent['send'].count(coord.coord_decisions.row_id(41, 'kid-a')), 2)  # 見出しと mark の例の 2 か所


if __name__ == '__main__':
    unittest.main()
