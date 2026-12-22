"""担当の様子の突き合わせ (coord_common.audit_findings) のテスト: カード・最後の発言・手の止まりと、一覧・点検を比べ、
本人に見えないまま本人を待っている担当や、カードと動きの食い違う担当を拾う"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402

NOW = 2_000_000.0
STOPPED_MS = (NOW - 150 * 60) * 1000  # 手が止まって 2 時間半


def card(key='child-a', phase='human_waiting', stage='あなたの承認を待っている', **kw):
    return {'key': key, 'phase': phase, 'stage': stage, **kw}


class AuditFindings(unittest.TestCase):
    def find(self, children, live=None, todo=None, checks=None):
        state = {'children': children, 'todo': todo or [], 'scheduled_checks': checks or []}
        return coord_common.audit_findings(state, live or {}, NOW)

    def test_owner_waiting_card_without_item_is_found(self):
        # カードは本人の答えを待つと書くのに、本人の一覧にその担当のチケットが無い
        self.assertEqual(self.find([card(stage='待ち: 色の案へのあなたの回答')])[0][0], 'child-a')

    def test_listed_child_is_quiet(self):
        self.assertEqual(self.find([card()], todo=[{'child': 'child-a'}]), [])

    def test_child_in_open_check_is_quiet(self):
        self.assertEqual(self.find([card()], checks=[{'id': 'chk-a', 'what': 'child-a の表を確認する'}]), [])

    def test_done_check_does_not_cover_child(self):
        self.assertEqual(len(self.find([card()], checks=[{'id': 'chk-a', 'what': 'child-a', 'done': True}])), 1)

    def test_waiting_for_someone_else_is_quiet(self):
        self.assertEqual(self.find([card(stage='待ち (#512 のビルドが通るまで)')]), [])

    def test_owner_word_in_unrelated_sentence_is_quiet(self):
        # 次の手に本人の語があっても、待ちの語から離れていれば本人待ちと読まない
        self.assertEqual(self.find([card(stage='待ち (#512 のビルドが通るまで)', next='通ったら配る順をあなたに尋ねる')]), [])

    def test_done_card_is_quiet_unless_working(self):
        self.assertEqual(self.find([card(phase='done')]), [])
        out = self.find([card(phase='done')], live={'child-a': {'working': True}})
        self.assertIn('カードは完了なのに動いている', out[0][1])

    def test_last_text_waiting_is_found_when_idle(self):
        c = card(phase='working', stage='着手')
        self.assertEqual(len(self.find([c], live={'child-a': {'last_text': '凡例の色の決定をお願いします'}})), 1)
        self.assertEqual(self.find([c], live={'child-a': {'working': True, 'last_text': '凡例の色の決定をお願いします'}}), [])

    def test_idle_working_card_is_found_after_two_hours(self):
        c = card(phase='working', stage='着手')
        self.assertIn('2 時間以上手が止まっている', self.find([c], live={'child-a': {'last_at_ms': STOPPED_MS, 'last_text': 'x'}})[0][1])
        self.assertEqual(self.find([c], live={'child-a': {'last_at_ms': (NOW - 300) * 1000, 'last_text': 'x'}}), [])


class AnswerStats(unittest.TestCase):
    def test_counts_only_answers_with_note(self):
        rows = [{'note': 'a'}, {'note': 'b'}, {'note': '  '}, {}]
        self.assertEqual(coord_common.answer_stats(rows)['all'], (2, 4))

    def test_recent_is_last_fifty(self):
        rows = [{}] * 5 + [{'note': 'x'}] * 3 + [{}] * 47
        st = coord_common.answer_stats(rows)
        self.assertEqual((st['all'], st['recent']), ((3, 55), (3, 50)))


if __name__ == '__main__':
    unittest.main()
