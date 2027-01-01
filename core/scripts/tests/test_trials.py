"""試しの検査 (coord_trials): 欄の検め・記録・期限の下書き・期限の後の強さ・理由を書いて通す・監視の通知"""
import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.pop('COORD_TRIALS_TODAY', None)  # ここは期限の来た動きを、自分の日付で見る
TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
from fakes import FakeLayers  # noqa: E402

D = datetime.date


def entry(**kw):
    base = {'kind': 'check', 'label': '試しの止め', 'added': '2099-03-10', 'until': '2099-03-24', 'asked_by': '試しの言葉「止めを外すか決める」',
            'effect': '止めた後に直した数', 'harms': {'override_rate': 0.1, 'ms_p95': 2000}, 'decide': '通した割合が 10% 未満なら残す',
            'remove': 'impl.py の CHECK_LEVELS から外す', 'task': 'skill-trials'}
    return {**base, **kw}


LAYER = """
def trial_errors(item):
    return ['試しの止め: 欄が無い'] if item.get('bad') else []


def old_warnings(item):
    return ['前からの注意'] if item.get('bad') else []


PUBLISH_ERRORS = ('trial_errors',)
ITEM_WARNINGS = ('old_warnings',)
CHECK_LEVELS = {'trial_errors': 'block'}
"""


