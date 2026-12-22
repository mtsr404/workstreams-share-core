"""coord_resources がコンテナのまとまりを分類し、止めるものを選び、dry-run で何もしないこと、止めた後に持ち主へ通知することを、試しの PC と試しの実行環境 (fakes.FakeLayers) で確認する。
コンテナのコマンドと実行環境の本物の出力の読み方は、それぞれのアダプター (PC・実行環境) のテストで確認する。
流し方: python3 -m unittest discover -s scripts/tests
"""
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import layers  # noqa: E402
import coord_resources as cr  # noqa: E402
from fakes import FakeLayers  # noqa: E402

NOW = 1_800_000_000.0
H = 3600
WT = '/w'

# 試しの PC: コンテナのコマンドは ctr。ps は「名前\tまとまり\t worktree \tポートの番号 (カンマ区切り)」、stats は「名前\tバイト数」の 1 行ずつ (インターフェースの一般の形)
FAKE_MACHINE = """
def container_cmd(kind, *args):
    return {'ps': ['ctr', 'ps'], 'stats': ['ctr', 'stats'], 'mem_total': ['ctr', 'mem'],
            'stop_group': ['ctr', 'stop', *args], 'start_group': ['ctr', 'start', *args]}.get(kind)
"""
# 試しの実行環境: worktree と本人の画面で開いているページはインターフェースの一般の形の JSON をそのまま返し、通知は argv に載せて送る (成否は終わりの値)
FAKE_RUNTIME = """
import json


def _read(runner, *args):
    code, out, err = runner(['rt', *args])
    if code != 0:
        raise RuntimeError(err)
    return json.loads(out)


def worktrees(runner):
    return _read(runner, 'worktrees')


def browser_pages(runner):
    return _read(runner, 'pages')


def run_current(runner=None, timeout=60):
    return _read(runner, 'run-current')['run']


def notify(run_id, subject, body, cfg=None, runner=None, timeout=60):
    code, _, _ = runner(['rt', 'send', '--to', 'run:' + run_id, '--subject', subject, '--body', body])
    return code == 0, ''
"""
STACK_UP = 'make up'  # 試しのプロジェクトがコンテナのまとまりを再開させる手順


def fake_layers():
    return FakeLayers(machine={'impl': FAKE_MACHINE}, runtime={'impl': FAKE_RUNTIME},
                      project={'layer.json': {'stack_up_command': STACK_UP}})


def dump(obj, path):
    with open(path, 'w') as f:
        json.dump(obj, f)


def load(path):
    with open(path) as f:
        return json.load(f)


class FakeRunner:
    """試しのコマンドの答えを返し、受けたコマンドを順に calls へ積む"""

    def __init__(self, ps_lines, stats_lines, worktrees, pages, mem_total=32_000_000_000, stop_code=0, send_ok=True):
        self.ps, self.stats, self.wts, self.pages = ps_lines, stats_lines, worktrees, pages
        self.mem_total, self.stop_code, self.send_ok = mem_total, stop_code, send_ok
        self.calls = []

    def __call__(self, cmd, timeout=60):
        self.calls.append(cmd)
        if cmd == ['ctr', 'ps']:
            return 0, '\n'.join(self.ps) + '\n', ''
        if cmd == ['ctr', 'stats']:
            return 0, '\n'.join(self.stats) + '\n', ''
        if cmd == ['ctr', 'mem']:
            return 0, f'{self.mem_total}\n', ''
        if cmd[:2] == ['ctr', 'stop']:
            return self.stop_code, '', '' if self.stop_code == 0 else 'boom'
        if cmd == ['rt', 'worktrees']:
            return 0, json.dumps(self.wts), ''
        if cmd == ['rt', 'pages']:
            return 0, json.dumps(self.pages), ''
        if cmd[:2] == ['rt', 'send']:
            return (0 if self.send_ok else 1), '', ''
        if cmd == ['rt', 'run-current']:
            return 0, json.dumps({'run': 'r-me'}), ''
        raise AssertionError(f'試しに無いコマンド: {cmd}')


def stack(name, gib, port, wd=None):
    """コンテナのまとまり 1 つ = app (gib) と proxy (公開ポート) の 2 コンテナ"""
    wd = wd or f'{WT}/{name}'
    proj = f'p-{name}'
    ps = [f'{proj}-app-1\t{proj}\t{wd}\t', f'{proj}-proxy-1\t{proj}\t{wd}\t{port}']
    stats = [f'{proj}-app-1\t{int(gib * cr.GIB)}', f'{proj}-proxy-1\t{20 * 1024 ** 2}']
    return ps, stats


