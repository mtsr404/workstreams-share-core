"""窓口がどれだけ立て込んでいるかを表す点 (coord_busy) と、見回りが点を記録に足す処理 (record_busy) のテスト"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_busy as cb  # noqa: E402
import sync_live  # noqa: E402

T0 = 1_447_132_400  # 正時から 800 秒ずれた時刻 (T0 % 3600 = 800)
RUN = 'run-a'


def msg(age_s, type_='status', to=f'run:{RUN}', id_=None, thread=None, read=True):
    """受信箱の 1 行。届けた時点で既読にする実行環境もあるので、既定を既読にして、既読でも数えることを確認する"""
    at = datetime.fromtimestamp(T0 - age_s, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'id': id_ or f'm-{age_s}_{type_}', 'type': type_, 'thread_id': thread, 'to_handle': to, 'created_at': at, 'read': read}


def answer(age_s, processed=False):
    a = {'question_id': f'q{age_s}', 'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(T0 - age_s))}
    if processed:
        a['processed_at'] = '2015-03-26 07:25'
    return a


class Point(unittest.TestCase):
    def test_open_child_questions_are_waiting_even_when_marked_read(self):
        messages = [msg(240, 'question', id_='msg-a'), msg(1500, 'question', id_='msg-b'), msg(45), msg(20, 'question', to='run:run-b')]
        p = cb.point(T0, RUN, messages, [])
        self.assertEqual((p['t'], p['waiting'], p['asks'], p['oldest_min'], p['arrived_10m']), (T0, 2, 2, 25, 2))

    def test_replied_and_closed_questions_are_not_waiting(self):
        messages = [msg(840, 'question', id_='msg-a'), msg(780, 'question', id_='msg-b'), msg(720, 'question', id_='msg-c'),
                    msg(660, 'question', id_='msg-d'), msg(120, 'status', id_='msg-r', thread='msg-a')]
        state = {'todo': [{'id': 'item-a', 'reply_to': 'msg-b'}]}
        p = cb.point(T0, RUN, messages, [], state=state, done={'msg-c': {'via': 'done'}})
        self.assertEqual((p['waiting'], p['oldest_min']), (1, 11))  # 残るのは msg-d だけ

    def test_reply_sent_to_the_child_closes_the_question(self):
        # 窓口の reply は宛先が担当なので、窓口宛てだけを見ると返し済みの質問が待ちに残る
        child = 'session:child-a'
        messages = [msg(15000, 'question', id_='msg-q'), msg(14000, 'status', to=child, id_='msg-r', thread='msg-q'),
                    msg(540, 'question', id_='msg-b')]
        p = cb.point(T0, RUN, messages, [])
        self.assertEqual((p['waiting'], p['asks'], p['oldest_min']), (1, 1, 9))
        self.assertEqual(p['arrived_10m'], 1)  # 届いた数に入るのは窓口宛ての分だけで、担当への reply は入れない

    def test_questions_older_than_six_hours_are_not_counted(self):
        # 返事をせずに済んだ古い質問が、待ちの数に残り続けないようにする
        p = cb.point(T0, RUN, [msg(cb.ASK_WINDOW_S + 60, 'question'), msg(cb.ASK_WINDOW_S - 60, 'question')], [])
        self.assertEqual(p['waiting'], 1)

    def test_pending_answers_add_to_waiting_with_their_age(self):
        answers = [answer(1380), answer(150, processed=True), answer(90), {'question_id': 'item-no-time'}]
        p = cb.point(T0, RUN, [msg(270, 'question')], answers)
        self.assertEqual((p['waiting'], p['asks'], p['answers'], p['oldest_min']), (4, 1, 3, 23))

    def test_empty_is_zero(self):
        p = cb.point(T0, RUN, [], [])
        self.assertEqual((p['waiting'], p['oldest_min'], p['arrived_10m'], p['asks'], p['answers']), (0, 0, 0, 0, 0))

    def test_fractional_seconds_and_camel_case_time_are_read(self):
        frac = dict(msg(360, 'question', id_='msg-f'), created_at=msg(360)['created_at'][:-1] + '.250Z')
        # 送った時刻を別の鍵で出す実行環境は、アダプターの normalize_message が created_at にそろえる (ここでは試しのアダプター)
        camel = {'id': 'msg-g', 'type': 'question', 'to_handle': f'run:{RUN}', 'createdAt': msg(30)['created_at']}
        fix = lambda m: {**m, 'created_at': m.get('created_at') or m.get('createdAt')}  # noqa: E731
        with mock.patch.object(cb.runtime, 'normalize_message', fix):
            p = cb.point(T0, RUN, [frac, camel], [])
        self.assertEqual((p['waiting'], p['oldest_min'], p['arrived_10m']), (2, 6, 2))

    def test_messages_without_time_are_skipped(self):
        self.assertEqual(cb.point(T0, RUN, [{'id': 'msg-h', 'type': 'question', 'to_handle': f'run:{RUN}'}], [])['waiting'], 0)


class AppendRead(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'busy.jsonl')

    def pt(self, t, w=1):
        return {'t': t, 'waiting': w, 'oldest_min': 0, 'arrived_10m': 0, 'answers': 0, 'stuck': 0}

    def test_read_returns_only_last_six_hours(self):
        for t in (T0 - 7 * 3600, T0 - 5 * 3600, T0):
            cb.append(self.pt(t), self.path)
        self.assertEqual([r['t'] for r in cb.read(self.path, now_s=T0)], [T0 - 5 * 3600, T0])

    def lines(self):
        with open(self.path) as f:
            return len(f.readlines())

    def test_trim_drops_points_older_than_one_day_once_the_head_is_an_hour_past(self):
        for t in (T0 - 24 * 3600 - 1800, T0 - 23 * 3600, T0 - 60):
            cb.append(self.pt(t), self.path, now_s=T0 - 60)
        self.assertEqual(self.lines(), 3)  # 先頭が 1 日と 30 分前のうちは、ファイルを書き直さない
        cb.append(self.pt(T0 + 3600), self.path)  # 先頭が 1 日と 1 時間を過ぎた
        self.assertEqual([r['t'] for r in cb.read(self.path, 10 * cb.KEEP_S, now_s=T0)], [T0 - 23 * 3600, T0 - 60, T0 + 3600])

    def test_unreadable_head_is_rewritten_away(self):
        with open(self.path, 'w') as f:
            f.write('{"t": null}\n')
        cb.append(self.pt(T0), self.path)
        self.assertEqual(self.lines(), 1)

    def test_trim_does_not_depend_on_the_minute_of_the_hour(self):
        # 落とすかどうかを正時の前後で決めないので、点を足す間隔が 1 分より長くても古い点は落ちる
        cb.append(self.pt(T0 - 3 * cb.KEEP_S), self.path)
        cb.append(self.pt(T0), self.path)
        self.assertEqual(self.lines(), 1)

    def test_broken_lines_and_missing_file_are_ignored(self):
        self.assertEqual(cb.read(self.path, now_s=T0), [])
        with open(self.path, 'w') as f:
            f.write('{broken\n123\n[1]\n{"t": "x"}\n' + json.dumps(self.pt(T0)) + '\n')
        self.assertEqual(len(cb.read(self.path, now_s=T0)), 1)


class RecordBusy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.busy = os.path.join(tmp.name, 'busy.jsonl')
        for p in (mock.patch.object(cb, 'BUSY', self.busy), mock.patch.object(sync_live, 'read_json', lambda path, default: [])):
            p.start()
            self.addCleanup(p.stop)

    def config(self, flow):
        return mock.patch.object(sync_live, 'load_config', lambda: {'run_id': RUN, 'flow': flow})

    def test_records_point_from_inbox(self):
        seen = []
        with self.config('legacy'):
            p = sync_live.record_busy(T0, inbox=lambda cfg, limit, session, timeout: (seen.append((session, timeout)) or [msg(120, 'question')], None))
        self.assertEqual(p['waiting'], 1)
        self.assertEqual(seen, [(None, sync_live.BUSY_INBOX_TIMEOUT_S)])  # 担当宛ての reply も数えに使うので宛先で絞らずに読み、待つ時間は短くする
        self.assertEqual(cb.read(self.busy, now_s=T0), [p])

    def test_unreadable_inbox_leaves_a_gap(self):
        with self.config('events'):
            self.assertIsNone(sync_live.record_busy(T0, inbox=lambda cfg, limit, session, timeout: (None, 'TimeoutExpired')))
        self.assertFalse(os.path.exists(self.busy))

    def test_without_run_id_records_nothing(self):
        with mock.patch.object(sync_live, 'load_config', lambda: {'flow': 'legacy'}):
            self.assertIsNone(sync_live.record_busy(T0, inbox=lambda *a: ([msg(1)], None)))
        self.assertFalse(os.path.exists(self.busy))


class Queue(unittest.TestCase):
    """順番待ちの列の並び: 先頭に本人の答え、同じチケットは新しい版だけを残し、status は列に入れない"""
    def ask(self, age_s, id_, draft=None, frm='h-c'):
        m = msg(age_s, 'question', id_=id_)
        m.update({'from_handle': frm, 'subject': f's {id_}', 'body': f'チケット: /x/.scratch/coord-points/{draft}' if draft else ''})
        return m

    def test_order_versions_and_status(self):
        messages = [self.ask(2700, 'msg-old', 'legend-3.json'), self.ask(420, 'msg-new', 'legend-4.json'),
                    self.ask(1500, 'msg-other', 'axis-2.json'), self.ask(2100, 'msg-nodraft'), msg(4000)]
        rows, superseded = cb.queue_rows(T0, RUN, messages, [answer(75)], {})
        self.assertEqual([r['id'] for r in rows], ['q75', 'msg-nodraft', 'msg-other', 'msg-new'])
        self.assertEqual(superseded, ['msg-old'])
        self.assertEqual(rows[0]['kind'], 'answer')

    def test_other_child_same_name_is_not_a_version(self):
        messages = [self.ask(2700, 'msg-a', 'chart-1.json', frm='h-a'), self.ask(420, 'msg-b', 'chart-2.json', frm='h-b')]
        rows, superseded = cb.queue_rows(T0, RUN, messages, [], {})
        self.assertEqual((len(rows), superseded), (2, []))

    def test_done_ask_and_processed_answer_are_out(self):
        rows, _ = cb.queue_rows(T0, RUN, [self.ask(420, 'msg-a')], [answer(75, processed=True)], {}, done={'msg-a': {}})
        self.assertEqual(rows, [])

    def test_record_busy_writes_queue_and_marks_old_versions(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        messages = [self.ask(2700, 'msg-old', 'legend-1.json'), self.ask(420, 'msg-new', 'legend-2.json')]
        with mock.patch.object(sync_live, 'load_config', return_value={'run_id': RUN}), \
             mock.patch.object(cb, 'BUSY', os.path.join(d, 'b.jsonl')), \
             mock.patch.object(sync_live, 'read_json', side_effect=lambda p, default: default), \
             mock.patch.object(sync_live.coord_common, 'read_child_asks', return_value={}), \
             mock.patch.object(sync_live.coord_common, 'mark_child_asks') as mark, \
             mock.patch('time.time', return_value=T0):
            sync_live.record_busy(T0, inbox=lambda *a: (messages, None), unread_reports=lambda: {})
        mark.assert_called_once()
        self.assertEqual(mark.call_args[0][:2], (['msg-old'], 'superseded'))
        self.assertEqual([r['id'] for r in json.load(open(os.path.join(d, 'coord-queue.json')))['rows']], ['msg-new'])

    def queued(self, age_s, routed=(), holds=None, **config):
        """下書き付きの質問 1 通と下書きの無い質問 1 通が届いているときに、窓口のキューに載る id"""
        import coord_route
        with tempfile.TemporaryDirectory() as d:
            draft = os.path.join(d, 'legend-2.json')
            open(draft, 'w').close()
            messages = [{**self.ask(age_s, 'msg-draft'), 'body': f'チケット: {draft}'}, self.ask(age_s, 'msg-plain')]
            with open(os.path.join(d, 'shadow.jsonl'), 'w', encoding='utf-8') as f:
                f.writelines(json.dumps({'msg_id': m}) + '\n' for m in routed)
            with open(os.path.join(d, 'holds.json'), 'w', encoding='utf-8') as f:
                json.dump(holds or {}, f)
            with mock.patch.object(sync_live, 'load_config', return_value={'run_id': RUN, 'route': 'live', **config}), \
                 mock.patch.object(cb, 'BUSY', os.path.join(d, 'b.jsonl')), \
                 mock.patch.object(coord_route, 'SHADOW', os.path.join(d, 'shadow.jsonl')), \
                 mock.patch.object(coord_route, 'HOLDS', os.path.join(d, 'holds.json')), \
                 mock.patch.object(sync_live, 'read_json', side_effect=lambda p, default: default), \
                 mock.patch.object(sync_live.coord_common, 'read_child_asks', return_value={}), \
                 mock.patch.object(sync_live.coord_common, 'child_handles', return_value={'h-c': 'child-c'}):
                sync_live.record_busy(T0, inbox=lambda *a: (messages, None), unread_reports=lambda: {})
            with open(os.path.join(d, 'coord-queue.json'), encoding='utf-8') as f:
                return sorted(r['id'] for r in json.load(f)['rows'])

    def test_draft_the_script_has_not_routed_is_not_handed_to_the_coordinator(self):
        both = ['msg-draft', 'msg-plain']
        self.assertEqual(self.queued(60), ['msg-plain'])
        self.assertEqual(self.queued(599), ['msg-plain'])
        self.assertEqual(self.queued(601), both)  # 10 分たっても動かなければ窓口が受ける
        self.assertEqual(self.queued(60, routed=['msg-draft']), both)  # 振り分けて窓口に回った
        self.assertEqual(self.queued(60, holds={'child-c': {'reason': '色を決め直す'}}), both)
        self.assertEqual(self.queued(60, route='shadow'), both)


if __name__ == '__main__':
    unittest.main()
