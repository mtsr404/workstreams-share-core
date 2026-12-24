"""担当を起こすだけの自動の文を送らない (置き換えの通知と、答え待ちのタスクへの見直しの期限)。
- チケットを置き換えたとき、担当へ送らず、担当のカードに出る古い id を新しい id に書き換える
- 担当のタスクの今の文が一覧に開いたチケットを名指ししていれば、見直しの期限を送らない
  (置き換えた後の版が開いている・チケットの欄がこのタスクに結ばれている、も同じ)。窓口の ledger due には出し続ける
- 待つ PR があるタスクは、前に送った時から PR の状態が変わったときだけ送る。閉じた PR では止めない"""
import contextlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_ledger_cmd  # noqa: E402
import sync_live  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_publish import ItemCommands  # noqa: E402

NOW_S = 1_000_000.0
NOW = '2015-03-09 14:20'


class RetargetCardIds(unittest.TestCase):
    def state(self, **card):
        return {'children': [dict({'key': 'kid'}, **card)]}

    def test_old_id_in_card_fields_is_replaced(self):
        s = self.state(now='map-legend を一覧に出した', wait_until='2015-03-10 09:00 map-legend の答え', note='古い話')
        self.assertEqual(cc.retarget_card_ids(s, 'kid', ['map-legend'], 'map-legend-b'), ['now', 'wait_until'])
        self.assertEqual(s['children'][0]['wait_until'], '2015-03-10 09:00 map-legend-b の答え')
        self.assertEqual(s['children'][0]['note'], '古い話')

    def test_longer_id_with_the_old_one_as_head_is_left(self):
        # 古い id が、別の id (map-legend-2・map-legend-b) の頭に当たっても書き換えない
        s = self.state(next='map-legend-2 と map-legend-b の答えを待つ')
        self.assertEqual(cc.retarget_card_ids(s, 'kid', ['map-legend'], 'map-legend-c'), [])
        self.assertEqual(s['children'][0]['next'], 'map-legend-2 と map-legend-b の答えを待つ')

    def test_unknown_child_or_no_card_changes_nothing(self):
        s = self.state(now='map-legend')
        self.assertEqual(cc.retarget_card_ids(s, 'other', ['map-legend'], 'map-legend-b'), [])
        self.assertEqual(cc.retarget_card_ids(s, None, ['map-legend'], 'map-legend-b'), [])


class PublishReplacesWithoutSending(ItemCommands, unittest.TestCase):
    def test_replacing_rewrites_the_card_and_sends_nothing(self):
        self.assertEqual(self.add(id='zoom')[0], 0)
        self.assertEqual(self.publish('zoom')[0], 0)
        s = self.read()
        s['children'][0].update(wait_until='2015-03-10 09:00 zoom の答え', next='zoom の答えで縮尺を直す')
        with open(self.state, 'w') as f:
            json.dump(s, f)
        self.assertEqual(self.add(id='zoom-2')[0], 0)
        # 担当が登録されていても、置き換えでは送らない
        with mock.patch.object(coord, 'load_config', return_value={'children': {'kid': 'sid-kid'}}), \
                mock.patch.object(coord, 'deliver', side_effect=AssertionError('担当へ送った')) as sent:
            code, out = self.publish('zoom-2')
        self.assertEqual(code, 0, out)
        sent.assert_not_called()
        card = self.read()['children'][0]
        self.assertEqual(card['wait_until'], '2015-03-10 09:00 zoom-2 の答え')
        self.assertEqual(card['next'], 'zoom-2 の答えで縮尺を直す')
        self.assertIn('kid のカードの next・wait_until の zoom を zoom-2 に書き換えた', out)

    def test_card_without_the_old_id_is_left_and_nothing_is_said(self):
        self.assertEqual(self.add(id='zoom')[0], 0)
        self.assertEqual(self.publish('zoom')[0], 0)
        self.assertEqual(self.add(id='zoom-2')[0], 0)
        code, out = self.publish('zoom-2')
        self.assertEqual(code, 0, out)
        self.assertNotIn('書き換えた', out)
        self.assertEqual(self.read()['children'][0], {'key': 'kid'})


def child_row(rid, status='下書き', pr=None):
    r = {'id': rid, 'what': '表の凡例を直す', 'status': status, 'revisit_at': '2015-03-09 13:40', 'mover': {'kind': 'child', 'name': 'kid'}}
    if pr:
        r['pr'] = pr
    return r


def item(iid, status='open'):
    return {'id': iid, 'title': '凡例を付けるか', 'status': status}


