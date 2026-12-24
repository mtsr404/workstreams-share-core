"""依頼の最後の開いたタスクを閉じるときに、依頼を済みにするか次のタスクを作るかを決めさせる (coord_request_close)。
後から付いた本人の言葉より前の証拠では済みにしない・PR が入って監視が閉じた後に決めるタスクを作る・チケットのタスクを依頼に結ぶ"""
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_op_guard  # noqa: E402
import coord_request_close as rc  # noqa: E402
import coord_requests as cr  # noqa: E402
import test_without_layers  # noqa: E402

NOW = time.mktime((2015, 4, 7, 15, 0, 0, 0, 0, -1))


def at(hours):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - hours * 3600))


def blank(**kw):
    return {'since': at(100), 'rows': [], 'none': {}, 'no_request': {}, **kw}


def row(rid, **kw):
    return {'id': rid, 'mover': {'kind': 'coord'}, **kw}


class LateWord(unittest.TestCase):
    """本人の言葉が後から付いた依頼は、それより前の証拠では済みにしない"""

    def setUp(self):
        self.r = cr.new(blank(), '棚のラベル', '依頼', ['w-a', 'w-b'], [], NOW - 9 * 3600)
        self.words = [{'id': 'w-a', 'at': at(9), 'text': 'ラベルを作って'}, {'id': 'w-b', 'at': at(3), 'text': '色が違う'}]

    def error(self, evidence, words=None, pr=lambda p: None):
        return cr.finish_error(self.r, evidence, {}, pr, self.words if words is None else words)

    def test_evidence_has_to_be_after_the_last_word(self):
        self.assertIn('色が違う', self.error('ラベルを棚に貼った'))
        self.assertIn('色が違う', self.error('2015-04-07 08:00 に貼った'))
        self.assertIsNone(self.error('2015-04-07 13:30 に色を直して貼り直した'))
        self.assertIn('色が違う', self.error('2015-04-07 13:30 に貼る', pr=lambda p: {'state': 'open'}) or '色が違う')
        self.assertIsNone(self.error('#12 で色を直した', pr=lambda p: {'state': 'merged', 'merged_s': NOW - 3600}))
        self.assertIn('色が違う', self.error('#12 で色を直した', pr=lambda p: {'state': 'merged', 'merged_s': NOW - 5 * 3600}))

    def test_pr_numbers_written_against_other_words(self):
        seen = []
        cr.evidence_s('PR#12 と修正#13 と tools#14', lambda p: seen.append(p))
        self.assertEqual(seen, ['#12', '#13', 'tools#14'])

    def test_first_words_and_plain_choices_do_not_ask_for_a_time(self):
        self.assertIsNone(self.error('ラベルを棚に貼った', self.words[:1]))
        self.assertIsNone(self.error('ラベルを棚に貼った', [self.words[0], {**self.words[1], 'choice_only': True}]))

    def test_a_time_still_to_come_is_not_evidence(self):
        self.assertEqual(cr.evidence_s('2015-04-08 10:00 に貼る', lambda p: None, NOW), 0)

    def test_not_closed_by_itself_when_a_word_came_after_the_evidence(self):
        for word_at, state in ((3, 'open'), (0.9, 'open'), (1.5, 'done')):
            data = blank()
            r = cr.new(data, '棚', '依頼', ['w-a', 'w-b'], ['ledger:L1'], NOW - 9 * 3600)
            closed = {'ledger_done': [{'id': 'L1', 'verified': 'x', 'closed_at': at(1 if word_at < 3 else 4)}]}
            with mock.patch.object(cr, 'finish_from', return_value=at(50)):
                cr.close_finished(data, closed, [], lambda p: {}, NOW, [{**self.words[0]}, {**self.words[1], 'at': at(word_at)}])
            self.assertEqual(r['state'], state, word_at)


