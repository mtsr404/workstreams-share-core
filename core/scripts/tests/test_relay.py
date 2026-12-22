"""coord.py relay のテスト。本人の答えは要約せずに書いたままの文で担当へ届ける"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# 試しの実行環境: 受信箱のメッセージの id は m-<数>、返事は試しのコマンドを流す (本物の形は実行環境のアダプターのテスト)
FAKE_RUNTIME = '''
def pattern(key):
    return r'm-\\d+' if key == 'message_id' else None
import subprocess
def reply(cfg, msg_id, body, sender=None, timeout=60):
    r = subprocess.run(['fake-reply', msg_id, body])
    return r.returncode == 0, r.stdout
'''


class RelayText(unittest.TestCase):
    def test_keeps_owner_words_and_separates_coordinator_note(self):
        # 本人の文は引用の形で原文のまま渡し、窓口の読みはその後ろの別の節に置く
        out = coord_common.relay_text('凡例の宿題', {'choices': ['コメント'], 'note': '色は 4 つで足りる\n目盛りは後で決める'}, '色の数だけ先に決めると読んだ')
        self.assertIn('> 色は 4 つで足りる\n> 目盛りは後で決める', out)
        self.assertLess(out.index('目盛りは後で'), out.index('【窓口の補足 (本人の言葉ではない)】'))

    def test_no_note_has_no_coordinator_section(self):
        self.assertNotIn('窓口の補足', coord_common.relay_text('凡例の色', {'choices': ['案 1']}, None))


class Relay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.answers = os.path.join(tmp.name, 'answers.json')
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-a', 'choices': ['案 1'], 'note': ''}], f)
        self.dash = tmp.name
        for name, value in (('ANSWERS', self.answers), ('STATE', self.state), ('DASH', tmp.name)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        c = mock.patch.object(coord, 'load_config', return_value={'children': {'child-a': 'session-a'}})
        c.start()
        self.addCleanup(c.stop)
        fl = FakeLayers(runtime={'impl': FAKE_RUNTIME})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def run_relay(self, item, code=0, child=None, about='work'):
        with open(self.state, 'w') as f:
            json.dump({'questions': [item], 'todo': []}, f)
        with mock.patch.object(coord, 'deliver', return_value=code) as d, \
                mock.patch.object(coord.subprocess, 'run', return_value=mock.Mock(returncode=code, stdout='', stderr='')) as run, \
                self.assertRaises(SystemExit) as cm, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            coord.relay(argparse.Namespace(idx=0, child=child, note=None, about=about))
        return cm.exception.code, d, run

    def relayed_at(self):
        with open(self.answers) as f:
            return json.load(f)[0].get('relayed_at')

    def test_goes_to_child_and_records(self):
        code, d, run = self.run_relay({'id': 'item-a', 'title': '凡例の色', 'child': 'child-a'})
        self.assertEqual(code, 0)
        self.assertEqual(d.call_args.args[0], 'child-a')
        self.assertTrue(self.relayed_at())

    def test_child_question_is_replied_to(self):
        _, d, run = self.run_relay({'id': 'item-a', 'title': '凡例の色', 'reply_to': 'm-7'})
        d.assert_not_called()
        self.assertEqual(run.call_args.args[0][:2], ['fake-reply', 'm-7'])

    def test_replied_answer_is_recorded_for_the_child_that_asked(self):
        """担当の欄が無くタスクの id だけのチケットも、質問を送った担当の決定として記録する"""
        with open(os.path.join(self.dash, 'events.jsonl'), 'w') as f:
            f.write(json.dumps({'op': 'add', 'kind': 'child_ask', 'key': 'msg:m-7', 'child': 'child-a'}) + '\n')
        self.run_relay({'id': 'item-a', 'title': '凡例の色', 'task': 'chore-a', 'reply_to': 'm-7'})
        with open(self.answers) as f:
            self.assertEqual(json.load(f)[0].get('relayed_to'), ['child-a'])

    def test_answer_to_a_finished_asker_is_sent_to_the_child(self):
        """別の PC の担当は答えを待つ間に終わる。返事の宛先が無ければ担当へ送り直す。ほかの失敗では二重に届きうるので送り直さない"""
        import coord_relay_cmd
        for detail, want in (('gone: no such seat', 1), ('timeout', 0)):
            with mock.patch.object(coord_relay_cmd.runtime, 'reply', return_value=(False, detail)), \
                    mock.patch.object(coord_relay_cmd.runtime, 'pattern', side_effect=lambda k: {'asker_gone': r'\bgone\b', 'message_id': r'm-\d+'}.get(k, r'(?!)')), \
                    mock.patch.object(coord, 'hold_if_gone', return_value=False), \
                    mock.patch.object(coord, 'deliver', return_value=0) as deliver, contextlib.redirect_stdout(io.StringIO()):
                code = coord_relay_cmd.carry({'reply_to': 'm-1'}, '答え', 0, 'child-a')
            self.assertEqual((deliver.call_count, code), (want, 0 if want else 1), detail)

    def test_child_name_in_reply_to_is_sent_not_replied(self):
        # --reply-to が担当の名前なら、受信箱のメッセージへの返事にはできないので、その担当へ新しく送る
        code, d, run = self.run_relay({'id': 'item-a', 'title': '凡例の色', 'child': 'child-a', 'reply_to': 'child-a'})
        self.assertEqual(code, 0)
        self.assertEqual(d.call_args.args[0], 'child-a')
        self.assertTrue(self.relayed_at())

    def test_failed_delivery_is_not_recorded(self):
        self.run_relay({'id': 'item-a', 'title': '凡例の色', 'child': 'child-a'}, code=1)
        self.assertIsNone(self.relayed_at())

    def test_unknown_child_stops(self):
        code, d, _ = self.run_relay({'id': 'item-a', 'title': '凡例の色', 'task': 'chore-a'})
        self.assertEqual(code, 1)
        d.assert_not_called()


    def test_relayed_answer_goes_to_each_childs_decision_ledger(self):
        # 宛先を 2 人にした答えは、2 人とも届け先になり、2 人の決定の記録に 1 行ずつ入る
        with open(self.state, 'w') as f:
            json.dump({'questions': [{'id': 'item-a', 'title': '凡例の色', 'child': 'child-a'}], 'todo': []}, f)
        with mock.patch.object(coord, 'load_config', return_value={'children': {'child-a': 'session-a', 'child-b': 'session-b'}}), \
                mock.patch.object(coord, 'deliver', return_value=0) as d, self.assertRaises(SystemExit), \
                contextlib.redirect_stdout(io.StringIO()):
            coord.relay(argparse.Namespace(idx=0, child=['child-a', 'child-b'], note=None, about='work'))
        self.assertEqual([c.args[0] for c in d.call_args_list], ['child-a', 'child-b'])
        rows = coord.coord_decisions.read_rows(self.dash)
        self.assertEqual(sorted(r['child'] for r in rows), ['child-a', 'child-b'])
        self.assertTrue(all(r['mark'] is None for r in rows))

    def test_failed_delivery_adds_no_decision(self):
        self.run_relay({'id': 'item-a', 'title': '凡例の色', 'child': 'child-a'}, code=1)
        self.assertEqual(coord.coord_decisions.read_rows(self.dash), [])

    def test_question_in_the_child_session_is_refused(self):
        code, _, _ = self.run_relay({'id': 'item-a', 'reply_choice': ['session-a', 'item-a']})
        self.assertEqual(code, 1)


class SendAnswer(unittest.TestCase):
    """send --answer で答えを届けたときも、relay と同じく届けた時刻と相手を答えの行に書く。
