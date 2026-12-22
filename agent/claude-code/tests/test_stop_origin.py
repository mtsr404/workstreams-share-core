"""実行の取り消しの出どころを本人に聞くチケットを止める検査 (layers/agent/impl.py の stop_origin_errors) のテスト"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template'))
import layers  # noqa: E402
agent_impl = layers.impl('agent')  # stop_origin_errors は agent の impl が持つ


class StopOrigin(unittest.TestCase):
    """理由の書かれていない取り消しについて、誰が止めたかを本人に尋ねるチケットは止める。取り消しは割り込みでも起きるため"""

    def test_asking_the_owner_who_stopped_is_caught(self):
        for why in ('画像の書き出しが取り消されたが、理由が分からないので先に進めてよいか聞く',
                    '索引の作り直しが止められた。止めたのはあなたか教えて'):
            errs = agent_impl.stop_origin_errors({'why': why})
            self.assertTrue(errs and errs[0].startswith(agent_impl.STOP_ORIGIN_MARK), why)

    def test_ordinary_stops_pass(self):
        for why in ('リンタが警告を出して止まった。設定を直した', '試しの配置が止まったので構築し直した', 'あなたが「そこまで」と書いたので打ち切った'):
            self.assertEqual(agent_impl.stop_origin_errors({'why': why}), [], why)


if __name__ == '__main__':
    unittest.main()