class Left(unittest.TestCase):
    """聞くのは、閉じると開いたタスクが無くなる開いた依頼だけ"""

    def left(self, tasks, state=None, change=None, pr=lambda p: None):
        data = blank()
        r = cr.new(data, '棚', '依頼', ['w-a'], tasks, NOW)
        r.update(change or {})
        return bool(rc.left_open(data, state or {'ledger': {'found': [row('A'), row('B')]}}, ['A'], pr))

    def test_only_when_nothing_else_is_open(self):
        self.assertTrue(self.left(['ledger:A']))
        self.assertTrue(self.left(['ledger:A', 'ledger:gone', 'child:kid']))  # 担当がいるだけでは、続きがあることにならない
        self.assertFalse(self.left(['ledger:A', 'ledger:B']))
        self.assertFalse(self.left(['ledger:B']))
        self.assertFalse(self.left(['ledger:A', 'item:q'], {'todo': [{'id': 'q'}], 'ledger': {'found': [row('A')]}}))
        self.assertFalse(self.left(['ledger:A', 'pr:#3'], pr=lambda p: {'state': 'open'}))
        self.assertTrue(self.left(['ledger:A', 'pr:#3'], pr=lambda p: {'state': 'merged'}))
        self.assertFalse(self.left(['ledger:A'], change={'state': 'hold'}))
        self.assertFalse(self.left(['ledger:A'], change={'waits': [{'state': 'waiting'}]}))

    def test_values(self):
        self.assertEqual(rc.pairs(['r-1,r-2=棚に 貼った=赤'], 'x'), [(['r-1', 'r-2'], '棚に 貼った=赤')])
        for bad in ('r-1', 'r-1=', '=貼った', 'r-1=<証拠>'):
            with self.assertRaises(ValueError):
                rc.pairs([bad], 'x')


class NextRows(unittest.TestCase):
    def add(self, picked, mover, conf, section='found'):
        state = {'ledger': {'found': [row('B')]}, 'ledger_done': [{'id': 'next-r-1'}]}
        with mock.patch.object(rc, 'load_config', return_value=conf):
            return state, rc.add_next_rows(state, {'id': 'A', 'mover': mover}, section, picked, '2015-04-07 15:00', '2015-04-08 09:00')

    def test_makes_one_row_for_the_worker_or_uses_the_open_one(self):
        conf = {'children': {'kid': 's', 'keeper': 's'}, 'ledger_steward': 'keeper'}
        state, out = self.add([(['r-1', 'r-2'], '色を直す'), (['r-3'], 'B')], {'kind': 'child', 'name': 'kid'}, conf)
        self.assertEqual(out, [(['r-1', 'r-2'], 'next-r-1-2'), (['r-3'], 'B')])  # 前に閉じた id は使わない
        made = state['ledger']['found'][-1]
        self.assertEqual((made['what'], made['mover']['name'], made['revisit_at']), ('色を直す', 'kid', '2015-04-08 09:00'))
        for mover, conf2, who in (({'kind': 'child', 'name': 'gone'}, conf, 'keeper'), ({'kind': 'event', 'name': 'x'}, {}, None)):
            state, _ = self.add([(['r-1'], '色を直す')], mover, conf2, 'on_hold')
            self.assertEqual(state['ledger']['unassigned'][-1]['mover'].get('name'), who)  # 保留の区分には作らない


class FollowMerged(unittest.TestCase):
    """PR が入って監視が閉じたタスクの後は、決めるタスクを 1 つ作る"""

    def follow(self, closed_h=2, how='pr_merged', start=50, tasks=('ledger:A',), n=2, change=None):
        data, calls = blank(), []
        for _ in range(n):
            cr.new(data, '棚', '依頼', ['w-a'], list(tasks), NOW - 9 * 3600).update(change or {})
        state = {'ledger': {'found': [row('B')]}, 'ledger_done': [{'id': 'A', 'closed_how': how, 'closed_at': at(closed_h)[:16]}]}
        path = os.path.join(tempfile.mkdtemp(), 'f.json')
        if start is not None:
            cr.write_json_atomic(path, {'at': at(start)})
        with mock.patch.object(cr, 'FOLLOW_FROM_FILE', path), mock.patch.object(cr, 'load_config', return_value={'ledger_steward': 'keeper'}):
            made = cr.follow_merged(data, state, lambda p: None, NOW, run=lambda a: calls.append(a) or True)
        return made, calls

    def test_one_task_for_all_requests_of_the_closed_row(self):
        made, calls = self.follow()
        self.assertEqual(made, ['close-A'])
        self.assertEqual([c[:2] for c in calls], [['ledger', 'add'], ['request', 'add']])
        self.assertIn('child:keeper', calls[0])

    def test_not_made(self):
        for kw in ({'closed_h': 0.2}, {'how': 'verified'}, {'start': 1}, {'start': None}, {'tasks': ('ledger:A', 'ledger:B')},
                   {'tasks': ('ledger:A', 'ledger:close-A')}, {'change': {'state': 'done'}}, {'change': {'waits': [{'state': 'waiting'}]}}):
            self.assertEqual(self.follow(**kw), ([], []), kw)


