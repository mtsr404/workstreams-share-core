"""別の機械で動く担当 (config の child_hosts): child add --host で載せ、child archive で外して控えのカードに残し、
この機械の worktree の片付けと突き合わせ (resume の 2b) からは外す。
別の機械の担当を載せる道が無く、立てても config の children に入らず、送り・resume・retro・archive が通らなかった"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import runtime  # noqa: E402
import test_child_archive as base  # noqa: E402

HOST = {'host': 'srv-a', 'dispatch': 'ctx-far-1', 'session': 'term_far-1', 'path': '/far/ws/child-a'}


class ChildAddHost(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.state, self.config = os.path.join(t.name, 'state.json'), os.path.join(t.name, 'config.json')
        with open(self.state, 'w') as f:
            json.dump({'children': []}, f)
        with open(self.config, 'w') as f:
            json.dump({'children': {}, 'coordinator_worktree': '/w/front'}, f)
        fake = FakeLayers()
        fake.__enter__()
        self.addCleanup(fake.__exit__, None, None, None)
        self.parent = mock.Mock(return_value=None)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', t.name),
                  mock.patch.object(coord, 'CONFIG', self.config), mock.patch.object(cc, 'CONFIG', self.config),
                  mock.patch.object(coord, 'done_pr_gate'), mock.patch.object(coord, 'tie_request'),
                  mock.patch.object(cc, 'ensure_parent', self.parent),
                  mock.patch.object(coord, 'register_coordinator', return_value=(True, '登録簿: 書いた'))):
            p.start()
            self.addCleanup(p.stop)

    def add(self, **kw):
        a = argparse.Namespace(**{**dict(key='child-a', title='棚の直し', repo='repo-a', tickets='', stage='着手', phase='working', badge='',
                                         now='', next='', note='', session='term_far-1', area=None, checked=None,
                                         host='srv-a', dispatch='ctx-far-1', remote_path='/far/ws/child-a/'), **kw})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.child_add(a)
            except SystemExit:
                return 1, out.getvalue()
        return 0, out.getvalue()

    def config_now(self):
        with open(self.config) as f:
            return json.load(f)

    def test_host_writes_children_and_child_hosts(self):
        code, out = self.add()
        self.assertEqual(code, 0, out)
        cfg = self.config_now()
        self.assertEqual(cfg['children'], {'child-a': 'term_far-1'})
        self.assertEqual(cfg['child_hosts'], {'child-a': HOST})
        self.assertIn('別の機械 srv-a', out)
        self.parent.assert_not_called()  # 別の機械の worktree はこの機械の一覧に無いので、親を付け直さない

    def test_host_without_path_or_session_is_refused(self):
        self.assertEqual(self.add(remote_path=None)[0], 1)
        self.assertEqual(self.add(session=None)[0], 1)
        self.assertEqual(self.add(dispatch=None)[0], 1)
        self.assertNotIn('child_hosts', self.config_now())

    def test_without_host_nothing_changes(self):
        self.assertEqual(self.add(host=None, remote_path=None, dispatch=None, session='sess-a')[0], 0)
        self.assertNotIn('child_hosts', self.config_now())
        self.parent.assert_called_once()


class ArchiveRemote(base.ChildArchive):
    """child archive は child_hosts からも外し、控えのカードの host に残す。この機械の worktree の片付けには渡さない"""

    test_moves_cards_and_drops_sessions = None
    test_child_with_open_items_stays = None
    test_item_child_field_wins_over_task_heading = None

    def setUp(self):
        super().setUp()
        self.cfg['child_hosts'] = {'child-a': HOST}
        self.cfg['children']['child-a'] = 'term_far-1'
        with open(self.config, 'w') as f:
            json.dump(self.cfg, f)

    def test_archive_drops_child_hosts_and_keeps_host_on_the_card(self):
        removed = mock.Mock(return_value=([], []))
        with mock.patch.object(coord, 'remove_child_worktrees', removed), mock.patch.object(coord, 'layer_hooks', return_value=[]):
            code, out = self.call(['child-a'])
        self.assertEqual(code, 0, out)
        cfg = self.read(self.config)
        self.assertNotIn('child-a', cfg['children'])
        self.assertEqual(cfg['child_hosts'], {})
        card = next(c for c in self.read(self.state)['children_archived'] if c['key'] == 'child-a')
        self.assertEqual(card['host'], HOST)
        self.assertEqual(card['session'], 'term_far-1')
        self.assertEqual(removed.call_args[0][0], [])  # 別の機械の worktree はこの機械で消さない
        self.assertIn('/far/ws/child-a は消していない', out)

    def test_config_only_child_keeps_its_host_too(self):
        far = dict(HOST, path='/far/ws/child-x')
        self.cfg['children']['child-x'] = 'ctx-far-x'
        self.cfg['child_hosts']['child-x'] = far
        with open(self.config, 'w') as f:
            json.dump(self.cfg, f)
        open(os.path.join(self.dash, 'retro-child-x.md'), 'w').close()
        with mock.patch.object(coord, 'remove_child_worktrees', return_value=([], [])):
            code, out = self.call(['child-x'])
        self.assertEqual(code, 0, out)
        card = next(c for c in self.read(self.state)['children_archived'] if c['key'] == 'child-x')
        self.assertEqual((card['host'], card['session']), (far, 'ctx-far-x'))

    def test_archive_removes_through_the_layer_hook(self):
        hook = mock.Mock(return_value=(True, '消した'))
        with mock.patch.object(coord, 'remove_child_worktrees', return_value=([], [])), \
                mock.patch.object(coord, 'layer_hooks', side_effect=lambda name: [hook] if name == 'REMOTE_WORKTREE_RM' else []):
            code, out = self.call(['child-a'])
        self.assertEqual(code, 0, out)
        hook.assert_called_once_with('child-a', HOST)
        self.assertIn('child-a の srv-a の worktree: 消した', out)

    def test_failing_hook_does_not_stop_the_archive(self):
        hook = mock.Mock(side_effect=RuntimeError('ssh 切れ'))
        with mock.patch.object(coord, 'remove_child_worktrees', return_value=([], [])), \
                mock.patch.object(coord, 'layer_hooks', side_effect=lambda name: [hook] if name == 'REMOTE_WORKTREE_RM' else []):
            code, out = self.call(['child-a'])
        self.assertEqual(code, 0, out)
        self.assertNotIn('child-a', self.read(self.config)['children'])
        self.assertIn('消すのに失敗した', out)


class MatchSkipsRemote(unittest.TestCase):
    def test_remote_name_under_the_front_is_not_idle_or_missing(self):
        cfg = {'children': {'kid-a': 's-a', 'kid-far': 'term_far-1'}, 'child_hosts': {'kid-far': HOST}}
        me = {'child_paths': ['/w/kid-a', '/far/ws/kid-far']}
        kids, missing, left, idle, tools = coord.child_worktree_match(cfg, me, {'kid-a': {'has_session': True}}, set())
        self.assertEqual((kids, missing, idle), (['kid-a'], [], []))


class OpenKeysAddRemote(unittest.TestCase):
    """インターフェースは、窓口の設定 (dict) に child_hosts があるときだけ、アダプターの remote_session_keys を足す"""

    IMPL = ('def read_open_session_keys(cli_path=None):\n    return {"s-a"}\n'
            'def remote_session_keys(cfg):\n    return {"term-far-1"}\n')

    def test_union_only_with_child_hosts(self):
        with FakeLayers(runtime={'impl': self.IMPL}):
            self.assertEqual(runtime.read_open_session_keys({'child_hosts': {'kid-far': HOST}}), {'s-a', 'term-far-1'})
            self.assertEqual(runtime.read_open_session_keys({'children': {}}), {'s-a'})
            self.assertEqual(runtime.read_open_session_keys('orca'), {'s-a'})



class RemoteCardNow(unittest.TestCase):
    """別の機械の担当のカードの now に、窓口へ届いた最新の連絡の頭の 1 行を写す (同じ連絡と、担当が自分で now を直す前の連絡では書き直さない)"""

    def setUp(self):
        import sync_watches
        self.sw = sync_watches
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.state = os.path.join(t.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'children': [{'key': 'kid-far', 'now': ''}, {'key': 'kid-near', 'now': '手で書いた'}]}, f)
        for p in (mock.patch.object(sync_watches._sync_live, 'STATE', self.state),
                  mock.patch.object(sync_watches, 'write_state', side_effect=lambda st, actor: sync_watches._sync_live.write_json_atomic(self.state, st)),
                  mock.patch.object(sync_watches.coord_common, 'child_handles', return_value={'h-far': 'kid-far', 'h-near': 'kid-near'}),
                  mock.patch.object(sync_watches.coord_common, 'message_time_s', side_effect=lambda m: m.get('t'))):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = {'child_hosts': {'kid-far': HOST}}

    def cards(self):
        with open(self.state) as f:
            return {c['key']: c for c in json.load(f)['children']}

    def test_newest_message_head_goes_to_now_once(self):
        msgs = [{'id': 'm-1', 'from_handle': 'h-far', 'type': 'status', 'subject': '古い', 'body': '前の報告', 't': 100},
                {'id': 'm-2', 'from_handle': 'h-far', 'type': 'worker_done', 'subject': '済んだ', 'body': '\n  凡例を   直した\n細部', 't': 200},
                {'id': 'm-3', 'from_handle': 'h-near', 'type': 'status', 'subject': 'Mac の担当', 'body': '写さない', 't': 300}]
        self.assertEqual(self.sw.remote_card_now(self.cfg, msgs), ['kid-far'])
        far = self.cards()['kid-far']
        self.assertTrue(far['now'].endswith('凡例を 直した'))
        self.assertEqual(far['now_from'], 'm-2')
        self.assertEqual(self.cards()['kid-near']['now'], '手で書いた')  # この機械の担当は担当が自分で直す
        self.assertEqual(self.sw.remote_card_now(self.cfg, msgs), [])  # 同じ連絡では書き直さない

    def test_a_now_the_worker_wrote_is_replaced_only_by_a_later_message(self):
        at = time.mktime((2015, 4, 12, 10, 0, 0, 0, 0, -1))
        msg = lambda mid, t: {'id': mid, 'from_handle': 'h-far', 'type': 'status', 'subject': 's', 'body': f'連絡 {mid}', 't': t}  # noqa: E731
        with open(self.state, encoding='utf-8') as f:
            s = json.load(f)
        next(c for c in s['children'] if c['key'] == 'kid-far').update(now='自分で書いた', now_set_at='2015-04-12 10:00:00')
        with open(self.state, 'w', encoding='utf-8') as f:
            json.dump(s, f)
        self.assertEqual(self.sw.remote_card_now(self.cfg, [msg('m-1', at - 60)]), [])  # 直す前に送った連絡が、後から見えた
        self.assertEqual(self.cards()['kid-far']['now'], '自分で書いた')
        self.assertEqual(self.sw.remote_card_now(self.cfg, [msg('m-1', at - 60), msg('m-2', at + 60)]), ['kid-far'])
        self.assertTrue(self.cards()['kid-far']['now'].endswith('連絡 m-2'))

    def test_subject_when_the_body_is_empty_and_nothing_without_child_hosts(self):
        msgs = [{'id': 'm-4', 'from_handle': 'h-far', 'type': 'question', 'subject': '値の判断', 'body': '', 't': 10}]
        self.assertEqual(self.sw.remote_card_now({}, msgs), [])
        self.sw.remote_card_now(self.cfg, msgs)
        self.assertTrue(self.cards()['kid-far']['now'].endswith('値の判断'))


if __name__ == '__main__':
    unittest.main()
