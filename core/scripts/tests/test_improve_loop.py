"""続けて良くする輪のテスト: 改善の前後の差し戻しの数・次に直す候補・監査役の見回りの通知・改善が止まった通知、
と見回りが挙げる止まりの形 (条件を確認しない「変化なし」・過ぎた日時を指すカードの次・過ぎた日付で待つタスク)"""
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common  # noqa: E402
import sync_live  # noqa: E402


NOW = time.mktime(time.strptime('2015-04-19 13:00', '%Y-%m-%d %H:%M'))


class Effects(unittest.TestCase):
    PUB = [f'2015-04-18 {h:02d}:00:00' for h in range(0, 24)] + [f'2015-04-19 {h:02d}:00:00' for h in range(0, 13)]

    def test_rate_before_and_after(self):
        imp = [{'at': '2015-04-18 11:00', 'kind': '見出し・文脈が分からない', 'what': '見出しの型'}]
        rej = [{'at': '2015-04-18 06:00', 'kind': '見出し・文脈が分からない'}, {'at': '2015-04-18 07:00', 'kind': '見出し・文脈が分からない'},
               {'at': '2015-04-18 15:00', 'kind': '後回しの案'}]
        e = coord_common.improvement_effects(imp, rej, self.PUB, NOW)[0]
        self.assertEqual(e['before'][0], 2)
        self.assertEqual(e['after'][0], 0)

    def test_candidates_list_kinds_without_or_with_failed_improvement(self):
        rej = [{'at': '2015-04-19 11:00', 'kind': '言葉の読み替え'}] * 3 + [{'at': '2015-04-19 10:00', 'kind': '手段の比較'}]
        imp = [{'at': '2015-04-18 14:00', 'kind': '言葉の読み替え', 'what': '原文の引用'}]
        rej_hist = rej + [{'at': '2015-04-18 09:00', 'kind': '言葉の読み替え'}]
        eff = coord_common.improvement_effects(imp, rej_hist, self.PUB, NOW)
        c = coord_common.next_improvement_candidates(rej, imp, eff, NOW)
        kinds = [k for k, _, _ in c]
        self.assertEqual(kinds[0], '言葉の読み替え')  # 改善を入れた後のほうが多い
        self.assertIn('手段の比較', kinds)  # 改善がまだ無い

    def test_catch_all_kind_is_not_a_candidate(self):
        """受け皿の「その他」は内容がそろわず、1 つの仕組みで止められないので、次に直す候補に出さない"""
        rej = [{'at': '2015-04-19 11:00', 'kind': 'その他'}] * 5 + [{'at': '2015-04-19 10:00', 'kind': '抜け・埋もれ'}]
        kinds = [k for k, _, _ in coord_common.next_improvement_candidates(rej, [], [], NOW)]
        self.assertEqual(kinds, ['抜け・埋もれ'])


