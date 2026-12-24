"""中央の記録 (core/central) と、閉じ方の制限・放置の検出を試す。タスクが消えないこと、証拠の無いまま閉じられないこと、閉じないタスクが見つかることを見る。
読む側は state.json の ledger・ledger_done を今と同じ形で読む。中央はタスクを消さず、証拠の無い閉じ方を受け付けず、放置を数えて 1 回だけ通知する。
中央を相手にするテストは、テストのたびに中央 (core/central) を一時のフォルダと空きポートで起動する (本物の中央・本物の記録に触れない)"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import ledger_central as lc  # noqa: E402
import sync_live  # noqa: E402
from test_movers import Base, coord  # noqa: E402

ROW_A = {'id': 'A-1', 'what': '甲', 'from': '会議', 'needs': '乙', 'status': '着手', 'added_at': '2015-03-10 09:00', 'revisit_at': '2015-03-12 09:00',
         'mover': {'kind': 'child', 'name': 'kid', 'at': '2015-03-10 09:00'}}
ROW_B = {'id': 'B-1', 'what': '丙', 'from': 'x', 'needs': 'y', 'status': 'z', 'revisit_at': '2015-03-10 09:00'}
DONE_OLD = {'id': 'D-old', 'what': '前', 'section': 'found', 'closed_at': '2015-02-27 10:00', 'closed_note': '済み'}


class FreshCentral:
    """テストのたびに、中央の記録を一時のフォルダと空きポートで起動し、終わったら止めて消す"""

    def start_central(self):
        home = tempfile.mkdtemp(prefix='coord-test-ledger-')
        self.addCleanup(shutil.rmtree, home, True)  # 起動に失敗してもフォルダは消す (片付けは後に足したものから流れるので、止めた後に消す)
        proc = lc.start_central(home, port='0', exit_with_parent=True)

        def stop():
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:  # 止めの合図に応えなければ強く止める (片付けの誤りでテストを落とさない)
                proc.kill()
                proc.wait(10)
        self.addCleanup(stop)
        p = mock.patch.dict(os.environ, {'COORD_LEDGER_HOME': home})
        p.start()
        self.addCleanup(p.stop)
        self.central_home = home


def stop_started_central(home, wait_s=30):
    """窓口のスクリプトが自分で再開させた中央 (親と切り離して起動する) を止める。起動していなければ何もしない
    (起動の失敗はテストの本体の誤りとして出す)。止めの合図の後は、中央が自分のロックのファイル daemon.lock を消すまで待ち、
    時間内に消えなければ強く止める"""
    try:
        with open(os.path.join(home, 'daemon.json'), encoding='utf-8') as f:
            pid = json.load(f)['pid']
    except (OSError, ValueError, KeyError):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not os.path.exists(os.path.join(home, 'daemon.lock')):
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def state0():
    return {'todo': [], 'ledger': {'unassigned': [dict(ROW_A)], 'found': [dict(ROW_B)], 'on_hold': []}, 'ledger_done': [dict(DONE_OLD), dict(DONE_OLD)]}


class StoreBase(FreshCentral, unittest.TestCase):
    def setUp(self):
        self.start_central()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'state.json')
        with open(self.path, 'w') as f:
            json.dump(state0(), f, ensure_ascii=False)

    def write(self, state, actor='テスト'):
        with cc.file_lock(self.path):
            return lc.write_state(self.path, state, actor, cc.write_json_atomic, cc.read_json)

    def read(self):
        return cc.read_json(self.path, None)

    def events(self, row_id=None):
        ids = [row_id] if row_id else sorted({r['id'] for r in lc.rows(self.dir)})
        return [(i, e['kind'], e['actor'], e['detail']) for i in ids for e in lc.history(self.dir, i)]

    def rows(self, row_id):
        return [r for r in lc.rows(self.dir) if r['id'] == row_id]


class Store(StoreBase):
    def test_import_once_and_copy_keeps_the_same_shape(self):
        s = self.read()
        before = json.dumps(s, ensure_ascii=False)
        self.assertEqual(self.write(s), [])
        self.assertEqual(json.dumps(self.read(), ensure_ascii=False), before)  # 並び・欄の順まで同じ
        self.assertEqual(len(lc.rows(self.dir)), 4)
        self.write(self.read())
        self.assertEqual(len(lc.rows(self.dir)), 4)  # 取り込みは一度だけ

    def test_one_row_is_one_central_task(self):
        """作業の記録の 1 行 = 中央のタスク 1 件。中央の ID と行の id の対応が残る"""
        self.write(self.read())
        got = [(r['task'], r['id'], r['section'], r['status']) for r in lc.rows(self.dir)]
        self.assertEqual(got, [('T1', 'A-1', 'unassigned', 'open'), ('T2', 'B-1', 'found', 'open'),
                               ('T3', 'D-old', 'found', 'closed'), ('T4', 'D-old', 'found', 'closed')])

    def test_import_uses_the_file_before_the_change(self):
        s = self.read()
        s['ledger']['found'].append({'id': 'C-new', 'what': '新'})
        self.write(s, 'coord.py ledger add')
        self.assertIn(('C-new', 'added', 'coord.py ledger add', 'found'), self.events('C-new'))

    def test_add_change_move_hand_are_recorded_with_who(self):
        self.write(self.read())
        s = self.read()
        s['ledger']['unassigned'][0]['status'] = '進んだ'
        s['ledger']['unassigned'][0]['mover'] = {'kind': 'coord', 'at': 'x'}
        r = s['ledger']['found'].pop()
        s['ledger']['on_hold'].append(r)
        self.write(s, 'coord.py ledger set')
        kinds = {(e[0], e[1]) for e in self.events()}
        self.assertIn(('A-1', 'changed'), kinds)
        self.assertIn(('A-1', 'handed'), kinds)
        self.assertIn(('B-1', 'moved'), kinds)
        self.assertEqual(self.read()['ledger']['on_hold'][0]['id'], 'B-1')

    def test_removed_row_comes_back(self):
        self.write(self.read())
        s = self.read()
        s['ledger']['found'] = []
        warns = self.write(s)
        self.assertTrue(any('B-1' in w and '戻した' in w for w in warns))
        self.assertEqual([r['id'] for r in self.read()['ledger']['found']], ['B-1'])
        self.assertIn('restored', [e[1] for e in self.events('B-1')])

    def test_removed_done_row_comes_back(self):
        self.write(self.read())
        s = self.read()
        s['ledger_done'] = []
        self.write(s)
        self.assertEqual(len(self.read()['ledger_done']), 2)

    def test_close_without_how_and_evidence_is_refused(self):
        self.write(self.read())
        s = self.read()
        r = s['ledger']['found'].pop()
        s['ledger_done'].append({**r, 'section': 'found', 'closed_at': 'x', 'closed_note': '済み'})
        warns = self.write(s)
        self.assertTrue(any('B-1' in w and '閉じなかった' in w for w in warns))
        after = self.read()
        self.assertEqual([r['id'] for r in after['ledger']['found']], ['B-1'])
        self.assertEqual(len(after['ledger_done']), 2)
        self.assertIn('close_refused', [e[1] for e in self.events('B-1')])

    def test_close_with_how_and_evidence(self):
        self.write(self.read())
        s = self.read()
        r = s['ledger']['found'].pop()
        s['ledger_done'].append({**r, 'section': 'found', 'closed_at': 'x', 'closed_note': '済み', 'closed_how': 'verified', 'evidence': '画面で確認した'})
        self.assertEqual(self.write(s), [])
        after = self.read()
        self.assertEqual(after['ledger']['found'], [])
        self.assertEqual(after['ledger_done'][-1]['evidence'], '画面で確認した')
        self.assertIn('closed', [e[1] for e in self.events('B-1')])
        r = self.rows('B-1')[0]
        self.assertEqual((r['status'], r['closure']['way'], r['closure']['evidence']), ('closed', 'verified', '画面で確認した'))

    def test_readding_a_closed_id_reopens_and_keeps_the_closed_row(self):
        self.write(self.read())
        s = self.read()
        s['ledger']['found'].append({'id': 'D-old', 'what': '戻す'})
        self.write(s)
        after = self.read()
        self.assertEqual([r['id'] for r in after['ledger_done']], ['D-old', 'D-old'])
        self.assertIn('reopened', [e[1] for e in self.events('D-old')])

    def test_central_home_and_book_from_env_and_config(self):
        with mock.patch.dict(os.environ, {'COORD_LEDGER_HOME': ''}):
            # レイヤーがフォルダを決めていればそれ、無ければ一般の既定
            mine = lc.layers.value('ledger_central_home')
            self.assertEqual(lc.central_home({}), os.path.expanduser(mine) if mine else lc.DEFAULT_HOME)
            self.assertEqual(lc.central_home({'ledger_central_home': '/c'}), '/c')
        with mock.patch.dict(os.environ, {'COORD_LEDGER_HOME': '/e'}):
            self.assertEqual(lc.central_home({'ledger_central_home': '/c'}), '/e')
        self.assertEqual(lc.book_of('/d/x/..', {}), '/d')
        self.assertEqual(lc.book_of('/d', {'ledger_book': 'b'}), 'b')
        with mock.patch.dict(os.environ, {'COORD_CENTRAL_ROOT': ''}):
            self.assertTrue(os.path.basename(lc.central_root({})) == 'central')
            self.assertEqual(lc.central_root({'ledger_central_root': '/r'}), '/r')
        with mock.patch.dict(os.environ, {'COORD_CENTRAL_ROOT': '/env'}):
            self.assertEqual(lc.central_root({'ledger_central_root': '/r'}), '/env')

    def test_central_is_started_when_it_is_not_running(self):
        """中央が動いていなければ、窓口のスクリプトがフォルダの中央を起動して書く"""
        home = tempfile.mkdtemp(prefix='coord-test-down-')
        self.addCleanup(shutil.rmtree, home, True)
        self.addCleanup(stop_started_central, home)  # フォルダを消す前に流れる
        with mock.patch.dict(os.environ, {'COORD_LEDGER_HOME': home, 'COORD_LEDGER_PORT': '0'}):
            self.assertEqual(self.write(self.read()), [])
            self.assertEqual(len(lc.rows(self.dir)), 4)

    def test_state_without_ledger_keeps_no_ledger(self):
        with open(self.path, 'w') as f:
            json.dump({'todo': []}, f)
        s = {'todo': [], 'x': 1}
        self.write(s)
        self.assertEqual(self.read(), {'todo': [], 'x': 1})

    def test_failed_write_rolls_back_the_store(self):
        s = self.read()
        s['ledger']['found'].append({'id': 'C-new'})

        def boom(path, obj):
            raise OSError('disk')
        with cc.file_lock(self.path), self.assertRaises(OSError):
            lc.write_state(self.path, s, 't', boom, cc.read_json)
        self.assertEqual(lc.rows(self.dir), [])  # 取り込みも書き換えも確定していない
        self.assertIsNone(lc.copy(self.dir))


class Closing(FreshCentral, Base):
    """ledger done・ledger drop の閉じ方の制限 (coord.py)"""

    def setUp(self):
        self.start_central()
        super().setUp()
        self.answers = os.path.join(self.dir, 'answers.json')
        with open(self.answers, 'w') as f:
            json.dump([], f)
        p = mock.patch.object(coord, 'ANSWERS', self.answers)
        p.start()
        self.addCleanup(p.stop)
        s = self.read()
        s['ledger']['unassigned'] = [{'id': 'R-1', 'what': '甲', 'from': 'x', 'needs': 'y', 'status': 'z', 'revisit_at': '2015-03-10 09:00'}]
        self.write(s)

    def test_done_without_verified_is_refused_with_how_to(self):
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(coord.ledger_done, row_id='R-1', note='済んだ', verified=None, owner_ok=False)
        self.assertIn('--verified', str(e.exception.code))
        self.assertIn('ledger drop', str(e.exception.code))
        self.assertEqual(self.read()['ledger']['unassigned'][0]['id'], 'R-1')

    def test_done_with_verified_records_how_and_evidence(self):
        self.run_cmd(coord.ledger_done, row_id='R-1', note='済んだ', verified='ローカルの画面で確認した', owner_ok=False)
        d = self.read()['ledger_done'][-1]
        self.assertEqual((d['closed_how'], d['evidence'], d['verified']), ('verified', 'ローカルの画面で確認した', 'ローカルの画面で確認した'))
        self.assertEqual(self.read()['ledger']['unassigned'], [])

    def test_drop_of_a_requested_row_needs_owner_source(self):
        # 本人の要求に結ばれたタスクだけ、取り下げに本人の出典が要る (結ばれていないタスクは窓口の理由で取り下げる。test_request_flow)
        import coord_requests as cr
        p = mock.patch.object(cr, 'REQUESTS', os.path.join(self.dir, 'requests.json'))
        p.start()
        self.addCleanup(p.stop)
        with cr.Edit() as data:
            rid = cr.new(data, '甲を作る', '依頼', ['w-0000000001'], ['ledger:R-1'])['id']
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(coord.ledger_drop, row_id='R-1', why='要らない', source=None)
        self.assertIn('出典', str(e.exception.code))
        with self.assertRaises(SystemExit):
            self.run_cmd(coord.ledger_drop, row_id='R-1', why='要らない', source='窓口の読み')
        import coord_request_close
        with mock.patch.object(coord_request_close, 'CLOSE_LOG', os.path.join(self.dir, 'request-close.jsonl')):
            with self.assertRaises(SystemExit) as e:  # 出典があっても、依頼が開いたまま残るなら、済みか次のタスクかを聞く
                self.run_cmd(coord.ledger_drop, row_id='R-1', why='要らない', source='w-0000000001')
            self.assertIn(rid, str(e.exception.code))
            self.run_cmd(coord.ledger_drop, row_id='R-1', why='要らない', source='w-0000000001', request_done=[f'{rid}=本人が要らないと答えた'])
        self.assertEqual(cr.load()['rows'][0]['state'], 'done')
        d = self.read()['ledger_done'][-1]
        self.assertEqual((d['id'], d['closed_how'], d['evidence']), ('R-1', 'dropped', 'w-0000000001'))

    def test_drop_accepts_answers_url_and_owner_item(self):
        for i, src in enumerate(('answers[3]', 'https://example.com/x', 'item-a')):
            s = self.read()
            s['ledger']['unassigned'].append({'id': f'R-{i + 2}', 'what': 'x'})
            self.write(s)
            self.run_cmd(coord.ledger_drop, row_id=f'R-{i + 2}', why='要らない', source=src)
            self.assertEqual(self.read()['ledger_done'][-1]['evidence'], src)

    def test_owner_ok_takes_the_owner_answer_as_source(self):
        s = self.read()
        s['ledger']['unassigned'][0]['kind'] = 'fix'
        self.write(s)
        with self.assertRaises(SystemExit):
            self.run_cmd(coord.ledger_done, row_id='R-1', note='外してよいと答えた', verified=None, owner_ok=True)
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'other'}, {'question_id': 'drop-R-1', 'choices': ['外してよい']}], f)
        self.run_cmd(coord.ledger_done, row_id='R-1', note='外してよいと答えた', verified=None, owner_ok=True)
        d = self.read()['ledger_done'][-1]
        self.assertEqual((d['closed_how'], d['evidence']), ('dropped', 'answers[1]'))

    def test_history_lists_who_did_what(self):
        self.run_cmd(coord.ledger_done, row_id='R-1', note='済んだ', verified='ログで確認した', owner_ok=False)
        out = self.run_cmd(coord.ledger_history, row_id='R-1')
        self.assertIn('closed', out)
        self.assertIn('ログで確認した', out)


class PrMerged(FreshCentral, unittest.TestCase):
    def setUp(self):
        self.start_central()

    def test_merged_pr_close_has_pr_and_time_as_evidence(self):
        st = {'ledger': {'unassigned': [{'id': 'P-1', 'pr': '#123', 'status': '#123 のマージ待ち'}]}, 'ledger_done': []}
        cc.close_rows_on_merged_pr(st, '2015-03-11 10:00', pr=lambda n: {'state': 'merged', 'base': 'main', 'merged_at': '2015-03-11T00:59:00Z'})
        d = st['ledger_done'][-1]
        self.assertEqual(d['closed_how'], 'pr_merged')
        self.assertIn('#123', d['evidence'])
        self.assertIn('2015-03-11T00:59:00Z', d['evidence'])
        self.assertEqual(lc.close_errors(d['closed_how'], d['evidence']), [])

    def test_watcher_close_goes_through_the_store(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'state.json')
            with open(path, 'w') as f:
                json.dump({'ledger': {'unassigned': [{'id': 'P-1', 'pr': '#123'}]}, 'ledger_done': []}, f)
            merged = {'state': 'merged', 'base': 'main', 'merged_at': '2015-03-11T00:59:00Z'}
            with mock.patch.object(sync_live, 'STATE', path), mock.patch.dict(sync_live.PR_ROWS_SEEN, {'at': 0}), \
                    mock.patch.object(sync_live, 'PR_ROWS_TOLD', os.path.join(d, 'told.json')):
                sync_live.close_merged_pr_rows(time.time(), pr=lambda n: merged, notify=lambda s, b: None)
            r = [r for r in lc.rows(d) if r['id'] == 'P-1'][0]
            self.assertEqual((r['status'], r['closure']['way']), ('closed', 'pr_merged'))
            self.assertIn(('closed', 'sync_live:PR が入ったタスク'), [(e['kind'], e['actor']) for e in lc.history(d, 'P-1')])


NOW = '2015-03-11 12:00'


def row(rid, **kw):
    return {'id': rid, 'what': rid, 'revisit_at': '2015-03-10 09:00', **kw}


class CentralNeglect(FreshCentral, unittest.TestCase):
    """放置は中央が数える。タスクは state.json から中央に取り込み、見直しの時刻だけの書き換え (延ばし) も中央を通す"""

    def setUp(self):
        self.start_central()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'state.json')

    def found(self, ledger, alive=(), shown=(), extend=()):
        """作業の記録を取り込み、extend のタスクの見直しの時刻を 1 回ずつ延ばしてから、放置を数える"""
        with open(self.path, 'w') as f:
            json.dump({'ledger': ledger, 'ledger_done': []}, f, ensure_ascii=False)
        with cc.file_lock(self.path):
            lc.write_state(self.path, cc.read_json(self.path, None), 't', cc.write_json_atomic, cc.read_json)
        for rid in extend:
            with cc.file_lock(self.path):
                s = cc.read_json(self.path, None)
                for rows in s['ledger'].values():
                    for r in rows:
                        if r['id'] == rid:
                            r['revisit_at'] = r['revisit_at'][:-1] + ('1' if r['revisit_at'][-1] != '1' else '2')
                lc.write_state(self.path, s, 't', cc.write_json_atomic, cc.read_json)
        return lc.neglect(self.dir, alive, shown, NOW)['rows']

    def ids(self, ledger, alive=(), shown=()):
        return [r['id'] for r in self.found(ledger, alive, shown)]


class Neglect(CentralNeglect):
    def test_each_holder_keeps_a_row_alive(self):
        led = {'unassigned': [row('child-alive', mover={'kind': 'child', 'name': 'kid'}), row('child-dead', mover={'kind': 'child', 'name': 'gone'}),
                              row('owner-shown', mover={'kind': 'owner', 'name': 'q1'}), row('owner-hidden', mover={'kind': 'owner', 'name': 'q2'}),
                              row('revisit-later', revisit_at='2015-03-12 09:00'), row('show-later', show_at='2015-03-11 18:00'),
                              row('coord-past', mover={'kind': 'coord'})],
               'on_hold': [row('hold')]}
        self.assertEqual(sorted(self.ids(led, alive={'kid'}, shown={'q1'})), ['child-dead', 'coord-past', 'owner-hidden'])

    def test_dependency_on_a_held_open_row_counts(self):
        led = {'found': [row('waits-held', blocked_by=[{'on': 'held'}]), row('held', revisit_at='2015-03-18 09:00'),
                         row('waits-dead', blocked_by=[{'on': 'dead'}]), row('dead'),
                         row('waits-worker', blocked_by=[{'on': 'some-worker'}]),
                         row('loop-a', blocked_by=[{'on': 'loop-b'}]), row('loop-b', blocked_by=[{'on': 'loop-a'}])]}
        self.assertEqual(sorted(self.ids(led)), ['dead', 'loop-a', 'loop-b', 'waits-dead', 'waits-worker'])

    def test_oldest_first_and_summary(self):
        self.found({'found': [row('new', revisit_at='2015-03-11 09:00'), row('old', revisit_at='2015-02-27 09:00')]})
        got = lc.neglect(self.dir, (), (), NOW)
        self.assertEqual([r['id'] for r in got['rows']], ['old', 'new'])
        s = got['summary']
        self.assertEqual((s['count'], s['oldest']['id'], s['oldest']['since'], s['ids'], s['at']), (2, 'old', '2015-02-27 09:00', ['old', 'new'], NOW))


class WatchNeglect(FreshCentral, unittest.TestCase):
    def setUp(self):
        self.start_central()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'state.json')
        with open(self.path, 'w') as f:
            json.dump({'todo': [{'id': 'q1'}], 'ledger': {'found': [row('dead', mover={'kind': 'child', 'name': 'kid'}),
                                                                   row('owner', mover={'kind': 'owner', 'name': 'q1'})]}, 'ledger_done': []}, f)
        for name, value in (('STATE', self.path), ('LOWERED', os.path.join(self.dir, 'lowered.json'))):
            p = mock.patch.object(sync_live, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(sync_live, 'load_config', return_value={'children': {'kid': 'sid'}})
        p.start()
        self.addCleanup(p.stop)
        self.sent = []

    def watch(self, live, ok=True, after_s=0):
        return sync_live.watch_neglect(live, now_s=time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M')) + after_s,
                                       notify=lambda s, b: self.sent.append((s, b)) or ok)

    def test_left_for_30_minutes_wakes_the_coordinator_again(self):
        """通知しても手が打たれず 30 分たてば、もう一度窓口を起こす。30 分の前と、手が打たれた後は起こさない"""
        self.watch({'kid': {'gone': True}})
        self.watch({'kid': {'gone': True}}, after_s=29 * 60)
        self.assertEqual(len(self.sent), 1)
        self.watch({'kid': {'gone': True}}, after_s=30 * 60)
        self.assertEqual(len(self.sent), 2)
        self.assertIn('30 分たっても放置のまま', self.sent[1][0])
        self.assertIn('dead', self.sent[1][1])
        self.watch({'kid': {'gone': True}}, after_s=45 * 60)
        self.assertEqual(len(self.sent), 2)  # 起こし直した時刻から数え直す
        self.watch({'kid': {'gone': False}}, after_s=60 * 60)
        self.assertEqual(len(self.sent), 2)  # 担当が生き返って放置でなくなれば起こさない

    def test_waiting_row_before_its_revisit_is_told_once_and_woken_again_after_revisit(self):
        """ほかの件を待つだけのタスクは、見直しの時刻が先でも 3 日動かなければ最初の 1 通に出す。30 分ごとの起こし直しは見直しの時刻まで止め、過ぎたら戻す"""
        with open(self.path, 'w') as f:
            json.dump({'todo': [], 'ledger': {'found': [
                row('waiter', added_at='2015-03-01 09:00', revisit_at='2015-03-11 20:00', blocked_by=[{'on': 'other'}]),
                row('other', added_at='2015-03-10 09:00', revisit_at='2015-03-20 09:00', mover={'kind': 'child', 'name': 'kid'})]},
                'ledger_done': []}, f)
        live = {'kid': {'gone': False}}
        self.watch(live)
        self.assertEqual(len(self.sent), 1)
        self.assertIn('waiter', self.sent[0][1])
        self.assertIn('待ったまま', self.sent[0][1])
        self.assertEqual(self.state()['ledger_neglect']['ids'], ['waiter'])  # 本人の画面の放置の一覧にも出る
        self.watch(live, after_s=30 * 60)
        self.watch(live, after_s=5 * 3600)
        self.assertEqual(len(self.sent), 1)  # 見直しの時刻 (20:00) までは起こし直さない
        self.watch(live, after_s=8 * 3600 + 30 * 60)  # 20:30
        self.assertEqual(len(self.sent), 2)
        self.assertIn('30 分たっても放置のまま', self.sent[1][0])
        self.assertIn('waiter', self.sent[1][1])

    def test_only_the_second_notice_is_sent_to_the_steward_at_once(self):
        """作業の記録の担当には、2 回目の放置だけ先に送り、1 回目と 3 回目からは 30 分のまとめに入れる。1 回目はまとめが出る時刻から 30 分を数える"""
        at0 = time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M'))
        with open(os.path.join(self.dir, 'steward-digest.json'), 'w') as f:
            json.dump({'last_sent_s': at0 - 600}, f)  # 次のまとめは 20 分後
        kept, now = [], []
        with mock.patch.object(sync_live, 'DASH', self.dir), \
                mock.patch.object(sync_live, 'deliver_to_steward', lambda s, b: kept.append(s) or True), \
                mock.patch.object(sync_live, 'deliver_to_steward_now', lambda s, b: now.append(s) or True):
            counts = []
            for m in (0, 31, 49, 50, 79, 101):
                sync_live.watch_neglect({'kid': {'gone': True}}, now_s=at0 + m * 60)
                counts.append((len(kept), len(now)))
        self.assertEqual(counts, [(1, 0), (1, 0), (1, 0), (1, 1), (1, 1), (2, 1)])

    def test_neglect_notice_is_not_held_for_the_digest(self):
        """放置の通知は 30 分のまとめに溜めず、すぐ窓口を起こす"""
        self.assertTrue('LEDGER-NEGLECT 新しく放置になったタスク 1 件'.startswith(sync_live.urgent_subjects()))

    def state(self):
        return cc.read_json(self.path, {})

    def test_new_neglect_is_told_once_and_written_to_state(self):
        self.watch({'kid': {'gone': True}})
        self.assertEqual(len(self.sent), 1)
        self.assertIn('LEDGER-NEGLECT', self.sent[0][0])
        self.assertIn('dead', self.sent[0][1])
        self.assertNotIn('owner [', self.sent[0][1])
        n = self.state()['ledger_neglect']
        self.assertEqual((n['count'], n['oldest']['id']), (1, 'dead'))
        self.assertEqual([(r['id'], bool(r['reason'])) for r in n['rows']], [('dead', True)])  # 画面で全部のタスクを見られる
        self.watch({'kid': {'gone': True}})
        self.assertEqual(len(self.sent), 1)  # 同じタスクには重ねない

    def test_told_again_after_it_moved_and_was_left_again(self):
        self.watch({'kid': {'gone': True}})
        self.watch({'kid': {'gone': False}})
        self.assertEqual(self.state()['ledger_neglect']['count'], 0)
        self.watch({'kid': {'gone': True}})
        self.assertEqual(len(self.sent), 2)

    def test_failed_notice_is_retried(self):
        self.watch({'kid': {'gone': True}}, ok=False)
        self.watch({'kid': {'gone': True}})
        self.assertEqual(len(self.sent), 2)

    def test_lowered_item_is_not_shown_to_owner(self):
        with open(os.path.join(self.dir, 'lowered.json'), 'w') as f:
            json.dump({'q1': {'at': '2015-03-11 10:00:01'}}, f)
        self.watch({'kid': {'gone': False}})
        self.assertEqual(self.state()['ledger_neglect']['ids'], ['owner'])

    def test_owner_sees_a_short_title_reason_and_next_not_the_id_or_the_text(self):
        """本人の画面に出す行は、一言・理由・次に誰が何をすれば進むか・いつから。id は窓口向けで、説明の転記 (what) は持たない"""
        with open(self.path) as f:
            s = json.load(f)
        s['ledger']['found'][0]['what'] = 'tests/Feature/Map/MapLegendTest.php の「凡例の色が縮尺ごとに時々ずれる」を直す'
        with open(self.path, 'w') as f:
            json.dump(s, f)
        self.watch({'kid': {'gone': True}})
        n = self.state()['ledger_neglect']
        row = n['rows'][0]
        self.assertNotIn('what', row)
        self.assertNotIn('what', n['oldest'])
        self.assertEqual(row['next'], '窓口が担当を立て直すか、別の担当に渡す')
        self.assertEqual(n['oldest']['title'], row['title'])
        self.assertNotIn('MapLegendTest', row['title'])
        self.assertNotIn('tests/', row['title'])
        self.assertIn('MapLegendTest', self.sent[0][1])  # 窓口への通知には説明を残す (どのタスクか探せる)

    def test_title_is_made_once_per_text_and_kept(self):
        """LLM に作らせた一言は説明ごとに残し、同じ説明では作り直さない。説明が変われば作り直す"""
        calls = []
        run = lambda prompt, model, timeout: calls.append(prompt) or '{"title": "地図の凡例のテストが時々落ちる"}'  # noqa: E731
        rows = [{'id': 'F-x', 'what': 'tests/a.php の「凡例の色」'}]
        got = sync_live.neglect_titles(self.dir, rows, run=run, background=False)
        self.assertEqual(got, {'F-x': '説明を短くしている途中'})  # この回は作り始めただけ
        self.assertEqual(sync_live.neglect_titles(self.dir, rows, run=run, background=False), {'F-x': '地図の凡例のテストが時々落ちる'})
        self.assertEqual(len(calls), 1)
        self.assertNotIn('a.php', calls[0].split('説明:')[0])
        sync_live.neglect_titles(self.dir, [{'id': 'F-x', 'what': '別の説明'}], run=run, background=False)
        self.assertEqual(len(calls), 2)

    def test_titles_of_other_rows_are_kept_and_failures_wait(self):
        """一言を作るときに、ほかのタスクの作り済みの一言を消さない。作れなかった説明は、しばらく作り直さない"""
        calls = []
        def run(prompt, model, timeout):
            calls.append(prompt)
            if '甲' in prompt:
                return '{"title": "甲の一言"}'
            raise RuntimeError('落ちた')
        a, b = {'id': 'A', 'what': '甲の作業を進める'}, {'id': 'B', 'what': '乙の作業を進める'}
        sync_live.neglect_titles(self.dir, [a], run=run, background=False)
        sync_live.neglect_titles(self.dir, [a, b], run=run, background=False)
        got = sync_live.neglect_titles(self.dir, [a, b], run=run, background=False)
        self.assertEqual(got['A'], '甲の一言')
        self.assertEqual(got['B'], '乙の作業を進める')  # 作れないうちはパスを外した説明の頭
        self.assertEqual(len(calls), 2)  # B は 1 回落ちたら、時間がたつまで呼ばない

    def test_title_with_a_path_or_id_is_not_kept(self):
        run = lambda prompt, model, timeout: '{"title": "tests/a.php の F-x-0101"}'  # noqa: E731
        rows = [{'id': 'F-x', 'what': '地図の画像の書き出しが止まる'}]
        sync_live.neglect_titles(self.dir, rows, run=run, background=False)
        self.assertEqual(sync_live.neglect_titles(self.dir, rows, background=False), {'F-x': '地図の画像の書き出しが止まる'})

    def test_plain_title_drops_paths_ids_and_long_quotes(self):
        self.assertEqual(sync_live.neglect_plain_title('tests/Feature/MapLegendTest.php の「凡例の色が縮尺ごとに時々ずれる」'), '')
        self.assertEqual(sync_live.neglect_plain_title('地図の PDF の凡例が文字化けする (F-map-font-0000)。直す'), '地図の PDF の凡例が文字化けする')

    def test_dashboard_gets_the_count(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('dashboard_server_neglect', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template', 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        view, *_ = server.state_view({'todo': [], 'ledger_neglect': {'count': 3}}, [])
        self.assertEqual(view['ledger_neglect'], {'count': 3})
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template', 'dashboard', 'index.html'), encoding='utf-8') as f:
            html = f.read()
        self.assertIn('放置されているタスク', html)
        self.assertIn('renderNeglect(state.request_band);', html)  # 帯は要求の単位の放置を出す (タスクの放置の数は監視と中央の記録が使う)


class Moves(StoreBase):
    """タスクの「動き」と、見直しの時刻を先へ送る操作。時刻を送るだけで内容の動かないタスクも、放置として数える"""

    def edit(self, fn, actor='テスト'):
        s = self.read()
        fn(s)
        self.write(s, actor)

    def moves(self):
        return {r['id']: (r['movedAt'], r['revisitSets']) for r in lc.rows(self.dir) if r['status'] == 'open'}

    def test_import_takes_added_at_or_import_time_as_last_move(self):
        before = time.strftime('%Y')
        self.write(self.read())
        after = time.strftime('%Y')
        m = self.moves()
        self.assertEqual(m['A-1'], ('2015-03-10 09:00', 1))  # added_at があればそれ。今の見直しの時刻を 1 回目とみなす
        self.assertIn(m['B-1'][0][:4], {before, after})  # added_at が無ければ取り込んだ時刻 (取り込みの前後の年のどちらか。年の変わり目をまたいでも落ちない)

    def test_revisit_only_change_is_not_a_move_and_counts_up(self):
        self.write(self.read())
        self.edit(lambda s: s['ledger']['unassigned'][0].update(revisit_at='2015-03-18 09:00'))
        self.assertEqual(self.moves()['A-1'], ('2015-03-10 09:00', 2))
        self.edit(lambda s: s['ledger']['unassigned'][0]['mover'].update(reminded=1, handed_at='x'))  # 送り直しの記録は動きでも設定でもない
        self.assertEqual(self.moves()['A-1'], ('2015-03-10 09:00', 2))

    def test_status_change_is_a_move_and_resets_the_count(self):
        self.write(self.read())
        self.edit(lambda s: s['ledger']['unassigned'][0].update(revisit_at='2015-03-18 09:00'))
        self.edit(lambda s: s['ledger']['unassigned'][0].update(status='進んだ'))
        moved_at, sets = self.moves()['A-1']
        self.assertNotEqual(moved_at, '2015-03-10 09:00')
        self.assertEqual(sets, 0)
        self.edit(lambda s: s['ledger']['unassigned'][0].update(revisit_at='2015-03-19 09:00'))
        self.assertEqual(self.moves()['A-1'][1], 1)  # 動きの後の 1 回目
        self.edit(lambda s: s['ledger']['unassigned'][0].update(status='また進んだ', revisit_at='2015-03-20 09:00'))
        self.assertEqual(self.moves()['A-1'][1], 1)  # 動きと一緒の設定が 1 回目

    def test_other_moves(self):
        self.write(self.read())
        cases = [lambda s: s['ledger']['unassigned'][0].update(mover={'kind': 'coord'}),
                 lambda s: s['ledger']['unassigned'][0].update(pr='#1'),
                 lambda s: s['ledger']['unassigned'][0]['mover'].update(reported_at='2015-03-11 10:00')]
        for fn in cases:
            self.edit(lambda s: s['ledger']['unassigned'][0].update(revisit_at=str(time.time())))
            self.assertGreaterEqual(self.moves()['A-1'][1], 1)
            self.edit(fn)
            self.assertEqual(self.moves()['A-1'][1], 0)

    def test_dependency_removed_is_a_move_added_is_not(self):
        self.edit(lambda s: s['ledger']['found'][0].update(blocked_by=[{'on': 'A-1'}]))
        self.edit(lambda s: s['ledger']['found'][0].update(revisit_at='2015-03-18 09:00'))
        self.assertEqual(self.moves()['B-1'][1], 2)
        self.edit(lambda s: s['ledger']['found'][0].update(blocked_by=[]))
        self.assertEqual(self.moves()['B-1'][1], 0)

    def test_moved_section_is_a_move(self):
        self.write(self.read())
        self.edit(lambda s: s['ledger']['found'][0].update(revisit_at='2015-03-18 09:00'))

        def move(s):
            s['ledger']['unassigned'].append(s['ledger']['found'].pop())
        self.edit(move)
        self.assertEqual(self.moves()['B-1'][1], 0)


class NeglectStrict(CentralNeglect):
    def reasons(self, ledger, alive=(), extend=()):
        return {r['id']: r['reason'] for r in self.found(ledger, alive, (), extend)}

    def test_revisit_extended_without_move_is_neglect(self):
        added = '2015-03-10 09:00'
        led = {'found': [row('once', added_at=added, revisit_at='2015-03-14 09:00'), row('twice', added_at=added, revisit_at='2015-03-14 09:00'),
                         row('thrice-child', added_at=added, revisit_at='2015-03-14 09:00', mover={'kind': 'child', 'name': 'kid'})]}
        # twice・thrice-child は取り込みの後に 2 回延ばす (見直しの時刻の設定が 3 回)
        got = self.reasons(led, alive={'kid'}, extend=('twice', 'thrice-child', 'twice', 'thrice-child'))
        self.assertEqual(got, {'twice': '見直す日を 2 回延ばしただけで、進んでいない'})  # 生きた担当が持つタスクは、担当が動いていることを進んでいる証拠とみなす

    def test_fourteen_days_without_move_is_neglect_except_on_hold(self):
        old = '2015-02-24 09:00'
        led = {'found': [row('old-child', added_at=old, revisit_at='2015-03-14 09:00', mover={'kind': 'child', 'name': 'kid'}),
                         row('young', added_at='2015-02-26 09:00', revisit_at='2015-03-14 09:00'), row('waits-old', added_at=old, blocked_by=[{'on': 'young'}])],
               'on_hold': [row('held-old', added_at=old)]}
        self.assertEqual(self.reasons(led, alive={'kid'}), {'old-child': '14 日だれも進めていない', 'waits-old': '14 日だれも進めていない'})

    def test_missing_moves_fall_back_to_added_at(self):
        led = {'found': [row('added-old', added_at='2015-02-08 09:00', revisit_at='2015-03-14 09:00'), row('no-added', revisit_at='2015-03-14 09:00')]}
        self.assertEqual(self.reasons(led), {'added-old': '14 日だれも進めていない'})


class FirstNotice(WatchNeglect):
    def test_first_round_sends_one_notice_with_every_row(self):
        s = self.state()
        s['ledger']['found'] += [row(f'x{i}') for i in range(30)]
        with open(self.path, 'w') as f:
            json.dump(s, f)
        self.watch({'kid': {'gone': True}})
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(all(f'x{i} [found]' in self.sent[0][1] for i in range(30)))
        self.assertIn('進める人が決まっていない', self.sent[0][1])


class CentralDown(unittest.TestCase):
    """中央が使えないとき、作業の記録のコマンドは何も書かず、ほかの書き込みは作業の記録を今のままにして書く"""
    def write(self, state, **kw):
        before = {'todo': [], 'ledger': {'found': [{'id': 'row-a'}]}}
        wrote = []
        with mock.patch.object(lc, '_write_state', side_effect=lc.LedgerUnavailable('起動できない')):
            warns = lc.write_state('/x/state.json', state, 'actor', lambda p, s: wrote.append(json.loads(json.dumps(s))), lambda p, d: before, **kw)
        return wrote, warns

    def test_items_are_written_without_the_ledger_change(self):
        wrote, warns = self.write({'todo': [{'id': 'ask-a'}], 'ledger': {'found': []}, 'ledger_done': [{'id': 'row-a'}]}, need_ledger=False)
        self.assertEqual(wrote, [{'todo': [{'id': 'ask-a'}], 'ledger': {'found': [{'id': 'row-a'}]}}])
        self.assertIn('作業の記録の書き換えは書いていない', warns[0])

    def test_missing_program_or_place_counts_as_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(lc, 'node', return_value=os.path.join(d, 'no-node')), self.assertRaises(lc.LedgerUnavailable):
                lc.start_central(os.path.join(d, 'home'))
            with open(os.path.join(d, 'file'), 'w'), self.assertRaises(lc.LedgerUnavailable):
                lc.start_central(os.path.join(d, 'file', 'home'))

    def test_ledger_command_stops(self):
        with self.assertRaises(lc.LedgerUnavailable):
            self.write({'todo': [], 'ledger': {}})


if __name__ == '__main__':
    unittest.main()
