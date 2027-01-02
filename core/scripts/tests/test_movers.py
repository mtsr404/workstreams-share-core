"""タスクの動かす人 (mover): タスクが誰にも動かされなくなる場面で、窓口のスクリプトが自動で渡すか止めるかを確認する。
タスクの抜けは、注意書きでなく自動の渡しと止めで防ぐ"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cm_common  # noqa: E402
import coord_movers as cm  # noqa: E402
import coord_wake  # noqa: E402
import sync_live  # noqa: E402

CONFIG = {'children': {'child-a': 'sid-0001', 'child-b': 'sid-0002'}, 'run_id': 'run-a'}


def fmt(sec):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(sec))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        os.makedirs(os.path.join(self.dir, 'reports'))
        self.state_path = os.path.join(self.dir, 'state.json')
        self.write({'ledger': {'unassigned': [], 'found': [], 'on_hold': []}, 'todo': [{'id': 'item-a', 'title': '段階の高さ'}],
                    'children': [{'key': 'child-a'}, {'key': 'child-b'}], 'scheduled_checks': []})
        self.sent = []
        for name, value in (('STATE', self.state_path), ('DASH', self.dir), ('CONFIG', os.path.join(self.dir, 'config.json'))):  # 担当を外すと config を書く
            p = mock.patch.object(coord, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'load_config', return_value=CONFIG)
        p.start()
        self.addCleanup(p.stop)
        # 担当へ回す前に済んでいそうな PR と突き合わせる所は、テストでは本物のコードホストと git を呼ばずに空にする
        for name in ('recent_prs_all', 'base_commits'):
            p = mock.patch.object(coord.coord_common, name, return_value=[])
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'deliver', side_effect=lambda child, f, text, q, **kw: self.sent.append((child, text)) or 0)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'die', side_effect=lambda msg: (_ for _ in ()).throw(SystemExit(msg)))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'archive_open_prs', return_value={})  # 担当を閉じるときに調査する開いた PR は、コードホストを呼ばずに無しとする
        p.start()
        self.addCleanup(p.stop)

    def write(self, s):
        with open(self.state_path, 'w') as f:
            json.dump(s, f, ensure_ascii=False)

    def read(self):
        with open(self.state_path) as f:
            return json.load(f)

    def run_cmd(self, fn, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            fn(argparse.Namespace(**kw))
        return out.getvalue()

    def add(self, row_id, to=None, section='unassigned', revisit=None):
        return self.run_cmd(coord.ledger_add, section=section, id=row_id, what=f'{row_id} の作業', from_='棚卸しの打ち合わせ', needs='段階の数', status='まだ数えていない',
                            revisit=revisit, show_at=None, to=to)

    def rows(self):
        return {r['id']: r for _, r in cm.open_rows(self.read())}


class AddNeedsAMover(Base):
    def test_a_row_without_a_mover_is_refused(self):
        with self.assertRaises(SystemExit) as e:
            self.add('row-a')
        self.assertIn('動かす人', str(e.exception))
        self.assertEqual(self.rows(), {})

    def test_hold_rows_need_no_mover(self):
        self.add('hold-a', section='on_hold')
        self.assertIn('hold-a', self.rows())

    def test_child_mover_is_sent_at_once(self):
        self.add('row-a', to='child:child-a')
        self.assertEqual(self.sent[0][0], 'child-a')
        self.assertIn('[タスク row-a]', self.sent[0][1])
        self.assertTrue(self.rows()['row-a']['mover']['handed_at'])

    def test_closed_child_unlisted_owner_item_and_far_coord_revisit_are_refused(self):
        for to, revisit, word in (('child:child-z', None, '今いない'), ('owner:item-z', None, '一覧'),
                                  ('coord', fmt(time.time() + 3 * 86400), '24 時間'), ('event:棚卸し', None, '--revisit'), ('manager', None, '--to は')):
            with self.assertRaises(SystemExit) as e:
                self.add('row-z', to=to, revisit=revisit)
            self.assertIn(word, str(e.exception), to)
        self.assertEqual(self.sent, [])

    def test_owner_mover_with_a_listed_item(self):
        self.add('row-b', to='owner:item-a')
        self.assertEqual(self.rows()['row-b']['mover'], {'kind': 'owner', 'name': 'item-a', 'at': mock.ANY})


class Hand(Base):
    def test_many_rows_go_to_one_child_in_one_message(self):
        self.add('row-a', to='coord')
        self.add('row-b', to='coord')
        self.run_cmd(coord.ledger_hand, row_ids=['row-a', 'row-b'], to='child:child-b', revisit=None, status=None)
        self.assertEqual(len(self.sent), 1)
        self.assertIn('row-a', self.sent[0][1])
        self.assertIn('row-b', self.sent[0][1])
        self.assertEqual({r['mover']['name'] for r in self.rows().values()}, {'child-b'})

    def test_a_child_holding_rows_cannot_be_archived(self):
        self.add('row-a', to='child:child-b')
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(coord.child_archive, keys=['child-b'], done=False, note='', decisions_checked=None)
        self.assertIn('child-b:row-a', str(e.exception))


class AnswerFreesRows(Base):
    def test_rows_waiting_for_the_answer_are_freed_and_sent(self):
        self.add('row-a', to='child:child-a')
        self.add('row-b', to='owner:item-a')
        s = self.read()
        rows = {r['id']: r for _, r in cm.open_rows(s)}
        rows['row-a']['blocked_by'] = [{'on': '本人の答え (item-a)', 'what': '段階の高さが決まる'}]
        self.write(s)
        self.sent.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            freed = coord.unblock_after_answer(['item-a'])
        self.assertEqual(sorted(r['id'] for r, _ in freed), ['row-a', 'row-b'])
        rows = self.rows()
        self.assertNotIn('blocked_by', rows['row-a'])
        self.assertEqual(rows['row-b']['mover']['kind'], 'coord')
        self.assertIn('item-a', rows['row-b']['status'])
        self.assertEqual([c for c, _ in self.sent], ['child-a'])
        self.assertIn('待っていた本人の答えが届いた', self.sent[0][1])

    def test_other_answers_free_nothing(self):
        self.add('row-a', to='coord')
        s = self.read()
        s['ledger']['unassigned'][0]['blocked_by'] = [{'on': '本人の答え (item-a-wide)', 'what': '段階の幅'}]
        self.write(s)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(coord.unblock_after_answer(['item-a']), [])


class ChildMustAnswerItsRows(Base):
    def overdue_row(self):
        self.add('row-a', to='child:child-a')
        s = self.read()
        r = s['ledger']['unassigned'][0]
        r['revisit_at'] = fmt(time.time() - 60)
        r['mover']['handed_at'] = fmt(time.time() - 3600)
        self.write(s)
        return s

    def test_waiting_rows_and_the_report_that_answers_them(self):
        s = self.overdue_row()
        self.assertEqual([r['id'] for r in cm.waiting_on_child(s, 'child-a', time.time(), [])], ['row-a'])
        said = [(fmt(time.time()), 'row-a は棚の数えが終わってから見る')]
        self.assertEqual(cm.waiting_on_child(s, 'child-a', time.time(), said), [])
        self.assertFalse(cm.said_done(s['ledger']['unassigned'][0], said))
        self.assertTrue(cm.said_done(s['ledger']['unassigned'][0], [(fmt(time.time()), 'row-a 済み: 前の数えで足りていた')]))
        old = [(fmt(time.time() - 7200), 'row-a の段階の話')]  # タスクを持たせる前の発言は返事に数えない
        self.assertEqual(len(cm.waiting_on_child(s, 'child-a', time.time(), old)), 1)

    def test_stop_is_refused_until_the_child_answers(self):
        s = self.overdue_row()
        tail = {'role': 'assistant', 'at': '', 'heard': '', 'heard_text': '', 'asked': None, 'background': 0, 'text': '#101 の PR を出した'}
        with mock.patch.object(coord_wake, 'transcript_tail', return_value=tail), mock.patch.object(coord_wake, 'DASH', self.dir), \
                mock.patch.object(coord_wake, 'may_stop', return_value=('listed', '本人の一覧に待ちのチケット')):
            reason = coord_wake.stop_reason(s, [], 'child-a', 'sid-0001')
            self.assertIn('row-a', reason)
            with open(os.path.join(self.dir, 'reports', 'child-a.jsonl'), 'w') as f:
                f.write(json.dumps({'at': fmt(time.time()), 'text': 'row-a は棚の数えが終わってから見る'}, ensure_ascii=False) + '\n')
            self.assertIsNone(coord_wake.stop_reason(s, [], 'child-a', 'sid-0001'))

    def test_remind_resends_to_the_child_and_moves_the_time(self):
        self.overdue_row()
        self.sent.clear()
        self.run_cmd(coord.ledger_remind)
        self.assertEqual(self.sent[0][0], 'child-a')
        self.assertIn('見直しの時刻が来た', self.sent[0][1])
        r = self.rows()['row-a']
        self.assertEqual(r['mover']['reminded'], 1)
        self.assertGreater(r['revisit_at'], fmt(time.time()))


class MoverNotice(unittest.TestCase):
    def test_rows_without_a_mover_go_to_the_coordinator_every_three_hours(self):
        # 保留の区分と、動かす人が無くてよい区分 (レイヤーの値 ledger_sections_without_mover。どのレイヤーに置いてもよい) のタスクは数えない
        state = {'ledger': {'unassigned': [{'id': 'row-a', 'what': '段階の数'}], 'on_hold': [{'id': 'hold-a'}], 'outside': [{'id': 'side-a'}]}}
        notified = {}
        with FakeLayers(project={'layer.json': {'ledger_sections_without_mover': ['outside']}}):
            subject, body = sync_live.mover_notification(state, notified, time.time(), remind=lambda: None)
            self.assertEqual(subject, 'MOVER-DUE 無し 1 件・動かない 0 件・済んだと返した 0 件')
            self.assertIn('row-a', body)
            self.assertNotIn('hold-a', body)
            self.assertNotIn('side-a', body)
            self.assertIsNone(sync_live.mover_notification(state, notified, time.time() + 60, remind=lambda: None))

    def test_every_row_said_done_is_named(self):
        """担当が済んだと返したタスクは、多くても id を全部出す (担当へは送り直さないので、ここに出なければ誰も閉じない)"""
        rows = [{'id': f'row-{i:02d}', 'what': '段階の数', 'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': '2015-03-08 09:00'}} for i in range(18)]
        said = [('2015-03-09 09:00', f"{r['id']} 済み: 数えた") for r in rows]
        with FakeLayers(), mock.patch.object(cm, 'children_said', return_value={'child-a': said}):
            subject, body = sync_live.mover_notification({'ledger': {'found': rows}}, {}, time.time(), remind=lambda: None)
        self.assertIn('済んだと返した 18 件', subject)
        self.assertTrue(all(r['id'] in body for r in rows), body)
        self.assertEqual(body.count('済み: 数えた'), 18)  # 報告の文も全件に付く
        self.assertIn('--verified', body)

    def test_second_notice_names_the_same_reports_by_id_only(self):
        rows = [{'id': f'row-{i}', 'what': '段階の数', 'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': '2015-03-08 09:00'}} for i in range(2)]
        said, notified = [(f'2015-03-09 09:0{i}', f'row-{i} 済み: 数えた') for i in range(2)], {}
        def notice(now_s):
            with FakeLayers(), mock.patch.object(cm, 'children_said', return_value={'child-a': said}):
                return sync_live.mover_notification({'ledger': {'found': rows}}, notified, now_s, remind=lambda: None)[1]
        now = time.time()
        self.assertEqual(notice(now).count('済み: 数えた'), 2)
        said.append(('2015-03-09 10:00', 'row-1 済み: 数え直した'))
        body = notice(now + 4 * 3600)
        self.assertIn('数え直した', body)
        self.assertNotIn('row-0 済み', body)
        self.assertIn('row-0', body)

    def test_a_row_continued_after_its_done_report_is_not_a_candidate(self):
        row = {'id': 'row-a', 'what': '段階の数', 'status': '03-09 10:00 child-a: row-a 続ける: 下の段',
               'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': '2015-03-08 09:00', 'reported_at': '2015-03-09 10:00'}}
        with FakeLayers(), mock.patch.object(cm, 'children_said', return_value={'child-a': [('2015-03-09 09:00', 'row-a 済み: 数えた')]}):
            self.assertIsNone(sync_live.mover_notification({'ledger': {'found': [row]}}, {}, time.time(), remind=lambda: None))

    def test_only_the_latest_word_on_a_row_counts_as_done(self):
        """前の「済み」の後に続けると返した・窓口が今の文を書き直したタスクは済みに数えない。転記を待つ新しい「済み」は数える"""
        def done(status, reported, *said):
            row = {'id': 'row-a', 'status': status, 'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': '2015-03-08 09:00', 'reported_at': reported}}
            return cm.said_done(row, list(said))
        first, on, again = ('2015-03-09 09:00', 'row-a 済み: 数えた'), ('2015-03-09 10:00', 'row-a 続ける: 下の段'), ('2015-03-09 11:00', 'row-a 済み: 下の段も数えた')
        self.assertTrue(done('03-09 09:00 child-a: row-a 済み: 数えた', '2015-03-09 09:00', first))
        self.assertFalse(done('03-09 10:00 child-a: row-a 続ける: 下の段', '2015-03-09 10:00', first, on))
        self.assertFalse(done('棚の数を見てから閉じる', '2015-03-09 09:00', first))
        self.assertTrue(done('03-09 10:00 child-a: row-a 続ける: 下の段', '2015-03-09 10:00', first, on, again))

    def test_the_record_is_read_once_for_many_children(self):
        import builtins, tempfile
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f'{d}/reports')
            with open(f'{d}/reports/child-a.jsonl', 'w') as f:
                f.write(json.dumps({'at': '2015-03-09 09:00', 'text': '報告'}, ensure_ascii=False) + '\n')
            with open(f'{d}/events.jsonl', 'w') as f:
                for child, kind in (('child-a', 'child_ask'), ('child-b', 'child_flag'), ('child-a', 'coord_send'), ('child-c', 'child_ask')):
                    f.write(json.dumps({'at': '2015-03-09 10:00', 'child': child, 'kind': kind, 'subject': '題', 'body': child}) + '\n')
            opened = []
            real = builtins.open
            with mock.patch.object(builtins, 'open', lambda p, *x, **k: opened.append(str(p)) or real(p, *x, **k)):
                got = cm.children_said({'child-a', 'child-b', 'child-x'}, d)
            self.assertEqual(got, {'child-a': [('2015-03-09 09:00', '報告'), ('2015-03-09 10:00', '題\nchild-a')], 'child-b': [('2015-03-09 10:00', '題\nchild-b')], 'child-x': []})
            self.assertEqual(len([p for p in opened if p.endswith('events.jsonl')]), 1)
            self.assertEqual(cm.child_said('child-a', d), got['child-a'])

    def test_resume_does_not_list_a_row_continued_after_its_done_report(self):
        row = {'id': 'row-a', 'what': '段階の数', 'status': '03-09 10:00 child-a: row-a 続ける: 下の段', 'revisit_at': '2099-03-09 10:00',
               'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': '2015-03-08 09:00', 'reported_at': '2015-03-09 10:00'}}
        with FakeLayers(), mock.patch.object(coord, 'read_json', return_value={'ledger': {'found': [row]}}), \
                mock.patch.object(cm, 'children_said', return_value={'child-a': [('2015-03-09 09:00', 'row-a 済み: 数えた')]}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(coord.movers_report(), [])
        self.assertIn('済んだと返した 0 件', out.getvalue())

    def test_without_the_project_value_only_on_hold_is_skipped(self):
        state = {'ledger': {'unassigned': [{'id': 'row-a', 'what': '段階の数'}], 'on_hold': [{'id': 'hold-a'}], 'outside': [{'id': 'side-a'}]}}
        with FakeLayers():
            subject, body = sync_live.mover_notification(state, {}, time.time(), remind=lambda: None)
        self.assertEqual(subject, 'MOVER-DUE 無し 2 件・動かない 0 件・済んだと返した 0 件')
        self.assertIn('side-a', body)
        self.assertNotIn('hold-a', body)


def asked_row(rid='ask-0308-090000', **kw):
    return {'id': rid, 'what': '凡例の色', 'from': 'audit item-q', 'status': f'03-09 09:00 child-a: {rid} 済み: 凡例を直した', 'revisit_at': '2015-03-08 11:00',
            'mover': {'kind': 'child', 'name': 'child-a', 'handed_at': '2015-03-08 09:00', 'reported_at': '2015-03-09 09:00'}, **kw}


class OwnerQuestionLeft(unittest.TestCase):
    """済んだと返したタスクでも、本人の質問への返事が記録に無ければ閉じる候補に入れない"""
    ANSWERS = [{'question_id': 'item-q', 'at': '2015-03-08 08:50', 'choices': [], 'note': 'なぜ色が 3 つなのか？'}]

    def lines(self, row=None, answers=None, **state):
        return cm.close_candidate_lines([(row or asked_row(), None)], state, self.ANSWERS if answers is None else answers)

    def test_unanswered_question_is_set_apart(self):
        close, ask = self.lines(questions=[{'id': 'item-q', 'title': '凡例'}])
        self.assertEqual(close, [])
        self.assertIn('なぜ色が 3 つなのか', ask[0])

    def test_template_progress_and_older_replies_do_not_count(self):
        for reply, at in (('作り直した: 凡例', '2015-03-08 09:30'), ('3 つは棚の段の数です', '2015-03-08 08:00')):
            self.assertEqual(self.lines(questions=[{'id': 'item-q', 'title': '凡例', 'reply': reply, 'reply_at': at}])[0], [], reply)

    def test_reply_on_the_item_or_on_its_replacement_counts(self):
        said = {'title': '凡例', 'reply': '棚が 3 つあるからです', 'reply_at': '2015-03-08 09:30'}
        self.assertEqual(len(self.lines(questions=[{'id': 'item-q', **said}])[0]), 1)
        old = {'id': 'item-q', 'title': '凡例', 'closed_note': cm_common.REPLACED_NOTE.format('item-r')}
        self.assertEqual(len(self.lines(questions=[old], todo=[{'id': 'item-r', **said}])[0]), 1)

    def test_place_of_the_answer_written_on_the_row_counts(self):
        row = asked_row()
        row['status'] += ' / 質問への返事: 窓口のチャット 03-08 09:20'
        self.assertEqual((len(self.lines(row)[0]), cm.status_says_done(row)), (1, True))

    def test_the_question_is_shown_even_behind_a_long_comment(self):
        note = '色は今のままでよい。' * 30 + '\n線はどうする？'
        self.assertIn('線はどうする？', self.lines(answers=[dict(self.ANSWERS[0], note=note)])[1][0])

    def test_a_comment_that_asks_nothing_is_a_close_candidate(self):
        self.assertEqual(len(self.lines(answers=[dict(self.ANSWERS[0], note='色を減らして')])[0]), 1)


class JoinOpenAsk(unittest.TestCase):
    """同じチケットの指摘は開いている追跡へ書き足し、後の指摘を前の「済み」で閉じさせない"""
    NOW_S = time.mktime(time.strptime('2015-03-09 10:00', '%Y-%m-%d %H:%M'))

    def join(self, rows, source='audit item-q'):
        return cm_common.add_to_open_ask(rows, '線の太さ', source, self.NOW_S)

    def test_joined_words_undo_the_done_report_until_a_newer_one(self):
        row = asked_row()
        self.assertIs(self.join([row]), row)
        self.assertIn('凡例の色', row['what'])
        self.assertIn('線の太さ', row['what'])
        said = [('2015-03-09 09:00', f"{row['id']} 済み: 凡例を直した")]
        self.assertEqual((cm.status_says_done(row), cm.said_done(row, said), cm.answered(row, said)), (False, False, False))
        self.assertGreater(row['revisit_at'], '2015-03-09 10:00')
        said.append(('2015-03-09 10:30', f"{row['id']} 済み: 線も直した"))
        self.assertEqual(cm.done_text(row, said), said[1][1])

    def test_other_items_and_other_sources_get_their_own_row(self):
        for source in ('audit item-q2', 'audit item', 'answers[3] item-q'):
            self.assertIsNone(self.join([asked_row()], source), source)
        self.assertIsNone(self.join([asked_row('F-legend')]))  # チケットの id が出るだけのほかのタスクには書き足さない


class TrackCommand(Base):
    def test_second_track_for_the_same_item_joins_and_another_item_adds(self):
        with mock.patch.object(coord, 'AUDIT_LOG', os.path.join(self.dir, 'audit-log.jsonl')):
            for item, words in (('item-q', '凡例の色'), ('item-q', '線の太さ'), ('item-r', '余白')):
                self.run_cmd(coord.audit_log, item=item, kind='長い・重い', quote='x', by=None, at=None, track=words, withdraw=False, reason=None)
        rows = self.read()['ledger']['owner_asks']
        self.assertEqual([r['from'] for r in rows], ['audit item-q', 'audit item-r'])
        self.assertIn('線の太さ', rows[0]['what'])


class AbsorbRowReports(unittest.TestCase):
    """担当の持つタスクの進みの報告を、窓口が読まなくてもタスクの状態に書き写す (読まれないタスクの報告がたまるのを防ぐ)"""

    def state(self):
        return {'ledger': {'found': [{'id': 'row-m', 'status': '数え始め', 'mover': {'kind': 'child', 'name': 'child-m'}},
                                     {'id': 'row-n', 'status': '数え始め', 'mover': {'kind': 'child', 'name': 'child-n'}}]}}

    def absorb(self, s, items, pos=0):
        done, seen, touched = cm.absorb_row_reports(s, {'child-m': items}, {'child-m': pos})
        return done, seen['child-m'], touched

    NOW = time.mktime((2015, 4, 12, 10, 0, 0, 0, 0, -1))

    def test_next_look_written_in_a_report(self):
        look = lambda text, tied=False: cm.next_look(text, self.NOW, tied)  # noqa: E731
        for text, at in (('row-m 続ける: 次は 04/12 12:30 に見る', '2015-04-12 12:30'), ('次の見直しは 2015-04-12 13:00', '2015-04-12 13:00'),
                         ('棚が空くのを待つ。4/12 11:00 に見直す', '2015-04-12 11:00'), ('次は 2015-05-20 10:00。取引先の返事を待つ', '2015-05-20 10:00'),
                         ('次: (1) 4/12 12:00 に棚を見る (2) 次は 2015-05-20 10:00', '2015-04-12 12:00'),
                         ('次は 4/14 10:00', None),  # 4 時間より先なのに、待つ相手が無い
                         ('次は 4/12 09:00', None), ('4/12 13:00 に入った', None), ('次は棚を数える', None), ('次は 2015-02-30 10:00', None)):
            self.assertEqual(look(text), at, text)
        self.assertEqual(look('次は 2015-05-20 10:00。取引先の返事を待つ', True), '2015-04-13 10:00')  # 本人の依頼に結ばれたタスクは 24 時間まで
        end = time.mktime((2015, 12, 31, 22, 0, 0, 0, 0, -1))
        self.assertEqual(cm.next_look('次は 1/1 01:00', end), '2016-01-01 01:00')

    def test_a_far_look_may_wait_for_a_pr_to_go_in(self):
        for text, at in (('次は 4/14 10:00 に見る (待つ物: #12 が棚に入ること)', '2015-04-14 10:00'), ('待つ物: #12 と #13 の棚入り 次は 4/14 10:00', '2015-04-14 10:00'),
                         ('#12 が入り次第、棚を並べる。次は 4/14 10:00', '2015-04-14 10:00'),
                         ('#12 は棚に入った。次は 4/14 10:00', None), ('#12 が入り、棚を並べた。次は 4/14 10:00', None),  # 済んだ話
                         ('先に入る物を待つ。次は 4/14 10:00', None), ('#12 を直した。次に入る物は無い。次は 4/14 10:00', None)):
            self.assertEqual(cm.next_look(text, self.NOW), at, text)
            self.assertEqual(cm.unused_look(text, self.NOW) is None, at is not None, text)
        self.assertEqual(cm.next_look('次は 4/14 10:00 に見る (待つ物: #12 が棚に入ること)', self.NOW, True), '2015-04-13 10:00')  # 24 時間の頭打ちは PR を待っても同じ

    def test_a_look_that_is_not_used_is_told_in_one_line(self):
        for text, part in (('次は 4/14 10:00', '何を待つか'), ('次は 4/12 09:00 に見る', 'もう過ぎている'), ('次は 2015-02-30 10:00 に見る', '無い日時')):
            self.assertIn(part, cm.unused_look(text, self.NOW), text)
            self.assertNotIn('\n', cm.unused_look(text, self.NOW))
        for text in ('次は 4/12 12:00', '次は 4/14 10:00。取引先の返事を待つ', '4/12 09:00 に棚へ入った', '次は棚を数える', '次は棚の写真 (4/12 09:00 に撮った) を並べる', '4/12 09:00 に見る。次は 4/12 12:00', ''):
            self.assertIsNone(cm.unused_look(text, self.NOW), text)

    def test_report_moves_the_next_look_of_its_own_row_only(self):
        s = self.state()
        for r in s['ledger']['found']:
            r['revisit_at'] = '2015-04-12 09:00'
        items = [{'at': '2015-04-12 10:00', 'text': 'row-m 続ける: 次は 4/12 13:00 に見る'}]
        cm.absorb_row_reports(s, {'child-m': items}, {'child-m': 0}, now_s=self.NOW)
        self.assertEqual([r['revisit_at'] for r in s['ledger']['found']], ['2015-04-12 13:00', '2015-04-12 09:00'])
        items.append({'at': '2015-04-12 10:05', 'text': 'row-m 途中: 半分を数えた'})  # 時刻の無い報告は、決めた時刻を変えない
        cm.absorb_row_reports(s, {'child-m': items}, {'child-m': 1}, now_s=self.NOW)
        self.assertEqual(s['ledger']['found'][0]['revisit_at'], '2015-04-12 13:00')

    def test_reports_behind_another_report_are_absorbed_but_stay_unread(self):
        s = self.state()
        items = [{'at': '2015-04-12 10:00', 'text': '前に読んだ報告'},
                 {'at': '2015-04-12 10:01', 'text': 'row-m 途中: 上の 2 段階を数えた'},
                 {'at': '2015-04-12 10:02', 'text': '[タスク row-m] 済み: 全段階'},
                 {'at': '2015-04-12 10:03', 'text': 'row-n 途中: 別の担当の行'},  # 担当が持っていないタスクの報告は取り込まない
                 {'at': '2015-04-12 10:04', 'text': 'row-m 途中: 数え直し'}]
        done, pos, _ = self.absorb(s, items, 1)
        self.assertEqual((len(done), pos), (3, 3))  # 既読は、持っていないタスクの報告の手前まで。その後ろは転記した報告も窓口が読む
        row = s['ledger']['found'][0]
        self.assertIn('数え直し', row['status'])
        self.assertEqual(row['mover']['reported_at'], '2015-04-12 10:04')
        self.assertEqual(s['ledger']['found'][1]['status'], '数え始め')
        # 次の回: 窓口が書いた今の文を、もう転記した報告で書き戻さない。新しい報告は、時刻の分が同じでも転記する
        row['status'] = '棚の順を先に決める'
        self.assertEqual(self.absorb(s, items, pos), ([], 3, False))
        self.assertEqual(row['status'], '棚の順を先に決める')
        self.absorb(s, items + [{'at': '2015-04-12 10:04', 'text': 'row-m 続ける: 下の段'}], pos)
        self.assertIn('下の段', row['status'])

    def test_label_added_by_the_script_and_joined_ids_are_read(self):
        s = self.state()
        s['ledger']['found'][1]['mover']['name'] = 'child-m'
        done, pos, _ = self.absorb(s, [{'at': '2015-04-12 10:00', 'text': '棚の写真を撮った'},
                                       {'at': '2015-04-12 10:01', 'text': '担当の推定 (確認していない): row-m 続ける: 段を数えた'},
                                       {'at': '2015-04-12 10:02', 'text': 'row-n・row-m 続ける: 写真を待つ'}])
        self.assertEqual((done, pos), ([('child-m', 'row-m'), ('child-m', 'row-n'), ('child-m', 'row-m')], 0))
        self.assertIn('写真を待つ', s['ledger']['found'][0]['status'])

    def test_old_reports_do_not_overwrite_a_newer_status(self):
        # 入れた直後: たまっていた報告より後に窓口が書いた今の文と、持たせる前の報告
        old = [{'at': '2015-04-12 10:00', 'text': '棚の写真を撮った'}, {'at': '2015-04-12 10:05', 'text': 'row-m 続ける: 段を数えた'}]
        for status, handed, want in (('4/12 11:0x 窓口: 棚を替えた', '', False), ('4/12 09:5x 窓口: 渡した', '', True), ('4/12 10:0x 窓口: 答え待ち', '', False),
                                     ('4/12 窓口: 渡した', '', False), ('4/11 窓口: 渡した', '', True), ('渡した', '2015-04-12 10:30', False),
                                     ('渡した', '2015-04-12 10:05', True), ('%d/30 09:00 窓口: 渡した' % 12, '', True)):
            s = self.state()
            s['ledger']['found'][0].update(status=status, mover={'kind': 'child', 'name': 'child-m', 'handed_at': handed})
            done, _, touched = self.absorb(s, old)
            self.assertEqual((bool(done), touched), (want, True), status)
            self.assertEqual('段を数えた' in s['ledger']['found'][0]['status'], want, status)

    def test_first_report_on_the_day_a_dated_row_was_added_is_absorbed(self):
        # 足した時の文が日付だけで始まる行。足した後の報告は写し、足す前の報告と、別の日に足した行の文は今までどおり守る
        for added, want in (('2015-04-12 10:01', True), ('2015-04-12 10:05', True), ('2015-04-12 10:08', False), ('2015-04-11 09:00', False), ('', False)):
            s = self.state()
            s['ledger']['found'][0].update(status='4/12 朝の整理で足した', added_at=added)
            done, _, _ = self.absorb(s, [{'at': '2015-04-12 10:05', 'text': 'row-m 受けた: 段を数える'}])
            self.assertEqual(bool(done), want, added)

    def test_plain_reports_are_left_for_the_coordinator(self):
        self.assertEqual(self.absorb(self.state(), [{'at': 'a', 'text': '棚の写真を撮った'}]), ([], 0, False))


class UnmarkedDecisionReminder(unittest.TestCase):
    """扱いの記録 (mark) の無い本人の決定を、担当へ直に送って記録を求める (見回りの一覧に出すだけだと何日も残る)"""

    def test_old_unmarked_decisions_of_active_children_are_sent_once_per_half_day(self):
        import coord_decisions as cd
        now = time.time()
        rows = [{'id': 'd1-a', 'child': 'child-m', 'relayed_at': fmt(now - 2 * 86400) + ':00', 'title': '段階の高さ', 'choices': ['4 段階']},
                {'id': 'd2-a', 'child': 'child-m', 'relayed_at': fmt(now - 3600) + ':00'},  # 渡してから 1 日を過ぎていない
                {'id': 'd3-a', 'child': 'child-m', 'relayed_at': fmt(now - 2 * 86400) + ':00', 'mark': {'kind': 'in'}},
                {'id': 'd4-z', 'child': 'child-z', 'relayed_at': fmt(now - 2 * 86400) + ':00'}]  # 閉じた子の決定は、監査役が --by-coord で扱いを記録する
        got = cd.unmarked_reminders(rows, {'child-m'}, now, {})
        self.assertEqual({k: [r['id'] for r in v] for k, v in got.items()}, {'child-m': ['d1-a']})
        self.assertEqual(cd.unmarked_reminders(rows, {'child-m'}, now, {'d1-a': now - 3600}), {})
        self.assertIn('coord-decision mark', cd.unmarked_reminder_text(got['child-m']))

    def test_sync_live_sends_and_remembers(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(sync_live, 'DASH', d), \
                mock.patch.object(sync_live, 'DECISION_REMINDED', os.path.join(d, 'r.json')):
            now = time.time()
            with open(os.path.join(d, 'decisions.json'), 'w') as f:
                json.dump([{'id': 'd1-a', 'child': 'child-m', 'relayed_at': fmt(now - 2 * 86400) + ':00'}], f)
            sent, notified = [], {}
            sync_live.remind_unmarked_decisions({'children': [{'key': 'child-m'}]}, notified, now, send=lambda c, t: sent.append(c) or True)
            sync_live.remind_unmarked_decisions({'children': [{'key': 'child-m'}]}, notified, now + 60, send=lambda c, t: sent.append(c) or True)
            self.assertEqual(sent, ['child-m'])
            self.assertIn('d1-a', json.load(open(os.path.join(d, 'r.json'))))


if __name__ == '__main__':
    unittest.main()
