"""窓口が本人の言葉を担当へ渡すとき、補足 (note) が原文から外れていたら送る前に止める (coord_common.note_fidelity_errors)。
判定役の答えのうち、引用が補足か原文に実在するものだけを数える。補足が向きを逆にしたり指示を落としたりすると、担当は本人の意図と違う作業を進めるため。
coord.py send --owner-words と relay --note がこの判定を通り、理由 (--note-checked) を付ければ送る"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TEMPLATE)
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402

OWNER = '凡例は右に置く。地図の縮尺はそのままでよい。'
NOTE = '- 凡例を左へ寄せる\n- 縮尺も合わせて直す'


def fake(problems, intent='凡例を右に置き、縮尺は触らない'):
    calls = []

    def run(prompt):
        calls.append(prompt)
        return '```json\n' + json.dumps({'owner_intent': intent, 'problems': problems}, ensure_ascii=False) + '\n```'
    run.calls = calls
    return run


class NoteFidelity(unittest.TestCase):
    def test_reversed_note_is_refused_with_the_quotes_and_the_way_out(self):
        run = fake([{'kind': '逆', 'note_quote': '凡例を左へ寄せる', 'owner_quote': '凡例は右に置く',
                     'why': '置く向きが逆になった'}])
        errs = cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=run)
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith(cc.NOTE_CHECK_MARK))
        for s in ('逆', '左へ寄せる', '置く向きが逆になった', '凡例を右に置き、縮尺は触らない', '--note-checked'):
            self.assertIn(s, errs[0])
        self.assertIn(OWNER, run.calls[0])
        self.assertIn(NOTE, run.calls[0])

    def test_quote_not_in_the_note_is_not_counted(self):
        run = fake([{'kind': '足し', 'note_quote': '凡例の色を全部替える', 'owner_quote': '', 'why': 'x'}])
        self.assertEqual(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=run), [])

    def test_dropped_part_is_counted_by_the_owner_quote(self):
        run = fake([{'kind': '落とし', 'note_quote': '', 'owner_quote': '縮尺はそのままでよい', 'why': '触らない指示が無い'}])
        self.assertEqual(len(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=run)), 1)
        run = fake([{'kind': '落とし', 'note_quote': '', 'owner_quote': '地図ごと消す', 'why': 'x'}])
        self.assertEqual(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=run), [])

    def test_spacing_differences_in_the_quote_still_count(self):
        run = fake([{'kind': '逆', 'note_quote': '凡例を左へ  寄せる', 'owner_quote': '', 'why': 'x'}])
        self.assertEqual(len(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=run)), 1)

    def test_no_problems_disabled_empty_note_and_failures_do_not_refuse(self):
        self.assertEqual(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=fake([])), [])
        never = fake([{'kind': '足し', 'note_quote': '凡例を左へ', 'owner_quote': '', 'why': 'x'}])
        self.assertEqual(cc.note_fidelity_errors(OWNER, NOTE, enabled=False, run=never), [])
        self.assertEqual(cc.note_fidelity_errors(OWNER, '  ', enabled=True, run=never), [])
        self.assertEqual(never.calls, [])

        def broken(prompt):
            raise RuntimeError('timeout')
        self.assertEqual(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=broken), [])
        self.assertEqual(cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=lambda p: 'JSON でない'), [])

    def test_added_work_is_read_together_with_the_note(self):
        run = fake([{'kind': '足し', 'note_quote': '縮尺の表も作る', 'owner_quote': '', 'why': 'x'}])
        self.assertEqual(len(cc.note_fidelity_errors(OWNER, NOTE, added='縮尺の表も作る (窓口の判断)', enabled=True, run=run)), 1)
        self.assertIn('縮尺の表も作る (窓口の判断)', run.calls[0])

    def test_prompt_uses_the_stronger_model_and_tells_the_project_rules(self):
        self.assertEqual(cc.NOTE_CHECK_MODEL, 'strong')
        rule = '変更は試しのブランチへ出し、まとめての取り込みは週に 1 回'
        with FakeLayers():
            plain = cc.note_check_prompt()
        for s in ('ひと続き', '置き換え', '向き先'):
            self.assertIn(s, plain)
        self.assertNotIn('の決まりに沿った補い', plain)
        with FakeLayers(personal={'layer.json': {'note_check_together_words': '「続きの話の例」'}}):
            self.assertIn('「続きの話の例」', cc.note_check_prompt())  # ひと続きの話の言い方の例はレイヤーの値
        with FakeLayers(project={'layer.json': {'note_check_house_rules': rule}}):
            self.assertIn(f'このプロジェクトの決まりに沿った補いも挙げない: {rule}。', cc.note_check_prompt())
            run = fake([])
            cc.note_fidelity_errors(OWNER, NOTE, enabled=True, run=run)
        self.assertIn(rule, run.calls[0])  # 判定役に渡す文に、プロジェクトの決まりが入る


REVERSED = [{'kind': '逆', 'note_quote': '凡例を左へ寄せる', 'owner_quote': '凡例は右に置く', 'why': '向きが逆'}]


class SendAndRelayCheckTheNote(unittest.TestCase):
    """送りの入口 2 つ (send の --owner-words・relay の --note) で判定を掛ける。外れていれば止め、--note-checked の理由があれば通す。止めた回も通した回も記録の欄に 1 行ずつ残す"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        self.answers = os.path.join(tmp.name, 'answers.json')
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-j', 'choices': ['右に置く'], 'note': '縮尺は触らない', 'at': '2015-03-16 10:00:04'}], f, ensure_ascii=False)
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-j', 'title': '凡例の位置', 'child': 'kid-j'}]}, f, ensure_ascii=False)
        for name, value in (('ANSWERS', self.answers), ('STATE', self.state), ('DASH', tmp.name)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        c = mock.patch.object(coord, 'load_config', return_value={'children': {'kid-j': 'sess-j'}, 'runtime_cli': 'rt', 'script_fixers': ['kid-j'], 'note_check': True})
        c.start()
        self.addCleanup(c.stop)

    def judge(self, problems):
        return mock.patch.object(coord.coord_common, 'run_reading', return_value=json.dumps({'owner_intent': 'i', 'problems': problems}, ensure_ascii=False))

    def call(self, fn, args):
        with mock.patch.object(coord, 'deliver', return_value=0) as d, mock.patch.object(coord, 'reply_to_child', return_value=0), \
                self.assertRaises(SystemExit) as cm, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            fn(args)
        return cm.exception.code, d, err.getvalue()

    def send_args(self, **kw):
        base = dict(child='kid-j', text=NOTE, file=None, owner_words=OWNER, added=None, about='other', design_approved=None, queue=False, now=False,
                    point=None, points_of=None, not_merge=None, answer=None, area=None, off_area=None, re=None, note_checked=None)
        return argparse.Namespace(**{**base, **kw})

    def rows(self):
        path = os.path.join(self.dash, coord.NOTE_CHECKS)
        if not os.path.exists(path):
            return []
        with open(path, encoding='utf-8') as f:
            return [json.loads(x) for x in f]

    def test_send_with_a_reversed_note_is_not_delivered(self):
        with self.judge(REVERSED):
            code, d, err = self.call(coord.send, self.send_args())
        self.assertEqual(code, 1)
        d.assert_not_called()
        self.assertIn(cc.NOTE_CHECK_MARK, err)
        self.assertEqual([r['result'] for r in self.rows()], ['blocked'])

    def test_send_with_a_faithful_note_or_a_reason_is_delivered(self):
        with self.judge([]):
            code, d, _ = self.call(coord.send, self.send_args())
        self.assertEqual(code, 0)
        d.assert_called_once()
        self.assertEqual(self.rows(), [])
        with self.judge(REVERSED) as j:
            code, d, _ = self.call(coord.send, self.send_args(note_checked='右寄せは地図の右端の意味だと本人に聞き直した'))
        self.assertEqual(code, 0)
        j.assert_not_called()
        self.assertEqual([r['result'] for r in self.rows()], ['override'])

    def test_send_without_owner_words_is_not_judged(self):
        with self.judge(REVERSED) as j:
            code, _, _ = self.call(coord.send, self.send_args(owner_words=None))
        self.assertEqual(code, 0)
        j.assert_not_called()

    def test_relay_note_is_judged_against_the_answer(self):
        args = argparse.Namespace(idx=0, child=None, note=NOTE, added=None, re=None, note_checked=None)
        with self.judge(REVERSED) as j:
            code, d, _ = self.call(coord.relay, args)
        self.assertEqual(code, 1)
        d.assert_not_called()
        prompt = j.call_args.args[0]
        self.assertIn('縮尺は触らない', prompt)
        self.assertIn('右に置く', prompt)
        args.note = None
        with self.judge(REVERSED) as j:
            code, d, _ = self.call(coord.relay, args)
        self.assertEqual(code, 0)
        j.assert_not_called()

    def test_off_in_config_does_not_judge(self):
        with mock.patch.object(coord, 'load_config', return_value={'children': {'kid-j': 'sess-j'}, 'runtime_cli': 'rt', 'script_fixers': ['kid-j']}), self.judge(REVERSED) as j:
            code, _, _ = self.call(coord.send, self.send_args())
        self.assertEqual(code, 0)
        j.assert_not_called()


if __name__ == '__main__':
    unittest.main()