def wt(name, busy=False, active_ago=None, main=False, path=None):
    """worktree 1 つ (実行環境のインターフェースの一般の形 {main, busy, last_active_s})"""
    return {path or f'{WT}/{name}': {'main': main, 'busy': busy, 'last_active_s': NOW - active_ago if active_ago is not None else None}}


class Base(unittest.TestCase):
    def setUp(self):
        fl = fake_layers()
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        self.tmp = tempfile.mkdtemp()
        self._reg = cr.REGISTRY
        cr.REGISTRY = os.path.join(self.tmp, 'registry')

    def tearDown(self):
        cr.REGISTRY = self._reg
        shutil.rmtree(self.tmp)

    def coord(self, run_id, coord_wt, cards, title=None):
        """窓口のフォルダ (config.json と state.json) を一時の場所に書いて登録簿に足す。
        cards の鍵は担当の worktree の名前、値はその担当のカード (カードの無い担当は None)"""
        d = os.path.join(self.tmp, run_id)
        os.makedirs(os.path.join(d, 'dashboard'))
        cfg = {'run_id': run_id, 'title': title or run_id, 'port': 8711, 'coordinator_worktree': coord_wt,
               'children': {k: f'sid-{k}' for k in cards}}
        dump(cfg, os.path.join(d, 'config.json'))
        state = {'children': [dict(key=k, **c) for k, c in cards.items() if c is not None]}
        dump(state, os.path.join(d, 'dashboard', 'state.json'))
        cr.register(d, runner=lambda cmd, timeout=60: (1, '', ''))
        return d

    def rows(self, runner):
        return {r['project']: r for r in cr.collect(runner, now=NOW)['stacks']}


class IdleTest(unittest.TestCase):
    """worktree は実行環境のインターフェースの一般の形 {busy, last_active_s}"""

    def test_working_is_zero(self):
        self.assertEqual(cr.idle_seconds({'busy': True, 'last_active_s': NOW - 5 * H}, NOW), 0)

    def test_last_active(self):
        self.assertAlmostEqual(cr.idle_seconds({'busy': False, 'last_active_s': NOW - 3 * H}, NOW), 3 * H, delta=1)

    def test_unknown(self):
        self.assertIsNone(cr.idle_seconds({'busy': False, 'last_active_s': None}, NOW))
        self.assertIsNone(cr.idle_seconds(None, NOW))


class ParseTest(unittest.TestCase):
    def test_open_page_ports_only_localhost(self):
        pages = [{'url': 'http://localhost:18000/a', 'loaded': False}, {'url': 'http://127.0.0.1:18000/', 'loaded': True},
                {'url': 'https://remote.example.com:18000/'}, {'url': 'file:///x.html'}, {'url': ''}, {'url': 'http://localhost/'}]
        self.assertEqual(cr.page_ports(pages), {18000: {'all': 2, 'loaded': 1}})


