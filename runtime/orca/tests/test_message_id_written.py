"""担当が文に書いた受信箱の id (pattern('message_id_written'))。Orca が付ける id は msg_ と 16 進の 12 字で、
子の最後の本文に書いてあれば窓口の返事待ちに数える (coord_child_msgs.waiting_coord)。msg_id のような語には当たらない"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template'))
import coord_child_msgs as cm  # noqa: E402
import runtime  # noqa: E402


class MessageIdWritten(unittest.TestCase):
    def test_issued_id_in_text(self):
        self.assertTrue(re.search(runtime.pattern('message_id_written'), '送った (msg_0123456789ab)'))
        self.assertTrue(cm.waiting_coord().search('msg_0123456789ab の答えを見てから進める'))

    def test_other_words_are_not_ids(self):
        for text in ('msg_id を書いた', 'msg_ABCDEF', 'msg_abc123'):
            self.assertIsNone(cm.waiting_coord().search(text), text)

    def test_wide_form_still_reads_whole_ids(self):
        self.assertTrue(re.fullmatch(runtime.pattern('message_id'), 'msg_ABCdef123'))


if __name__ == '__main__':
    unittest.main()
