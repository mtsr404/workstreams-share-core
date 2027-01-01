"""出典 (本人の言葉) → 要求 → タスク → 結果 の 4 段階。
目的は、数える・結ぶ・閉じたかを確認する所をモデルの判断に任せないこと。結果の種類・証拠・本人に伝わった時刻はプログラムが記録から埋め、
抜け 7 つを数えて窓口の定期チェックに出す (足す・閉じるときに断らない)。要求と結果は中央 (SQLite) も持ち、前の版に戻しても消えない"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_requests as cr  # noqa: E402
import ledger_central as lc  # noqa: E402
import sync_notices  # noqa: E402
from test_ledger_central import FreshCentral  # noqa: E402
from test_ledger_tree import TreeBase  # noqa: E402
from test_movers import coord  # noqa: E402

NOW = time.mktime((2015, 4, 7, 15, 0, 0, 0, 0, -1))


def at(hours):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - hours * 3600))


def blank(**kw):
    return {'since': at(100), 'rows': [], 'none': {}, 'no_request': {}, **kw}


def merged(hours_ago):
    return lambda p: {'state': 'merged', 'merged_s': NOW - hours_ago * 3600}


class Results(unittest.TestCase):
    """結果の種類・証拠・伝わった時刻を、記録から埋める"""

    def fill(self, row, state=None, answers=(), words=(), pr=lambda p: None, pairs=()):
        data = {'rows': [row]}
        cr.fill_results(data, state or {}, list(answers), list(words), pr, list(pairs), NOW)
        return row.get('result')

    def closed(self, kind='依頼', tasks=(), words=('w-a',), state='done', by='x'):
        r = cr.new(blank(), '棚のラベル', kind, list(words), list(tasks), NOW - 50 * 3600)
        r['state'], r['closed'] = state, {'at': at(1), 'by': by}
        return r

    def test_merged_pr_is_put_out_and_told_by_a_chat_reply_after_it(self):
        r = self.closed(tasks=['pr:#108'])
        pairs = [{'at': at(4), 'said': '前', 'reply': '#108 を出す前の話', 'reply_at': at(4)},
                 {'at': at(2.5), 'said': 'どう?', 'reply': '#108 が入りました', 'reply_at': at(2)},
                 {'at': at(1.5), 'said': '了解', 'reply': None, 'reply_at': None}]
        res = self.fill(r, pr=merged(3), pairs=pairs)
        self.assertEqual(res['kind'], '出した')
        self.assertEqual(len(res['evidence']), 1)
        self.assertTrue(res['evidence'][0].startswith('#108 ('))
        self.assertEqual((res['told_at'], res['told_in'], res['seen_at']), (at(2), 'チャット', at(1.5)))

    def test_owner_answer_on_the_item_decides_and_is_told_by_itself(self):
        r = self.closed(tasks=['item:ask-a'])
        words = [{'id': 'w-ans', 'at': at(3), 'item': 'ask-a', 'text': '[チケット ask-a への答え] 選択: 案 1'}]
        res = self.fill(r, words=words)
        self.assertEqual((res['kind'], res['evidence']), ('答えで決まった', ['w-ans', 'item:ask-a']))
        self.assertEqual((res['told_at'], res['told_in'], res['seen_at']), (at(3), '本人の答え', at(3)))

    def test_hold_and_stop_cite_the_owner_words(self):
        words = [{'id': 'w-stop', 'at': at(2), 'text': 'この棚の件は 止める'}]
        for state, kind in (('stopped', '取り下げ'), ('hold', '保留')):
            r = self.closed(state=state, by='本人' + '「この棚の件は止める」')
            res = self.fill(r, words=words)
            self.assertEqual((res['kind'], res['evidence'], res['told_in']), (kind, ['w-stop'], '本人の言葉'))

    def test_verified_ledger_row_is_put_out_and_told_by_a_published_item(self):
        r = self.closed(tasks=['ledger:row-a'])
        state = {'ledger_done': [{'id': 'row-a', 'closed_how': 'verified', 'evidence': '画面で確認した', 'closed_at': at(3)}],
                 'todo': [{'id': 'tell-a', 'ledger_row': 'row-a', 'published_at': at(2)}]}
        res = self.fill(r, state=state, answers=[{'question_id': 'tell-a', 'at': at(1)}])
        self.assertEqual(res['kind'], '出した')
        self.assertEqual(res['evidence'], ['ledger:row-a (verified: 画面で確認した)'])
        self.assertEqual((res['told_at'], res['told_in'], res['seen_at']), (at(2), '一覧のチケット tell-a', at(1)))

    def test_pr_written_in_the_close_evidence_counts(self):
        r = self.closed(by='#77 が入った')
        res = self.fill(r, pr=merged(2))
        self.assertEqual((res['kind'], res['evidence'][0][:5]), ('出した', '#77 ('))

    def test_work_done_on_the_row_wins_over_the_answer_that_started_it(self):
        # 本人の答えから立った要求でも、要求に結んだタスクを確認して閉じたなら「出した」
        r = self.closed(tasks=['item:ask-a', 'ledger:row-a'], words=['w-ans'])
        words = [{'id': 'w-ans', 'at': at(9), 'item': 'ask-a', 'text': '[チケット ask-a への答え] 作る'}]
        state = {'ledger_done': [{'id': 'row-a', 'closed_how': 'pr_merged', 'evidence': '#9 2015-04-07', 'closed_at': at(2)}]}
        self.assertEqual(self.fill(r, state=state, words=words)['kind'], '出した')

    def test_question_answered_in_chat(self):
        r = self.closed(kind='質問', words=['w-q'])
        words = [{'id': 'w-q', 'at': at(4), 'text': '棚のラベルは 何枚 ある?'}]
        pairs = [{'at': at(4), 'said': '棚のラベルは何枚ある?', 'reply': '12 枚です', 'reply_at': at(3.9)}]
        res = self.fill(r, words=words, pairs=pairs)
        self.assertEqual((res['kind'], res['evidence'][0][:5], res['told_in']), ('出した', 'chat:', 'チャット'))

    def test_no_evidence_closes_anyway_and_keeps_the_written_text(self):
        r = self.closed(tasks=['child:child-a'])
        r['result'] = {'text': 'ラベルを作った'}
        res = self.fill(r)
        self.assertEqual((r['state'], res['kind'], res['evidence'], res['told_at'], res['text']), ('done', '', [], None, 'ラベルを作った'))

    def test_filled_result_is_not_refilled_and_reopening_moves_it_away(self):
        r = self.closed(tasks=['pr:#108'])
        pairs = [{'at': at(0.5), 'said': 'x', 'reply': '#108 が入った', 'reply_at': at(0.5)}]
        first = dict(self.fill(r, pr=merged(3), pairs=pairs))
        self.assertTrue(cr.result_done(first))
        self.assertEqual(self.fill(r, pr=lambda p: None), first)
        data = {'rows': [r], 'none': {}}
        cr.link(data, r, ['w-more'], (), NOW)
        self.assertEqual((r['state'], 'result' in r, r['reopened'][-1]['result']['kind']), ('open', False, '出した'))


class Gaps(unittest.TestCase):
    """抜け 7 つを数える (足したばかりの物は 30 分待つ)"""

    def gaps(self, data, state, words=(), live=(), pr=lambda p: None):
        return {k: [g['key'] for g in v] for k, v in cr.gaps(data, state, list(words), {}, set(live), pr, NOW).items()}

    def test_tasks_without_request_or_reason(self):
        data = blank(no_request={'ledger:own': '窓口の片付け'})
        cr.new(data, '棚のラベル', '依頼', ['w-a'], ['ledger:P', 'item:ask-a'], NOW - 5 * 3600)
        state = {'ledger': {'found': [
            {'id': 'P', 'added_at': at(5)}, {'id': 'C', 'parent': 'P', 'added_at': at(5)},           # 結んだタスクの子
            {'id': 'via-item', 'added_at': at(5)},                                                    # 結んだチケットのタスク
            {'id': 'own', 'added_at': at(5)}, {'id': 'kid', 'parent': 'own', 'added_at': at(5)},      # 理由のあるタスクの子
            {'id': 'loose', 'added_at': at(5), 'what': '浮いた行', 'mover': {'kind': 'child', 'name': 'child-b'}},
            {'id': 'fresh', 'added_at': at(0.1)}],                                                    # 足したばかり
            'on_hold': [{'id': 'held', 'added_at': at(50)}]},
            'todo': [{'id': 'ask-a', 'ledger_row': 'via-item', 'child': 'child-a', 'published_at': at(5)},
                     {'id': 'ask-b', 'published_at': at(5), 'title': '浮いたチケット'}]}
        got = self.gaps(data, state, live=['child-a', 'child-b'])
        self.assertEqual(got['tasks'], ['ledger:loose', 'item:ask-b', 'child:child-b'])

    def test_open_request_without_open_task_or_wait(self):
        data = blank()
        empty = cr.new(data, '空', '依頼', ['w-a'], [], NOW - 5 * 3600)
        waiting = cr.new(data, '待ち', '依頼', ['w-b'], [], NOW - 5 * 3600)
        waiting['wait'] = '本人の来週の会議を待つ'
        cr.new(data, '担当', '依頼', ['w-c'], ['child:child-a'], NOW - 5 * 3600)
        cr.new(data, '行', '依頼', ['w-d'], ['ledger:row-a'], NOW - 5 * 3600)
        cr.new(data, '新しい', '依頼', ['w-e'], [], NOW - 60)
        gone = cr.new(data, '居ない担当', '依頼', ['w-f'], ['child:child-z'], NOW - 5 * 3600)
        got = self.gaps(data, {'ledger': {'found': [{'id': 'row-a', 'added_at': at(5)}]}}, live=['child-a'])
        self.assertEqual(got['requests'], [empty['id'], gone['id']])

    def test_results_without_evidence_or_not_told_and_unsorted_words(self):
        data = blank()
        a = cr.new(data, 'a', '依頼', ['w-a'], [], NOW - 9 * 3600)
        b = cr.new(data, 'b', '依頼', ['w-b'], [], NOW - 9 * 3600)
        a['state'], a['result'] = 'done', {'kind': '', 'evidence': [], 'told_at': None}
        b['state'], b['result'] = 'done', {'kind': '出した', 'evidence': ['#1'], 'told_at': None}
        words = [{'id': 'w-a', 'at': at(9), 'text': 'x'}, {'id': 'w-new', 'at': at(2), 'text': '棚を足して'}]
        got = self.gaps(data, {}, words)
        self.assertEqual((got['evidence'], got['told'], got['words']), ([a['id']], [a['id'], b['id']], ['w-new']))

    def test_flow_counts_each_stage(self):
        data = blank()
        cr.new(data, 'a', '依頼', ['w-a'], ['ledger:row-a', 'pr:#1'], NOW - 9 * 3600)
        state = {'ledger': {'found': [{'id': 'row-a', 'added_at': at(9)}, {'id': 'row-b', 'added_at': at(9)}]}}
        words = [{'id': 'w-a', 'at': at(9), 'text': 'x'}, {'id': 'w-old', 'at': at(200), 'text': 'y'}]
        gap = cr.gaps(data, state, words, {}, set(), lambda p: None, NOW)
        f = cr.flow(data, state, words, set(), gap)
        self.assertEqual((f['words'], f['requests'], f['tasks'], f['tasks_open'], f['tasks_open_linked'], f['results'], f['gaps']['tasks']),
                         (1, 1, 2, 2, 1, 0, 1))


class ToldSince(unittest.TestCase):
    """伝わっていない結果は、config の told_since より前に閉じた物を数えない。記録は変えない"""

    def report(self, since, **kw):
        data = blank()
        for i, closed in enumerate(('2031-03-04 23:59:59', '2031-03-05 00:00:00', '')):
            r = cr.new(data, f'r{i}', '依頼', [f'w-{i}'], [], NOW - 9 * 3600)
            r['state'], r['result'] = 'done', {'kind': '', 'evidence': [], 'told_at': None, 'closed_at': closed}
        before = json.dumps(data, sort_keys=True)
        with mock.patch.object(cr, 'load_config', lambda: {'told_since': since} if since else {}), mock.patch.object(cr, 'read_json', lambda p, d=None: d), \
                mock.patch.object(cr.coord_owner_words, 'read_rows', lambda: []):
            rep = cr.gap_report(NOW, pr=lambda p: None, data=data, write=False, **kw)
        self.assertEqual(json.dumps(data, sort_keys=True), before)
        return rep, [r['id'] for r in data['rows']]

    def test_results_closed_before_the_day_are_left_out_and_counted_apart(self):
        rep, ids = self.report('2031-03-05')
        self.assertEqual([g['key'] for g in rep['gaps']['told']], ids[1:])  # 起点の日の 0 時ちょうどと、閉じた日の分からない物は数える
        self.assertEqual((rep['counts']['told'], rep['told_before'], cr.told_note(rep)), (2, 1, '3/4 以前の 1 件は対象外'))
        self.assertEqual(rep['counts']['evidence'], 3)  # ほかの抜けの数え方は変えない

    def test_without_the_value_or_for_the_board_everything_is_counted(self):
        for since, kw in ((None, {}), ('3/5', {}), ('2031-03-05', {'whole': True})):
            rep, ids = self.report(since, **kw)
            self.assertEqual((rep['counts']['told'], rep['told_before'], cr.told_note(rep)), (3, 0, ''), (since, kw))


class GapNotice(unittest.TestCase):
    """定期チェックの通知は、新しく切れた所があるときだけ 1 時間に 1 通。分けていない出典だけでは出さない"""

    def report(self, **kinds):
        gaps = {k: [{'key': x, 'what': ''} for x in kinds.get(k, [])] for k in cr.GAP_KINDS}
        return {'counts': {k: len(v) for k, v in gaps.items()}, 'gaps': gaps}

    def test_once_per_new_gap_and_again_when_it_comes_back(self):
        notified = {}
        first = sync_notices.request_gap_notification(notified, NOW, self.report(tasks=['ledger:a'], told=['r-1']))
        self.assertTrue(first[0].startswith('REQUEST-GAPS 出典から結果までの切れた所 2 件 (新しく 2 件)'))
        self.assertIn('[要求も理由も無いタスク] ledger:a', first[1])
        self.assertIsNone(sync_notices.request_gap_notification(notified, NOW + 7200, self.report(tasks=['ledger:a'], told=['r-1'])))
        # 新しい抜けでも 1 時間たつまで待つ
        self.assertIsNone(sync_notices.request_gap_notification(notified, NOW + 600, self.report(tasks=['ledger:a', 'ledger:b'])))
        # 直った物は外れ、また切れたら通知する
        self.assertIsNone(sync_notices.request_gap_notification(notified, NOW + 7300, self.report()))
        again = sync_notices.request_gap_notification(notified, NOW + 7400, self.report(tasks=['ledger:a']))
        self.assertIn('(新しく 1 件)', again[0])

    def test_unsorted_words_alone_do_not_notify(self):
        self.assertIsNone(sync_notices.request_gap_notification({}, NOW, self.report(words=['w-a'])))

    def test_patrol_adds_the_gap_notice(self):
        out = sync_notices.request_notifications({}, NOW, refresh=lambda now: ({}, [], []), state={},
                                                 gap_report=lambda now: self.report(requests=['r-1']))
        self.assertEqual([m[0].split(' ')[0] for m in out], ['REQUEST-GAPS'])


class CentralKeepsRequests(FreshCentral):
    """要求と結果は中央も持つ。前の版のスクリプト (中央を通さず requests.json を書く) に戻しても消えない"""

    def setUp(self):
        self.start_central()
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, 'requests.json')

    def read(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def old_version_edit(self, change):
        """前の版の書き方: requests.json を読み、4 つの欄だけ持って書く (中央は通さない。行の欄はそのまま)"""
        d = self.read()
        d = {k: d.get(k) for k in ('since', 'rows', 'none', 'no_request')}
        change(d)
        with open(self.path, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)

    def test_requests_and_results_survive_the_previous_version(self):
        with cr.Edit(self.path) as data:
            data['since'] = at(100)
            r = cr.new(data, '棚のラベル', '依頼', ['w-a'], ['pr:#108'], NOW)
            r['state'], r['closed'] = 'done', {'at': at(1), 'by': '#108'}
            r['result'] = {'kind': '出した', 'evidence': ['#108 (入った)'], 'told_at': at(0.5)}
            cr.new(data, '看板', '依頼', ['w-b'], ['ledger:row-b'], NOW)
        rid = r['id']
        # 前の版が要求を 1 つ足す。前の版は行の欄をそのまま書くので、結果も残る
        self.old_version_edit(lambda d: d['rows'].append({'id': 'r-old-1', 'what': '前の版で足した', 'kind': '依頼', 'words': ['w-c'], 'tasks': [],
                                                          'state': 'open', 'opened_at': at(0), 'touched_at': at(0)}))
        self.assertEqual(self.read()['rows'][0]['result']['kind'], '出した')
        # 古い記録から書き戻して、要求と結果が抜けても、今の版が中央から戻す
        self.old_version_edit(lambda d: d.update(rows=[x for x in d['rows'] if x['id'] != rid]))
        with cr.Edit(self.path) as data:
            pass
        rows = {x['id']: x for x in self.read()['rows']}
        self.assertIn(rid, rows)
        self.assertIn('r-old-1', rows)
        self.assertEqual(rows[rid]['result']['kind'], '出した')
        self.assertEqual(lc.requests_copy(self.dir)['rows'][0]['result']['kind'], '出した')

    def test_central_down_still_writes_requests_json(self):
        with mock.patch.object(lc, 'requests_sync', side_effect=lc.LedgerUnavailable('止まっている')):
            with cr.Edit(self.path) as data:
                cr.new(data, '棚のラベル', '依頼', ['w-a'], [], NOW)
        self.assertEqual(len(self.read()['rows']), 1)


class DropRule(TreeBase):
    """本人の要求に結ばれたタスクの取り下げには、本人の出典が要る。ほかのタスクも、窓口の理由だけでは取り下げない"""

    def setUp(self):
        super().setUp()
        self.requests = os.path.join(self.dir, 'requests.json')
        p = mock.patch.object(cr, 'REQUESTS', self.requests)
        p.start()
        self.addCleanup(p.stop)

    def drop_without_source(self, row_id, with_children=False, **kw):
        return self.run_cmd(coord.ledger_drop, row_id=row_id, why='前の PR で済んでいた', source=None, with_children=with_children, **kw)

    def test_unlinked_row_is_not_dropped_by_the_coordinator_reason_alone(self):
        self.add('loose')
        self.add('other')
        self.drop_without_source('loose')
        self.assertIn('loose', self.open_ids())
        self.assertEqual([d['id'] for d in self.read()['todo_drafts']], ['drop-loose'])
        self.drop_without_source('loose', replaced_by='other')
        done = {d['id']: d for d in self.read()['ledger_done']}
        self.assertEqual((done['loose']['closed_how'], done['loose']['evidence']), ('dropped', 'replaced: other'))

    def test_row_linked_to_a_request_and_its_children_need_the_owner_source(self):
        self.add('P')
        self.add('C', parent='P')
        with cr.Edit(self.requests) as data:
            cr.new(data, '棚のラベル', '依頼', ['w-a'], ['ledger:P'], NOW)
        for row_id in ('C', 'P'):
            self.assertIn('本人の要求に結ばれたタスク', self.refused(self.drop_without_source, row_id, True))
        self.assertEqual(sorted(self.open_ids()), ['C', 'P'])
        # 中央も同じ決まりで閉じない (窓口のスクリプトを通さずに state を書いても)
        self.assertEqual(lc.close_errors('dropped', '窓口の理由: 重なり', requested=False), [])
        self.assertTrue(lc.close_errors('dropped', '窓口の理由: 重なり', requested=True))


if __name__ == '__main__':
    unittest.main()