class ClassifyTest(Base):
    def setUp(self):
        super().setUp()
        self.coord('r-a', f'{WT}/desk-a', {'sleepy-pr': {'phase': 'pr_waiting'}, 'sleepy-done': {'phase': 'done', 'stage': '?'},
                                             'sleepy-owner': {'phase': 'human_waiting'}, 'busy': {'phase': 'pr_waiting'},
                                             'recent': {'phase': 'done'}, 'mid-work': {'phase': 'working', 'stage': '完了'},
                                             'no-phase': {'stage': 'PR #1 マージ待ち'}, 'shown': {'phase': 'done'},
                                             'cardless': None, 'sleepy-unknown': {'phase': 'done'}, 'boundary': {'phase': 'done'}}, title='地図の窓口')
        self.coord('r-b', f'{WT}/desk-b', {'second-pr': {'phase': 'pr_waiting', 'stage': ''}}, title='凡例の窓口')
        names = [('desk-a', 12), ('second-pr', 3.75), ('stranger', 13.5), ('boundary', 2.1), ('sleepy-pr', 4.5), ('cardless', 1.65),
                 ('shown', 10.5), ('mid-work', 9), ('sleepy-unknown', 1.95), ('recent', 7.5), ('no-phase', 1.8), ('busy', 6),
                 ('sleepy-owner', 3), ('sleepy-done', 1.5)]
        ps, stats = [], []
        for i, (n, g) in enumerate(names):
            a, b = stack(n, g, 18000 + i); ps += a; stats += b
        a, b = stack('main', 3, 18030, wd='/repo'); ps += a; stats += b
        wts = {}
        for n, _ in names:
            if n not in ('busy', 'recent', 'sleepy-unknown', 'boundary'):
                wts.update(wt(n, active_ago=3 * H))
        for w in (wt('busy', busy=True, active_ago=10 * H), wt('recent', active_ago=H), wt('sleepy-unknown'),
                  wt('boundary', active_ago=2 * H), wt('main', main=True, path='/repo', active_ago=10 * H)):
            wts.update(w)
        pages = [{'url': f'http://localhost:{18000 + 6}/main', 'loaded': False}]  # shown は names の 7 番目
        self.runner = FakeRunner(ps, stats, wts, pages)

    def test_classification(self):
        r = self.rows(self.runner)
        ok = sorted(k for k, v in r.items() if not v['reasons'])
        self.assertEqual(ok, ['p-boundary', 'p-second-pr', 'p-sleepy-done', 'p-sleepy-owner', 'p-sleepy-pr'])
        self.assertIn('作業中', r['p-busy']['reasons'])
        self.assertTrue(any('2 時間未満' in x for x in r['p-recent']['reasons']))
        self.assertIn('段階が作業中', r['p-mid-work']['reasons'])
        self.assertIn('段階が分からない', r['p-no-phase']['reasons'])
        self.assertIn(f'{layers.child_word()}のカードが無い', r['p-cardless']['reasons'])
        self.assertIn('最後に動いた時刻が分からない', r['p-sleepy-unknown']['reasons'])
        self.assertEqual(r['p-shown']['reasons'], ['本人の画面で開いている (1 枚)'])
        self.assertEqual(r['p-desk-a']['reasons'], ['窓口自身'])
        self.assertEqual(r['p-stranger']['reasons'], ['持ち主の窓口が分からない'])
        self.assertEqual(r['p-main']['reasons'], ['元のリポジトリ'])
        self.assertEqual((r['p-second-pr']['owner_run'], r['p-second-pr']['child']), ('r-b', 'second-pr'))
        self.assertEqual(r['p-sleepy-pr']['phase'], 'pr_waiting')

    def test_mem_is_summed_per_project_and_sorted(self):
        rows = cr.collect(self.runner, now=NOW)['stacks']
        self.assertEqual(rows[0]['project'], 'p-stranger')
        self.assertEqual(rows[0]['mem_bytes'], int(13.5 * cr.GIB) + 20 * 1024 ** 2)
        self.assertEqual([r['mem_bytes'] for r in rows], sorted((r['mem_bytes'] for r in rows), reverse=True))

    def test_unloaded_pages_can_be_ignored(self):
        rows = cr.classify(cr.container_stacks(self.runner)[0], cr.load_registry(), cr.runtime_worktrees(self.runner),
                           cr.browser_pages(self.runner), NOW, count_unloaded_pages=False)
        shown = next(r for r in rows if r['project'] == 'p-shown')
        self.assertEqual(shown['reasons'], [])
        self.assertEqual((shown['views_all'], shown['views_loaded']), (1, 0))

    def test_same_child_name_in_two_coordinators_is_not_stopped(self):
        self.coord('r-c', f'{WT}/desk-c', {'sleepy-pr': {'phase': 'done'}})
        self.assertIn('持ち主の窓口が複数ある', self.rows(self.runner)['p-sleepy-pr']['reasons'])

    def test_pick_largest_first_until_need(self):
        rows = cr.collect(self.runner, now=NOW)['stacks']
        self.assertEqual([r['project'] for r in cr.pick(rows, 6 * cr.GIB)], ['p-sleepy-pr', 'p-second-pr'])
        self.assertEqual([r['project'] for r in cr.pick(rows, 1)], ['p-sleepy-pr'])
        self.assertEqual(len(cr.pick(rows)), 5)
        self.assertEqual(len(cr.pick(rows, 100 * cr.GIB)), 5)  # 空きが足りないときも、止めてはいけないものは選ばない

    def main(self, *argv):
        """試しのデータで cr.main を呼び、(戻り値, 標準出力) を返す。引数の誤りで抜けたときは SystemExit の code を戻り値にする"""
        import contextlib, io
        orig, orig_clock = cr.run, cr.clock
        cr.run, cr.clock = self.runner, lambda: NOW
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                try:
                    code = cr.main(list(argv))
                except SystemExit as e:
                    code = e.code
        finally:
            cr.run, cr.clock = orig, orig_clock
        return code, out.getvalue()

    def stopped(self):
        return [c for c in self.runner.calls if c[:2] == ['ctr', 'stop']]

    def test_dry_run_stops_nothing(self):
        _, out = self.main('reclaim', '--need', '6')
        self.assertFalse(self.stopped())
        self.assertFalse([c for c in self.runner.calls if c[:2] == ['rt', 'send']])
        self.assertIn('dry-run', out)
        self.assertFalse(os.path.exists(os.path.join(cr.REGISTRY, cr.RECLAIM_LOG)))

    def test_apply_requires_positive_need(self):
        for argv in (['reclaim', '--apply'], ['reclaim', '--need', '0', '--apply'], ['reclaim', '--need', '-1', '--apply']):
            with self.subTest(argv=argv):
                code, _ = self.main(*argv)
                self.assertEqual(code, 2)
        self.assertFalse(self.stopped())

    def test_tiny_need_picks_one_not_all(self):
        code, _ = self.main('reclaim', '--need', '0.0000000001', '--apply', '--as-run', 'r-a')
        self.assertEqual((code, self.stopped()), (0, [['ctr', 'stop', 'p-sleepy-pr']]))

    def test_apply_with_shortfall_stops_nothing(self):
        code, out = self.main('reclaim', '--need', '100', '--apply', '--as-run', 'r-a')
        self.assertEqual(code, 3)
        self.assertFalse(self.stopped())
        self.assertIn('何も止めない', out)
        self.assertFalse(os.path.exists(os.path.join(cr.REGISTRY, cr.RECLAIM_LOG)))

    def test_apply_via_main(self):
        code, out = self.main('reclaim', '--need', '6', '--apply', '--as-run', 'r-a')
        self.assertEqual(code, 0)
        self.assertEqual(len(self.stopped()), 2)

    def test_child_added_after_register_is_found(self):
        # 登録の後で config.json に増えた担当も、登録簿を作り直さずに持ち主の窓口へ結び付く
        d = os.path.join(self.tmp, 'r-b')
        cfg = load(os.path.join(d, 'config.json'))
        cfg['children']['stranger'] = 'sid'
        dump(cfg, os.path.join(d, 'config.json'))
        dump({'children': [{'key': 'second-pr', 'phase': 'pr_waiting'}, {'key': 'stranger', 'phase': 'done'}]},
             os.path.join(d, 'dashboard', 'state.json'))
        self.assertEqual(self.rows(self.runner)['p-stranger']['reasons'], [])

    def test_coordinator_whose_config_is_gone_is_ignored(self):
        os.remove(os.path.join(self.tmp, 'r-b', 'config.json'))
        self.assertEqual(self.rows(self.runner)['p-second-pr']['reasons'], ['持ち主の窓口が分からない'])

    def test_unregister(self):
        self.assertEqual(self.main('unregister', '--run', 'r-b')[0], 0)
        self.assertEqual([e['run_id'] for e in cr.load_registry()], ['r-a'])
        self.assertFalse(cr.unregister('r-b'))
        self.assertEqual(self.rows(self.runner)['p-second-pr']['reasons'], ['持ち主の窓口が分からない'])

    def test_apply_stops_and_notifies_only_other_coordinators(self):
        rows = cr.pick(cr.collect(self.runner, now=NOW)['stacks'], 6 * cr.GIB)
        cr.apply_stop(rows, 'r-a', runner=self.runner)
        self.assertEqual(self.stopped(), [['ctr', 'stop', 'p-sleepy-pr'], ['ctr', 'stop', 'p-second-pr']])
        sends = [c for c in self.runner.calls if c[:2] == ['rt', 'send']]
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][sends[0].index('--to') + 1], 'run:r-b')
        self.assertEqual(sends[0][sends[0].index('--subject') + 1], 'RECLAIMED second-pr')
        body = sends[0][sends[0].index('--body') + 1]
        # プロジェクトがコンテナのまとまりを再開させる手順を持っていれば、それも案内する
        for want in ('地図の窓口', 'p-second-pr', 'ctr start p-second-pr', 'PR 済み・マージ待ち', f'{STACK_UP}、または ctr start'):
            self.assertIn(want, body)
        with open(os.path.join(cr.REGISTRY, cr.RECLAIM_LOG)) as f:
            log = [json.loads(l) for l in f]
        self.assertEqual([(l['project'], l['stopped'], l['notified_owner']) for l in log],
                         [('p-sleepy-pr', True, None), ('p-second-pr', True, True)])

    def test_failed_stop_is_logged_and_not_notified(self):
        self.runner.stop_code = 1
        rows = [r for r in cr.collect(self.runner, now=NOW)['stacks'] if r['project'] == 'p-second-pr']
        cr.apply_stop(rows, 'r-a', runner=self.runner)
        self.assertFalse([c for c in self.runner.calls if c[:2] == ['rt', 'send']])
        log = load(os.path.join(cr.REGISTRY, cr.RECLAIM_LOG))
        self.assertEqual((log['stopped'], log['error']), (False, 'boom'))


