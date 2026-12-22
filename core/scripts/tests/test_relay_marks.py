"""answers done が、担当へ渡した時刻 (relayed_at) の無い答えを処理済みにしないこと、audit-log の取り消しの形を確認する。
渡した時刻の無いまま処理済みにすると、届いたかどうかを後から記録で見分けられない"""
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
import coord_common as cc  # noqa: E402


class Base(unittest.TestCase):
    ANSWERS = [{'question_id': 'item-a', 'choices': ['案 1 凡例を右に置く'], 'note': '', 'at': '2015-02-17 10:00:01'},
               {'question_id': 'item-b', 'choices': ['案 2'], 'note': '目盛りは 5 刻みにして', 'at': '2015-02-17 10:00:05'},
               {'question_id': 'item-c', 'choices': [], 'note': '凡例の色はいくつ?', 'at': '2015-02-17 10:00:07'}]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.answers = os.path.join(tmp.name, 'answers.json')
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.answers, 'w') as f:
            json.dump(self.ANSWERS, f, ensure_ascii=False)
        with open(self.state, 'w') as f:
            json.dump({'todo': []}, f)
        for name, value in (('ANSWERS', self.answers), ('STATE', self.state), ('DASH', tmp.name), ('AUDIT_LOG', os.path.join(tmp.name, 'audit-log.jsonl'))):
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(cc, 'AUDIT_LOG', os.path.join(tmp.name, 'audit-log.jsonl'))
        p.start()
        self.addCleanup(p.stop)

    def run_cmd(self, fn, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                fn(argparse.Namespace(**kw))
                code = 0
            except SystemExit as e:
                code = e.code
        return code, out.getvalue() + err.getvalue()

    def rows(self):
        with open(self.answers) as f:
            return json.load(f)


class AnswersDone(Base):

    def test_relayed_answer_and_comment_pass(self):
        rows = self.rows()
        rows[0]['relayed_at'] = '2015-02-17 10:00:04'
        rows[2]['relayed_at'] = '2015-02-17 10:00:09'  # コメントだけの答えも、渡す・答える・追うのどれかをしてから処理済みにする
        with open(self.answers, 'w') as f:
            json.dump(rows, f)
        code, out = self.run_cmd(coord.answers_done, idx=[0, 2], no_relay=None)
        self.assertEqual(code, 0, out)
        self.assertTrue(all(r.get('processed_at') for r in (self.rows()[0], self.rows()[2])))


class CommentDoesNotReshowItem(Base):
    """コメントだけの答えを処理済みにしたとき、内容の変わらないチケットを本人の一覧へ戻さない"""

    def setUp(self):
        super().setUp()
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'item-c', 'title': '凡例の置き場所', 'revised_at': '2015-02-17 10:00:01'}]}, f)
        rows = self.rows()
        rows[2]['relayed_at'] = '2015-02-17 10:00:09'
        with open(self.answers, 'w') as f:
            json.dump(rows, f)

    def item(self):
        with open(self.state) as f:
            return json.load(f)['todo'][0]

    def test_processing_comment_keeps_revised_time(self):
        code, out = self.run_cmd(coord.answers_done, idx=[2], no_relay=None)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.item()['revised_at'], '2015-02-17 10:00:01')
        # 画面と同じ判定: 答えの時刻より後に直していないので、一覧には出ない
        self.assertFalse(self.item()['revised_at'] > self.rows()[2]['at'])

    def test_rewriting_after_comment_reshows(self):
        self.run_cmd(coord.answers_done, idx=[2], no_relay=None)
        code, out = self.run_cmd(coord.todo_edit, id='item-c', field='title', value='凡例の置き場所 (下に置く案)', json=False, show=False)
        self.assertEqual(code, 0, out)
        self.assertGreater(self.item()['revised_at'], self.rows()[2]['at'])


class RelayAcceptsSendOptions(unittest.TestCase):
    # 窓口が send の書き方 (--not-merge) で relay を打っても通る
    def test_not_merge_and_now_are_accepted(self):
        with mock.patch.object(sys, 'argv', ['coord.py', 'relay', '7', '--about', 'work', '--not-merge', '凡例だけの話', '--now']), \
                mock.patch.object(coord, 'relay') as relay:
            coord.main()
        args = relay.call_args.args[0]
        self.assertEqual((args.idx, args.not_merge, args.now), (7, '凡例だけの話', True))


class AuditLogWithdraw(Base):
    def log(self, **kw):
        base = dict(item='item-d', kind=None, quote=None, by=None, at=None, track=None, withdraw=False, reason=None)
        return self.run_cmd(coord.audit_log, **{**base, **kw})


    def test_same_minute_rows_need_kind_and_only_that_kind_is_withdrawn(self):
        # 同じ分の同じチケットに、種類の違う 2 行 (取り消したい誤りの行と、残す正しい行) が並ぶ
        self.log(kind='抜け・埋もれ', quote='答えが届いていない', at='2015-02-17 08:10')
        self.log(kind='長い・重い', quote='前置きが三段階ある', at='2015-02-17 08:10')
        code, out = self.log(withdraw=True, at='2015-02-17 08:10', reason='届いた記録が後で見つかった')
        self.assertEqual(code, 1)
        self.assertIn('抜け・埋もれ / 長い・重い', out)
        code, out = self.log(withdraw=True, at='2015-02-17 08:10', kind='抜け・埋もれ', reason='届いた記録が後で見つかった')
        self.assertEqual(code, 0, out)
        self.assertEqual([r['kind'] for r in cc.read_audit_log()], ['長い・重い'])

    def test_withdraw_is_recorded_as_auditor_with_target_by(self):
        self.log(kind='抜け・埋もれ', quote='答えが届いていない', at='2015-02-17 08:30', by='owner')
        self.log(withdraw=True, at='2015-02-17 08:30', reason='別のチケットと取り違えた', by=None)
        row = cc.read_audit_log(include_withdrawn=True)[-1]
        self.assertEqual((row['by'], row['target_by']), ('auditor', ['owner']))
        self.log(item='item-f', kind='長い・重い', quote='表が二枚ある', by=None)
        self.assertEqual(cc.read_audit_log()[-1]['by'], 'owner')  # 取り消しでない記録の by の既定は owner

    def test_old_withdraw_rows_without_kind_still_work(self):
        # 前の形の取り消しの行 (target_kind が無い形)
        with open(cc.AUDIT_LOG, 'w') as f:
            f.write(json.dumps({'at': '2015-02-17 08:30', 'item': 'item-e', 'kind': '抜け・埋もれ', 'quote': '目盛りが無い', 'by': 'auditor'}, ensure_ascii=False) + '\n')
            f.write(json.dumps({'at': '2015-02-17 08:45', 'withdraw': True, 'item': 'item-e', 'target_at': '2015-02-17 08:30', 'reason': '取り違え', 'by': 'owner'}, ensure_ascii=False) + '\n')
        self.assertEqual(cc.read_audit_log(), [])

    def test_withdraw_of_missing_row_stops(self):
        code, out = self.log(withdraw=True, at='2015-02-17 07:50', reason='別のチケットと取り違えた')
        self.assertEqual(code, 1)
        self.assertIn('記録が audit-log に無い', out)


if __name__ == '__main__':
    unittest.main()
