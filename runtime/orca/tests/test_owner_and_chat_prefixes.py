"""Orca が担当の会話に入れる文のうち、本人の発言の集め (コアの coord_owner_words) と窓口とのやりとり (coord_chat) で外す・区切る頭。
集めは届けた連絡の罫線・再起動の通知・続きの依頼・受信箱の通知の行を外し、やりとりは届けた連絡・受信箱の通知・再起動の通知で区切る"""
import os
import sys
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_chat  # noqa: E402
import coord_owner_words as ow  # noqa: E402


class OwnerWords(unittest.TestCase):
    def test_orca_lines_are_not_owner_words(self):
        for text in ('──── From: coord-main (status) ────', 'Orca restarted the session', 'Continue where you left off.',
                     'You have 3 orchestration messages'):
            self.assertTrue(ow.not_owner().match(text), text)

    def test_owner_like_lines_stay(self):
        for text in ('進んでいない作業はある?', 'You have to check this'):
            self.assertIsNone(ow.not_owner().match(text), text)


class Chat(unittest.TestCase):
    def test_orca_lines_split_the_replies(self):
        for text in ('──── From: coord-main', 'You have 2 orchestration messages', 'Orca restarted'):
            self.assertEqual(coord_chat.incoming_kind(text), 'other', text)
        self.assertIsNone(coord_chat.incoming_kind('Continue where you left off'))
        self.assertEqual(coord_chat.incoming_kind('この画面どうなった?'), 'owner')


if __name__ == '__main__':
    unittest.main()
