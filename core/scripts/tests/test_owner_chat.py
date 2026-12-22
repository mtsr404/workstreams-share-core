"""decisions add: 本人が会話で決めたことを、時刻と引用を付けて決定のタスクにする。
担当を付ければ担当の決定 (扱いの記録の無い決定) になり、--ask なら本人への質問の一覧に時刻つきで入ることを確認する"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402
import coord_decisions as cd  # noqa: E402

# 会話の記録の形 (実行環境とエージェントが入れる文・記録の保存先のコピー) を読む試しは、エージェントのアダプターのテストに置く


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        self.state = os.path.join(tmp.name, 'state.json')
        self.answers = os.path.join(tmp.name, 'answers.json')
        self.config = os.path.join(tmp.name, 'config.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'questions': [{'id': 'q-legend', 'child': 'helper-a', 'title': '凡例のフォルダ'}], 'ledger': {}}, f)
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'q-legend', 'choices': ['凡例を左に置く'], 'at': '2015-03-17 08:00:01'},
                       {'question_id': 'q-scale', 'choices': ['一日おき'], 'at': '2015-03-17 08:00:02'}], f)
        with open(self.config, 'w') as f:
            json.dump({'children': {'helper-a': 's-a', 'helper-b': 's-b'}, 'auditor': 'rev-a'}, f)
        for name, value in (('STATE', self.state), ('ANSWERS', self.answers), ('DASH', self.dash), ('CONFIG', self.config)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'load_config', return_value={'children': {'helper-a': 's-a', 'helper-b': 's-b'}})
        p.start()
        self.addCleanup(p.stop)

    def call(self, fn, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                fn(argparse.Namespace(**kw))
            except SystemExit as e:
                return e.code, out.getvalue() + err.getvalue()
        return 0, out.getvalue()


class DecisionsAdd(Fixture):
    def test_chat_decision_becomes_a_row_of_the_child(self):
        code, _ = self.call(coord.decisions_add, chat_at='2015-03-17 09:40', quote='目盛りは 5 刻みにそろえる', child=['helper-b'], ask=False)
        self.assertEqual(code, 0)
        row = cd.read_rows(self.dash)[0]
        self.assertEqual((row['id'], row['child'], row['chat_at'], row['mark']), ('c201503170940-helper-b', 'helper-b', '2015-03-17 09:40', None))
        # 扱いの記録 (mark) が空の決定は、承認の検査でも閉じるときの検査でもまだ済んでいない決定として数える

    def test_ask_goes_to_owner_asks_with_the_time(self):
        code, _ = self.call(coord.decisions_add, chat_at='2015-03-17 09:46', quote='前の週の表でも同じ崩れが出ていた', child=None, ask=True)
        self.assertEqual(code, 0)
        with open(self.state) as f:
            asks = json.load(f)['ledger']['owner_asks']
        self.assertEqual(asks[0]['chat_at'], '2015-03-17 09:46')


if __name__ == '__main__':
    unittest.main()
