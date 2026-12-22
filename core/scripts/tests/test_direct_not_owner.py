"""本人の書き込みでない文 (要約のコマンドだけ・窓口の頭書きで始まる文) を「本人が直接書いた」と窓口へ通知しない"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import agent  # noqa: E402
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402


class NotOwnerWriting(unittest.TestCase):
    def test_compaction_and_coordinator_header_are_not_reported(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sync_live, 'DASH', d), mock.patch.object(sync_live, 'DIRECT_NOTIFIED', os.path.join(d, 'n.json')), \
                mock.patch.object(sync_live, 'load_config', return_value={'children': {}}), mock.patch.object(agent, 'compact_command', return_value='/squash'), \
                mock.patch.object(sync_live, 'flush_direct'), mock.patch.object(sync_live, 'queue_direct') as q:
            cc.write_json_atomic(os.path.join(d, 'n.json'), {'child-a': 1})
            for at, text in ((2, '/squash'), (3, cc.COORD_HEADER + '続けてください'), (4, '/squash して色も直して'), (5, '窓口からの線を細く')):
                sync_live.notify_new_direct({'child-a': (text, at)})
            self.assertEqual([c.args[1].split('\n')[1] for c in q.call_args_list], ['/squash して色も直して', '窓口からの線を細く'])
            self.assertEqual(cc.read_json(os.path.join(d, 'n.json'), {}), {'child-a': 5})


if __name__ == '__main__':
    unittest.main()