class Notices(unittest.TestCase):
    CFG = {'auditor': 'aud-k'}

    def setUp(self):
        self.material = [2, 1, 0, 0, 0]
        p = mock.patch.object(sync_live, 'patrol_material', side_effect=lambda: list(self.material))
        p.start()
        self.addCleanup(p.stop)

    def test_no_patrol_when_nothing_new_since_the_last_one(self):
        """前の見回りから材料が増えていなければ、時間がたっても次の見回りを出さない"""
        notified = {}
        live = {'aud-k': {'working': False, 'last_at_ms': (NOW - 40 * 60) * 1000}}
        self.assertIsNotNone(sync_live.patrol_notification(self.CFG, live, notified, NOW))
        self.assertIsNone(sync_live.patrol_notification(self.CFG, live, notified, NOW + 3 * 3600))
        self.material[0] += 1  # 本人の発言が 1 つ増えた
        self.assertIn('AUDIT-PATROL', sync_live.patrol_notification(self.CFG, live, notified, NOW + 3 * 3600)[0])

    def test_auditors_own_writes_are_not_new_material(self):
        """監査役が自分で書いた記録・チケット・報告は、新しい材料に数えない (数えると見回りが次の見回りを呼び続ける)"""
        import json
        import tempfile
        self.addCleanup(mock.patch.stopall)
        mock.patch.stopall()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        os.makedirs(os.path.join(d, 'reports'))
        state = os.path.join(d, 'state.json')
        for p in (mock.patch.object(sync_live, 'DASH', d), mock.patch.object(sync_live, 'STATE', state),
                  mock.patch.object(sync_live, 'ANSWERS', os.path.join(d, 'answers.json')),
                  mock.patch.object(sync_live, 'load_config', return_value={'auditor': 'aud-k'})):
            p.start()

        def write(path, rows, mode='a'):
            with open(os.path.join(d, path), mode) as f:
                f.write(''.join(json.dumps(r) + '\n' for r in rows))
        write('audit-log.jsonl', [{'by': 'owner', 'item': 'item-u1'}])
        with open(state, 'w') as f:
            json.dump({'todo': [{'id': 'item-u1', 'child': 'kid-u'}]}, f)
        before = sync_live.patrol_material()
        write('audit-log.jsonl', [{'by': 'auditor', 'item': 'item-u1'}])
        write('reports/aud-k.jsonl', [{'x': 1}])
        with open(state, 'w') as f:
            json.dump({'todo': [{'id': 'item-u1', 'child': 'kid-u'}, {'id': 'item-u2', 'child': 'aud-k'}]}, f)
        self.assertEqual(sync_live.patrol_material(), before)
        write('reports/kid-u.jsonl', [{'x': 1}])
        self.assertNotEqual(sync_live.patrol_material(), before)

    def test_patrol_when_auditor_idle_once_an_hour(self):
        notified = {}
        live = {'aud-k': {'working': False, 'last_at_ms': (NOW - 40 * 60) * 1000}}
        self.assertIn('AUDIT-PATROL', sync_live.patrol_notification(self.CFG, live, notified, NOW)[0])
        self.assertIsNone(sync_live.patrol_notification(self.CFG, live, notified, NOW + 120))  # 1 時間に 1 回
        self.assertIsNone(sync_live.patrol_notification(self.CFG, {'aud-k': {'working': True, 'last_at_ms': 0}}, {}, NOW))
        self.assertIsNone(sync_live.patrol_notification(self.CFG, {'aud-k': {'working': False, 'last_at_ms': (NOW - 3 * 60) * 1000}}, {}, NOW))

    def test_stall_goes_to_coordinator_when_rejections_without_improvement(self):
        rej = [{'at': '2015-04-19 11:00', 'kind': 'x', 'by': 'owner'}]
        n = sync_live.improve_stall_notification({}, {}, NOW, rows=[{'at': '2015-04-18 20:00'}], rejections=rej)
        self.assertIn('IMPROVE-STALL', n[0])
        self.assertIsNone(sync_live.improve_stall_notification({}, {}, NOW, rows=[{'at': '2015-04-19 09:00'}], rejections=rej))  # 4 時間前に改善がある
        self.assertIsNone(sync_live.improve_stall_notification({}, {}, NOW, rows=[{'at': '2015-04-18 20:00'}], rejections=[]))


class UncheckedConditionRows(unittest.TestCase):
    """条件がそろうのを待つタスクのうち、見直しの時刻が無く、条件を確認しないまま「変化なし」と書いたタスクを挙げる"""

    def test_condition_wait_with_no_change_and_no_due_is_listed(self):
        import coord_common as cc
        state = {'ledger': {'grp-k': [
            {'id': 'W-a', 'what': '凡例の色見本を、紙の大きさが決まったら作り直す', 'status': '4/20 朝の見回り: 変化なし。紙の大きさ待ち'},
            {'id': 'W-b', 'what': '紙の大きさが決まったら作り直す', 'status': '4/20: 変化なし', 'due': '2015-04-22 10:00'},
            {'id': 'W-c', 'what': '紙の大きさが決まったら作り直す', 'status': '条件: 紙の大きさ / 今: 4/15 に決まった (#103)'},
            {'id': 'W-d', 'what': '見出しの字を太くする', 'status': '変化なし'}]}}
        self.assertEqual([r.split()[2].rstrip(':') for r in cc.unchecked_condition_rows(state)], ['W-a'])


