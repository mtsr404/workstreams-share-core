"""実行環境のアダプター Orca: 担当の会話を空にしてから最初の入力を送る (coord.py child reset) シェルの構築の仕方と、
開くボタンの流れ (タブを探す・作る・引き渡し・開き直し・worktree の移動・前に出す・成功の確認)。
起きた症状ごとに回帰テストを置く: (1) 2 回目から 404 (2) タブが無い・内容が繋がっていない (3) 押しただけで ok
(5) Basic 認証の画面 (6) worktree には移るがタブが前に出ない"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import layers  # noqa: E402

impl = layers.impl('runtime')


class ClearThenSend(unittest.TestCase):
    def test_clears_when_idle_then_sends_the_file(self):
        popen = mock.Mock()
        cfg = {'orca_app': '/opt/app-a/Orca', 'chat_send': '/opt/app-a/send.mjs'}
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout='ok', stderr=''))
        with tempfile.TemporaryFile() as log, mock.patch.object(impl.subprocess, 'Popen', popen), mock.patch.object(impl.subprocess, 'run', run):
            self.assertEqual(impl.send_command_then_file_when_idle(cfg, 's-helper-a', '/clear', 1800, '/data-a/first.txt', log, label='child-reset'), (True, None))
        # 空にするコマンドは手が空くまで呼んだ側で待って送る
        self.assertEqual(run.call_args[0][0], ['/opt/app-a/Orca', '/opt/app-a/send.mjs', 's-helper-a', '--command', 'clear', '--when-idle', '1800'])
        args = popen.call_args[0][0]
        self.assertEqual(args[:2], ['/bin/sh', '-c'])
        self.assertIn('--file "$4"', args[2])
        self.assertEqual(args[3:], ['child-reset', '/opt/app-a/Orca', '/opt/app-a/send.mjs', 's-helper-a', '/data-a/first.txt'])
        self.assertEqual(popen.call_args[1]['env']['ELECTRON_RUN_AS_NODE'], '1')
        self.assertTrue(popen.call_args[1]['start_new_session'])

    def test_not_idle_or_refused_command_sends_no_file_and_fails(self):
        # 手が空かなかったとき・コマンドが断られたとき: 引き継ぎの文を送らず (False, 理由) を返す
        popen = mock.Mock()
        cfg = {'orca_app': '/opt/app-a/Orca', 'chat_send': '/opt/app-a/send.mjs'}
        run = mock.Mock(return_value=mock.Mock(returncode=1, stdout='', stderr='まだ作業中'))
        with tempfile.TemporaryFile() as log, mock.patch.object(impl.subprocess, 'Popen', popen), mock.patch.object(impl.subprocess, 'run', run):
            ok, err = impl.send_command_then_file_when_idle(cfg, 's-helper-a', '/clear', 1800, '/data-a/first.txt', log, label='child-reset')
        self.assertFalse(ok)
        self.assertIn('まだ作業中', err)
        popen.assert_not_called()

    def test_words_for_the_core(self):
        self.assertEqual(impl.WORDS.get('status_kind'), 'status')
        self.assertEqual(impl.WORDS.get('not_idle_log'), 'まだ作業中')  # orca-chat-send.mjs が --when-idle で諦めたときの reason
        with open(layers.path('runtime', 'orca-chat-send.mjs'), encoding='utf-8') as f:
            self.assertIn("reason: 'まだ作業中'", f.read())


class FakeOrca:
    """タブの状態を持つ試しの Orca。tabs は {page: {url, live, body}}。live が偽のタブは tab list にだけ残り、eval・goto・close が届かない"""
    def __init__(self, tabs=(), resets=0, pages=None, stale=0, screen=True):
        self.tabs = {t['browserPageId']: dict(t) for t in tabs}
        self.active = next((p for p, t in self.tabs.items() if t.get('active')), None)
        self.resets = resets  # worktree の切り替えが後から終わり、前に出したタブを前のタブへ戻す回数 (症状 6)
        self.pages = pages or {}  # URL ごとの内容 {url: {title, text, pw}}
        self.calls, self.n = [], 0
        self.stale = stale  # 画面の URL 欄が、Orca の選んだタブより前のタブのままの回数 
        self.shown = self.tabs.get(self.active, {}).get('url')
        self.screen_on = screen  # 画面を読めるか (読む許可が無い PC では読めない)

    def screen(self, cfg=None):
        if not self.screen_on:
            return None
        if self.stale:
            self.stale -= 1
        else:
            self.shown = self.tabs.get(self.active, {}).get('url')
        return self.shown

    def body(self, url):
        return dict({'title': 'page-a', 'text': 'contents-a', 'pw': False}, **self.pages.get(url.split('?')[0], {}), href=url)

    def __call__(self, cfg, *args, timeout=60):
        self.calls.append(args)
        page = args[args.index('--page') + 1] if '--page' in args else None
        t = self.tabs.get(page)
        dead = {'ok': False, 'error': {'code': 'browser_tab_not_found'}}
        if args[:2] == ('tab', 'list'):
            return {'ok': True, 'result': {'tabs': [dict(v, browserPageId=k, active=k == self.active) for k, v in self.tabs.items()]}}
        if args[:2] == ('tab', 'current'):
            return {'ok': True, 'result': {'tab': {'browserPageId': self.active}}}
        if args[:2] == ('tab', 'create'):
            self.n += 1
            new = f'p-new-{self.n}'
            self.tabs[new] = {'url': args[args.index('--url') + 1], 'live': True}
            self.active = new
            return {'ok': True, 'result': {'browserPageId': new}}
        if args[:2] == ('tab', 'close'):
            self.tabs.pop(page, None)  # 届かないタブも、閉じようとすると一覧から消える
            return {'ok': bool(t and t.get('live', True))} if t and t.get('live', True) else dead
        if args[:2] == ('tab', 'switch'):
            if not t or not t.get('live', True):
                return dead
            self.active = page
            if self.resets:
                self.resets -= 1
                self.active = next(p for p in self.tabs if p != page)
            return {'ok': True}
        if args[0] == 'goto':
            if not t or not t.get('live', True):
                return dead
            t['url'] = args[args.index('--url') + 1]
            return {'ok': True}
        if args[0] == 'eval':
            if not t or not t.get('live', True):
                return dead
            return {'ok': True, 'result': {'result': json.dumps(self.body(t['url']))}}
        return {'ok': True}

    def opened(self, kind):
        return [c for c in self.calls if c[:2] == ('tab', kind) or c[0] == kind]


class Reopen(unittest.TestCase):
    """ログインの要らない開く先 (ローカルの HTML・localhost のページ)"""
    URL = 'file:///data-a/summary-a.html?v=1430000000'

    def run_open(self, tabs, url=URL, **kw):
        self.orca = FakeOrca(tabs, **kw)
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            return impl.open_url_view({}, '/data-a', '/data-a/summary-a.html', True, url=url)

    def test_existing_tab_is_reopened_with_the_new_version_and_brought_front(self):
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html?v=1429900000', 'worktreeId': 'wt-a'},
                             {'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}])
        self.assertEqual((res['ok'], res['how'], res['url'], res['front']), (True, 'reload', self.URL, True))
        goto = self.orca.opened('goto')[0]
        self.assertEqual(goto, ('goto', '--page', 'page-a', '--url', self.URL, '--worktree', 'id:wt-a'))
        self.assertLess(self.orca.calls.index(goto), self.orca.calls.index(self.orca.opened('switch')[0]))

    def test_new_tab_whose_id_changed_when_the_worktree_came_front_is_found_again(self):
        # worktree を前に移すと、作ったばかりのタブが別の id で出し直され、作った時の id には「browser_tab_not_found」が返る
        class Remounts(FakeOrca):
            def __call__(self, cfg, *args, timeout=60):
                if args[:2] == ('worktree', 'activate'):
                    self.calls.append(args)
                    self.tabs = {f'm-{k}': v for k, v in self.tabs.items()}
                    self.active = self.active and f'm-{self.active}'
                    return {'ok': True}
                return FakeOrca.__call__(self, cfg, *args, timeout=timeout)
        self.orca = Remounts([{'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}])
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            res = impl.open_url_view({}, '/data-a', '/data-a/summary-a.html', True, url=self.URL)
        self.assertEqual((res['ok'], res['error'], res['front']), (True, None, True))
        self.assertEqual(self.orca.tabs[self.orca.active]['url'], self.URL)
        self.assertEqual(len([t for t in self.orca.tabs.values() if t['url'] == self.URL]), 1)

    def test_tab_gone_after_the_worktree_came_front_is_created_again(self):
        # 作ったタブが前に移した後に一覧から消えていれば、移した後に 1 回だけ作り直す (窓口が手で開き直した順と同じ)
        class Drops(FakeOrca):
            def __call__(self, cfg, *args, timeout=60):
                if args[:2] == ('worktree', 'activate') and not getattr(self, 'dropped', False):
                    self.calls.append(args)
                    self.dropped = True
                    self.tabs = {k: v for k, v in self.tabs.items() if k.startswith('page-')}
                    return {'ok': True}
                return FakeOrca.__call__(self, cfg, *args, timeout=timeout)
        self.orca = Drops([{'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}])
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            res = impl.open_url_view({}, '/data-a', '/data-a/summary-a.html', True, url=self.URL)
        self.assertEqual((res['ok'], res['error']), (True, None))
        self.assertEqual(len(self.orca.opened('create')), 2)

    def test_page_that_rewrites_its_own_url_after_loading_is_still_front(self):
        # 読み込んだ後にページが自分で URL から指定を外す (閉じたパネルの指定など)。比べる相手の URL を最初に 1 回だけ読むと、
        # 正しいタブが前に出ていても画面の URL と食い違い、「タブが前に出ていない」で外れ続けた
        class Rewrites(FakeOrca):
            def __call__(self, cfg, *args, timeout=60):
                out = FakeOrca.__call__(self, cfg, *args, timeout=timeout)
                if args[0] == 'eval' and '--page' in args:
                    t = self.tabs.get(args[args.index('--page') + 1])
                    if t and '&panel=' in t['url']:
                        t['url'] = t['url'].split('&panel=')[0]
                return out
        url = self.URL + '&panel=a'
        self.orca = Rewrites([])
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            res = impl.open_url_view({}, '/data-a', '/data-a/summary-a.html', True, url=url)
        self.assertEqual((res['ok'], res['front']), (True, True), res.get('error'))

    def press_that_loses_the_tab(self, when, orca=FakeOrca, **listing):
        """直に開く押下の途中で、開いたタブを消す。when(args, 画面を読んだ回数) が真になった時から、作り直したタブも消える"""
        class Closes(orca):
            reads, lost = 0, False

            def screen(self, cfg=None):
                self.reads += 1
                return orca.screen(self, cfg)

            def __call__(self, cfg, *args, timeout=60):
                self.lost = self.lost or when(args, self.reads)
                if self.lost:
                    self.tabs = {k: v for k, v in self.tabs.items() if k == 'page-b'}
                    self.active = 'page-b'
                    if listing and args[:2] == ('tab', 'list'):
                        return listing['answer']
                return orca.__call__(self, cfg, *args, timeout=timeout)
        self.orca = Closes([{'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}])
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            return impl.open_url_view({}, '/data-a', 'https://docs.example/a', True, url='https://docs.example/a')

    def test_tab_closed_after_its_contents_were_read_is_returned_as_lost(self):
        # 前に出て内容も読めた後、終わりの確認の前にタブが消えた。前に読んだ内容で「開けた」と返さない
        evals = []

        def second_read(args, reads):
            if args[0] == 'eval' and reads:
                evals.append(args)
            return len(evals) == 2
        res = self.press_that_loses_the_tab(second_read)
        self.assertEqual((res['ok'], res['lost'], res['error'], res['front']), (False, True, impl.LOST_TAB, False))
        self.assertIn('gone', res['timing'])
        self.assertIn('moved', res)  # server.py はこの欄で、開く処理が最後まで進んだ返事と見分ける

    def test_tab_that_keeps_disappearing_is_returned_as_lost(self):
        res = self.press_that_loses_the_tab(lambda args, reads: args[:2] == ('tab', 'switch'))
        self.assertEqual((res['ok'], res['error']), (False, impl.LOST_TAB))
        self.assertLessEqual(len(self.orca.opened('create')), 2)

    def test_unreadable_tab_list_does_not_say_the_tab_is_gone(self):
        res = self.press_that_loses_the_tab(lambda args, reads: args[:2] == ('tab', 'switch'), answer={'ok': False, 'error': 'timeout'})
        self.assertFalse(res['ok'])
        self.assertFalse(res.get('lost'))

    def test_a_newer_press_still_reports_a_lost_tab(self):
        def newer(args, reads):
            if args[:2] == ('tab', 'current'):
                impl.PRESSES[0] += 1
                return True
            return False
        res = self.press_that_loses_the_tab(newer)
        self.assertEqual((res['ok'], res['error']), (False, impl.LOST_TAB))
        self.assertTrue(res['lost'])
        self.assertIn('newer', res['timing'])

    def test_new_tab_has_the_given_url_and_is_not_reopened(self):
        res = self.run_open([])
        self.assertEqual(self.orca.opened('create')[0][self.orca.opened('create')[0].index('--url') + 1], self.URL)
        self.assertEqual((res['ok'], res['how']), (True, 'direct'))
        self.assertFalse(self.orca.opened('goto'))

    def test_symptom2_tab_listed_but_not_reachable_is_closed_and_made_again(self):
        # tab list にだけ残り、画面に無いタブ (eval が browser_tab_not_found)。前は goto して落ち、古いタブのまま ok と返していた
        res = self.run_open([{'browserPageId': 'ghost', 'url': 'file:///data-a/summary-a.html', 'live': False, 'loaded': True}])
        self.assertEqual((res['ok'], res['how'], res['closed_empty']), (True, 'recreated', ['ghost']))
        self.assertFalse(self.orca.opened('goto'))
        self.assertNotIn('ghost', self.orca.tabs)
        self.assertEqual(self.orca.active, 'p-new-1')

    def test_tab_that_is_only_not_loaded_yet_is_used(self):
        # loaded が false でも eval が届くタブ (画面にあり、まだ読み込んでいない裏のタブ) は閉じない
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html', 'loaded': False}])
        self.assertEqual((res['ok'], res['how'], res['closed_empty']), (True, 'reload', []))

    def test_symptom6_tab_is_switched_again_until_it_is_in_front(self):
        # worktree の切り替えが後から終わり、前のタブへ戻ることがある。tab current を読んで出し直す
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'},
                             {'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}], resets=1)
        self.assertEqual((res['ok'], res['front']), (True, True))
        self.assertEqual(len(self.orca.opened('switch')), 2)
        self.assertTrue(all('--focus' in c for c in self.orca.opened('switch')))

    def test_screen_is_not_read_while_orca_selects_another_tab(self):
        # 画面の URL 欄の読み取りは 1 回 3〜5 秒かかる (遅く見える)。Orca の選んだタブが別の回は読まずに出し直す
        reads = []
        self.orca = FakeOrca([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'},
                              {'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}], resets=1)
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=lambda cfg: reads.append(1) or self.orca.screen(cfg)):
            res = impl.open_url_view({}, '/data-a', '/data-a/summary-a.html', True, url=self.URL)
        self.assertEqual((res['ok'], res['front'], len(reads)), (True, True, 1))

    def test_new_tab_comes_front_before_its_contents_are_read(self):
        # 本人から見える時刻を早めるため、作ったタブは内容の確認の前に前へ出す
        res = self.run_open([])
        read = next(i for i, c in enumerate(self.orca.calls) if c[0] == 'eval')
        self.assertTrue(res['ok'])
        self.assertLess(self.orca.calls.index(self.orca.opened('switch')[0]), read)
        self.assertIn('shown', res['timing'])

    def test_wrong_page_made_by_this_press_is_closed_and_the_old_tab_comes_back(self):
        res = self.run_open([{'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}],
                            pages={'file:///data-a/summary-a.html': {'title': '401 Unauthorized'}})
        self.assertFalse(res['ok'])
        self.assertIn('401', res['error'])
        self.assertIn('閉じた', res['error'])
        self.assertEqual((list(self.orca.tabs), self.orca.active), (['page-b'], 'page-b'))

    def test_wrong_page_in_a_tab_that_was_already_open_is_not_closed(self):
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'}],
                            pages={'file:///data-a/summary-a.html': {'title': '401 Unauthorized'}})
        self.assertFalse(res['ok'])
        self.assertIn('page-a', self.orca.tabs)

    def test_seconds_of_each_stage_are_returned(self):
        # 開くボタンの記録 (open-log) に段階ごとの秒を残し、どこが遅いかを後から分ける
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'}])
        self.assertTrue({'before', 'front', 'screen', 'total'} <= set(res['timing']))

    def test_symptom6_screen_still_shows_the_old_tab_though_orca_says_front(self):
        # tab current は開いたタブなのに、画面の URL 欄は前のタブ (ダッシュボード) のまま。画面で読み、出し直す
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'},
                             {'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}], stale=1)
        self.assertEqual((res['ok'], res['front'], res['front_seen']), (True, True, self.URL))
        self.assertEqual(len(self.orca.opened('switch')), 2)

    def test_symptom6_screen_that_never_shows_the_tab_is_not_ok(self):
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'},
                             {'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}], stale=9)
        self.assertFalse(res['ok'])
        self.assertIn('画面に出ているのは file:///other', res['error'])
        self.assertEqual(sum(c[:2] == ('worktree', 'activate') for c in self.orca.calls), 2)  # 3 回目の前に worktree を移し直す

    def test_without_screen_reading_orca_selection_decides(self):
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'}], screen=False)
        self.assertEqual((res['ok'], res['front'], res['front_seen']), (True, True, None))

    def test_symptom6_tab_that_never_comes_front_is_not_ok(self):
        res = self.run_open([{'browserPageId': 'page-a', 'url': 'file:///data-a/summary-a.html'},
                             {'browserPageId': 'page-b', 'url': 'file:///other', 'active': True}], resets=9)
        self.assertEqual((res['ok'], res['front']), (False, False))
        self.assertIn('前に出ていない', res['error'])
        self.assertEqual(len(self.orca.opened('switch')), impl.FRONT_TRIES)


class ReopenWithLogin(unittest.TestCase):
    """PR 環境などログインの要る開く先 (「|opt=…」の引き渡しの指定つき)。どの担当のチケットでも、2 回目から壊れていた"""
    TARGET = 'https://pr-a.example.test/app/page-a|opt=x'
    URL = 'https://pr-a.example.test/app/page-a'

    def setUp(self):
        self.runs = []
        p = mock.patch.object(impl, '_all_words', lambda: {'handoff_ok': 'HANDOFF_OK'})
        p.start()
        self.addCleanup(p.stop)

    def run_open(self, tabs=(), out='HANDOFF_OK tabs=1', opens=None, pages=None, resets=0, **kw_open):
        """opens: スクリプトが開いた (使い回した・作った) タブ。スクリプトは開いたタブを前に出して終わる"""
        self.orca = getattr(self, 'orca', None) or FakeOrca(tabs, pages=pages, resets=resets)

        def run(argv, **kw):
            self.runs.append(argv)
            if opens:
                self.orca.tabs.setdefault(opens, {'url': self.URL, 'live': True})
                self.orca.active = opens
            return mock.Mock(stdout=out, stderr='')
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.subprocess, 'run', side_effect=run), \
                mock.patch.object(impl.time, 'sleep'), mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            return impl.open_url_view({}, '/data-a', self.TARGET, False, handoff='/opt/handoff-a', url=self.URL, **kw_open)

    def test_symptom1_every_click_goes_through_the_handoff_and_never_opens_the_spec_as_a_url(self):
        # 前は 2 回目から「…/page-a|opt=x」へ goto し、| が %7C になって 404 になった
        for n in range(3):
            res = self.run_open(opens='page-a')
            self.assertEqual((res['ok'], res['how'], res['url']), (True, 'handoff', self.URL))
        self.assertEqual(self.runs, [['/opt/handoff-a', '--worktree', '/data-a', self.TARGET]] * 3)
        self.assertFalse(self.orca.opened('goto') or self.orca.opened('create'))
        self.assertFalse(any('|opt=' in a for c in self.orca.calls for a in c))

    def test_login_is_read_from_the_child_while_the_tab_opens_in_the_given_worktree(self):
        self.run_open(opens='page-a', login_from='/child-a')
        self.assertEqual(self.runs, [['/opt/handoff-a', '--worktree', '/data-a', '--project-dir', '/child-a', self.TARGET]])

    def test_worktree_comes_front_before_the_handoff(self):
        # スクリプトは内容の確認の前にタブを前に出すので、worktree を先に移しておかないと本人から見えない
        moved = []

        def handoff_run(argv, **kw):
            moved.extend(c for c in self.orca.calls if c[:2] == ('worktree', 'activate'))
            self.orca.tabs['page-a'] = {'url': self.URL, 'live': True}
            self.orca.active = 'page-a'
            return mock.Mock(stdout='HANDOFF_OK tabs=1', stderr='')
        self.orca = FakeOrca()
        with mock.patch.object(impl, 'json_call', side_effect=self.orca), mock.patch.object(impl.subprocess, 'run', side_effect=handoff_run), \
                mock.patch.object(impl.time, 'sleep'), mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            res = impl.open_url_view({}, '/data-a', self.TARGET, False, handoff='/opt/handoff-a', url=self.URL)
        self.assertTrue(res['ok'])
        self.assertEqual(len(moved), 1)
        self.assertEqual(sum(c[:2] == ('worktree', 'activate') for c in self.orca.calls), 1)

    def run_with(self, orca, screen=None):
        self.orca = orca

        def handoff_run(argv, **kw):
            self.runs.append(argv)
            orca.tabs[f'page-{len(self.runs)}'] = {'url': self.URL, 'live': True}
            orca.active = f'page-{len(self.runs)}'
            if getattr(orca, 'lose_first', False) and len(self.runs) == 1:
                del orca.tabs['page-1']  # 渡した直後に消えた
            return mock.Mock(stdout='HANDOFF_OK tabs=1', stderr='')
        with mock.patch.object(impl, 'json_call', side_effect=orca), mock.patch.object(impl.subprocess, 'run', side_effect=handoff_run), \
                mock.patch.object(impl.time, 'sleep'), mock.patch.object(impl, 'screen_url', side_effect=screen or orca.screen):
            return impl.open_url_view({}, '/data-a', self.TARGET, False, handoff='/opt/handoff-a', url=self.URL)

    def test_tab_closed_after_it_was_shown_is_not_a_failure(self):
        # 前に出したページが確認の間に閉じられた。前は出し直し続けて「開かなかった」と返していた
        orca = FakeOrca([{'browserPageId': 'page-b', 'url': 'https://other.example.test/', 'active': True}])

        def owner_closes(cfg):
            orca.tabs.pop('page-1', None)
            orca.active = 'page-b'
            return 'https://other.example.test/'
        res = self.run_with(orca, owner_closes)
        self.assertEqual((res['ok'], res['error']), (True, None))
        self.assertIn('gone', res['timing'])
        self.assertEqual(len(self.runs), 1)  # 閉じられたページを開き直さない
        self.assertEqual(sum(c[:2] == ('worktree', 'activate') for c in orca.calls), 1)

    def test_a_newer_press_is_not_fought_over_the_screen(self):
        orca = FakeOrca([{'browserPageId': 'page-b', 'url': 'https://other.example.test/'}])

        def newer(cfg):
            impl.PRESSES[0] += 1
            return 'https://other.example.test/'
        res = self.run_with(orca, newer)
        self.assertEqual((res['ok'], res['error']), (True, None))
        self.assertIn('newer', res['timing'])
        self.assertEqual(len(orca.opened('switch')), 1)

    def test_tab_lost_before_it_was_shown_goes_through_the_handoff_again(self):
        orca = FakeOrca([{'browserPageId': 'page-b', 'url': 'https://other.example.test/', 'active': True}])
        orca.lose_first = True
        orig_list = orca.__call__

        def call(cfg, *args, timeout=60):
            out = orig_list(cfg, *args, timeout=timeout)
            if args[:2] == ('tab', 'list') and len(self.runs) == 1 and not getattr(orca, 'stale_listed', False):
                orca.stale_listed = True
                out['result']['tabs'].append({'browserPageId': 'page-1', 'url': 'https://moved.example.test/', 'active': True})
            return out
        res = self.run_with(type('Lost', (), {'__call__': staticmethod(call), 'tabs': orca.tabs, 'lose_first': True, 'screen': orca.screen,
                                              '__setattr__': lambda s, k, v: setattr(orca, k, v)})())
        self.assertEqual((res['ok'], res['error'], len(self.runs)), (True, None, 2))

    def test_symptom2_unreachable_tab_is_closed_before_the_handoff(self):
        # スクリプトは同じ URL のタブを使い回すので、届かないタブは渡す前に閉じる
        res = self.run_open([{'browserPageId': 'ghost', 'url': self.URL, 'live': False}], opens='page-b')
        self.assertLess(self.orca.calls.index(self.orca.opened('close')[0]), len(self.orca.calls))
        self.assertEqual((res['ok'], res['closed_empty']), (True, ['ghost']))
        self.assertEqual(self.orca.active, 'page-b')

    def test_symptom3_failed_handoff_is_not_ok(self):
        # ログイン画面のまま・404 の文が出たなどで、スクリプトが合図を出さなければ開けたと数えない
        res = self.run_open([{'browserPageId': 'page-a', 'url': self.URL}], out='OPEN_FAILED: エラー表示「見つかりません」が出ている')
        self.assertFalse(res['ok'])
        self.assertIn('見つかりません', res['error'])
        self.assertFalse(self.orca.opened('switch'))

    def test_symptom3_login_page_after_the_switch_is_not_ok(self):
        # スクリプトが通った後でも、前に出したタブがログイン画面に戻っていれば ok にしない
        login = 'https://pr-a.example.test/app/login'
        self.orca = FakeOrca([{'browserPageId': 'page-a', 'url': login}], pages={login: {'pw': True}})
        res = self.run_open(opens='page-a')
        self.assertFalse(res['ok'])
        self.assertIn('ログイン画面のまま (/app/login)', res['error'])

    def test_symptom5_basic_auth_page_is_not_ok(self):
        res = self.run_open(opens='page-a', pages={self.URL: {'title': '401 Unauthorized', 'text': ''}})
        self.assertFalse(res['ok'])
        self.assertIn('Basic 認証', res['error'])

    def test_symptom6_handoff_tab_is_brought_front_again(self):
        res = self.run_open([{'browserPageId': 'page-z', 'url': 'https://elsewhere.example.test/'}], opens='page-a', resets=2)
        self.assertEqual((res['ok'], res['front']), (True, True))
        self.assertEqual(len(self.orca.opened('switch')), 3)

    def test_tab_that_died_during_the_handoff_is_not_picked(self):
        # 渡す前には届いた同じ URL のタブが、渡している間に一覧にだけ残るタブになり、スクリプトは別のタブを開く。
        # 一覧の先頭の同じ URL のタブを選ぶと「前に出せない (browser_tab_not_found)」で失敗する
        self.orca = FakeOrca([{'browserPageId': 'page-old', 'url': self.URL}])
        orig = self.orca.__call__

        def dies_on_handoff(argv, **kw):
            self.orca.tabs['page-old']['live'] = False
            self.orca.tabs['page-new'] = {'url': self.URL, 'live': True}
            self.orca.active = 'page-new'
            self.runs.append(argv)
            return mock.Mock(stdout='HANDOFF_OK tabs=1', stderr='')
        with mock.patch.object(impl, 'json_call', side_effect=orig), mock.patch.object(impl.subprocess, 'run', side_effect=dies_on_handoff), \
                mock.patch.object(impl.time, 'sleep'), mock.patch.object(impl, 'screen_url', side_effect=self.orca.screen):
            res = impl.open_url_view({}, '/data-a', self.TARGET, False, handoff='/opt/handoff-a', url=self.URL)
        self.assertEqual((res['ok'], res['error']), (True, None))
        self.assertEqual(self.orca.active, 'page-new')

    def test_page_that_moved_after_login_is_found_as_the_front_tab(self):
        self.orca = FakeOrca([{'browserPageId': 'page-b', 'url': 'https://pr-b.example.test/x'}])
        self.URL = 'https://pr-a.example.test/app/page-a/step-a'
        res = self.run_open(opens='page-a')
        self.assertTrue(res['ok'])
        self.assertEqual(self.orca.active, 'page-a')


class ReopenDropsSpec(unittest.TestCase):
    def test_page_without_login_drops_the_spec_from_the_url(self):
        orca = FakeOrca([{'browserPageId': 'page-a', 'url': 'http://localhost:1/a'}])
        with mock.patch.object(impl, 'json_call', side_effect=orca), mock.patch.object(impl.time, 'sleep'), \
                mock.patch.object(impl, 'screen_url', side_effect=orca.screen):
            res = impl.open_url_view({}, '/data-a', 'http://localhost:1/a|expect=x', True, url='http://localhost:1/a|expect=x')
        goto = orca.opened('goto')[0]
        self.assertEqual(goto[goto.index('--url') + 1], 'http://localhost:1/a')
        self.assertEqual((res['ok'], res['how']), (True, 'reload'))


if __name__ == '__main__':
    unittest.main()
