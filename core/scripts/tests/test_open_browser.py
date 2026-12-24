"""開く先の種類 browser のテスト: チケットの URL を、本人がログインしているブラウザのプロフィールで開く。
ブラウザが開いていなくても、ボタン 1 つで開いて本人がログインできる状態にする"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord  # noqa: E402
from fakes import FakeLayers  # noqa: E402

LOGIN = 'https://app.example.com/login'
PR_ENV = 'https://pr-7.env.example.test/app/page-a'
CODE_PR = 'https://code.example/x/y/pull/12'
VIEW_URLS = r'^https://code\.example/'  # 試しのプロジェクトの層の値 view_urls (本人が実行環境の画面で読む外のサイト)
HANDOFF_URLS = r'^https://pr-[0-9]+\.env\.example\.test/'  # 試しのプロジェクトの層の値 handoff_urls (PR 環境の形)
PROFILE = 'profile-b'  # レイヤーの値 browser_profile (どのレイヤーに置いてもよい) の試しの値
# 試しの PC: 本人のブラウザで開いた URL とプロフィールを控える (本物の開き方は PC のアダプターのテスト)
FAKE_MACHINE = '''
OPENED = []
def open_url(url, profile=None):
    OPENED.append((url, profile))
    return True, ''
'''


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, 'coord-main')
        os.makedirs(self.root)
        self.config = {'coordinator_worktree': self.root + '/', 'port': 18080, 'children': {}}


class ServerOpensInBrowser(Base):
    def handler(self, items):
        spec = importlib.util.spec_from_file_location('coord_server_browser', os.path.join(TEMPLATE, 'dashboard', 'server.py'))
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        h = server.Handler.__new__(server.Handler)
        self.sent = {}
        h._json = lambda code, body: self.sent.update(code=code, body=body)
        h._open_browser_view = lambda wt, path, login_from=None: self.sent.update(code=200, view=path, wt=wt)
        self.items = items
        return server, h

    def press(self, server, h, data, config=None):
        """押して、本人のブラウザで開いた [(URL, プロフィール)] を返す"""
        with FakeLayers(machine={'impl': FAKE_MACHINE}, personal={'layer.json': {'browser_profile': PROFILE}}) as fl, \
                mock.patch.object(server, 'load_config', return_value=config or self.config), mock.patch.object(server, 'listed_items', return_value=self.items):
            h._open_view(data)
            return list(fl.module('machine').OPENED)

    def test_browser_kind_opens_in_the_logged_in_profile(self):
        server, h = self.handler([{'id': 'login', 'open': [{'kind': 'browser', 'url': LOGIN, 'label': '製品のログイン画面を開く'}]}])
        opened = self.press(server, h, {'path': LOGIN, 'kind': 'browser'})
        self.assertEqual(opened, [(LOGIN, PROFILE)])
        self.assertEqual((self.sent['code'], self.sent['body']['how']), (200, 'browser'))
        self.assertNotIn('view', self.sent)

    def test_item_kind_wins_over_what_the_page_sends(self):
        # 古い画面は kind を送らない。チケットに browser と書いてあれば本人のブラウザで開く
        server, h = self.handler([{'id': 'login', 'open': [{'kind': 'browser', 'url': LOGIN}]}])
        self.assertEqual(self.press(server, h, {'path': LOGIN}), [(LOGIN, PROFILE)])

    def test_page_cannot_force_browser_for_a_url_item(self):
        # 画面が kind browser を送っても、チケットが url なら本人の画面の開く先で開く
        server, h = self.handler([{'id': 'pr', 'open': [{'kind': 'url', 'url': 'https://code.example/x/y/pull/1'}]}])
        self.assertEqual(self.press(server, h, {'path': 'https://code.example/x/y/pull/1', 'kind': 'browser', 'worktree': ''}), [])
        self.assertEqual(self.sent['view'], 'https://code.example/x/y/pull/1')

    def test_unlisted_url_is_refused(self):
        server, h = self.handler([{'id': 'login', 'open': [{'kind': 'browser', 'url': LOGIN}]}])
        self.assertEqual(self.press(server, h, {'path': 'https://attacker.example/', 'kind': 'browser'}), [])
        self.assertEqual(self.sent['code'], 403)

    def test_non_http_browser_target_is_refused(self):
        server, h = self.handler([{'id': 'x', 'open': [{'kind': 'browser', 'path': 'file:///etc/passwd'}]}])
        self.assertEqual(self.press(server, h, {'path': 'file:///etc/passwd', 'kind': 'browser'}), [])
        self.assertEqual(self.sent['code'], 400)

    def test_browser_item_that_needs_the_handoff_is_opened_through_the_runtime(self):
        # 前から kind browser で載っている PR 環境は、本人のブラウザで URL をそのまま開かず (ログインを通らない)、実行環境の開き方へ回す
        server, h = self.handler([{'id': 'pr-env', 'open': [{'kind': 'browser', 'url': PR_ENV}]}])
        with FakeLayers(machine={'impl': FAKE_MACHINE}, project={'layer.json': {'handoff_urls': HANDOFF_URLS}}) as fl, \
                mock.patch.object(server, 'load_config', return_value=self.config), mock.patch.object(server, 'listed_items', return_value=self.items):
            h._open_view({'path': PR_ENV, 'kind': 'browser'})
            self.assertEqual(fl.module('machine').OPENED, [])
        self.assertEqual(self.sent['view'], PR_ENV)

    def test_handoff_url_of_a_helper_item_opens_in_the_coordinator_worktree(self):
        # PR 環境は、どの担当のチケットからでも窓口の worktree のタブで開く (担当の worktree へ本人の画面を移さない)
        helper = os.path.join(os.path.dirname(self.root), 'helper-a')
        os.makedirs(helper)
        server, h = self.handler([{'id': 'pr-env', 'open': [{'kind': 'url', 'url': PR_ENV + '|as=role-a', 'worktree': helper}]}])
        with FakeLayers(machine={'impl': FAKE_MACHINE}, project={'layer.json': {'handoff_urls': HANDOFF_URLS}}), \
                mock.patch.object(server, 'load_config', return_value=self.config), mock.patch.object(server, 'listed_items', return_value=self.items):
            h._open_view({'path': PR_ENV + '|as=role-a', 'kind': 'url', 'worktree': helper})
        self.assertEqual((self.sent['view'], self.sent['wt'].rstrip('/')), (PR_ENV + '|as=role-a', self.root))

    def test_browser_item_of_a_view_site_opens_in_the_coordinator_view(self):
        # 担当が PR のページを kind browser で書いたチケットも、本人のブラウザでなく窓口の worktree の画面で開く
        server, h = self.handler([{'id': 'pr', 'open': [{'kind': 'browser', 'url': CODE_PR}]}])
        with FakeLayers(machine={'impl': FAKE_MACHINE}, project={'layer.json': {'view_urls': VIEW_URLS}}) as fl, \
                mock.patch.object(server, 'load_config', return_value=self.config), mock.patch.object(server, 'listed_items', return_value=self.items):
            h._open_view({'path': CODE_PR, 'kind': 'browser'})
            self.assertEqual(fl.module('machine').OPENED, [])
        self.assertEqual((self.sent['view'], self.sent['wt'].rstrip('/')), (CODE_PR, self.root))

    def test_browser_item_stays_in_the_browser_when_outside_sites_open_directly(self):
        # 使える回数が 1 回のログインのリンクなど。外のサイトを直に開く設定 (値 login_urls) があっても、kind browser は本人のブラウザで 1 回だけ開く
        server, h = self.handler([{'id': 'login', 'open': [{'kind': 'browser', 'url': LOGIN}]}])
        with FakeLayers(machine={'impl': FAKE_MACHINE}, project={'layer.json': {'login_urls': r'^https://app\.example/'}}) as fl, \
                mock.patch.object(server, 'load_config', return_value=self.config), mock.patch.object(server, 'listed_items', return_value=self.items):
            h._open_view({'path': LOGIN, 'kind': 'browser'})
            self.assertEqual([o[0] for o in fl.module('machine').OPENED], [LOGIN])
        self.assertNotIn('view', self.sent)

    def test_view_site_is_given_to_the_page_as_url_kind(self):
        # 画面のボタンに本人のブラウザの名前を添えない (押した時の開き方と同じにする)。ほかの kind browser はそのまま
        server, _ = self.handler([])
        items = [{'id': 'pr', 'open': [{'kind': 'browser', 'url': CODE_PR}, {'kind': 'browser', 'url': LOGIN}, {'kind': 'url', 'url': 'https://x.example/'}]}]
        with FakeLayers(machine={'impl': FAKE_MACHINE}, project={'layer.json': {'view_urls': VIEW_URLS}}):
            t = server.with_item_files(items)[0]
        self.assertEqual([o['kind'] for o in t['open']], ['url', 'browser', 'url'])

    def test_profile_from_config(self):
        server, h = self.handler([{'id': 'login', 'open': [{'kind': 'browser', 'url': LOGIN}]}])
        self.assertEqual(self.press(server, h, {'path': LOGIN}, config={**self.config, 'browser_profile': 'profile-a'}), [(LOGIN, 'profile-a')])


class TodoEditRefusesNonUrlBrowser(Base):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.root, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'todo_drafts': [{'id': 'q', 'title': 't'}]}, f)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'load_config', return_value=self.config),
                  mock.patch.object(coord.coord_common, 'video_playable_errors', return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def edit(self, opens):
        args = argparse.Namespace(id='q', field='open', value=json.dumps(opens), json=True, show=False, points_from=None)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                coord.todo_edit(args)
                return 0, err.getvalue()
            except SystemExit as e:
                return e.code, err.getvalue()

    def test_file_with_browser_kind_stops(self):
        code, err = self.edit([{'kind': 'browser', 'path': '/x/a.md'}])
        self.assertEqual(code, 1)
        self.assertIn('kind browser は http・https の URL だけ', err)

    def test_handoff_url_with_browser_kind_stops(self):
        with FakeLayers(project={'layer.json': {'handoff_urls': HANDOFF_URLS}}):
            code, err = self.edit([{'kind': 'browser', 'url': PR_ENV + '|as=role-a'}])
        self.assertEqual(code, 1)
        self.assertIn('kind url と worktree で書く', err)

    def test_view_site_with_browser_kind_stops(self):
        with FakeLayers(project={'layer.json': {'view_urls': VIEW_URLS}}):
            code, err = self.edit([{'kind': 'browser', 'url': CODE_PR}])
        self.assertEqual(code, 1)
        self.assertIn('kind url で書く', err)

    def test_url_with_browser_kind_is_stored(self):
        code, _ = self.edit([{'kind': 'browser', 'url': LOGIN, 'label': 'ログイン画面'}])
        self.assertEqual(code, 0)
        with open(self.state) as f:
            self.assertEqual(json.load(f)['todo_drafts'][0]['open'][0]['kind'], 'browser')


class ButtonCarriesKind(unittest.TestCase):
    def test_open_button_sends_the_kind_and_marks_browser(self):
        src = open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8').read()
        line = next(l for l in src.splitlines() if '<button class="open" data-wt=' in l)
        self.assertIn('data-kind="${esc(o.kind || \'\')}"', line)
        self.assertIn("(${esc(pcWord('browser'))})", line)  # ブラウザの名前はサーバーの meta.pc_words から
        self.assertRegex(src, re.escape("kind: b.dataset.kind || undefined"))


if __name__ == '__main__':
    unittest.main()