class UsageTest(Base):
    def test_usage_counts_all_containers_and_caches(self):
        ps, stats = stack('a', 3, 18000)
        stats = stats + [f'builder\t{cr.GIB}']  # まとまりの名前の無いコンテナもメモリを使う
        runner = FakeRunner(ps, stats, {}, [], mem_total=12 * cr.GIB)
        d = cr.usage(runner, now=NOW)
        self.assertEqual(d['used_bytes'], 4 * cr.GIB + 20 * 1024 ** 2)
        self.assertAlmostEqual(d['ratio'], d['used_bytes'] / (12 * cr.GIB))
        n = len(runner.calls)
        self.assertEqual(cr.usage(runner, now=NOW + 49)['used_bytes'], d['used_bytes'])
        self.assertEqual(len(runner.calls), n)  # 50 秒以内はコンテナのコマンドを呼ばない
        cr.usage(runner, now=NOW + 51)
        self.assertGreater(len(runner.calls), n)


class TemplateSyncTest(unittest.TestCase):
    def test_coord_py_phases_match(self):
        # coord.py は coord_resources を import せずに段階の一覧を自分でも持つ。2 つの一覧が食い違えば落とす
        import ast
        with open(os.path.join(os.path.dirname(cr.__file__), 'coord-template', 'coord.py'), encoding='utf-8') as f:
            src = f.read()
        node = next(n for n in ast.parse(src).body if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'CHILD_PHASES')
        self.assertEqual(tuple(ast.literal_eval(node.value)), tuple(cr.PHASES))


