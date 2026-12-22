"""題か決めることに仕組みの語があるチケットで how が空なら、担当へ注意を返す (止めはしない)。
how が無いと、本人はどういう筋道で作るのかを読めないまま決めることになる"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, os.path.join(HERE, '..'))
import coord_common as cc  # noqa: E402
import coord_checkpoint  # noqa: E402
import coord_findings  # noqa: E402


class MechanismHow(unittest.TestCase):
    def test_mechanism_item_without_how_is_warned_not_blocked(self):
        item = {'id': 'item-a', 'kind': 'question', 'title': '棚の段階を数える方式', 'decide': '段階の高さで分ける形にするか'}
        e = cc.mechanism_how_errors(item)
        self.assertEqual(len(e), 1)
        self.assertIn('何を入れて・どう処理して・何が出るか', e[0])
        e = coord_findings.tag('mechanism_how_errors', e)
        self.assertEqual(cc.split_gate(e), ([], e))  # 止めない

    def test_how_written_or_not_a_mechanism_item_is_silent(self):
        self.assertEqual(cc.mechanism_how_errors({'title': '段階の数え方の設計', 'decide': '段階の高さで分けるか', 'how': '入れる: 棚の写真 / 処理: 段階の線を探す / 出る: 段階の数'}), [])
        self.assertEqual(cc.mechanism_how_errors({'title': '凡例の並び', 'decide': '段階の名前を上から並べるか'}), [])

    def test_child_draft_check_and_publish_run_it(self):
        # 担当の側 (coord_checkpoint の下書きの検査) も publish_errors を流し、how の無い仕組みのチケットに注意が出る
        item = {'id': 'item-a', 'kind': 'question', 'title': '棚の段階を数える方式', 'decide': '段階の高さで分ける形にするか'}
        self.assertTrue([e for e in coord_checkpoint.item_errors(cc, item) if '何を入れて・どう処理して・何が出るか' in e])
        import coord_item_checks  # todo publish は coord_item_checks.publish_errors で PUBLISH_ERRORS を流す
        self.assertIn('mechanism_how_errors', coord_item_checks.PUBLISH_ERRORS)
        with open(os.path.join(HERE, '..', 'coord-template', 'coord_todo_cmd.py'), encoding='utf-8') as f:
            self.assertIn('coord_item_checks.publish_errors(drafts[i]', f.read())


if __name__ == '__main__':
    unittest.main()
