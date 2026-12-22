"""coord-ci-watch のテスト。CI 待ちのスクリプトを持つリポジトリではそれを流し、持たないリポジトリや git の外では
コードホストのアダプターで検査を待つこと (どちらの場所でもコマンドが見つからずに落ちないこと) を確認する"""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
WATCH_SCRIPT = 'tools/ci-wait'  # 試しのプロジェクトのレイヤーの ci_watch_script
QUIET = '^step .* ok$'  # 試しのプロジェクトのレイヤーの ci_watch_quiet (通知しない行)


def write_exec(path, body):
    with open(path, 'w') as f:
        f.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)


class CiWatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.bin = os.path.join(tmp.name, 'bin')
        os.makedirs(self.bin)
        self.host_log = os.path.join(tmp.name, 'ch.log')
        # coord-ci-watch を試しのプロジェクトのレイヤーといっしょに写す (ローカルのレイヤーの値に左右されない)
        skill = os.path.join(tmp.name, 'skill')
        os.makedirs(os.path.join(skill, 'coord-template', 'layers'))
        shutil.copy(os.path.join(SCRIPTS, 'coord-ci-watch'), skill)
        for name in ('layers.py', 'layers.sh'):
            shutil.copy(os.path.join(SCRIPTS, 'coord-template', name), os.path.join(skill, 'coord-template'))
        # 試しのコードホストのアダプター。待つ関数と結果を出す関数の 2 つを、試しのコマンド ch で持つ
        self.impl = os.path.join(skill, 'coord-template', 'layers', 'codehost', 'impl.sh')
        os.makedirs(os.path.dirname(self.impl), exist_ok=True)
        with open(self.impl, 'w') as f:
            f.write('codehost_checks_watch() { local pr="$1"; shift; ch checks "$pr" --follow "$@"; }\n'
                    'codehost_checks() { local pr="$1"; shift; ch checks "$pr" "$@"; }\n')
        os.makedirs(os.path.join(skill, 'coord-template', 'layers', 'project'), exist_ok=True)
        with open(os.path.join(skill, 'coord-template', 'layers', 'project', 'layer.json'), 'w') as f:
            json.dump({'ci_watch_script': WATCH_SCRIPT, 'ci_watch_quiet': QUIET}, f)
        self.script = os.path.join(skill, 'coord-ci-watch')
        self.project_json = os.path.join(skill, 'coord-template', 'layers', 'project', 'layer.json')
        # 試しのコマンド ch: 受けた引数をログに足す。--follow のときは途中の表を出して CH_FOLLOW_EXIT の値で終わる
        write_exec(os.path.join(self.bin, 'ch'), f'#!/bin/bash\necho "$@" >> {self.host_log}\n'
                   'if [[ " $* " == *" --follow "* ]]; then echo "途中の表"; exit ${CH_FOLLOW_EXIT:-0}; fi\necho "check-a\tpass"\n')

    def repo(self, name, with_watch):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(path, 'tools'))
        subprocess.run(['git', 'init', '-q', path], check=True)
        if with_watch:
            write_exec(os.path.join(path, WATCH_SCRIPT),
                       '#!/bin/bash\necho "step lint ok"\necho "step pack ng"\necho "finished $*"\nexit 3\n')
        return path

    def run_watch(self, args, cwd, follow_exit=0):
        env = {**os.environ, 'PATH': f"{self.bin}:{os.environ['PATH']}", 'CH_FOLLOW_EXIT': str(follow_exit)}
        return subprocess.run([self.script, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=30)

    def host_calls(self):
        if not os.path.exists(self.host_log):
            return []
        with open(self.host_log) as f:
            return f.read().splitlines()

    def test_non_number_first_argument_prints_usage_and_does_not_watch(self):
        """--help などを PR 番号として受け取り、監視を始めていた。数字でなければ冒頭の使い方を出して 2 で終える"""
        repo = self.repo('repo-help', True)
        for args in (['--help'], [], ['abc'], ['--repo-dir', repo, '--help']):
            r = self.run_watch(args, repo)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn('使い方: 監視に coord-ci-watch', r.stderr, args)
            self.assertNotIn('finished', r.stdout, args)  # CI 待ちのスクリプトを流していない
        self.assertEqual(self.host_calls(), [])

    def test_worktree_with_watch_script_uses_it_and_drops_passed(self):
        r = self.run_watch(['123'], self.repo('repo-a', True))
        self.assertEqual(r.returncode, 3)
        self.assertNotIn(' ok', r.stdout)
        self.assertIn('step pack ng', r.stdout)
        self.assertIn('finished 123', r.stdout)
        self.assertEqual(self.host_calls(), [])

    def test_without_quiet_lines_everything_is_shown(self):
        with open(self.project_json, 'w') as f:
            json.dump({'ci_watch_script': WATCH_SCRIPT}, f)
        r = self.run_watch(['123'], self.repo('repo-a', True))
        self.assertEqual(r.returncode, 3)
        self.assertIn('step lint ok', r.stdout)

    def test_repo_without_watch_script_falls_back_to_codehost(self):
        r = self.run_watch(['124'], self.repo('repo-b', False), follow_exit=1)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.host_calls(), ['checks 124 --follow', 'checks 124'])
        self.assertIn('CI の結果 (PR #124)', r.stdout)
        self.assertIn('check-a', r.stdout)
        self.assertNotIn('途中の表', r.stdout)

    def test_codehost_without_result_function_stops_before_waiting(self):
        """アダプターが待つ関数だけを持ち、結果を出す関数 (codehost_checks) を持たないときは、待つ前に exit 2 で止める (command not found で落ちない)"""
        with open(self.impl, 'w') as f:
            f.write('codehost_checks_watch() { local pr="$1"; shift; ch checks "$pr" --follow "$@"; }\n')
        r = self.run_watch(['124'], self.repo('repo-b', False))
        self.assertEqual(r.returncode, 2)
        self.assertIn('codehost_checks', r.stderr)
        self.assertEqual(self.host_calls(), [])

    def test_repo_dir_option_and_outside_git(self):
        repo_a = self.repo('repo-a', True)
        r = self.run_watch(['--repo-dir', repo_a, '123'], self.tmp)
        self.assertIn('finished 123', r.stdout)
        outside = os.path.join(self.tmp, 'plain')
        os.makedirs(outside)
        r = self.run_watch(['125', '--repo', 'group-x/repo-b'], outside)
        self.assertEqual(r.returncode, 0)
        self.assertIn('checks 125 --follow --repo group-x/repo-b', self.host_calls())

    def test_ready_gate_stops_before_watching(self):
        """ready の後の CI の回が立たないとアダプターが言えば、監視せずにその文を出して 4 で終える (draft のときの赤い回を失敗と出さない)"""
        tpl = os.path.join(os.path.dirname(self.script), 'coord-template')
        shutil.copy(os.path.join(SCRIPTS, 'coord-template', 'codehost.py'), tpl)
        with open(os.path.join(tpl, 'layers', 'codehost', 'impl.py'), 'w') as f:
            f.write('def ready_gate(number, **kw):\n    return "READY RUN MISSING: PR #" + str(number) if number == "126" else None\n')
        repo = self.repo('repo-a', True)
        r = self.run_watch(['126'], repo)
        self.assertEqual(r.returncode, 4)
        self.assertIn('READY RUN MISSING: PR #126', r.stdout)
        self.assertNotIn('finished', r.stdout)  # CI 待ちのスクリプトを流していない
        r = self.run_watch(['123'], repo)  # 回が立っていれば今までどおり
        self.assertEqual(r.returncode, 3)
        self.assertIn('finished 123', r.stdout)

    def test_missing_pr_number(self):
        self.assertEqual(self.run_watch([], self.tmp).returncode, 2)



