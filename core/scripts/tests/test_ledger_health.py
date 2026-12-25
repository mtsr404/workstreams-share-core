"""一覧の頭の 1 本の帯 (タスク: 途中・放置・誤り) の数え方のテスト。
放置は監視が毎分数える ledger_neglect をそのまま使い、途中と誤りはここで state.ledger から数える"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import ledger_health  # noqa: E402

NOW = '2015-03-28 12:00'


def state(rows, todo=(), waiting=(), drafts=(), questions=()):
    return {'ledger': rows, 'todo': [{'id': i} for i in todo], 'todo_waiting': [{'id': i} for i in waiting],
            'todo_drafts': [{'id': i} for i in drafts], 'questions': [{'id': i} for i in questions]}


class Count(unittest.TestCase):
    def test_open_counts_every_section(self):
        h = ledger_health.summary(state({'found': [{'id': 'a', 'mover': {'kind': 'child', 'name': 'x'}}], 'on_hold': [{'id': 'b'}], 'human': [{'id': 'c'}]}), NOW)
        self.assertEqual((h['open'], h['errors']), (3, []))

    def test_three_kinds_of_errors(self):
        rows = {'found': [
            {'id': 'late', 'what': '見直しを過ぎた', 'revisit_at': '2015-03-28 11:00', 'mover': {'kind': 'child', 'name': 'k'}},
            {'id': 'gone', 'what': '消えたチケットを待つ', 'mover': {'kind': 'owner', 'name': 'q-gone'}},
            {'id': 'none', 'what': '進める人が無い'},
            {'id': 'ok', 'what': '先の見直し', 'revisit_at': '2015-03-29 09:00', 'mover': {'kind': 'owner', 'name': 'q-open'}}]}
        h = ledger_health.summary(state(rows, todo=['q-open']), NOW)
        self.assertEqual([(e['id'], e['why']) for e in h['errors']],
                         [('late', '見直しの時刻 03-28 11:00 を過ぎた'), ('gone', '一覧に無いチケットを待っている'), ('none', '進める人が無い')])
        self.assertEqual(h['errors'][0]['who'], 'k')

    def test_waiting_draft_and_held_items_are_not_missing(self):
        rows = {'found': [{'id': f'r{i}', 'mover': {'kind': 'owner', 'name': q}} for i, q in enumerate(('w', 'd', 'h'))]}
        self.assertEqual(ledger_health.summary(state(rows, waiting=['w'], drafts=['d'], questions=['h']), NOW)['errors'], [])

    def test_hold_and_owner_sections_need_no_mover(self):
        self.assertEqual(ledger_health.summary(state({'on_hold': [{'id': 'a'}], 'human': [{'id': 'b'}]}), NOW)['errors'], [])

    def test_broken_ledger_does_not_raise(self):
        self.assertEqual(ledger_health.summary({'ledger': {'found': 'x', 'sales': [None, 3]}}, NOW),
                         {'open': 0, 'errors': [], 'by_mover': {}})

    def test_held_rows_are_not_late(self):
        """保留の欄の行は、見直しの時刻を過ぎても、畳んだチケットを待っていても、遅れ・誤りに数えない (保留は待つと決めた物)"""
        rows = {'on_hold': [{'id': 'h', 'revisit_at': '2015-03-28 09:00', 'mover': {'kind': 'owner', 'name': 'q'}},
                            {'id': 'f', 'mover': {'kind': 'owner', 'name': 'folded'}}],  # 本人が畳んだチケットを待つ保留も誤りにしない
                'found': [{'id': 'l', 'revisit_at': '2015-03-28 09:00', 'mover': {'kind': 'coord'}}]}
        self.assertEqual([e['id'] for e in ledger_health.summary(state(rows, todo=['q']), NOW)['errors']], ['l'])


class ByMover(unittest.TestCase):
    def test_open_is_split_by_who_moves_it(self):
        rows = {'found': [{'id': 'a', 'mover': {'kind': 'child', 'name': 'x'}}, {'id': 'b', 'mover': {'kind': 'child', 'name': 'y'}},
                          {'id': 'c', 'mover': {'kind': 'coord'}}, {'id': 'd', 'mover': {'kind': 'owner', 'name': 'q'}},
                          {'id': 'e', 'mover': {'kind': 'person', 'name': 'p'}}, {'id': 'f', 'mover': {'kind': 'event', 'name': 'ev'}}, {'id': 'g'}]}
        h = ledger_health.summary(state(rows, todo=['q']), NOW)
        self.assertEqual(h['by_mover'], {'child': 2, 'coord': 1, 'owner': 1, 'person': 1, 'event': 1, 'none': 1})
        self.assertEqual(sum(h['by_mover'].values()), h['open'])

    def test_overdue_revisit_is_late_not_broken_and_has_a_turn(self):
        rows = {'found': [{'id': 'l', 'revisit_at': '2015-03-28 09:00', 'mover': {'kind': 'coord'}}, {'id': 'n'}]}
        errs = ledger_health.summary(state(rows), NOW)['errors']
        self.assertEqual([(e['id'], e['late'], e['turn']) for e in errs], [('l', True, 'coord'), ('n', False, 'none')])


class RequestBand(unittest.TestCase):
    """帯の数は本人が見てすることのある物だけ: 放置 (AI の番で動いていない要求) と、社内の人を待っている要求 (人ごと)"""
    def test_people_and_quiet_are_counted_by_request(self):
        import coord_requests as cr
        req = lambda i, st, opened, tasks=(): {'id': i, 'state': st, 'opened_at': opened, 'tasks': list(tasks), 'words': [], 'what': f'{i} の題'}  # noqa: E731
        data = cr._shape({'since': '2015-03-01 00:00', 'rows': [
            req('r1', 'open', '2015-03-27 10:00', ['ledger:p']),          # 子と孫の 3 行が甲さん。要求は 1 件
            req('r2', 'open', '2015-03-28 09:00', ['item:q']),            # チケットの行が甲さん
            req('r3', 'open', '2015-03-20 09:00', ['ledger:h']),          # 保留の行は待ちに数えない
            req('r4', 'open', '2015-03-26 09:00', ['ledger:o']),          # 乙さん
            req('r5', 'done', '2015-03-10 09:00', ['ledger:x'])]})
        person = lambda n: {'kind': 'person', 'name': n}  # noqa: E731
        st = {'ledger': {'found': [{'id': 'p', 'mover': {'kind': 'coord'}}, {'id': 'c1', 'parent': 'p', 'mover': person('甲さん')},
                                   {'id': 'c2', 'parent': 'c1', 'mover': person('甲さん')}, {'id': 'c3', 'parent': 'p', 'mover': person('甲さん')},
                                   {'id': 'qr', 'mover': person('甲さん')}, {'id': 'o', 'mover': person('乙さん')}, {'id': 'x', 'mover': person('丙さん')}],
                         'on_hold': [{'id': 'h', 'mover': person('丁さん')}]},
              'todo': [{'id': 'q', 'ledger_row': 'qr'}]}
        b = cr.band(data, st, {'ids': ['r4', 'r3', 'r5', 'gone'], 'why': {'r3': '渡す担当がいない', 'r4': '13 時間動いていない'}})
        self.assertEqual(b['persons'], [('甲さん', 2), ('乙さん', 1)])
        self.assertEqual(b['quiet'], 2)  # 閉じた要求と記録に無い id は数えない
        self.assertEqual(b['rows'], [{'what': 'r3 の題', 'why': '渡す担当がいない'}, {'what': 'r4 の題', 'why': '13 時間動いていない'}])  # 開いた古い順
        self.assertNotIn('open', b)  # 要求の総数・増減・済みは出さない
        self.assertIn(f'{cr.STALL_S // 3600} 時間動いていない', b['basis'][0])  # 数の根拠の式は stalled の値から作る

    def test_quiet_split_leaves_only_the_ai_side(self):
        """止まっている要求から、本人の答え待ち (チケットが一覧にある・番が owner。本人に見えない待ちのチケットは数えない) と外の出来事待ちを除き、AI の番の物だけを放置に残す"""
        import coord_requests as cr
        req = lambda i, tasks=(), turn=None: {'id': i, 'state': 'open', 'opened_at': '2015-03-01 00:00', 'tasks': list(tasks), 'words': [],  # noqa: E731
                                               **({'turn': {'who': turn}} if turn else {})}
        rows = [req('ai', ['ledger:a']), req('ask', ['item:q']), req('hidden', ['item:h']), req('own', ['ledger:a'], 'owner'), req('ev', ['ledger:e']), req('done-tasks'),
                {**req('watched', ['ledger:a']), 'waits': [{'state': 'waiting', 'on': 'pr'}]},         # 監視が確認する待つ物がある
                {**req('said-only', ['ledger:a']), 'wait': '来週の会議を待つ', 'waits': [{'state': 'done'}]}]  # 理由の文だけ・済んだ待ちでは外さない
        data = cr._shape({'rows': rows})
        st = {'ledger': {'found': [{'id': 'a', 'mover': {'kind': 'child', 'name': 'w'}}, {'id': 'e', 'mover': {'kind': 'event', 'name': '配布'}}]},
              'todo': [{'id': 'q'}], 'todo_waiting': [{'id': 'h'}]}
        out = cr.quiet_split([(r, '', f'{r["id"]} のわけ') for r in rows], data, st, answers=[])
        self.assertEqual((out['ids'], out['owner'], out['event']), (['ai', 'done-tasks', 'hidden', 'said-only'], ['ask', 'own'], ['ev', 'watched']))
        self.assertEqual(out['why'], {'ai': 'ai のわけ', 'done-tasks': 'done-tasks のわけ', 'hidden': 'hidden のわけ', 'said-only': 'said-only のわけ'})


class Page(unittest.TestCase):
    def test_server_passes_it_and_page_draws_one_band(self):
        spec = importlib.util.spec_from_file_location('dashboard_server_health', os.path.join(HERE, '..', 'coord-template', 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        view, *_ = server.state_view({'todo': [], 'ledger': {'found': [{'id': 'n'}]}}, [])
        self.assertEqual(view['ledger_health']['open'], 1)
        self.assertEqual(len(view['ledger_health']['errors']), 1)
        with open(os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        self.assertIn('renderNeglect(state.request_band);', html)
        band = '\n'.join(l for l in html[html.index('function renderNeglect'):html.index('// 書きかけの回答')].splitlines() if not l.strip().startswith('//'))
        for said in ('放置 <b', '社内の人を待っている依頼'):
            self.assertIn(said, band)
        # 本人が見てすることの無い数 (依頼の総数・増減・済み・答え待ち) と、本人の一覧の枚数・担当・窓口・保留・タスクの行は出さない
        for gone in ('あなたの依頼', '昨日から', '済み', '本人の一覧', '担当', '窓口', '保留', ' 行', '</b> 枚'):
            self.assertNotIn(gone, band)
        view, *_ = server.state_view({'todo': []}, [], {'rows': [{'id': 'r', 'state': 'open', 'opened_at': '2015-03-01 00:00', 'tasks': [], 'words': [], 'what': '題'}]}, {'ids': ['r'], 'why': {'r': '13 時間動いていない'}})
        self.assertEqual((view['request_band']['quiet'], view['request_band']['rows']), (1, [{'what': '題', 'why': '13 時間動いていない'}]))


class BandText(unittest.TestCase):
    """帯の文を画面の関数 (renderNeglect) を node で動かして読む。社内の人を待っている依頼は 1 件以上のときだけ出す"""
    def draw(self, band):
        import json
        import subprocess
        import layers
        with open(os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        i = html.index('function renderNeglect')
        js = '\n'.join([html[html.index('const esc = '):html.index('\n', html.index('const esc = '))],
                        'const el = {hidden: false, innerHTML: ""};',
                        'const document = {getElementById: id => id === "neglect" ? el : null};',
                        html[i:html.index('// 書きかけの回答', i)],
                        f'renderNeglect({json.dumps(band)});',
                        'console.log(JSON.stringify(el.innerHTML.replace(/<[^>]+>/g, "")));'])
        node = os.environ.get('COORD_TOOL_NODE') or layers.tool('node')
        r = subprocess.run([node, '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_people_part_is_left_out_when_zero(self):
        self.assertEqual(self.draw({'persons': [], 'quiet': 0, 'rows': [], 'basis': ['放置 = 式 A', '社内 = 式 B']}), '放置 0 件放置 = 式 A')  # 社内の人の式は出さない

    def test_people_part_shows_top_three_and_the_rest(self):
        ps = [['甲さん', 5], ['乙さん', 3], ['丙さん', 2], ['丁さん', 1], ['戊さん', 1]]
        self.assertEqual(self.draw({'persons': ps, 'quiet': 1, 'rows': [{'what': '題 A', 'why': '13 時間動いていない'}]}),
                         '放置 1 件／ 社内の人を待っている依頼: 甲さん 5 件・乙さん 3 件・丙さん 2 件 ほか 2 人題 A 13 時間動いていない')


if __name__ == '__main__':
    unittest.main()
