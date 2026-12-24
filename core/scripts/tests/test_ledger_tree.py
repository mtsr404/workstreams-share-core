"""タスクの親子。目的は、タスクが抜けない・放置されないこと。
タスクの parent の欄に親のタスクの id を書く。中央 (core/central のコピー) はそれをタスクの親として持ち、輪と開いたタスクに無い親を止め、
開いた子があるタスクを閉じず、親子で放置を数える。coord.py は ledger add/set --parent で親を付け、閉じる前に開いた子を確認する"""
import json
import os
import re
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
from test_ledger_central import FreshCentral  # noqa: E402
from test_movers import Base, coord  # noqa: E402

DASHBOARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template', 'dashboard')


class TreeBase(FreshCentral, Base):
    def setUp(self):
        self.start_central()
        super().setUp()
        p = mock.patch.object(coord, 'ANSWERS', os.path.join(self.dir, 'answers.json'))
        p.start()
        self.addCleanup(p.stop)

    def add(self, row_id, parent=None, section='unassigned'):
        return self.run_cmd(coord.ledger_add, section=section, id=row_id, what=f'{row_id} の作業', from_='議事録', needs='x', status='新規',
                            revisit=None, show_at=None, to='coord', parent=parent)

    def set_parent(self, row_id, parent):
        return self.run_cmd(coord.ledger_set, row_id=row_id, status=None, needs=None, what=None, section=None, to_section=None,
                            revisit=None, pr=None, show_at=None, parent=parent)

    def done(self, row_id):
        return self.run_cmd(coord.ledger_done, row_id=row_id, note='済んだ', verified='画面で確認した', owner_ok=False)

    def drop(self, row_id, with_children=False):
        return self.run_cmd(coord.ledger_drop, row_id=row_id, why='要らない', source='w-0000000001', with_children=with_children)

    def open_ids(self):
        return [r['id'] for rows in self.read()['ledger'].values() for r in rows]

    def parents(self):
        return {r['id']: r.get('parent') for rows in self.read()['ledger'].values() for r in rows}

    def central_parents(self):
        rows = lc.rows(self.dir)
        return {r['id']: r['parent'] for r in rows if r['status'] == 'open'}

    def refused(self, fn, *args, **kw):
        with self.assertRaises(SystemExit) as e:
            fn(*args, **kw)
        return str(e.exception.code)


class Parent(TreeBase):
    def test_add_with_parent_is_kept_in_state_and_central(self):
        self.add('P')
        self.add('C', parent='P')
        self.add('G', parent='C', section='found')
        self.assertEqual(self.parents(), {'P': None, 'C': 'P', 'G': 'C'})
        self.assertEqual(self.central_parents(), {'P': None, 'C': 'P', 'G': 'C'})
        tasks = {r['id']: r['task'] for r in lc.rows(self.dir)}
        self.assertEqual({r['id']: r['parentTask'] for r in lc.rows(self.dir)}, {'P': None, 'C': tasks['P'], 'G': tasks['C']})

    def test_row_without_parent_has_no_parent_field(self):
        self.add('A')
        self.assertNotIn('parent', self.read()['ledger']['unassigned'][0])

    def test_parent_must_be_an_open_row(self):
        self.add('A')
        self.assertIn('開いたタスクに無い', self.refused(self.add, 'C', parent='nothing'))
        self.assertNotIn('C', self.open_ids())

    def test_set_parent_and_remove_it(self):
        self.add('P')
        self.add('Q')
        self.add('C')
        self.set_parent('C', 'P')
        self.assertEqual(self.central_parents()['C'], 'P')
        self.set_parent('C', 'Q')
        self.assertEqual(self.central_parents()['C'], 'Q')
        self.set_parent('C', 'none')
        self.assertIsNone(self.central_parents()['C'])
        self.assertNotIn('parent', [r for r in self.read()['ledger']['unassigned'] if r['id'] == 'C'][0])

    def test_reparent_that_makes_a_loop_is_refused(self):
        self.add('P')
        self.add('C', parent='P')
        self.add('G', parent='C')
        self.assertIn('輪', self.refused(self.set_parent, 'P', 'G'))
        self.assertIn('自分', self.refused(self.set_parent, 'C', 'C'))
        self.assertEqual(self.central_parents(), {'P': None, 'C': 'P', 'G': 'C'})

    def test_central_refuses_a_loop_written_directly(self):
        """coord.py を通らずに state を書き換えても、中央が輪を止める"""
        self.add('P')
        self.add('C', parent='P')
        with cc.file_lock(self.state_path):
            s = cc.read_json(self.state_path, None)
            s['ledger']['unassigned'][0]['parent'] = 'C'
            warns = lc.write_state(self.state_path, s, 't', cc.write_json_atomic, cc.read_json)
        self.assertTrue(any('輪' in w for w in warns), warns)
        self.assertEqual(self.parents(), {'P': None, 'C': 'P'})


