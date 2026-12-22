"""本人の答え・通知・受信箱を出来事の記録に書く処理 (coord_flow と sync_live の通知) のテスト。
記録に書くだけで、送る順番の列には入れない"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_events as ev  # noqa: E402
import coord_flow as cf  # noqa: E402
import runtime  # noqa: E402
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402

T0 = 1_447_000_000.0
CHILDREN = {'child-p': 'sid-0001', 'child-q': 'sid-0002'}
ITEM = {'id': 'item-a', 'kind': 'question', 'title': '棚の段階の数を 4 にするか', 'decide': '段階を 3 つのままにするか 4 つに増やすか', 'how': '選んだ段階の数を担当へ返す', 'child': 'child-p'}


class Temp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.events = os.path.join(tmp.name, 'events.jsonl')
        p = mock.patch.object(ev, 'EVENTS', self.events)
        p.start()
        self.addCleanup(p.stop)

    def view(self):
        return ev.load()


class RecordAnswer(Temp):
    def test_records_without_queue_or_delivery(self):
        ev_id = cf.record_answer(0, {'question_id': 'item-a', 'choices': ['4 段階']}, ITEM, 'child-p', CHILDREN)
        e = self.view()[ev_id]
        self.assertEqual((e['child'], e['answer_idx'], e['item']), ('child-p', 0, 'item-a'))
        self.assertNotIn('queue', e)
        self.assertNotIn('deliver', e)

    def test_same_answer_twice_is_one_event(self):
        a = cf.record_answer(0, {'question_id': 'item-a', 'choices': ['4 段階']}, ITEM, 'child-p', CHILDREN)
        self.assertEqual(a, cf.record_answer(0, {'question_id': 'item-a', 'choices': ['4 段階']}, ITEM, 'child-p', CHILDREN))

    def test_unknown_child_is_not_written(self):
        ev_id = cf.record_answer(0, {'question_id': 'item-a', 'choices': ['4 段階']}, dict(ITEM, child='child-z'), None, CHILDREN)
        self.assertNotIn('child', self.view()[ev_id])


class Notices(Temp):
    def test_notice_and_owner_child_chat_are_only_recorded(self):
        n = cf.record_notice('LEGEND', '凡例の通知')
        c = cf.record_owner_child_chat('child-p', '段階は 4 つにして')
        v = self.view()
        self.assertEqual((v[n]['kind'], v[c]['kind'], v[c]['child']), ('notice', 'owner_child_chat', 'child-p'))
        self.assertFalse(any('queue' in e for e in v.values()))

    def test_sync_live_notice_is_recorded_and_digested(self):
        sent = []
        with mock.patch.object(sync_live, '_send_to_coordinator_now', side_effect=lambda s, b: sent.append(s)), \
                mock.patch.object(sync_live, 'coord_digest_path', return_value=os.path.join(self.dir, 'digest.json')), mock.patch.object(sync_live, 'DASH', self.dir):
            sync_live.notify_coordinator('TODO-WAITING item-a', '待ち 3 時間')
            sync_live.notify_coordinator('SERVER-DOWN', '画面のサーバーが落ちた')
            sync_live.notify_coordinator('CHECK chk-a', '棚を見る')  # 時刻の決まった点検も、まとめで遅らせない
        self.assertEqual(sent, ['SERVER-DOWN', 'CHECK chk-a'])  # 急ぎの件名はまとめを待たずに送る
        self.assertEqual(sorted(e['subject'] for e in self.view().values()), ['CHECK chk-a', 'SERVER-DOWN', 'TODO-WAITING item-a'])
        self.assertTrue(os.path.exists(os.path.join(self.dir, 'digest.json')))

    def test_only_text_known_to_be_the_owners_is_owner_direct(self):
        # 実行環境や窓口が担当の会話に入れた文と、送り手の分からない文は、本人が担当の会話に書いた文に数えない
        def snapshot(messages):
            with FakeLayers(), mock.patch.object(sync_live, 'load_config', return_value={'children': {'child-p': 'sid-0001'}}), \
                    mock.patch.object(sync_live, 'agent_states', return_value={}), \
                    mock.patch.object(sync_live, 'tail', return_value={'messages': messages, 'working': False}), \
                    mock.patch.object(sync_live, 'read_reports', return_value=[]), mock.patch.object(sync_live, 'container_usage', return_value={}):
                return sync_live.snapshot(previous={})
        data, direct = snapshot([{'role': 'user', 'text': '段階の高さを先にそろえよう', 'at_ms': 1000, 'sender': 'owner'},
                                 {'role': 'user', 'text': '[自動の続き] 棚の数えを続ける', 'at_ms': 2000, 'sender': 'other'},
                                 {'role': 'user', 'text': '誰の文か分からない', 'at_ms': 3000}])
        self.assertEqual(direct['child-p'], ('段階の高さを先にそろえよう', 1000))
        self.assertEqual(data['children']['child-p']['direct_user_text'], '段階の高さを先にそろえよう')
        _, direct = snapshot([{'role': 'user', 'text': '誰の文か分からない', 'at_ms': 3000}])
        self.assertEqual(direct['child-p'], ('', None))

    def test_sync_live_direct_is_recorded_and_queued_for_digest(self):
        with mock.patch.object(sync_live, 'direct_pending_path', return_value=os.path.join(self.dir, 'dp.json')):
            sync_live.queue_direct('child-p', '段階は 3 つで足りる', T0)
        self.assertTrue(os.path.exists(os.path.join(self.dir, 'dp.json')))
        self.assertEqual([e['kind'] for e in self.view().values()], ['owner_child_chat'])


def inbox_msg(id_, sender, type_='status', at=T0, to=None, subject='棚の数え'):
    # 受信箱の時刻は UTC (末尾 Z)。宛先の既定は窓口 run-a の受信箱
    return {'id': id_, 'from_handle': f'session:{sender}', 'to_handle': to or runtime.run_handle('run-a'), 'type': type_,
            'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at)), 'subject': subject, 'body': '段階ごとの数'}


class RecordInbox(Temp):
    """受信箱の質問・通知・監査役からの文を、出来事の記録へ写す処理のテスト"""
    NAMES = {'session:sid-0001': 'child-p', 'session:sid-0009': 'auditor-a'}

    def record(self, msgs, **kw):
        return cf.record_inbox(msgs, 'run-a', self.NAMES, 'auditor-a', now_s=T0 + 60, **kw)

    def test_kinds_by_sender_and_type(self):
        self.record([inbox_msg('m-0001', 'sid-0001', 'question'), inbox_msg('m-0002', 'sid-0001'), inbox_msg('m-0003', 'sid-0009', 'question')])
        kinds = {v['msg_id']: (v['kind'], v.get('child')) for v in self.view().values()}
        self.assertEqual(kinds, {'m-0001': ('child_ask', 'child-p'), 'm-0002': ('child_flag', 'child-p'), 'm-0003': ('auditor', 'auditor-a')})

    def test_second_read_adds_nothing(self):
        msgs = [inbox_msg('m-0001', 'sid-0001', 'question')]
        self.assertEqual(len(self.record(msgs)), 1)
        self.assertEqual(self.record(msgs), [])
        self.assertEqual(len(self.view()), 1)

    def test_coordinator_own_sends_are_skipped(self):
        self.record([inbox_msg('m-0001', 'sid-0100'), inbox_msg('m-0002', 'sid-0001')], own='session:sid-0100')
        self.assertEqual([v['msg_id'] for v in self.view().values()], ['m-0002'])

    def test_unknown_sender_is_kept_with_its_handle(self):
        self.record([inbox_msg('m-0001', 'sid-0050')])
        (row,) = self.view().values()
        self.assertEqual((row['kind'], row.get('child'), row['sender']), ('child_flag', None, 'session:sid-0050'))

    def test_other_runs_and_old_messages_are_skipped(self):
        self.record([inbox_msg('m-0001', 'sid-0001', to=runtime.run_handle('run-b')), inbox_msg('m-0002', 'sid-0001', at=T0 - cf.INBOX_WINDOW_S - 3600)])
        self.assertEqual(self.view(), {})

    def test_nothing_is_queued(self):
        self.record([inbox_msg('m-0001', 'sid-0001', 'question')])
        self.assertFalse(any('queue' in v for v in self.view().values()))


class CoordinatorHandle(unittest.TestCase):
    def test_reads_registry(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'run-a.json'), 'w') as f:
                json.dump({'coordinator_session': 'sid-0100'}, f)
            with FakeLayers():  # 送り手の名前の形は実行環境が決める。アダプターが無ければ session:<id>
                self.assertEqual(cf.coordinator_handle('run-a', d), 'session:sid-0100')
            fake = "def session_handle(sid):\n    return 'from:' + sid\n"
            with FakeLayers(runtime={'impl': fake}):
                self.assertEqual(cf.coordinator_handle('run-a', d), 'from:sid-0100')
            self.assertIsNone(cf.coordinator_handle('run-z', d))