class LedgerDueForChildRows(unittest.TestCase):
    def due(self, state, notified=None, pr=None, now_s=NOW_S):
        notified = {} if notified is None else notified
        return [s for s, _ in sync_live.due_notifications(state, notified, now_s, NOW, pr=pr or (lambda ref: None))]

    def test_row_waiting_on_an_open_item_is_quiet(self):
        state = {'ledger': {'found': [child_row('F-legend', '03-02 09:10 kid: F-legend 続ける: map-legend-b の答え待ち')]}, 'todo': [item('map-legend-b')]}
        self.assertEqual(self.due(state), [])

    def test_row_naming_a_closed_item_or_only_a_longer_id_is_sent(self):
        # 名指ししたチケットが閉じた・別の id の頭に当たるだけなら、答え待ちではない
        row = child_row('F-legend', 'F-legend 続ける: map-legend-b の答え待ち')
        self.assertEqual(self.due({'ledger': {'found': [row]}, 'todo': [item('map-legend-b', 'closed')]}), ['CHILD-LEDGER-DUE kid 1 件'])
        self.assertEqual(self.due({'ledger': {'found': [row]}, 'todo': [item('map-legend')]}), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_item_waiting_list_counts_as_open(self):
        state = {'ledger': {'found': [child_row('F-legend', 'map-legend-b の答え待ち')]}, cc.TODO_WAITING: [item('map-legend-b')]}
        self.assertEqual(self.due(state), [])

    def test_pr_row_is_sent_again_only_when_the_pr_moved(self):
        state = {'ledger': {'found': [child_row('P-pr7', 'P-pr7 続ける: CI 待ち', pr='#7')]}}
        pr = {'state': 'open', 'merged_at': None, 'base': 'shelf'}
        notified = {}
        self.assertEqual(self.due(state, notified, lambda ref: pr), ['CHILD-LEDGER-DUE kid 1 件'])
        later = NOW_S + sync_live.LEDGER_RENOTIFY_S
        self.assertEqual(self.due(state, notified, lambda ref: pr, later), [])  # 3 時間たっても PR が同じなら送らない
        merged = dict(pr, state='merged', merged_at='2015-03-09T15:00:00Z')
        self.assertEqual(self.due(state, notified, lambda ref: merged, later), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_unreadable_pr_falls_back_to_the_interval(self):
        state = {'ledger': {'found': [child_row('P-pr7', '続ける', pr='#7')]}}
        notified = {}
        self.assertEqual(self.due(state, notified), ['CHILD-LEDGER-DUE kid 1 件'])
        self.assertEqual(self.due(state, notified, now_s=NOW_S + sync_live.LEDGER_RENOTIFY_S), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_pr_held_back_by_the_interval_is_not_marked_as_sent(self):
        # 3 時間の間隔で送らなかった回は、PR の状態を「送った」に残さない (次の回に動いた PR として送る)
        state = {'ledger': {'found': [child_row('P-pr7', '続ける', pr='#7')]}}
        pr = {'state': 'open', 'merged_at': None, 'base': 'shelf'}
        notified = {'ledger_child_s:kid': NOW_S - 60}
        self.assertEqual(self.due(state, notified, lambda ref: pr), [])
        self.assertEqual(notified.get('ledger_pr'), {})

    def test_row_naming_a_replaced_item_follows_to_the_open_version(self):
        row = child_row('F-legend', 'kid: 続ける: map-legend の答え待ち')
        old = [dict(item(a, 'closed'), closed_note=cc.REPLACED_NOTE.format(b)) for a, b in (('map-legend', 'map-legend-b'), ('map-legend-b', 'map-key'))]
        state = {'ledger': {'found': [row]}, 'questions': old, 'todo': [item('map-key')]}
        self.assertEqual(self.due(state), [])
        # 最後の版に答えが出て閉じれば、答え待ちではない
        self.assertEqual(self.due(dict(state, todo=[item('map-key', 'closed')])), ['CHILD-LEDGER-DUE kid 1 件'])
        old[1]['closed_note'] = cc.REPLACED_NOTE.format('map-legend')  # 輪になっていても止まらない
        self.assertEqual(self.due(state), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_an_item_with_the_childs_own_name_is_not_a_wait(self):
        row = child_row('F-legend', '03-02 09:10 kid: 続ける: 凡例を描く')
        self.assertEqual(self.due({'ledger': {'found': [row]}, 'todo': [item('kid')]}), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_item_tied_by_its_fields_is_quiet_but_stays_in_the_coordinators_list(self):
        for tie in ({'task': 'F-legend'}, {'ledger_row': 'F-legend', 'task': 'kid'}):
            state = {'ledger': {'found': [child_row('F-legend', '続ける')]}, 'todo': [dict(item('map-legend'), **tie)]}
            self.assertEqual(self.due(state), [], tie)
            out = io.StringIO()
            with mock.patch.object(coord, 'read_json', return_value=state), mock.patch.object(coord, 'NOW', return_value=NOW), \
                    mock.patch.object(coord_ledger_cmd.coord_decisions, 'read_rows', return_value=[]), contextlib.redirect_stdout(out):
                coord_ledger_cmd.ledger_due(None)
            self.assertIn('F-legend', out.getvalue())
            self.assertIn('本人のチケット map-legend が開いている', out.getvalue())

    def test_rows_reported_done_are_listed_apart_as_close_candidates(self):
        done = child_row('F-legend', '03-02 09:10 kid: F-legend 済み: 凡例を描いた')
        done['mover'].update(handed_at='2015-03-01 09:00', reported_at='2015-03-02 09:10')
        state = {'ledger': {'found': [done, child_row('F-shelf', '続ける')]}}
        out = io.StringIO()
        with mock.patch.object(coord, 'read_json', side_effect=lambda p, d=None: state if p == coord.STATE else []), mock.patch.object(coord, 'NOW', return_value=NOW), \
                mock.patch.object(coord_ledger_cmd.coord_decisions, 'read_rows', return_value=[]), contextlib.redirect_stdout(out):
            coord_ledger_cmd.ledger_due(None)
        head, _, tail = out.getvalue().partition('閉じる候補: 1 件')
        self.assertIn('見直しの時刻が来た作業の記録: 1 件', head)
        self.assertNotIn('凡例を描いた', head)
        self.assertIn('凡例を描いた', tail)
        self.assertIn('--verified', tail)

    def test_item_tied_to_another_row_or_back_with_the_ai_is_sent(self):
        rows = {'found': [child_row('F-legend', '続ける')]}
        self.assertEqual(self.due({'ledger': rows, 'todo': [dict(item('map-legend'), task='F-other', child='kid')]}), ['CHILD-LEDGER-DUE kid 1 件'])
        # 本人がコメントを返し、担当が直す番のチケット
        self.assertEqual(self.due({'ledger': rows, cc.TODO_WAITING: [dict(item('map-legend'), task='F-legend')]}), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_tied_item_does_not_stop_a_row_whose_awaited_pr_came_in(self):
        # 待っていた PR が入って次の作業が始められるタスクは、結んだチケットが別の話でも止めない
        row = child_row('F-legend', '条件: #701 が棚に入る / 今: 入ったので棚で色を見る')
        state = {'ledger': {'found': [row]}, 'todo': [dict(item('map-legend'), task='F-legend')]}
        for pr_state, want in (('merged', ['CHILD-LEDGER-DUE kid 1 件']), ('open', [])):
            self.assertEqual(self.due(state, pr=lambda ref: {'state': pr_state, 'merged_at': None, 'base': 'shelf'}), want, pr_state)

    def test_prs_named_as_a_wait_in_the_text(self):
        prs = {'701': {'state': 'open', 'merged_at': None, 'base': 'shelf'}, '702': {'state': 'open', 'merged_at': None, 'base': 'shelf'},
               '703': {'state': 'merged', 'merged_at': '2015-03-01T00:00:00Z', 'base': 'shelf'}}
        row = child_row('F-legend', '続ける: #703 の続き。#701 は OPEN で #702 はその後。#702 が入ってから凡例を足す')
        state, notified, look = {'ledger': {'found': [row]}}, {}, lambda ref: prs.get(ref)
        step = sync_live.LEDGER_RENOTIFY_S
        self.assertEqual(self.due(state, notified, look), ['CHILD-LEDGER-DUE kid 1 件'])
        self.assertEqual(self.due(state, notified, look, NOW_S + step), [])
        prs['701'] = dict(prs['701'], state='merged', merged_at='2015-03-09T15:00:00Z')  # 2 つのうち 1 つが動いた
        self.assertEqual(self.due(state, notified, look, NOW_S + step), ['CHILD-LEDGER-DUE kid 1 件'])
        self.assertEqual(self.due(state, notified, look, NOW_S + 2 * step), [])
        prs['702'] = dict(prs['702'], state='closed')
        for n in (2, 3):  # 全部閉じたら、待つ物は無いので間隔ごとに送る
            self.assertEqual(self.due(state, notified, look, NOW_S + n * step), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_row_waiting_for_its_turn_is_sent_again_only_when_the_pr_moved(self):
        step = sync_live.LEDGER_RENOTIFY_S
        opened = {'state': 'open', 'merged_at': None, 'base': 'shelf'}
        for text in ('続ける: 承認は済み。PR #701 は順番待ち', '#701 の順番の通知が届くまで入れない', '承認は出た (https://github.com/a/b/pull/701)。順番の通知が来た時に入れる'):
            state, notified, now = {'ledger': {'found': [child_row('F-legend', text)]}}, {}, dict(opened)
            look = lambda ref: now
            with mock.patch.object(cc, 'pr_urls', lambda text: [('', '701')] if '/pull/701' in text else []):
                self.assertEqual(self.due(state, notified, look), ['CHILD-LEDGER-DUE kid 1 件'], text)
                self.assertEqual(self.due(state, notified, look, NOW_S + step), [], text)
                now.update(state='merged', merged_at='2015-03-09T15:00:00Z')
                self.assertEqual(self.due(state, notified, look, NOW_S + step), ['CHILD-LEDGER-DUE kid 1 件'], text)

    def test_prs_ahead_in_the_line_do_not_send_the_row_waiting_for_its_turn(self):
        # 順番を待つ文には、前に並ぶほかの担当の PR も書かれる。それが入っても、書き足されても、担当のすることは順番の通知が来るまで無い
        prs = {n: {'state': 'open', 'merged_at': None, 'base': 'shelf'} for n in ('701', '702', '703')}
        row = child_row('F-legend', '続ける: #701 は順番待ち。前は #702')
        later = {'revisit_at': '2016-03-09 13:40'}
        mine, other = {**child_row('P-pr701', pr='#701'), **later}, {**child_row('P-pr702', pr='#702'), **later, 'mover': {'kind': 'child', 'name': 'other'}}
        state, notified, look = {'ledger': {'found': [row, mine, other]}, 'children': [{'key': 'kid'}, {'key': 'other'}]}, {}, lambda ref: prs.get(ref)
        step = sync_live.LEDGER_RENOTIFY_S
        self.assertEqual(self.due(state, notified, look), ['CHILD-LEDGER-DUE kid 1 件'])
        prs['702'] = {'state': 'merged', 'merged_at': '2015-03-09T15:00:00Z', 'base': 'shelf'}
        row['status'] = '続ける: #701 は順番待ち。#702 は入り、前に #703 が並んだ'
        self.assertEqual(self.due(state, notified, look, NOW_S + step), [])
        prs['701'] = dict(prs['702'])
        self.assertEqual(self.due(state, notified, look, NOW_S + step), ['CHILD-LEDGER-DUE kid 1 件'])

    def test_row_waiting_for_its_turn_is_sent_once_a_day_even_if_the_pr_is_still(self):
        # 順番のほかに作業が残るタスクを見落とさないため。PR が入るのを待つタスクは、動くまで送らない
        day = 24 * 3600
        for text, want in (('#701 は順番待ち', ['CHILD-LEDGER-DUE kid 1 件']), ('#701 が入ったら凡例を足す', [])):
            state, notified, look = {'ledger': {'found': [child_row('F-legend', text)]}}, {}, lambda ref: {'state': 'open', 'merged_at': None, 'base': 'shelf'}
            self.assertEqual(self.due(state, notified, look), ['CHILD-LEDGER-DUE kid 1 件'], text)
            self.assertEqual(self.due(state, notified, look, NOW_S + day - 60), [], text)
            self.assertEqual(self.due(state, notified, look, NOW_S + day), want, text)
            self.assertEqual(self.due(state, notified, look, NOW_S + 2 * day - 60), [], text)  # 送った後は、また 24 時間空ける

    def test_turn_without_a_pr_or_unreadable_is_sent_at_the_interval(self):
        # 待つ PR が分からなければ、止まったままを見落とさないように間隔ごとに送る
        for text, look in (('順番の通知を待つ', lambda ref: {'state': 'open'}), ('#701 は順番待ち', lambda ref: None)):
            state, notified = {'ledger': {'found': [child_row('F-legend', text)]}}, {}
            for n in (0, 1):
                self.assertEqual(self.due(state, notified, look, NOW_S + n * sync_live.LEDGER_RENOTIFY_S), ['CHILD-LEDGER-DUE kid 1 件'], text)

    def test_a_pr_only_mentioned_or_unreadable_does_not_stop(self):
        opened = {'state': 'open', 'merged_at': None, 'base': 'shelf'}
        for text, look in (('続ける: #701 のブランチで凡例を直している', lambda ref: opened), ('#701 が入ったら凡例を足す', lambda ref: None)):
            state, notified = {'ledger': {'found': [child_row('F-legend', text)]}}, {}
            for n in (0, 1):
                self.assertEqual(self.due(state, notified, look, NOW_S + n * sync_live.LEDGER_RENOTIFY_S), ['CHILD-LEDGER-DUE kid 1 件'], text)

    def test_coord_and_event_rows_are_unchanged(self):
        r = child_row('F-legend', 'map-legend-b の答え待ち', pr='#7')
        r['mover'] = {'kind': 'event', 'name': '棚の入れ替え'}
        state = {'ledger': {'found': [r]}, 'todo': [item('map-legend-b')]}
        self.assertEqual(self.due(state, pr=lambda ref: {'state': 'open'}), ['LEDGER-DUE 1 件'])


if __name__ == '__main__':
    unittest.main()