書かないと、届けた答えがまだ届いていない答えに数えられる"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.answers = os.path.join(tmp.name, 'answers.json')
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'item-a', 'choices': ['案 2'], 'note': '', 'at': '2015-03-17 10:00:01'}], f)
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-a', 'title': '凡例の色', 'child': 'child-a'}]}, f)
        for name, value in (('ANSWERS', self.answers), ('STATE', self.state), ('DASH', tmp.name)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        c = mock.patch.object(coord, 'load_config', return_value={'children': {'child-a': 'session-a'}, 'script_fixers': ['child-a']})
        c.start()
        self.addCleanup(c.stop)

    def send(self, answer, code=0):
        args = argparse.Namespace(child='child-a', text='本人は案 2 を選んだ。凡例を右に置いて進める', file=None, owner_words=None, about='other', design_approved=None,
                                  queue=False, now=False, point=None, points_of=None, not_merge=None, answer=answer)
        with mock.patch.object(coord, 'deliver', return_value=code) as d, self.assertRaises(SystemExit) as cm, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            coord.send(args)
        return cm.exception.code, d, err.getvalue()

    def row(self):
        with open(self.answers) as f:
            return json.load(f)[0]

    def test_marks_relayed_at_and_to(self):
        code, d, _ = self.send([0])
        self.assertEqual(code, 0)
        self.assertIn('d0-child-a', d.call_args.args[2])  # 送る文には、担当が決定の記録に書く番号の例も入る
        self.assertTrue(self.row()['relayed_at'])
        self.assertEqual(self.row()['relayed_to'], ['child-a'])
        with open(os.path.join(os.path.dirname(self.answers), 'decisions.json')) as f:
            self.assertEqual([r['child'] for r in json.load(f)], ['child-a'])

    def test_unknown_number_stops_before_sending(self):
        code, d, err = self.send([4])
        self.assertEqual(code, 1)
        d.assert_not_called()
        self.assertIn('answers[4] がない', err)

    def test_failed_delivery_is_not_marked(self):
        self.send([0], code=1)
        self.assertNotIn('relayed_at', self.row())


if __name__ == '__main__':
    unittest.main()
