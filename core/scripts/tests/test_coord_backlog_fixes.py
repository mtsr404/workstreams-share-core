"""窓口に溜まった待ちの数え方と通知の仕方。
- 担当の質問が「チケット: <ファイル>」で指すチケットを窓口が一覧に出したら (コピーから出した・出し直した場合も)、その質問を待ちから外す
- いちばん古い待ちが 30 分を超えたら、BUSY-DUE を監査役へ 30 分に 1 回だけ送り、窓口へは送らない"""
import calendar
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, os.path.join(HERE, '..'))
import layers  # noqa: E402
import coord_busy as cb  # noqa: E402
import coord_common  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402

NOW = calendar.timegm(time.strptime('2015-03-06T07:00:00', '%Y-%m-%dT%H:%M:%S'))
NAMES = {'session:s-a': 'helper-a', 'session:s-b': 'helper-b'}


def iso(minutes_ago):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(NOW - minutes_ago * 60))


def local(minutes_ago):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - minutes_ago * 60))


def question(id_, minutes_ago, body, frm='session:s-a'):
    return {'id': id_, 'type': 'question', 'from_handle': frm, 'to_handle': runtime.run_handle('run-a'), 'subject': '並びを見てほしい',
            'body': body, 'created_at': iso(minutes_ago)}


class ListedAsksClose(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'coord-points', 'legend-a.json')
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump({'item': {'title': '凡例の色を三つに減らす'}, 'points': {}}, f, ensure_ascii=False)

    def rows(self, state, messages=None):
        messages = messages or [question('q-001', 42, f'チケット: {self.path}')]
        return coord_common.open_child_asks(messages, 'run-a', state, {}, NOW, NAMES, due_s=0)

    def test_an_ask_closes_when_the_item_is_listed_from_the_child_file(self):
        self.assertEqual([r['id'] for r in self.rows({})], ['q-001'])  # チケットを出す前は待ちに残る
        state = {'todo': [{'id': 'legend-a', 'from_child': self.path, 'child': 'helper-a', 'drafted_at': local(33)}]}
        self.assertEqual(self.rows(state), [])

    def test_a_copied_item_closes_by_the_same_child_and_title(self):
        # チケットのファイルを別の場所へコピー、コピーから出したとき
        state = {'questions': [{'id': 'legend-a', 'from_child': '/tmp/copy-a/item.json', 'child': 'helper-a',
                                'title': '凡例の色を三つに減らす', 'drafted_at': local(28), 'status': 'closed'}]}
        self.assertEqual(self.rows(state), [])
        other = {'questions': [{**state['questions'][0], 'child': 'helper-b'}]}
        self.assertEqual(len(self.rows(other)), 1)  # 題が同じでも担当が違うチケットでは外さない

    def test_an_older_item_with_the_same_title_does_not_close_a_new_ask(self):
        # 質問より前に出ていた同じチケットでは外さない
        state = {'todo': [{'id': 'legend-a', 'from_child': self.path, 'child': 'helper-a', 'drafted_at': local(95)}]}
        self.assertEqual(len(self.rows(state)), 1)

    def test_a_redo_revised_from_the_child_file_closes_but_an_unrelated_revise_does_not(self):
        # ファイルを書き換えてから質問が届き、その後に revise で出し直したとき
        os.utime(self.path, (NOW - 50 * 60, NOW - 50 * 60))
        redo = {'todo': [{'id': 'legend-a', 'from_child': self.path, 'child': 'helper-a',
                          'drafted_at': local(95), 'revised_at': local(12)}]}
        self.assertEqual(self.rows(redo), [])
        # 出し直しが質問より前なら外さない
        self.assertEqual(len(self.rows({'todo': [{**redo['todo'][0], 'revised_at': local(64)}]})), 1)
        # 出し直しの後にファイルがまた書き換わったら、その内容はまだ出ていないので外さない
        os.utime(self.path, (NOW - 6 * 60, NOW - 6 * 60))
        self.assertEqual(len(self.rows(redo)), 1)

    def test_a_redo_revised_from_a_copy_closes_by_the_same_child_and_title(self):
        # コピーから revise で出し直したときも、担当と題で突き合わせる
        os.utime(self.path, (NOW - 50 * 60, NOW - 50 * 60))
        state = {'questions': [{'id': 'legend-a', 'from_child': '/tmp/copy-a/item.json', 'child': 'helper-a',
                                'title': '凡例の色を三つに減らす', 'drafted_at': local(95), 'revised_at': local(12)}]}
        self.assertEqual(self.rows(state), [])
        other = {'questions': [{**state['questions'][0], 'child': 'helper-b'}]}
        self.assertEqual(len(self.rows(other)), 1)

    def test_asks_without_an_item_line_are_untouched(self):
        state = {'todo': [{'id': 'item-z', 'from_child': self.path, 'child': 'helper-a', 'drafted_at': local(2)}]}
        self.assertEqual(len(self.rows(state, [question('q-002', 42, '目盛りの単位を聞きたい')])), 1)


