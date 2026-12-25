"""テストとシェルのスクリプトが、一時フォルダを残さない (own_tmp・owned-tmp.sh)。
普通の終わり・途中で落ちたとき・強制終了の次の回のどれでも、流す前と後で一時フォルダの数が増えない"""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
TEMPLATE = os.path.join(SCRIPTS, 'coord-template')
sys.path.insert(0, TEMPLATE)
import own_tmp  # noqa: E402

# 消す処理を書いていないテスト。レイヤーを読むだけで、作った物が全部まとまる
CARELESS = '''
import os, subprocess, sys, tempfile, time, unittest
sys.path.insert(0, {template!r})
import layers
class T(unittest.TestCase):
    def test_leaves_folders(self):
        for _ in range(3):
            tempfile.mkdtemp(prefix='trial-state-')
        subprocess.run([sys.executable, '-c', 'import tempfile; tempfile.mkdtemp()'], check=True)
        print('ready', flush=True)
        {end}
unittest.main()
'''
SHELL = '. {lib}; owned_tmp; trap \'rm -rf "$OWNED_TMP"\' EXIT; trap "exit 143" TERM; mkdir "$OWNED_TMP/skill"; echo ready; {end}'


class OwnTmp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = os.path.join(t.name, 'tmp')
        os.mkdir(self.dir)
        self.env = {k: v for k, v in os.environ.items() if k not in ('COORD_TRIALS_DIR', 'COORD_TEST_STATE_DIR')}
        self.env['TMPDIR'] = self.dir

    def py(self, end):
        return [sys.executable, '-c', CARELESS.format(template=TEMPLATE, end=end)]

    def sh(self, end):
        return ['/bin/bash', '-c', SHELL.format(lib=os.path.join(SCRIPTS, 'owned-tmp.sh'), end=end)]

    def run_all(self, args):
        return subprocess.run(args, env=self.env, capture_output=True, text=True, timeout=60)

    def cut(self, args, sig):
        """始まった所で止める"""
        p = subprocess.Popen(args, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            self.assertEqual(p.stdout.readline(), 'ready\n')
        finally:
            os.killpg(p.pid, sig)
            p.wait(30)
            p.stdout.close()

    def left(self):
        return sorted(os.listdir(self.dir))

    def test_nothing_is_left_after_the_end_or_a_failure(self):
        for args, rc in ((self.py('pass'), 0), (self.py('self.fail()'), 1), (self.py('raise KeyboardInterrupt'), None), (self.sh('true'), 0), (self.sh('exit 3'), 3)):
            r = self.run_all(args)
            self.assertIn('ready', r.stdout, r.stderr)
            if rc is not None:
                self.assertEqual(r.returncode, rc, r.stderr)
            self.assertEqual(self.left(), [], args[-1][-60:])

    def test_the_next_run_clears_what_a_forced_kill_left(self):
        for killed in (self.py('time.sleep(60)'), self.sh('sleep 60')):
            for after in (self.py('pass'), self.sh('true')):  # python とシェルは互いの残りも消す
                self.cut(killed, signal.SIGKILL)
                self.assertEqual(len(self.left()), 1)
                self.run_all(after)
                self.assertEqual(self.left(), [])

    def test_a_stopped_shell_clears_its_own(self):
        self.cut(self.sh('sleep 60 & wait'), signal.SIGTERM)
        self.assertEqual(self.left(), [])

    def test_only_folders_of_finished_runs_are_cleared(self):
        dead = subprocess.Popen(['true'])
        dead.wait()
        names = {'mine': f'ws-tmp-{os.getpid()}-a', 'log': f'ws-tmp-{dead.pid}-b', 'old': f'ws-tmp-{dead.pid}-c', 'gone': f'ws-tmp-{dead.pid}-d', 'other': 'tmp.skill', 'odd': 'ws-tmp-x-e'}
        for clear in (lambda: own_tmp.sweep(self.dir), lambda: self.run_all(self.sh('true'))):
            for n in names.values():
                os.makedirs(os.path.join(self.dir, n, 'skill'), exist_ok=True)
            for n, days in (('log', 0), ('old', own_tmp.KEEP_DAYS + 1)):  # 落ちた回の記録は、しばらく残す
                keep = os.path.join(self.dir, names[n], own_tmp.KEEP)
                open(keep, 'w').close()
                at = time.time() - days * 86400
                os.utime(keep, (at, at))
            clear()
            self.assertEqual(self.left(), sorted(names[k] for k in ('mine', 'log', 'other', 'odd')))

    def test_a_real_test_file_adds_nothing_when_run_alone(self):
        """1 本だけを直に流す形。消し忘れの多かった物を選ぶ"""
        for name in ('test_origin_context.py', 'test_request_close.py'):
            r = subprocess.run([sys.executable, name], cwd=HERE, env=self.env, capture_output=True, text=True, timeout=300)
            self.assertEqual((r.returncode, self.left()), (0, []), r.stderr[-1500:])


if __name__ == '__main__':
    unittest.main()