class Closing(TreeBase):
    def setUp(self):
        super().setUp()
        self.add('P')
        self.add('C1', parent='P')
        self.add('C2', parent='P')

    def test_row_with_open_children_is_not_closed(self):
        msg = self.refused(self.done, 'P')
        self.assertIn('開いた子がある (C1, C2)', msg)
        self.assertIn('--parent', msg)
        self.assertIn('P', self.open_ids())

    def test_closes_after_children_closed(self):
        self.done('C1')
        self.done('C2')
        self.done('P')
        self.assertEqual(self.open_ids(), [])
        self.assertEqual([d['id'] for d in self.read()['ledger_done']], ['C1', 'C2', 'P'])
        self.assertEqual(self.read()['ledger_done'][0]['parent'], 'P')

    def test_drop_needs_children_handled_first(self):
        msg = self.refused(self.drop, 'P')
        self.assertIn('--with-children', msg)
        self.assertIn('--parent', msg)
        self.assertIn('P', self.open_ids())

    def test_drop_with_children_drops_the_whole_subtree(self):
        self.add('G', parent='C1')
        self.add('X')
        self.drop('P', with_children=True)
        self.assertEqual(self.open_ids(), ['X'])
        done = {d['id']: d for d in self.read()['ledger_done']}
        self.assertEqual(set(done), {'P', 'C1', 'C2', 'G'})
        self.assertTrue(all(d['closed_how'] == 'dropped' and d['evidence'] == 'w-0000000001' for d in done.values()))
        self.assertIn('P', done['G']['closed_note'])

    def test_drop_after_reparenting_children(self):
        self.add('Q')
        self.set_parent('C1', 'Q')
        self.set_parent('C2', 'none')
        self.drop('P')
        self.assertEqual(self.central_parents(), {'C1': 'Q', 'C2': None, 'Q': None})

    def test_merged_pr_does_not_close_a_parent_with_open_children(self):
        st = {'ledger': {'unassigned': [{'id': 'P', 'pr': '#123'}, {'id': 'C', 'parent': 'P'}]}, 'ledger_done': []}
        merged = {'state': 'merged', 'base': 'main', 'merged_at': '2015-04-01T01:00:01Z'}
        self.assertEqual(cc.close_rows_on_merged_pr(st, '2015-04-01 10:00', pr=lambda n: merged), [])
        self.assertEqual([r['id'] for r in st['ledger']['unassigned']], ['P', 'C'])


NOW = '2015-04-01 12:00'