class RegisterTest(Base):
    def test_register_fills_worktree_from_git_when_missing(self):
        d = os.path.join(self.tmp, 'c')
        os.makedirs(d)
        dump({'run_id': 'run-p', 'title': 'T', 'port': 1, 'children': {'k': 's'}}, os.path.join(d, 'config.json'))
        path = cr.register(d, runner=lambda cmd, timeout=60: (0, '/the/worktree\n', ''))
        e = load(path)
        self.assertEqual((e['run_id'], e['coordinator_worktree'], e['children'], e['coord_dir']), ('run-p', '/the/worktree', {'k': 's'}, d))
        self.assertEqual([x['run_id'] for x in cr.load_registry()], ['run-p'])

    def test_register_keeps_coordinator_session_and_ignores_child(self):
        d = os.path.join(self.tmp, 'coord-session')
        os.makedirs(d)
        with open(os.path.join(d, 'config.json'), 'w') as f:
            json.dump({'run_id': 'run-q', 'coordinator_worktree': '/w', 'children': {'child-a': 'sess-child'}}, f)
        with mock.patch.dict(os.environ, {cr.runtime.session_env(): 'coordinator'}):
            path = cr.register(d)
        with mock.patch.dict(os.environ, {cr.runtime.session_env(): 'sess-child'}):
            cr.register(d)
        self.assertEqual(load(path)['coordinator_session'], 'coordinator')

    def test_register_without_config_fails(self):
        with self.assertRaises(SystemExit):
            cr.register(os.path.join(self.tmp, 'none'))


if __name__ == '__main__':
    unittest.main()
