"""担当の止まる前の判断 (coord_turn_rules.child_stop) で、本人の一覧にある担当のチケットへ本人がコメントだけを書いた (選択肢を選んでいない) ときは
まだ答えが出ていないので止まってよく、選択肢を選んだら答えが出たので待ち先の無い止まり方として止める。
試しのアダプターは tests/test_child_stop_and_ask_ui.py と同じもの (一般の形の行をそのまま JSON にした記録)"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_child_stop_and_ask_ui import T0, Base, say  # noqa: E402
import shutil  # noqa: E402

import coord_turn_rules as rules  # noqa: E402

TEMPLATE = os.path.join(HERE, '..', 'coord-template')


class OwnerCommentOnOwnItem(Base):
    def setUp(self):
        super().setUp()
        self.coord = os.path.join(self.dir, 'coord')
        os.makedirs(os.path.join(self.coord, 'dashboard'))
        shutil.copy(os.path.join(TEMPLATE, 'coord_wake.py'), self.coord)
        self.state = {'children': [{'key': 'kid-q', 'stage': '凡例の見本づくり'}], 'todo': [], 'todo_drafts': []}

    def decide(self, answers):
        path = os.path.join(self.coord, 't.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(say(T0, '見本の色の案を窓口へ送りました。'))
        return rules.child_stop(self.coord, 'kid-q', path, state=self.state, answers=answers)

    def test_comment_only_still_lets_it_stop_and_a_choice_is_an_answer(self):
        self.state['todo'] = [{'id': 'item-q', 'child': 'kid-q', 'revised_at': '2015-01-08 10:10'}]
        self.assertIsNone(self.decide([{'question_id': 'item-q', 'at': '2015-01-08 10:25', 'choices': [], 'note': '色数を減らして'}]))
        self.assertIsNotNone(self.decide([{'question_id': 'item-q', 'at': '2015-01-08 10:25', 'choices': ['案 2'], 'note': ''}]))


if __name__ == '__main__':
    unittest.main()