class Neglect(FreshCentral, unittest.TestCase):
    """放置の 2 つの決まり (中央が数える)"""

    def setUp(self):
        self.start_central()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'state.json')

    def found(self, ledger, done=(), alive=()):
        with open(self.path, 'w') as f:
            json.dump({'ledger': ledger, 'ledger_done': list(done)}, f, ensure_ascii=False)
        with cc.file_lock(self.path):
            lc.write_state(self.path, cc.read_json(self.path, None), 't', cc.write_json_atomic, cc.read_json)
        return [(r['id'], r['reason']) for r in lc.neglect(self.dir, alive, (), NOW)['rows']]

    def test_a_moving_child_keeps_the_parent(self):
        got = self.found({'found': [{'id': 'P', 'added_at': '2015-03-01 09:00', 'revisit_at': '2015-03-31 09:00'},
                                    {'id': 'C', 'parent': 'P', 'revisit_at': '2015-03-31 09:00', 'mover': {'kind': 'child', 'name': 'kid'}}]},
                         alive={'kid'})
        self.assertEqual(got, [])

    def test_parent_whose_children_all_closed_is_neglect_at_once(self):
        done = [{'id': 'C', 'parent': 'P', 'section': 'found', 'closed_at': '2015-04-01 11:00', 'closed_how': 'verified', 'evidence': 'x'}]
        got = self.found({'found': [{'id': 'P', 'added_at': '2015-04-01 09:00', 'revisit_at': '2015-04-08 09:00'}]}, done)
        self.assertEqual(got, [('P', '分けた作業は全部終わったのに、このタスクが閉じていない')])

    def test_watcher_tells_the_parent_left_open(self):
        with open(self.path, 'w') as f:
            json.dump({'todo': [], 'ledger': {'found': [{'id': 'P', 'added_at': '2015-04-01 09:00', 'revisit_at': '2015-04-08 09:00'},
                                                        {'id': 'C', 'parent': 'P', 'revisit_at': '2015-04-08 09:00'}]}, 'ledger_done': []}, f)
        with cc.file_lock(self.path):
            s = cc.read_json(self.path, None)
            lc.write_state(self.path, s, 't', cc.write_json_atomic, cc.read_json)
            s = cc.read_json(self.path, None)
            r = s['ledger']['found'].pop()
            s['ledger_done'].append({**r, 'section': 'found', 'closed_at': '2015-04-01 11:00', 'closed_how': 'verified', 'evidence': 'x'})
            lc.write_state(self.path, s, 't', cc.write_json_atomic, cc.read_json)
        sent = []
        with mock.patch.object(sync_live, 'STATE', self.path), mock.patch.object(sync_live, 'LOWERED', os.path.join(self.dir, 'l.json')), \
                mock.patch.object(sync_live, 'load_config', return_value={'children': {}}):
            sync_live.watch_neglect({}, now_s=time.mktime(time.strptime(NOW, '%Y-%m-%d %H:%M')), notify=lambda s, b: sent.append((s, b)) or True)
        self.assertEqual(len(sent), 1)
        self.assertIn('P [found] 分けた作業は全部終わったのに、このタスクが閉じていない', sent[0][1])
        self.assertEqual(cc.read_json(self.path, {})['ledger_neglect']['ids'], ['P'])

    def notices(self, mover, now, known=('P', '2015-04-02 09:00')):
        """子が全部閉じた親 P (進める人 mover、見直しは known の時刻) を監視に見せ、(通知, 画面に出す放置の id) を返す"""
        rid, revisit = known
        done = [{'id': 'C', 'parent': rid, 'section': 'found', 'closed_at': '2015-04-01 11:00', 'closed_how': 'verified', 'evidence': 'x'}]
        if not os.path.exists(self.path):
            self.found({'found': [{'id': rid, 'added_at': '2015-04-01 09:00', 'revisit_at': revisit, 'mover': mover}]}, done)
        sent = []
        with mock.patch.object(sync_live, 'STATE', self.path), mock.patch.object(sync_live, 'LOWERED', os.path.join(self.dir, 'l.json')), \
                mock.patch.object(sync_live, 'load_config', return_value={'children': {'kid': 's'}}):
            sync_live.watch_neglect({'kid': {}}, now_s=time.mktime(time.strptime(now, '%Y-%m-%d %H:%M')), notify=lambda s, b: sent.append(b) or True)
        return sent, cc.read_json(self.path, {})['ledger_neglect']['ids']

    def test_a_row_waiting_for_a_time_is_not_told_until_then_but_stays_in_the_count(self):
        for mover in ({'kind': 'event', 'name': '棚の入れ替え'}, {'kind': 'person', 'name': '棚の係'}):
            with self.subTest(mover['kind']):
                if os.path.exists(self.path):
                    self.setUp()
                for now in ('2015-04-01 12:00', '2015-04-01 13:00', '2015-04-02 08:59'):  # 30 分ごとの起こし直しも出さない
                    self.assertEqual(self.notices(mover, now), ([], ['P']))
                sent, ids = self.notices(mover, '2015-04-02 09:01')
                self.assertEqual((len(sent), ids), (1, ['P']))
                self.assertIn('P [found] 分けた作業は全部終わったのに', sent[0])

    def test_a_row_moved_by_a_child_or_the_coordinator_is_told_at_once(self):
        for mover in ({'kind': 'child', 'name': 'kid'}, {'kind': 'coord'}):
            with self.subTest(mover['kind']):
                if os.path.exists(self.path):
                    self.setUp()
                self.assertEqual(len(self.notices(mover, '2015-04-01 12:00')[0]), 1)


class Dashboard(unittest.TestCase):
    """サーバーがタスクの親を画面へ渡す (作業の記録の表そのものは画面に出さない)"""

    def html(self):
        with open(os.path.join(DASHBOARD, 'index.html'), encoding='utf-8') as f:
            return f.read()

    def test_server_passes_parent_through(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('dashboard_server_tree', os.path.join(DASHBOARD, 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        view, *_ = server.state_view({'todo': [], 'ledger': {'found': [{'id': 'P'}, {'id': 'C', 'parent': 'P'}]}}, [])
        self.assertEqual(view['ledger']['found'][1]['parent'], 'P')


if __name__ == '__main__':
    unittest.main()