class PastCardNext(unittest.TestCase):
    """担当のカードの「次」の最初の日時が 30 分より前に過ぎたまま残っているものを挙げる。かっこの中の日時と、済んだ記録の日時は見ない"""

    def rows(self, nxt, now='2015-04-20 10:00:01'):
        import time
        import coord_common as cc
        now_s = time.mktime(time.strptime(now, '%Y-%m-%d %H:%M:%S'))
        return cc.past_card_next({'children': [{'key': 'kid-u', 'next': nxt}]}, now_s)

    def test_past_date_time_is_listed(self):
        for nxt in ('4/20 (月) 7:30 の色の見直しと 8:10 の版の書き出し。見本の送り 4/21・22・24',
                    '見本待ち: 4/19 16:00 (凡例の色)・17:20 (紙 3 枚)。その間は手を空ける',
                    '4/18 の見本合わせの後に描き直す'):
            self.assertEqual(len(self.rows(nxt)), 1, nxt)
            self.assertIn('kid-u', self.rows(nxt)[0])

    def test_future_recent_and_parenthesized_records_are_not_listed(self):
        for nxt in ('4/21 8:30 の見本合わせ', '4/20 9:50 の色合わせ', '4/20 の夜に送る',
                    '#102 は見本と合わせ済み (4/19 15:3x)。答え待ち', '見本が届いたら並べる (4/13 の 4 枚は並べ済み)', ''):
            self.assertEqual(self.rows(nxt), [], nxt)

    def test_listed_in_patrol(self):
        import time
        import coord_common as cc
        now_s = time.mktime(time.strptime('2015-04-20 10:00:01', '%Y-%m-%d %H:%M:%S'))
        heads = dict(cc.patrol_findings({'children': [{'key': 'kid-u', 'next': '4/19 16:00 の見本合わせ'}]}, [], [], [], now_s))
        self.assertTrue(any('カードの次' in h for h in heads))
        self.assertEqual(len([v for h, v in heads.items() if 'カードの次' in h][0]), 1)


class PastDateLedgerRows(unittest.TestCase):
    """見直しの時刻 (due) が無く、本文の日付 (「〜の後」「〜まで」) で待つタスクで、その日が過ぎたものを挙げる (due が無いと、その日が来ても誰も見ない)"""

    def rows(self, status, due=None, now='2015-04-20 14:00:01'):
        import time
        import coord_common as cc
        now_s = time.mktime(time.strptime(now, '%Y-%m-%d %H:%M:%S'))
        return cc.past_date_ledger_rows({'ledger': {'unassigned': [{'id': 'R-x', 'what': 'legend-v2', 'status': status, 'due': due}]}}, now_s)

    def test_passed_date_wait_without_due_is_listed(self):
        for st in ('4/14 朝: 見本は届かなかった。次の見本合わせ (4/20) の後に見る', '4/17 の色合わせの後に選ぶ', '4/19 まで置く'):
            self.assertEqual(len(self.rows(st)), 1, st)

    def test_due_future_or_record_dates_are_not_listed(self):
        for st, due in (('次の見本合わせ (4/20) の後に見る', '2015-04-27 10:00'), ('4/27 の見本合わせの後に見る', None),
                        ('4/14 に描いた。済んだ', None), ('#103 は 4/20 11:4x に取り込んだ。次の版を待つ', None)):
            self.assertEqual(self.rows(st, due), [], st)


class LedgerRevisitCounts(unittest.TestCase):
    """タスクの見直しの時刻は due にも revisit_at にも入る。どちらかが入っていれば、どちらの一覧にも挙げない"""

    def test_revisit_at_keeps_rows_out_of_both_lists(self):
        import time
        import coord_common as cc
        now_s = time.mktime(time.strptime('2015-04-20 14:00:01', '%Y-%m-%d %H:%M:%S'))
        state = {'ledger': {'u': [{'id': 'W-a', 'what': '紙の大きさが決まったら作り直す', 'status': '4/7 の後。変化なし', 'revisit_at': '2015-04-27 10:00'}]}}
        self.assertEqual(cc.past_date_ledger_rows(state, now_s), [])
        self.assertEqual(cc.unchecked_condition_rows(state), [])
        del state['ledger']['u'][0]['revisit_at']
        self.assertEqual(len(cc.past_date_ledger_rows(state, now_s)), 1)
        self.assertEqual(len(cc.unchecked_condition_rows(state)), 1)


if __name__ == '__main__':
    unittest.main()