class Trials(unittest.TestCase):
    def layers(self, trials=None, adopted=None, baseline=('old_warnings',), **values):
        self.state = tempfile.mkdtemp(prefix='trial-state-')
        personal = {'impl': LAYER, 'layer.json': {'pc_state_dir': self.state, 'check_trials': trials if trials is not None else {'trial_errors': entry()},
                                                  'check_adopted': adopted or {}, 'check_baseline': list(baseline), **values}}
        env = mock.patch.dict(os.environ, {'COORD_TRIALS_DIR': os.path.join(self.state, 'trials')})  # テストごとに記録を分ける
        env.start()
        self.addCleanup(env.stop)
        fake = FakeLayers(personal=personal)
        fake.__enter__()
        self.addCleanup(fake.__exit__)
        import coord_trials
        import coord_findings
        import coord_item_checks
        coord_trials.PASSES.clear()
        self.addCleanup(coord_trials.PASSES.clear)
        return coord_trials, coord_findings, coord_item_checks

    def rows(self, t):
        path = t.log_path()
        if not os.path.exists(path):
            return []
        with open(path, encoding='utf-8') as f:
            return [json.loads(x) for x in f]

    def mine(self, errors):
        return [e.check for e in errors if e.check == 'trial_errors']

    def test_every_registered_name_needs_a_place(self):
        t, _, _ = self.layers(trials={}, baseline=())
        errors = t.coverage_errors()
        self.assertTrue(any(e.startswith('trial_errors') for e in errors))
        self.assertTrue(any(e.startswith('old_warnings') for e in errors))

    def test_trial_needs_all_fields_and_a_short_period(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(until='2099-05-02', decide='')})
        errors = ' / '.join(t.coverage_errors())
        self.assertIn('decide', errors)
        self.assertIn('1〜14 日', errors)

    def test_inventory_may_wait_longer_and_extension_needs_a_reason(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(until='2099-04-14', inventory=True)})
        self.assertEqual([e for e in t.coverage_errors() if e.startswith('trial_errors')], [])
        t, _, _ = self.layers(trials={'trial_errors': entry(until='2099-04-05', extended=True)})
        self.assertIn('extend_reason', ' '.join(t.coverage_errors()))

    def test_stale_trial_name_is_reported(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(), 'gone_errors': entry()})
        self.assertIn('gone_errors: 試しの一覧にあるが', ' '.join(t.coverage_errors()))

    def test_gate_records_fired_trial_checks_and_empty_rounds(self):
        t, cf, ic = self.layers()
        errors = ic.publish_errors({'bad': True}) + ic.item_warnings({'bad': True})
        block, warn = cf.split(errors)
        self.assertEqual(self.mine(block), ['trial_errors'])
        cf.split(ic.publish_errors({}))
        gates = [r for r in self.rows(t) if r['t'] == 'gate']
        self.assertEqual(['trial_errors' in r['fired'] for r in gates], [True] + [False] * (len(gates) - 1))  # 当たらない回には残さない
        self.assertEqual(gates[0]['fired']['trial_errors']['level'], 'block')
        self.assertIn('old_warnings', gates[0]['fired'])  # 試しでない名前も、当たった回は残す
        self.assertEqual(sum(1 for r in self.rows(t) if r['t'] == 'ms' and r['check'] == 'trial_errors'), 2)  # 検めた回数は止めない回も数える
        with t.quiet():
            cf.split(ic.publish_errors({'bad': True}))
        self.assertEqual(len([r for r in self.rows(t) if r['t'] == 'gate']), len(gates))  # 下書きを先に見るだけの検めは数えない

    def test_overdue_trial_warns_instead_of_blocking(self):
        t, cf, ic = self.layers()
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            block, warn = cf.split(ic.publish_errors({'bad': True}))
        self.assertEqual(self.mine(block), [])
        self.assertEqual(self.mine(warn), ['trial_errors'])

    def test_pass_check_only_for_trials_and_is_recorded(self):
        t, cf, ic = self.layers()
        self.assertTrue(t.set_passes(['old_warnings=要らない']))
        self.assertTrue(t.set_passes(['trial_errors']))
        self.assertEqual(t.set_passes(['trial_errors=図で足りている']), [])
        block, warn = cf.split(ic.publish_errors({'bad': True}))  # 目の前のチケットとして渡さなければ通さない
        self.assertEqual(self.mine(block), ['trial_errors'])
        block, warn = cf.split(ic.publish_errors({'bad': True}), t.PASSES)
        self.assertEqual(self.mine(block), [])
        fired = [r['fired']['trial_errors'] for r in self.rows(t) if r['t'] == 'gate']
        self.assertEqual([(f['level'], f.get('passed')) for f in fired], [('block', None), ('block', '図で足りている')])  # 元の強さで数え、通した理由を添える
        s = t.summary('trial_errors', t.today(), t.today())
        self.assertEqual((s['blocks'], s['passes'], s['override_rate']), (2, 1, 0.5))

    def test_tokens_are_counted_for_the_check_that_called(self):
        t, _, _ = self.layers(trials={'reading_errors': entry(kind='llm'), 'trace': entry(kind='llm')})

        @t.judged
        def reading_errors():
            def trace():  # 同じ名前の関数を中から呼んでも、judged を付けた判定の名前で数える
                t.record_tokens({'input_tokens': 100, 'output_tokens': 20})
            trace()
        reading_errors()
        t.record_tokens({'input_tokens': 5})  # judged の外から呼んだ分は残さない
        self.assertEqual([(r['check'], r['tokens']) for r in self.rows(t) if r['t'] == 'tokens'], [('reading_errors', 120)])
        s = t.summary('reading_errors', t.today(), t.today())
        self.assertEqual((s['runs'], s['llm_calls'], s['tokens']), (1, 1, 120))

    def test_summary_and_draft_carry_the_numbers(self):
        t, _, _ = self.layers()
        rows = [{'t': 'gate', 'at': '2031-05-14 10:00:07', 'fired': {'trial_errors': {'level': 'block', 'n': 1, 'sample': f'例 {i}',
                                                                                     **({'passed': 'x'} if i < 2 else {})}}} for i in range(8)]
        rows += [{'t': 'ms', 'at': '2031-05-15 10:00:07', 'check': 'trial_errors', 'ms': 3000}] * 10
        s = t.summary('trial_errors', D(2031, 5, 13), D(2031, 5, 27), rows)
        self.assertEqual((s['runs'], s['blocks'], s['passes'], s['override_rate']), (10, 8, 2, 0.25))
        self.assertEqual(s['samples'], [f'例 {i}' for i in range(3, 8)])
        over = t.harms_over(t.trials()['trial_errors'], s)
        self.assertEqual({k for k, _, _ in over}, {'override_rate', 'ms_p95'})
        item = t.draft_item('trial_errors', t.trials()['trial_errors'], s, '/r.md')['item']
        self.assertEqual([o['label'] for o in item['options']], ['本採用', '直して延長', '外す'])
        self.assertIn('止めた 8 回', item['why'])
        self.assertIn('許容を超えた', item['why'])
        report = t.report_text('trial_errors', t.trials()['trial_errors'], s)
        self.assertIn('| 止めた後に理由を書いて通した回数 | 2 |', report)
        self.assertIn('例 7', report)

    def test_page_lists_trials_by_deadline_with_numbers(self):
        """試しの一覧のページ (trials.html の /api/trials): 試しは期限の近い順、残すと決めたものは後。数は足した日から今日まで"""
        today = datetime.date.today()
        day = lambda n: (today + datetime.timedelta(days=n)).isoformat()
        t, _, _ = self.layers(trials={'trial_errors': entry(added=day(-3), until=day(9)), 'trial-hook': entry(kind='hook', added=day(-1), until=day(2))},
                              adopted={'old_warnings': entry(added=day(-30), until=day(-16))}, baseline=())
        t.record({'t': 'ms', 'check': 'trial_errors', 'ms': 9000})
        t.record_hook('trial-hook', 'deny', 20, 'だめ')
        with mock.patch.object(t, 'today', return_value=today):
            p = t.page(live_children={'some-child'})
        self.assertEqual([(r['name'], r['status'], r['days_left']) for r in p['trials']],
                         [('trial-hook', 'trial', 2), ('trial_errors', 'trial', 9), ('old_warnings', 'adopted', -16)])
        rows = {r['name']: r for r in p['trials']}
        self.assertEqual((rows['trial_errors']['summary']['runs'], [o['key'] for o in rows['trial_errors']['over']]), (1, ['ms_p95']))
        self.assertEqual((rows['trial-hook']['summary']['blocks'], rows['trial-hook']['samples']), (1, ['だめ']))
        self.assertEqual(p['kinds']['hook'], 'フック')
        self.assertEqual((rows['trial_errors']['decider'], rows['trial_errors']['decider_closed']), ('窓口', False))  # 窓口が出す試しは閉じない

    def test_page_marks_trials_whose_decider_was_closed(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(kind='external', task='gone-child')}, baseline=())
        self.assertTrue(t.page(live_children={'other'})['trials'][0]['decider_closed'])
        self.assertFalse(t.page(live_children={'gone-child'})['trials'][0]['decider_closed'])
        self.assertFalse(t.page()['trials'][0]['decider_closed'])  # 担当の一覧を渡さなければ印を付けない

    def test_page_says_the_coordinator_decides_what_the_watcher_drafts(self):
        for kind in ('check', 'hook', 'llm', 'watch'):  # 期限の下書きは監視が作るので、足した担当が閉じてもチケットは出る
            t, _, _ = self.layers(trials={'trial_errors': entry(kind=kind, task='gone-child')}, baseline=())
            row = t.page(live_children={'other'})['trials'][0]
            self.assertEqual((kind, row['decider'], row['decider_closed']), (kind, '窓口', False))

    def test_page_does_not_count_runs_before_the_trial_was_added(self):
        today = datetime.date.today()
        t, _, _ = self.layers(trials={'trial_errors': entry(added=(today + datetime.timedelta(days=1)).isoformat(),
                                                            until=(today + datetime.timedelta(days=5)).isoformat())}, baseline=())
        t.record({'t': 'ms', 'check': 'trial_errors', 'ms': 10})
        with mock.patch.object(t, 'today', return_value=today):
            self.assertEqual(t.page()['trials'][0]['summary']['runs'], 0)

    def test_extended_trial_has_no_second_extension(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(extended=True, extend_reason='d1 で延長')})
        s = t.summary('trial_errors', D(2099, 3, 10), D(2099, 3, 24), [])
        self.assertNotIn('直して延長', [o['label'] for o in t.draft_item('trial_errors', t.trials()['trial_errors'], s, '/r.md')['item']['options']])

    def test_no_samples_says_so(self):
        t, _, _ = self.layers()
        s = t.summary('trial_errors', D(2099, 3, 10), D(2099, 3, 24), [])
        self.assertIn('止めていても 0 になる', t.report_text('trial_errors', t.trials()['trial_errors'], s))

    def test_due_drafts_once_and_skip_external(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(), 'outside': entry(kind='external', until='2099-03-20')})
        out = tempfile.mkdtemp()
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            made = t.write_drafts(out)
            again = t.write_drafts(out)
        self.assertEqual([n for n, _ in made], ['trial_errors'])
        self.assertEqual(made, again)
        with open(made[0][1], encoding='utf-8') as f:
            self.assertEqual(json.load(f)['item']['kind'], 'question')

    def test_trials_due_on_the_same_day_share_one_draft(self):
        two = {'trial_errors': entry(), 'other_errors': entry(label='別の止め'), 'later_errors': entry(until='2099-03-23')}
        t, _, _ = self.layers(trials=two)
        out = tempfile.mkdtemp()
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            made = dict(t.write_drafts(out))
            self.assertEqual(sorted(made), ['later_errors', 'other_errors・trial_errors'])
            path = made['other_errors・trial_errors']
            with open(path, encoding='utf-8') as f:
                draft = json.load(f)
            self.assertEqual((draft['names'], len(draft['item']['options'])), (['other_errors', 'trial_errors'], 3))
            with open(draft['item']['evidence'][0], encoding='utf-8') as f:
                report = f.read()
            self.assertIn('| 別の止め | 0 | 0 | 0 | 記録が入っているかを確認してから決める (1 回も記録が無い) |', report)
            self.assertIn('| 試しの止め |', report)
            with mock.patch.object(t, 'trials', return_value={'trial_errors': entry()}):  # 残りが 1 件でも聞き直さない
                self.assertEqual([p for _, p in t.write_drafts(out)], [path])

    def test_text_shown_without_split_is_recorded(self):
        # 止めない注意は split を通らず、2 週間 0 回と数えられていた
        t, f, c = self.layers()
        out = f.noted(c.item_warnings({'bad': True, 'id': 'some-ticket'}), item={'id': 'some-ticket'})
        self.assertIn('前からの注意', out)
        row = self.rows(t)[-1]
        self.assertEqual((row['item'], row['fired']['old_warnings']['level']), ('some-ticket', 'warn'))
        f.noted([f.Finding('欄が無い', 'trial_errors')], 'block')
        self.assertEqual(self.rows(t)[-1]['fired']['trial_errors']['level'], 'block')
        self.assertEqual(f.noted([]), [])

    def test_gate_row_keeps_the_ticket(self):
        t, f, _ = self.layers()
        t.note_gate([(f.Finding('欄が無い', 'trial_errors'), 'block', None)], 'some-ticket')
        self.assertEqual(self.rows(t)[-1]['item'], 'some-ticket')

    def test_adopted_check_comes_back_when_harms_are_over_once_a_month(self):
        t, _, _ = self.layers(trials={}, adopted={'trial_errors': entry()})
        t.record({'t': 'ms', 'check': 'trial_errors', 'ms': 9000})
        self.assertEqual([n for n, _ in t.review_due()], ['trial_errors'])
        out = tempfile.mkdtemp()
        first = t.write_drafts(out)
        self.assertEqual(first, t.write_drafts(out))
        self.assertTrue(first[0][1].endswith(f"trial_errors-review-{t.today():%Y%m}.json"))
        self.assertTrue(t.item_id(first[0][1]).startswith('trial-trial-errors-review-'))

    def test_review_counts_only_what_came_after_the_decision(self):
        """残すと決める前の超過では聞き直さない。決めた後の 2 週間で超えたら、前の下書きを使わず新しく作る"""
        kept = entry(adopted='2099-04-02')
        t, _, _ = self.layers(trials={}, adopted={'trial_errors': kept})
        over = {'ms_p95': 9000, 'runs': 1, 'blocks': 0, 'warns': 0, 'passes': 0, 'tokens_per_day': 0, 'samples': []}
        with mock.patch.object(t, 'summary', return_value=over):
            self.assertEqual(t.review_due(D(2099, 4, 3)), [])
            self.assertEqual(t.review_due(D(2099, 4, 2) + datetime.timedelta(days=t.REVIEW_WINDOW_DAYS)), [])
            self.assertEqual([n for n, _ in t.review_due(D(2099, 4, 3) + datetime.timedelta(days=t.REVIEW_WINDOW_DAYS))], ['trial_errors'])
        self.assertNotEqual(t.stem_of('trial_errors', kept, True, D(2099, 4, 20)), t.stem_of('trial_errors', entry(), True, D(2099, 4, 20)))

    def test_hook_runs_are_counted_from_hook_rows_only(self):
        t, _, _ = self.layers(trials={'trial-hook': entry(kind='hook')}, baseline=('old_warnings', 'trial_errors'))
        t.record({'t': 'gate', 'fired': {}})
        t.record_hook('trial-hook', None, 10)
        t.record_hook('trial-hook', 'deny', 20, 'だめ')
        s = t.summary('trial-hook', t.today(), t.today())
        self.assertEqual((s['runs'], s['blocks'], s['samples']), (2, 1, ['だめ']))

    def test_judge_rows_replace_the_rows_of_a_hook_that_never_stops(self):
        # 操作のコマンドの中で止める判定: 同じ名前のフックは何も止めないので、フックの行だけを数えると止めた回数が 0 になる
        t, _, _ = self.layers(trials={'trial-hook': entry(kind='hook')}, baseline=('old_warnings', 'trial_errors'))
        on = t.today()
        t.record_hook('trial-hook', None, 5)
        self.assertEqual(t.summary('trial-hook', on, on)['blocks'], 0)  # 索引を、判定の行が無い形で先に作る
        t.record_judge('trial-hook', False, 700, '通した')
        t.record_judge('trial-hook', True, 900, '食い違う')
        s = t.summary('trial-hook', on, on)
        self.assertEqual((s['runs'], s['blocks'], s['ms_p95'], s['samples']), (2, 1, 900, ['食い違う']))
        self.assertEqual(s, t.summary('trial-hook', on, on, self.rows(t)))
        t.record_judge('no-such-trial', True, 1)
        self.assertNotIn('no-such-trial', [r.get('check') for r in self.rows(t)])

    def test_index_reads_only_new_rows_and_matches_the_rows(self):
        # 試しの一覧は記録を (日, 名前) ごとに数えた索引から出す。足された行だけを読み、数は記録の行から数えたものと同じ
        t, _, _ = self.layers(trials={'trial-hook': entry(kind='hook')}, baseline=('old_warnings', 'trial_errors'))
        on = t.today()
        for ms, dec in ((10, None), (30, 'deny'), (20, 'context')):
            t.record_hook('trial-hook', dec, ms, 'だめ' if dec else '')
        s = t.summary('trial-hook', on, on)
        self.assertEqual(s, t.summary('trial-hook', on, on, self.rows(t)))
        self.assertEqual((s['runs'], s['blocks'], s['warns'], s['ms_p95']), (3, 1, 1, 30))
        with open(t.log_path(), 'a', encoding='utf-8') as f:  # 書きかけの行は数えず、書き終わってから数える
            f.write(json.dumps({'at': f'{on} 10:00:00', 't': 'hook', 'check': 'trial-hook', 'decision': 'deny', 'ms': 5}))
        self.assertEqual(t.summary('trial-hook', on, on)['runs'], 3)
        with open(t.log_path(), 'a', encoding='utf-8') as f:
            f.write('\n')
        self.assertEqual(t.summary('trial-hook', on, on)['blocks'], 2)
        with open(t.log_path(), 'w', encoding='utf-8') as f:  # 記録が縮んだ (消した・移した) ら索引を作り直す
            f.write('')
        self.assertEqual(t.summary('trial-hook', on, on)['runs'], 0)

    def test_page_reads_the_log_once(self):
        today = datetime.date.today()
        t, _, _ = self.layers(trials={'trial_errors': entry(added=today.isoformat(), until=(today + datetime.timedelta(days=14)).isoformat())})
        t.record({'t': 'gate', 'fired': {'trial_errors': {'level': 'block', 'n': 1, 'sample': '欄が無い'}}})
        t.page()
        with mock.patch.object(t, '_add_row', side_effect=AssertionError('記録を読み直した')):
            self.assertEqual(t.page()['trials'][0]['summary']['blocks'], 1)

    def test_one_coordinator_owns_each_draft(self):
        t, _, _ = self.layers()
        out = tempfile.mkdtemp()
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            self.assertEqual(len(t.write_drafts(out, owner='/a')), 1)
            self.assertEqual(t.write_drafts(out, owner='/b'), [])
            self.assertEqual(len(t.write_drafts(out, owner='/a')), 1)

    def test_closed_item_is_not_announced_again(self):
        t, _, _ = self.layers()
        import sync_notices
        out = tempfile.mkdtemp()
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            state = {'questions': [{'id': 'trial-trial-errors-due-2099-03-24'}]}
            self.assertIsNone(sync_notices.trial_notification(state, {}, 10 ** 9, out_dir=out))

    def test_broken_entry_keeps_blocking_after_the_deadline(self):
        t, cf, ic = self.layers(trials={'trial_errors': entry(harms={'p95': 1})})
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            self.assertEqual(self.mine(cf.split(ic.publish_errors({'bad': True}))[0]), ['trial_errors'])

    def test_llm_judge_counts_what_it_returned(self):
        t, _, _ = self.layers(trials={'owner_reply_gate': entry(kind='llm')})

        @t.judged
        def owner_reply_gate(x):
            return '答えていない' if x else None
        owner_reply_gate(1)
        owner_reply_gate(0)
        s = t.summary('owner_reply_gate', t.today(), t.today())
        self.assertEqual((s['runs'], s['warns'], s['samples']), (2, 1, ['答えていない']))

    def test_bad_entry_does_not_stop_other_drafts(self):
        t, _, _ = self.layers(trials={'trial_errors': entry(), 'broken': entry(added='03/10')})
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            self.assertEqual([n for n, _ in t.write_drafts(tempfile.mkdtemp())], ['trial_errors'])

    def test_notice_tells_the_coordinator_until_taken_at_most_three_times(self):
        t, _, _ = self.layers()
        import sync_notices
        out = tempfile.mkdtemp()
        notified, state, base = {}, {}, 10 ** 9
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            first = sync_notices.trial_notification(state, notified, base, out_dir=out)
            self.assertTrue(first[0].startswith('TRIAL-DUE 1'))
            self.assertIn('--from-child', first[1])
            self.assertIn('--id trial-trial-errors-due-2099-03-24', first[1])
            self.assertIsNone(sync_notices.trial_notification(state, notified, base + 60, out_dir=out))  # 1 時間に 1 回
            day = 24 * 3600
            self.assertIsNotNone(sync_notices.trial_notification(state, notified, base + day + 3600, out_dir=out))
            self.assertIsNotNone(sync_notices.trial_notification(state, notified, base + 2 * day + 7200, out_dir=out))
            self.assertIsNone(sync_notices.trial_notification(state, notified, base + 3 * day + 9000, out_dir=out))
            path = os.path.join(out, 'trial_errors-due-2099-03-24.json')
            notified2 = {}
            self.assertIsNone(sync_notices.trial_notification({'todo': [{'from_child': path}]}, notified2, base, out_dir=out))

    def test_a_draft_taken_up_under_another_id_is_not_announced_again(self):
        t, _, _ = self.layers()
        import sync_notices
        out, base, day = tempfile.mkdtemp(), 4 * 10 ** 9, 24 * 3600
        at = lambda s: time.strftime('%Y-%m-%d %H:%M', time.localtime(s))  # noqa: E731
        with mock.patch.object(t, 'today', return_value=D(2099, 3, 25)):
            def second(**state):
                notified = {}
                self.assertIsNotNone(sync_notices.trial_notification({}, notified, base, out_dir=out))
                return sync_notices.trial_notification(state, notified, base + day + 3600, out_dir=out)
            row = {'id': 'row-a', 'what': '止め (trial_errors) を残すか決める', 'added_at': at(base + 600)}
            self.assertIsNone(second(ledger={'infra': [row]}))
            self.assertIsNone(second(ledger={'infra': [{**row, 'what': '残すか決める', 'from': 'trial-trial-errors-due-2099-03-24 の通知'}]}))
            self.assertIsNone(second(questions=[{'id': 'item-q', 'title': 'trial_errorsを残すか', 'drafted_at': at(base + 600)}]))
            self.assertIsNotNone(second(ledger={'infra': [{**row, 'added_at': at(base - day)}]}))  # 通知の前からある別の作業
            self.assertIsNotNone(second(ledger={'infra': [{**row, 'what': 'other_trial_errors を直す'}]}))


if __name__ == '__main__':
    unittest.main()
