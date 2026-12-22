"""ledger set --minutes: タスクの出どころ (from) に議事録のコピーの場所を足す・差し替える。from のほかの文は変えず、前後が引けない場所は書かない"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_ledger_cmd as lcmd  # noqa: E402
import coord_origin_context as oc  # noqa: E402

FLOW = [{'at': '0:10:00', 'who': '甲さん', 'text': 'x', 'focus': True}]


class Minutes(unittest.TestCase):
    def run_with(self, fr, path, flow=FLOW, url='https://docs.example.com/d/sample-minutes-doc-0001/edit'):
        seen = []

        def excerpt(new, config):
            seen.append(new)
            return (flow, '文字起こし', None) if flow else (None, None, '同じ時刻の行がありません。')
        with mock.patch.object(oc, 'meeting_excerpt', excerpt), mock.patch.object(oc, 'header_url', lambda new, config: url), \
                mock.patch.object(lcmd.coord_common, 'load_config', lambda: {}):
            return lcmd.with_minutes(fr, path), seen

    def test_path_is_added_and_the_rest_is_kept(self):
        fr = '会議 3/4 訪問の議事録 0:10:00 (甲さん『やりたい』)'
        new, seen = self.run_with(fr, 'wt-a/.scratch/mtg.txt')
        self.assertEqual(new, fr + ' (議事録のコピー: wt-a/.scratch/mtg.txt)')
        self.assertEqual(seen, [new])

    def test_old_path_is_replaced_only(self):
        new, _ = self.run_with('会議 3/4 0:10:00 (wt-a/old.md) 甲さん『やりたい』', 'wt-b/.scratch/new.txt')
        self.assertEqual(new, '会議 3/4 0:10:00 (wt-b/.scratch/new.txt) 甲さん『やりたい』')

    def test_not_written_when_the_excerpt_cannot_be_read(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr') as err:
            self.run_with('会議 3/4 0:10:00', 'wt-a/mtg.txt', flow=None)
        self.assertIn('同じ時刻の行がありません', ''.join(c.args[0] for c in err.write.call_args_list))

    def test_copy_without_the_minutes_url_is_refused(self):
        """コピーの頭に元の議事録の URL が無ければ書かない (カードのラベルから元の議事録を開けない)"""
        with self.assertRaises(SystemExit), mock.patch('sys.stderr') as err:
            self.run_with('会議 3/4 0:10:00', 'wt-a/mtg.txt', url=None)
        self.assertIn('出典', ''.join(c.args[0] for c in err.write.call_args_list))

    def test_odd_path_is_refused(self):
        with self.assertRaises(SystemExit), mock.patch('sys.stderr'):
            self.run_with('会議 3/4 0:10:00', 'mtg.pdf')


if __name__ == '__main__':
    unittest.main()