class CiWatchRewrite(unittest.TestCase):
    """裏の監視に CI 待ちのスクリプトを直に渡したら、coord-ci-watch を通す形に書き換える (フック coord-ci-watch-guard が使う)"""

    def rewrite(self, command, script=WATCH_SCRIPT):
        import sys
        from unittest import mock
        sys.path.insert(0, os.path.join(SCRIPTS, 'coord-template'))
        import coord_turn_rules
        import layers
        with mock.patch.object(layers, 'value', side_effect=lambda k, d=None: script if k == 'ci_watch_script' else d), \
                mock.patch.object(layers, 'skill_path', return_value='/S/scripts'):
            return coord_turn_rules.ci_watch_rewrite(command)

    def test_direct_runs_are_rewritten(self):
        self.assertEqual(self.rewrite('tools/ci-wait 42 --interval 30'), '/S/scripts/coord-ci-watch 42 --interval 30')
        self.assertEqual(self.rewrite('cd /w/a && ./tools/ci-wait 42'), 'cd /w/a && /S/scripts/coord-ci-watch 42')
        self.assertEqual(self.rewrite('/w/pr-1/tools/ci-wait 42 2>&1'), '/S/scripts/coord-ci-watch --repo-dir /w/pr-1 42 2>&1')

    def test_bare_name_gets_the_absolute_path(self):
        """名前だけで渡すと PATH に無くて command not found になり、絶対パスで呼び直す往復があった"""
        self.assertEqual(self.rewrite('cd /w/a && coord-ci-watch 42 2>&1'), 'cd /w/a && /S/scripts/coord-ci-watch 42 2>&1')
        self.assertEqual(self.rewrite('coord-ci-watch 42 || /S/scripts/coord-ci-watch 42'), '/S/scripts/coord-ci-watch 42 || /S/scripts/coord-ci-watch 42')
        self.assertEqual(self.rewrite('coord-ci-watch 42', script=''), '/S/scripts/coord-ci-watch 42')
        self.assertIsNone(self.rewrite('/x/scripts/coord-ci-watch 42'))
        self.assertIsNone(self.rewrite('cat coord-ci-watch.log'))

    def test_others_are_left(self):
        self.assertIsNone(self.rewrite('/S/scripts/coord-ci-watch 42'))
        self.assertIsNone(self.rewrite('tail -f tools/ci-wait.log'))
        self.assertIsNone(self.rewrite('cat tools/ci-wait'.replace('ci-wait', 'ci-waiter')))
        self.assertIsNone(self.rewrite('tools/ci-wait 42', script=''))


if __name__ == '__main__':
    unittest.main()
