"""見回りと監視の読み違いを減らす決まり: 別のリポジトリの PR・過ぎた予定・答えた後のカード・待ちの付け替え・注意"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_compact  # noqa: E402
import coord_decisions  # noqa: E402
import coord_item_checks as ic  # noqa: E402
import coord_route  # noqa: E402
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402

NOW = time.mktime((2015, 4, 7, 15, 0, 0, 0, 0, -1))
REPOS = {'layer.json': {'repos': {'': 'o/shop', 'depot': 'o/shop-depot'}}}


class PrRefs(unittest.TestCase):
    def test_other_repo_lists_and_home(self):
        with FakeLayers(project=REPOS):
            self.assertEqual(cc.text_pr_refs('depot #91・#92 を待つ。#431 も'), ['depot#91', 'depot#92', '431'])
            self.assertEqual(cc.text_pr_refs('#92 を待つ', 'shop-depot', lambda r: {'state': 'open'}), ['depot#92'])
            self.assertEqual(cc.text_pr_refs('#92 を待つ'), [])  # 主のリポジトリの 2 桁は番号と読まない
            self.assertEqual(cc.pr_field_refs('#431・depot #92'), ['#431', 'depot#92'])
            for value, want in (([431, 432, 433], ['#431', '#432', '#433']), (['431', '#432'], ['#431', '#432']), ([431], ['#431']), (['431'], ['#431']),
                                (['depot #92', 431, 'depot#93'], ['depot#92', '#431', 'depot#93']), ('431, 432', ['#431', '#432']), (431, ['#431']),
                                ([], []), ([None, ''], []), (None, [])):
                self.assertEqual(cc.pr_field_refs(value), want, value)

    def test_waits_on_several_prs_until_all_are_in(self):
        state = {'children': [{'key': 'child-a', 'stage': '待ち: #431 と #432 が入るのを待つ'}]}
        with FakeLayers(project=REPOS):
            one = cc.card_waits_on_merged_pr(state, lambda r: {'state': 'merged' if r == '431' else 'open', 'base': 'b'})
            both = cc.card_waits_on_merged_pr(state, lambda r: {'state': 'merged', 'base': 'b'})
        self.assertEqual((one, [x[1] for x in both]), ([], ['#431', '#432']))

    def test_own_pr_authors(self):
        prs = [{'ref': '#431', 'author': 'me'}, {'ref': '#432', 'author': 'someone'}, {'ref': '#433'}]
        with FakeLayers(project=REPOS):
            self.assertEqual([p['ref'] for p in cc.prs_without_rows({}, prs, {'own_pr_authors': ['me']})], ['#431', '#433'])
            self.assertEqual(len(cc.prs_without_rows({}, prs, {})), 3)

    def test_row_that_waits_to_start_is_not_closed(self):
        state = {'ledger': {'found': [{'id': 'row-a', 'pr': '#431', 'status': '', 'blocked_by': [{'on': '#431'}]}]}}
        with FakeLayers(project=REPOS):
            done = cc.close_rows_on_merged_pr(state, '2015-04-07 15:00', pr=lambda n: {'state': 'merged', 'base': 'b', 'merged_at': '2015-04-07T05:00:00Z'})
        self.assertEqual(done[0][2], 'start')
        self.assertNotIn('blocked_by', state['ledger']['found'][0])


class Cards(unittest.TestCase):
    def card(self, **kw):
        return {'children': [{'key': 'child-a', **kw}]}

    def test_stage_past_its_time(self):
        self.assertEqual(len(cc.past_card_next(self.card(stage='待ち: 4/6 10:00 の回'), NOW, field='stage')), 1)
        self.assertEqual(cc.past_card_next(self.card(stage='待ち: 4/6 10:00 の回、次は 4/8 10:00'), NOW, field='stage'), [])
        self.assertEqual(cc.past_card_next(self.card(stage='実装 4/6 10:00'), NOW, field='stage'), [])

    def test_result_read_later_the_same_day(self):
        self.assertEqual(cc.past_card_next(self.card(next='4/7 12:00 の回の結果を 18:00 に見る'), NOW), [])

    def test_answer_gives_thirty_minutes_and_only_the_same_sentence_counts(self):
        state = {'questions': [{'id': 'ask-shelf', 'status': 'closed'}], **self.card(stage='ask-shelf の答え待ち')}
        at = lambda s: time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - s))  # noqa: E731
        self.assertEqual(cc.card_waits_on_answered_item(state, [{'question_id': 'ask-shelf', 'at': at(60)}], NOW), [])
        old = [{'question_id': 'ask-shelf', 'at': at(7200)}]
        self.assertEqual(len(cc.card_waits_on_answered_item(state, old, NOW)), 1)
        state['children'][0]['stage'] = 'ask-shelf を受けて直した。看板の色の答え待ち'
        self.assertEqual(cc.card_waits_on_answered_item(state, old, NOW), [])

    def test_row_that_needs_a_closed_child(self):
        state = {'children_archived': [{'key': 'shelf-worker'}], 'ledger': {'found': [{'id': 'row-a', 'needs': 'shelf-worker が並べ替える'}], 'on_hold': [{'id': 'row-b', 'needs': 'shelf-worker が並べ替える'}]}}
        rows = cc.rows_needing_closed_child(state)
        self.assertEqual((len(rows), 'row-a' in rows[0]), (1, True))


class OwnerWaits(unittest.TestCase):
    def test_replaced_item_moves_the_wait(self):
        state = {'ledger': {'found': [{'id': 'row-a', 'mover': {'kind': 'owner', 'name': 'ask-a'}}]}}
        self.assertEqual(cc.retarget_owner_waits(state, ['ask-a'], 'ask-b'), ['row-a'])
        self.assertEqual(state['ledger']['found'][0]['mover'], {'kind': 'owner', 'name': 'ask-b', 'replaced': 'ask-a'})

    def test_item_being_remade_still_counts(self):
        state = {'ledger': {'found': [{'id': 'row-a', 'status': '本人の答え待ち ask-a'}]}, 'todo_waiting': [{'id': 'ask-a'}]}
        self.assertEqual(cc.owner_wait_rows_without_item(state), [])
        self.assertEqual(len(cc.owner_wait_rows_without_item({**state, 'todo_waiting': []})), 1)


class Neglect(unittest.TestCase):
    def test_what_a_row_waits_for(self):
        state = {'todo': [{'id': 'ask-own', 'ledger_row': 'row-a'}, {'id': 'ask-other', 'ledger_row': 'row-z'}],
                 'ledger': {'found': [{'id': 'row-a', 'mover': {'kind': 'owner', 'name': 'ask-own'}, 'status': 'ask-own の答えを待つ'},
                                      {'id': 'row-b', 'mover': {'kind': 'owner', 'name': 'ask-other'}},
                                      {'id': 'row-c', 'mover': {'kind': 'child', 'name': 'child-a'}, 'status': 'ask-other の答えを待っている'},
                                      {'id': 'row-d', 'blocked_by': [{'on': 'row-a'}]}, {'id': 'row-e', 'status': '作っている'}],
                            'on_hold': [{'id': 'row-f', 'blocked_by': [{'on': 'row-a'}]}]}}
        self.assertEqual(cc.row_waits(state), {'row-b': 'ask-other', 'row-c': 'ask-other', 'row-d': 'row-a'})

    def test_last_move_is_read_from_the_row(self):
        rows = [{'id': 'row-a', 'status': '4/5 にラベルを並べた', 'mover': {'at': '2015-04-02 10:10'}}, {'id': 'row-b', 'status': '4/20 に始める'}, {'id': 'row-c'}]
        self.assertEqual(cc.row_moved({'ledger': {'found': rows}}, NOW), {'row-a': '2015-04-05 23:59'})


class Warnings(unittest.TestCase):
    def test_asked_again_after_no(self):
        past = [{'question_id': 'ask-old', 'title': '棚卸しの集計を夜間に自動で流す', 'choices': ['作らない'], 'answered_at': '2015-03-02 09:00'}]
        item = {'id': 'ask-new', 'title': '棚卸しの集計を夜間に自動で流す', 'decide': '作るか'}
        self.assertEqual(len(ic.past_no_build_warnings(item, past)), 1)
        self.assertEqual(ic.past_no_build_warnings({**item, 'why': 'ask-old から変わった点'}, past), [])

    def test_bundle_and_page_url(self):
        self.assertTrue(ic.bundled_features_warnings({'title': '要望 2 件', 'options': [{'label': '両方作る'}]}))
        item = {'why': '見本は http://localhost:8123/shelf'}
        self.assertTrue(ic.page_url_without_open_warnings(item))
        self.assertEqual(ic.page_url_without_open_warnings({**item, 'open': [{'kind': 'url', 'url': 'http://localhost:8123/shelf'}]}), [])

    def test_target_to_open_needs_a_button(self):
        base = {'kind': 'action', 'title': '棚の図を差し替える', 'decide': '図を差し替えたか', 'how': 'https://example.test/shelf を開いて、差し替えを押す'}
        self.assertTrue(ic.open_target_missing_errors(base))
        self.assertTrue(ic.open_target_missing_errors({**base, 'evidence': ['https://example.test/shelf']}))
        for ok in ({'open': [{'kind': 'url', 'url': 'https://example.test/shelf'}]}, {'acts': [{'kind': 'open', 'url': 'https://example.test/shelf'}]},
                   {'acts': [{'kind': 'copy', 'path': '/x/a.txt'}]},  # 人に貼る文
                   {'how': '担当の人に会って、棚の場所を伝える'}, {'how': '伝えたら「済んだ」を押す', 'why': '元の表は https://example.test/shelf'},
                   {'kind': 'question'}):
            self.assertEqual(ic.open_target_missing_errors({**base, **ok}), [], ok)
        with FakeLayers(project={'layer.json': {'open_target_approvals': ['print']}}):
            self.assertTrue(ic.open_target_missing_errors({**base, 'kind': 'question', 'approval': ['print']}))

    def test_work_on_a_site_needs_a_button_to_that_page(self):
        base = {'kind': 'action', 'title': '地図のサイトにログインする', 'decide': 'ログインしたか', 'how': '終わったら「済んだ」を押す'}
        page = 'https://example.test/login'
        self.assertIn('ログインする', ic.open_target_missing_errors(base)[0])
        self.assertTrue(ic.open_target_missing_errors({**base, 'open': [{'kind': 'url', 'url': page}]}))  # ログインしていない画面で開く
        for ok in ({'open': [{'kind': 'browser', 'url': page}]}, {'open': [{'kind': 'url', 'url': 'http://localhost:8123/start'}]},
                   {'how': '下の 1 行をターミナルで流す'}, {'kind': 'question'}):
            self.assertEqual(ic.open_target_missing_errors({**base, **ok}), [], ok)
        self.assertTrue(ic.open_target_missing_errors({'kind': 'question', 'title': '地図のサイトで本人確認を 1 回してほしい'}))

    def test_a_page_left_open_is_refused_even_with_a_button(self):
        for why in ('ブラウザに出ている画面で押す', 'ブラウザ (仕事用) で開いてある画面で押す', 'ブラウザにタブを開いておいた'):
            item = {'kind': 'question', 'title': '地図を見る', 'why': why, 'open': [{'kind': 'browser', 'url': 'https://example.test/'}]}
            self.assertTrue(ic.open_target_missing_errors(item), why)
        for why in ('ブラウザで開いているサイトの名前を記録する', '前面に出たことのあるアプリだけを並べる'):
            self.assertEqual(ic.open_target_missing_errors({'kind': 'question', 'title': '記録の範囲', 'why': why}), [], why)

    def test_quick_redo(self):
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - 120))
        self.assertTrue(ic.quick_redo_warning({'note': 'あ' * 300, 'at': at}, NOW))
        self.assertEqual(ic.quick_redo_warning({'note': 'あ' * 30, 'at': at}, NOW), '')
        self.assertEqual(ic.quick_redo_warning({'note': 'あ' * 300, 'at': at}, NOW + 3600), '')

    def test_operation_answer_is_marked(self):
        self.assertEqual(coord_decisions.operation_mark({'choices': ['マージした']}, 'n')['kind'], 'none')
        self.assertIsNone(coord_decisions.operation_mark({'choices': ['マージした'], 'note': '色も直して'}, 'n'))
        self.assertIsNone(coord_decisions.operation_mark({'choices': ['案 2']}, 'n'))


class RouteReplied(unittest.TestCase):
    MSGS = [{'id': 'm1', 'from_handle': 'c', 'body': 'チケット: /nowhere/a.json', 'created_at': '2015-04-07T01:02:03Z'},
            {'id': 'm2', 'from_handle': 'c', 'body': 'チケット: /nowhere/a.json', 'created_at': '2015-04-07T02:03:04Z'}]

    def test_settled_question_is_not_listed(self):
        self.assertIn('done', coord_route.coordinator_replied('m1', self.MSGS, {'m1': {'at': '2015-04-07 13:13:13', 'via': 'done'}}))
        self.assertIn('同じ下書きの質問 m2', coord_route.coordinator_replied('m1', self.MSGS, {'m2': {'at': '2015-04-07 13:14:15', 'via': 'send'}}))
        self.assertEqual(coord_route.coordinator_replied('m1', self.MSGS, {'m2': {'at': '2015-04-07 13:14:15', 'via': 'route'}}), '')


class NotTheOwner(unittest.TestCase):
    def test_compact_sent_by_the_watch(self):
        seen = {}
        with mock.patch.object(coord_compact.agent, 'compact_command', return_value='/short'):
            coord_compact.note_sent(seen, 'child-a', NOW)
            self.assertTrue(coord_compact.sent_by_watch(seen, ['child-a'], '/short', (NOW + 5) * 1000))
            self.assertFalse(coord_compact.sent_by_watch(seen, ['child-a'], '/short', (NOW + 900) * 1000))
            self.assertFalse(coord_compact.sent_by_watch(seen, ['child-b'], '/short', NOW * 1000))

    def test_message_from_another_worker(self):
        told, events = [], []
        with mock.patch.object(sync_live, 'read_json', side_effect=lambda p, d: {'child-a': 1} if p == sync_live.DIRECT_NOTIFIED else {}), \
                mock.patch.object(sync_live, 'load_config', return_value={'children': {'child-a': 'sid-a'}}), \
                mock.patch.object(sync_live, 'write_json_atomic'), mock.patch.object(sync_live, 'flush_direct'), \
                mock.patch.object(sync_live, 'queue_direct', side_effect=lambda *a: told.append(a)), \
                mock.patch.object(sync_live.coord_events, 'add', side_effect=lambda *a, **k: events.append(k)):
            sync_live.notify_new_direct({'child-a': ('窓口の担当 child-b からです。ラベルを渡す', 2)})
            sync_live.notify_new_direct({'child-a': ('ラベルを大きく', 3)})
        self.assertEqual((len(told), events[0]['via']), (1, '担当 child-b'))


if __name__ == '__main__':
    unittest.main()
