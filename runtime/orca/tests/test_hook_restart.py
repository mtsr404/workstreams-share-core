"""hook_restart.py: due・restart・notification の試し"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template')
sys.path.insert(0, TEMPLATE)
import layers  # noqa: E402

hr = layers.module('runtime', 'hook_restart')
impl = layers.impl('runtime')
MARK = 'mark-of-the-check'
SETTINGS_AT = 1_800_000_000


def settings_of(wt):
    return os.path.join(wt, '.agent', 'settings.json') if wt else None


class Base(unittest.TestCase):
    def setUp(self):
        for name, fn in (('settings_path', settings_of), ('hook_mark', lambda: MARK)):
            p = mock.patch.object(hr, name, fn)
            p.start()
            self.addCleanup(p.stop)


class Due(Base):
    def setUp(self):
        super().setUp()
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.wt = {}
        for name, hook in (('child-a', True), ('child-b', False), ('child-c', True)):
            d = os.path.join(t.name, name, '.agent')
            os.makedirs(d)
            with open(os.path.join(d, 'settings.json'), 'w') as f:
                f.write('{"hooks": "%s"}' % (MARK if hook else 'other'))
            self.wt[name] = os.path.join(t.name, name)
        self.children = {'child-a': 'aaaa1111-0001', 'child-b': 'agent_1234_x', 'child-c': 'cccc3333-0003'}
        self.procs = [{'pid': '101', 'session': 'aaaa1111-0001'}, {'pid': '102', 'session': 'agent_1234_x'}, {'pid': '103', 'session': 'cccc3333-0003'}]
        self.started = {'101': SETTINGS_AT - 3000, '102': SETTINGS_AT - 3000, '103': SETTINGS_AT + 60}.get

    def places(self, state='done'):
        return {hr.norm(sid): (self.wt[c], state) for c, sid in self.children.items()}

    def due(self, **kw):
        return hr.due(self.children, self.procs, kw.pop('places', self.places()), self.started, mtime=lambda p: SETTINGS_AT, now_s=SETTINGS_AT + 100, **kw)

    def test_only_children_whose_settings_with_the_check_changed_after_start(self):
        # child-b は設定に検査を示す文字列が無い。child-c は設定より後に起動
        self.assertEqual([d[0] for d in self.due()], ['child-a'])

    def test_working_children_wait_for_the_break(self):
        self.assertEqual(self.due(places=self.places('working')), [])

    def test_children_without_a_process_are_picked_up_when_they_start(self):
        self.procs = [p for p in self.procs if p['pid'] != '101']
        self.assertEqual(self.due(), [])
        self.procs.append({'pid': '101', 'session': 'aaaa1111-0001'})
        self.assertEqual([d[0] for d in self.due()], ['child-a'])

    def test_same_change_is_restarted_once_and_busy_retries_later(self):
        done = {'child-a': {'mtime': SETTINGS_AT, 'at': SETTINGS_AT + 90, 'result': 'pending'}}
        self.assertEqual(self.due(done=done), [])  # pending
        done['child-a'].update(result='busy', at=SETTINGS_AT + 100 - hr.PENDING_S - 1)
        self.assertEqual(len(self.due(done=done)), 1)  # busy は PENDING_S の後に見直す
        done['child-a'].update(result='restarted')
        self.assertEqual(self.due(done=done), [])

    def test_without_the_mark_nothing_is_due(self):
        with mock.patch.object(hr, 'hook_mark', lambda: None):
            self.assertEqual(self.due(hook=hr.has_hook), [])


class Restart(Base):
    def run_with(self, states):
        calls, killed = [], []
        it = iter(states)

        def run(cmd, **kw):
            calls.append(cmd)
            out = json.dumps({'working': next(it)}) if '--fence-only' in cmd else '{"sent":true}'
            return type('R', (), {'stdout': out})()
        result = hr.restart('sid', '123', run=run, sleep=lambda s: None, kill=lambda pid, sig: killed.append(pid))
        return result, killed, calls

    def test_idle_twice_kills_then_sends(self):
        result, killed, calls = self.run_with([False, False])
        self.assertEqual((result, killed), ('restarted', [123]))
        self.assertIn('--queue', calls[-1])

    def test_busy_is_left_alone(self):
        for states in ([True], [False, True]):
            result, killed, _ = self.run_with(states)
            self.assertEqual((result, killed), ('busy', []))


class Watcher(Base):
    def test_spawns_and_reports_restarted_once(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        log = os.path.join(t.name, 'hook-restart.jsonl')
        wt = os.path.join(t.name, 'w')
        os.makedirs(os.path.join(wt, '.agent'))
        st = settings_of(wt)
        with open(st, 'w') as f:
            f.write(MARK)
        m = os.path.getmtime(st)
        spawned, notified = [], {}
        cfg = {'children': {'child-a': 's1'}}
        kw = dict(processes=[{'pid': '9', 'session': 's1'}], places={'s1': (wt, 'done')}, started=lambda pid: m - 100,
                  spawn=spawned.append, log=log)
        self.assertIsNone(hr.notification(cfg, notified, m + 10, **kw))
        self.assertEqual(spawned[0][2:5], ['child-a', 's1', '9'])
        self.assertIsNone(hr.notification(cfg, notified, m + 20, **kw))  # pending の間は重ねない
        self.assertEqual(len(spawned), 1)
        with open(log, 'w') as f:
            f.write(json.dumps({'at': '2031-05-14 16:27:43', 'child': 'child-a', 'pid': '9', 'mtime': m, 'result': 'restarted'}) + '\n')
        subject, body = hr.notification(cfg, notified, m + 30, **kw)
        self.assertEqual(subject, 'HOOK-RESTART 1 人')
        self.assertIn('child-a (pid 9) を 16:27 に起動し直した', body)
        self.assertIsNone(hr.notification(cfg, notified, m + 40, **kw))  # 同じ行は 1 回
        self.assertEqual(len(spawned), 1)  # restarted の変更は見ない

    def test_registered_after_the_account_notices(self):
        self.assertEqual([f.__name__ for f in impl.DUE_NOTICES][-1], 'hook_restart_notice')


if __name__ == '__main__':
    unittest.main()