class BusyGoesToTheAuditor(unittest.TestCase):
    def test_over_30_minutes_rings_once_per_half_hour_with_the_waiting_list(self):
        notified = {}
        rows = [f'41 分 {layers.child_word()}の質問 q-003 helper-b: 目盛りの刻み']
        self.assertIsNone(cb.busy_notification({'oldest_min': 25, 'waiting': 2}, rows, notified, NOW))
        subject, body = cb.busy_notification({'oldest_min': 41, 'waiting': 7}, rows, notified, NOW)
        self.assertEqual(subject, 'BUSY-DUE 最古 41 分・待ち 7 件')
        self.assertIn('q-003', body)
        self.assertIn('child-asks done', body)
        self.assertIsNone(cb.busy_notification({'oldest_min': 55, 'waiting': 7}, rows, notified, NOW + 1700))
        self.assertIsNotNone(cb.busy_notification({'oldest_min': 70, 'waiting': 8}, rows, notified, NOW + 1801))

    def test_waiting_rows_name_asks_answers_and_old_drafts_oldest_first(self):
        messages = [question('q-004', 47, '質問の内容', frm='session:s-b'), question('q-005', 4, '質問の内容')]
        answers = [{'question_id': 'item-b', 'at': local(22)}, {'question_id': 'done', 'at': local(88), 'processed_at': 'x'}]
        state = {'todo_drafts': [{'id': 'item-c', 'child': 'helper-c', 'title': '凡例の次の質問', 'drafted_at': local(95)},
                                 {'id': 'fresh', 'title': '置いたばかりの案', 'drafted_at': local(2)}]}
        rows = cb.waiting_rows(NOW, 'run-a', messages, answers, state=state, done={})
        self.assertTrue(rows[0].startswith('95 分 出していない下書き item-c'))
        self.assertTrue(rows[1].startswith(f'47 分 {layers.child_word()}の質問 q-004'))
        self.assertIn('本人の答え item-b', ' '.join(rows))
        self.assertNotIn('fresh', ' '.join(rows))
        self.assertNotIn(' done', ' '.join(rows))

    def test_record_busy_sends_to_the_auditor_not_the_coordinator(self):
        with tempfile.TemporaryDirectory() as dash:
            due = os.path.join(dash, 'due-notified.json')
            msgs = [question('q-004', 47, '質問の内容', frm='session:s-b')]
            with mock.patch.object(sync_live, 'load_config', return_value={'run_id': 'run-a', 'auditor': 'rev-a'}), \
                    mock.patch.object(sync_live, 'DUE_NOTIFIED', due), mock.patch.object(sync_live, 'ANSWERS', os.path.join(dash, 'a.json')), \
                    mock.patch.object(sync_live, 'STATE', os.path.join(dash, 's.json')), mock.patch.object(cb, 'BUSY', os.path.join(dash, 'busy.jsonl')), \
                    mock.patch.object(coord_common, 'read_child_asks', return_value={}), \
                    mock.patch.object(sync_live, 'send_to_child', return_value=True) as to_auditor, \
                    mock.patch.object(sync_live, 'notify_coordinator') as coordinator:
                p = sync_live.record_busy(NOW, inbox=lambda *a: (msgs, None))
                self.assertEqual(p['oldest_min'], 47)
                self.assertEqual(to_auditor.call_args[0][0], 'rev-a')
                self.assertTrue(to_auditor.call_args[0][1].startswith('BUSY-DUE'))
                coordinator.assert_not_called()
                sync_live.record_busy(NOW + 60, inbox=lambda *a: (msgs, None))
                self.assertEqual(to_auditor.call_count, 1)  # 30 分たつまでは送り直さない
                with open(due) as f:
                    self.assertIn('busy_due_s', json.load(f))

    def test_report_that_only_needs_reading_is_listed_once(self):
        # 読むだけで済む報告は待ちに数えず、依頼を書いた報告だけを数える
        t0 = time.mktime(time.strptime('2015-03-07 13:00', '%Y-%m-%d %H:%M'))
        report = {'at': '2015-03-07 06:50', 'text': '凡例の色を二つに減らした'}
        ask = {'at': '2015-03-07 13:04', 'text': '窓口に頼むこと: 試しのフォルダを一つ貸してほしい'}
        unread = {'helper-d': [report]}
        with tempfile.TemporaryDirectory() as dash:
            due = os.path.join(dash, 'due-notified.json')
            sent = []
            # 返事の記録 (events.jsonl) は空とみなす。返事の無いときに、報告に書いた依頼が待ちに入るかを見る
            with mock.patch.object(cb, 'last_coord_replies', return_value={}), \
                    mock.patch.object(sync_live, 'load_config', return_value={'auditor': 'rev-a', 'run_id': 'run-a'}), \
                    mock.patch.object(sync_live, 'DUE_NOTIFIED', due), mock.patch.object(sync_live, 'ANSWERS', os.path.join(dash, 'a.json')), \
                    mock.patch.object(sync_live, 'STATE', os.path.join(dash, 's.json')), mock.patch.object(cb, 'BUSY', os.path.join(dash, 'busy.jsonl')), \
                    mock.patch.object(coord_common, 'read_child_asks', return_value={}):
                send = lambda *a: sent.append(a) or True  # noqa: E731
                inbox = lambda *a: ([], None)  # noqa: E731
                # 依頼を含まない報告は待ちに入らない
                p = sync_live.record_busy(t0, inbox=inbox, unread_reports=lambda: unread, send=send)
                self.assertEqual(p['reports'], 0)
                self.assertEqual(sent, [])
                # 依頼を含む報告は、担当の質問と同じく待ちの一覧に載る
                unread = {'helper-d': [report], 'helper-e': [ask]}
                sync_live.record_busy(t0 + 3600 + 1, inbox=inbox, unread_reports=lambda: unread, send=send)
                self.assertEqual(len(sent), 1)
                self.assertIn(f'{layers.child_word()}の依頼 (報告に書いた) helper-e', sent[0][2])
                self.assertNotIn('helper-d [2015-03-07 06:50]', sent[0][2])


if __name__ == '__main__':
    unittest.main()
