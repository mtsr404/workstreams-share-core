"""決まった形の本人の答えを、窓口のスクリプトが担当へ渡す仕組みのテスト"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord  # noqa: E402
import coord_common as cc  # noqa: E402

CHILDREN = {'child-a': 'sess-a'}
ITEM = {'id': 'item-c', 'kind': 'question', 'title': '表に合計の行を入れるか', 'decide': '月ごとの表の最後に合計の行を入れるか', 'how': '答えを担当に渡し、担当が表の作りを決める',
        'child': 'child-a', 'work_stage': '設計'}
ANSWER = {'question_id': 'item-c', 'choices': ['B 入れる (推奨)'], 'note': '', 'at': '2015-03-17 10:00:01', 'processed_at': None}


class Eligibility(unittest.TestCase):
    def child(self, item=None, answer=None, moments=()):
        return cc.auto_relay_child(dict(ITEM, **(item or {})), dict(ANSWER, **(answer or {})), CHILDREN, list(moments))

    def test_choice_only_answer_with_child_and_how(self):
        self.assertEqual(self.child(), 'child-a')

    def test_comments_are_carried_too(self):
        """本人のコメントもスクリプトが渡す。ただし内容が空のコメントは渡さない"""
        self.assertEqual(self.child(answer={'note': '凡例の色はいくつ？'}), 'child-a')
        self.assertEqual(self.child(answer={'choices': ['コメント'], 'note': 'x'}), 'child-a')
        self.assertEqual(self.child(answer={'choices': [], 'note': 'x'}), 'child-a')
        self.assertIsNone(self.child(answer={'choices': []}))
        self.assertIsNone(self.child(answer={'choices': ['コメント'], 'note': '  '}))

    def test_comment_rules_for_items_stay(self):
        # コメントであっても、次のチケットはスクリプトでなく窓口が渡す: 承認で止める検査に当たるチケット・外へ送る文・action・担当の決まっていないチケット
        self.assertIsNone(self.child(answer={'note': 'x'}, moments=['配布の前']))
        self.assertIsNone(self.child(item={'kind': 'action'}, answer={'note': 'x'}))
        self.assertIsNone(self.child(item={'child': None}, answer={'note': 'x'}))

    def test_items_without_how_are_carried_with_a_default_line(self):
        """how の無いチケットも渡す"""
        self.assertEqual(self.child(item={'how': ''}), 'child-a')
        self.assertIn('担当がチケットの説明どおり決める', cc.auto_relay_note(dict(ITEM, how='')))

    def test_outgoing_text_items_stay(self):
        """人に送る文を承認するチケットは、窓口が自分で渡す"""
        self.assertIsNone(self.child(item={'acts': [{'kind': 'copy', 'label': '外の窓口あての文を写す', 'path': '/tmp/a.txt'}]}))

    def test_items_without_child_or_actions_stay(self):
        self.assertIsNone(self.child(item={'child': None}))
        self.assertIsNone(self.child(item={'child': 'child-z'}))
        self.assertIsNone(self.child(item={'kind': 'action'}))  # act の「済んだ」
        self.assertIsNone(self.child(item={'reply_choice': ['sess-a', 'qid']}))

    def test_approval_gate_items_stay(self):
        # 承認の止める検査 (点検表の時点) に当たるチケットは、承認の後の手順を窓口が確認する
        self.assertIsNone(self.child(moments=['配布の前']))

    def test_not_twice(self):
        self.assertIsNone(self.child(answer={'relayed_at': '2015-03-17 10:00:02'}))
        self.assertIsNone(self.child(answer={'processed_at': '2015-03-17 10:00:02'}))


class RelayAuto(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.answers = os.path.join(tmp.name, 'answers.json')
        self.state = os.path.join(tmp.name, 'state.json')
        for name, value in (('ANSWERS', self.answers), ('STATE', self.state), ('DASH', tmp.name)):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        c = mock.patch.object(coord, 'load_config', return_value={'children': CHILDREN})
        c.start()
        self.addCleanup(c.stop)

    def run_auto(self, item, answer, code=0):
        with open(self.answers, 'w') as f:
            json.dump([answer], f)
        with open(self.state, 'w') as f:
            json.dump({'todo': [item]}, f)
        out = io.StringIO()
        with mock.patch.object(coord, 'deliver', return_value=code) as d, contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                coord.relay_auto(argparse.Namespace(idx=0))
                exit_code = 0
            except SystemExit as e:
                exit_code = e.code
        with open(self.answers) as f:
            return exit_code, d, json.load(f)[0]

    def test_relays_and_marks_processed(self):
        code, d, row = self.run_auto(ITEM, ANSWER)
        self.assertEqual(code, 0)
        self.assertEqual(d.call_args.args[0], 'child-a')
        text = d.call_args.args[2]
        self.assertIn('選択: B 入れる (推奨)', text)
        self.assertIn(f"根拠: チケット {ITEM['id']}", text)
        self.assertIn('d0-child-a', text)
        self.assertTrue(row['relayed_at'] and row['processed_at'] and row['auto_relayed'])
        self.assertEqual(row['relayed_to'], ['child-a'])

    def test_comment_is_carried_with_title_and_decide_only(self):
        code, d, row = self.run_auto(ITEM, dict(ANSWER, choices=['コメント'], note='一つだけ\n縦軸は対数にする？'))
        self.assertEqual(code, 0)
        text = d.call_args.args[2]
        self.assertIn('本人のコメント (原文のまま)', text)
        self.assertIn('チケット: item-c 表に合計の行を入れるか', text)
        self.assertIn('決めること: 月ごとの表の最後に合計の行を入れるか', text)
        self.assertIn('> 一つだけ\n> 縦軸は対数にする？', text)
        self.assertNotIn('根拠:', text)  # 窓口の補足は付けない
        self.assertNotIn('選択:', text)
        self.assertTrue(row['auto_relayed'] and row['auto_relayed_comment'])
        with open(self.state) as f:
            self.assertEqual([t['id'] for t in json.load(f)['todo']], ['item-c'])  # コメントだけならチケットは開いたまま

    def test_choice_with_note_keeps_the_choice_and_waits(self):
        _, d, _ = self.run_auto(ITEM, dict(ANSWER, note='表の幅も教えて'))
        self.assertIn('選択: B 入れる (推奨)', d.call_args.args[2])
        with open(self.state) as f:
            s = json.load(f)
        self.assertEqual([t['id'] for t in s.get(cc.TODO_WAITING, [])], ['item-c'])

    def test_not_eligible_does_nothing(self):
        _, d, row = self.run_auto(dict(ITEM, kind='action'), ANSWER)
        d.assert_not_called()
        self.assertIsNone(row['processed_at'])
        self.assertNotIn('relayed_at', row)

    def test_failed_delivery_leaves_it_to_the_coordinator(self):
        code, _, row = self.run_auto(ITEM, ANSWER, code=1)
        self.assertEqual(code, 1)
        self.assertIsNone(row['processed_at'])
        self.assertNotIn('relayed_at', row)

    def test_relay_auto_finds_the_item_in_waiting(self):
        with open(self.answers, 'w') as f:
            json.dump([dict(ANSWER, choices=[], note='後で読む')], f)
        with open(self.state, 'w') as f:
            json.dump({cc.TODO_WAITING: [ITEM]}, f)
        with mock.patch.object(coord, 'deliver', return_value=0) as d, contextlib.redirect_stdout(io.StringIO()):
            coord.relay_auto(argparse.Namespace(idx=0))
        self.assertIn('> 後で読む', d.call_args.args[2])

    def test_second_run_does_not_relay_again(self):
        self.run_auto(ITEM, ANSWER)
        with open(self.answers) as f:
            relayed = json.load(f)[0]
        _, d, _ = self.run_auto(ITEM, relayed)
        d.assert_not_called()


class ServerNotice(unittest.TestCase):
    def load_server(self):
        spec = importlib.util.spec_from_file_location('coord_server', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        return server

    def notice(self, item, answer, relayed='{"relayed": true}'):
        server = self.load_server()
        with mock.patch.object(server, 'read_json', return_value={'todo': [item]}), mock.patch.object(server, 'load_config', return_value={'children': CHILDREN}), \
                mock.patch.object(server, 'notify_coordinator') as notify, mock.patch.object(server.subprocess, 'run', return_value=mock.Mock(stdout=relayed, stderr='', returncode=0)) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            server.notify_answer(4, answer)
        return notify, run

    def test_answer_the_script_carries_is_not_put_on_the_coordinators_queue(self):
        """スクリプトが渡す答えを、窓口への ANSWER の通知にも重ねて出さない (同じ答えを 2 回渡さないため)"""
        notify, run = self.notice(ITEM, ANSWER)
        notify.assert_not_called()
        self.assertEqual(run.call_args.args[0][-2:], ['relay-auto', '4'])

    def test_comment_on_item_moved_to_waiting_is_carried(self):
        """server.py はコメントを受けたチケットを先に todo_waiting へ移すので、渡す側は todo_waiting のチケットも探す"""
        server = self.load_server()
        with mock.patch.object(server, 'read_json', return_value={cc.TODO_WAITING: [ITEM]}), mock.patch.object(server, 'load_config', return_value={'children': CHILDREN}), \
                mock.patch.object(server, 'notify_coordinator') as notify, mock.patch.object(server.subprocess, 'run', return_value=mock.Mock(stdout='{"relayed": true}', stderr='', returncode=0)) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            server.notify_answer(4, dict(ANSWER, choices=[], note='単位は円？'))
        notify.assert_not_called()
        self.assertEqual(run.call_args.args[0][-2:], ['relay-auto', '4'])

    def test_failed_carry_goes_to_the_coordinator(self):
        notify, _ = self.notice(ITEM, ANSWER, relayed='{"relayed": false, "child": "child-a", "error": "delivery"}')
        subject, body = notify.call_args.args
        self.assertEqual(subject, 'ANSWER item-c')
        self.assertIn('渡せなかった', body)
        self.assertIn('処理したら coord.py answers done 4', body)

    def test_other_answers_are_as_before(self):
        notify, run = self.notice(dict(ITEM, kind='action'), dict(ANSWER, note='期限はいつ？'))
        self.assertIn('処理したら coord.py answers done 4', notify.call_args.args[1])
        run.assert_not_called()


class RelayAutoClosesAnswered(RelayAuto):
    """選択肢で答えて担当へ渡したチケットは一覧から閉じ、答えた質問の側へ移す"""

    def test_relayed_choice_answer_closes_the_item(self):
        code, _, _ = self.run_auto(ITEM, ANSWER)
        self.assertEqual(code, 0)
        with open(self.state) as f:
            s = json.load(f)
        self.assertEqual([t['id'] for t in s.get('todo', [])], [])
        self.assertEqual([t['id'] for t in s.get('questions', [])], ['item-c'])


if __name__ == '__main__':
    unittest.main()
