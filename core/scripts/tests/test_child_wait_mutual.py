"""担当どうしの片側だけの待ち (互いの待ち) を見回りが拾うテスト (通知するだけで止めない)。
担当 A のカードが担当 B の名前と待つ言い方を同じ文に持つのに、B のカードに A の名前も、その文の PR の番号も無ければ拾う。
B が待たれていることを知らないと、A は待ち続け、B は別の作業を続ける"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402


def st(a_now, b_now):
    return {'children': [{'key': 'child-a', 'stage': '確認中', 'now': a_now},
                         {'key': 'child-b', 'stage': '実装', 'now': b_now}]}


class ChildWaitMutual(unittest.TestCase):
    def test_unacknowledged_wait_is_found(self):
        rows = cc.card_waits_on_child_without_mention(st('#417 の数え直し (child-b) が届いたら表を閉じる', '#418 の見直し'))
        self.assertTrue(rows and rows[0].startswith('child-a') and '#417' in rows[0])

    def test_acknowledged_by_pr_passes(self):
        self.assertEqual(cc.card_waits_on_child_without_mention(st('#417 の結果 (child-b) が来たら続ける', '#417 を数え直している')), [])

    def test_acknowledged_by_name_passes(self):
        self.assertEqual(cc.card_waits_on_child_without_mention(st('child-b の表を待って閉じる', 'child-a に表を返す')), [])

    def test_queue_turn_wait_passes(self):
        # 順番待ちで前の担当を名指ししても、番を回すのは窓口 (前の担当は知らなくてよい)
        self.assertEqual(cc.card_waits_on_child_without_mention(st('待ち: 通しの検査の番 (child-b の次)', '#418')), [])
        self.assertTrue(cc.card_waits_on_child_without_mention(st('待ち: child-b の側の直し', '#418')))

    def test_queue_turn_wait_extra_from_layer(self):
        a = '検査の順番待ち: #417 の通しの検査 (child-b が済んでから)'
        self.assertTrue(cc.card_waits_on_child_without_mention(st(a, '#418')))
        with mock.patch.object(cc.layers, 'value', side_effect=lambda k: '通しの検査[^。]{0,20}番|順番待ち' if k == 'queue_turn_wait_extra' else None):
            self.assertEqual(cc.card_waits_on_child_without_mention(st(a, '#418')), [])

    def test_no_wait_word_passes(self):
        self.assertEqual(cc.card_waits_on_child_without_mention(st('child-b の表で確認終えた', '#418')), [])

    def test_closed_card_passes(self):
        s = st('child-b の表を待つ', '#418')
        s['children'][0]['now'] = ''
        s['children'][0]['stage'] = '閉じた: child-b の表を待つ'
        self.assertEqual(cc.card_waits_on_child_without_mention(s), [])

    def test_in_patrol(self):
        heads = [h for h, _ in cc.patrol_findings(st('#417 の結果 (child-b) を待つ', '#418'), [], [], [], 1_428_000_000)]
        self.assertTrue(any('互いの待ち' in h for h in heads))
        rows = dict(cc.patrol_findings(st('#417 の結果 (child-b) を待つ', '#418'), [], [], [], 1_428_000_000))
        self.assertTrue(any(r.startswith('child-a') for h, rs in rows.items() if '互いの待ち' in h for r in rs))


if __name__ == '__main__':
    unittest.main()