class ItemRow(unittest.TestCase):
    """チケットのタスクを依頼に結ぶので、答えた後も開いたタスクが残る"""

    def test_linked_when_shown_and_when_answered(self):
        state = {'todo': [{'id': 'q', 'title': '棚の色', 'task': 'A', 'child': 'kid'}], 'ledger': {'found': [row('A')]}}
        data = blank()
        r = cr.new(data, '棚', '依頼', ['w-a'], ['item:q'], NOW)
        cr.link_shown_items(data, state, NOW)
        self.assertIn('ledger:A', r['tasks'])
        data, answers = blank(), [{'question_id': 'q', 'choices': [], 'note': '赤にして', 'at': at(1)}]
        cr.sort_answers(data, [{'id': cr.coord_owner_words.word_id('answer:0'), 'at': at(1), 'text': '赤にして'}], answers, state, NOW)
        self.assertEqual(set(data['rows'][0]['tasks']), {'item:q', 'child:kid', 'ledger:A'})

    def test_closed_or_worker_names_are_not_linked(self):
        self.assertEqual(cr.item_row({'task': 'kid'}, {'ledger': {'found': [row('A')]}}), [])
        self.assertEqual(cr.item_row({}, {}), [])


class Guard(unittest.TestCase):
    """タスクと一緒に済みにする依頼も、request done と同じ確認を通る"""

    def test_requests_are_seen_as_request_done(self):
        cmd = 'coord ' + shlex.join(['ledger', 'done', 'A', '--note', 'x', '--verified', 'y', '--request-done', 'r-1,r-2=棚に貼った', '--request-next', 'r-3=B'])
        self.assertEqual([o[:3] for o in coord_op_guard.parse(cmd)], [('ledger', 'done', ['A']), ('request', 'done', ['r-1']), ('request', 'done', ['r-2'])])
        self.assertEqual(dict(coord_op_guard.requests_done_of(cmd)), {'r-1': '棚に貼った', 'r-2': '棚に貼った'})


class Command(test_without_layers.WithoutAnyLayer):
    """本物のコマンド: 止まる → 出たコマンドを流す → 閉じる"""

    test_every_module_imports = test_ledger_add_and_close = test_dashboard_serves = None

    def ok(self, *args):
        r = self.run_py('coord.py', *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def requests(self):
        with open(os.path.join(self.dir, 'dashboard', 'requests.json'), encoding='utf-8') as f:
            return {r['id']: r for r in json.load(f)['rows']}

    def add(self, rid):
        self.ok('ledger', 'add', '--section', 'unassigned', '--id', rid, '--what', '棚に貼る', '--from', '試し', '--needs', '貼れること', '--status', '着手', '--to', 'coord')

    def test_stops_once_and_the_printed_command_goes_through(self):
        self.ok('request', 'start')
        self.add('L-9')
        ids = [re.search(r'r-\d+-\d+', self.ok('request', 'new', '--what', what, '--kind', '依頼', '--meeting', '棚の会', '--quote', what + 'を作って',
                                              '--turn', 'worker', '--next', '貼る', '--task', 'ledger:L-9')).group() for what in ('棚の札', '棚の色')]
        r = self.run_py('coord.py', 'ledger', 'done', 'L-9', '--note', '済んだ', '--verified', '棚を見て札が貼ってあった')
        self.assertNotEqual(r.returncode, 0)
        out = r.stdout + r.stderr
        for word in (*ids, '棚の札を作って', '棚の色を作って', '2 件ある'):
            self.assertIn(word, out)
        cmd = shlex.split(re.search(r'済み: (.*)', out).group(1))
        cmd += ['--request-next', f'{ids[1]}=色を塗る']
        r = subprocess.run([sys.executable, *cmd[1:]], cwd=self.dir, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = self.requests()
        self.assertEqual((rows[ids[0]]['state'], rows[ids[0]]['closed']['by']), ('done', '棚を見て札が貼ってあった'))
        self.assertEqual(rows[ids[1]]['state'], 'open')
        self.assertIn(f'ledger:next-{ids[1]}', rows[ids[1]]['tasks'])
        with open(os.path.join(self.dir, 'dashboard', 'request-close.jsonl'), encoding='utf-8') as f:
            self.assertEqual([json.loads(x)['kind'] for x in f], ['stopped', 'next', 'done'])


if __name__ == '__main__':
    unittest.main()
