"""窓口を立てる → 担当を足す → チケットを出す → 本人が答える → 担当に届く → コメントに返す → 閉じる、の一周。

レイヤーの取り合わせを替えて同じ一周を流す (語の一覧では見つからない、特定のレイヤーの振る舞いへの頼りを見つける):
- コアだけ (レイヤーなし)
- 別の持ち主 (英語の言い回しと呼び名)
- 別の実行環境 (受信箱も送りも、ただのファイル)
本物のレイヤーは見ない (COORD_LAYERS_DIR で試しのフォルダだけを見せる)。家のフォルダ・登録簿・中央の記録も一時のフォルダ"""
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

SCRIPTS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
SKILL = os.path.dirname(SCRIPTS)

# 別の実行環境: 送った文を <家>/box/<宛先>.jsonl に書く
FILE_RUNTIME = '''
import json
import os

NAME = 'FileBox'
BOX = os.path.join(os.path.expanduser('~'), 'box')


def _put(to, body):
    os.makedirs(BOX, exist_ok=True)
    with open(os.path.join(BOX, to + '.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps(body, ensure_ascii=False) + '\\n')


def send_to_session(cfg, sid, body, queue=True, tmp_dir=None):
    _put(sid, body)
    return 0, 'queued'


def notify(run_id, subject, body, cfg=None, runner=None, timeout=60):
    _put('coordinator', subject + '\\n' + body)
    return True, 'ok'


def session_states(cfg):
    return {'s-docs': {'state': 'done', 'since_ms': 0, 'tool': None, 'tool_input': None}}


def read_open_session_keys(cli_path=None):
    return {'s-docs'}
'''
OTHER_OWNER = {'language': 'en', 'role_words': {'child': 'agent', 'parent': 'lead'}, 'heading_mark': '##'}


def free_port():
    with contextlib.closing(socket.socket()) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# 後片付けをする別のプロセス。テストが終わるか途中で落とされると標準入力が閉じるので、そこで窓口・中央の記録を止めて一時のフォルダを消す
# (addCleanup だけだと、時間切れや全体のチェックの中断でテストごと落とされたとき、監視と中央が動いたまま残る)
CLEANER = '''
import os, shutil, signal, subprocess, sys, time
sys.stdin.read()
tmp, coord = sys.argv[1:3]


def ours():
    rows = subprocess.run(['ps', '-axww', '-o', 'pid=,command='], capture_output=True, text=True).stdout.splitlines()
    return [int(r.split(None, 1)[0]) for r in rows if tmp in r and int(r.split(None, 1)[0]) != os.getpid()]


def stop(sig):
    for pid in ours():
        try:
            os.kill(pid, sig)
        except OSError:
            pass


stop(signal.SIGTERM)  # 立てている途中のスクリプトと中央
if os.path.exists(os.path.join(coord, 'restart.sh')):
    subprocess.run(['bash', os.path.join(coord, 'restart.sh'), 'off'], cwd=coord, capture_output=True, timeout=120)
for _ in range(50):
    if not ours():
        break
    stop(signal.SIGTERM)
    time.sleep(0.2)
stop(signal.SIGKILL)
shutil.rmtree(tmp, True)
'''


class Loop:
    MOVER = 'coord'  # 実行環境が無いと担当へは渡せないので、タスクは窓口が持つ

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='coord-loop-')
        self.home, self.dir, wt = (os.path.join(self.tmp, x) for x in ('home', 'coord', 'desk'))
        for d in (self.home, wt):
            os.makedirs(d)
        lay = os.path.join(self.tmp, 'layers')
        for kind, files in {'none': {}, **self.LAYERS}.items():
            os.makedirs(os.path.join(lay, kind))
            for name, body in files.items():
                with open(os.path.join(lay, kind, name), 'w', encoding='utf-8') as f:
                    f.write(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False))
        sys.path.insert(0, os.path.join(SCRIPTS, 'coord-template'))
        import layers
        sys.path.remove(os.path.join(SCRIPTS, 'coord-template'))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('COORD_', 'WORKSTREAMS_', 'ORCA_', 'CLAUDE'))}
        self.env.update(HOME=self.home, COORD_LAYERS_DIR=lay, COORD_REGISTRY_DIR=os.path.join(self.tmp, 'registry'), COORD_LEDGER_PORT='0',
                        COORD_LEDGER_HOME=os.path.join(self.tmp, 'ledger'), COORD_CENTRAL_NODE=os.environ.get('COORD_TOOL_NODE') or layers.tool('node'))
        self.port = free_port()
        cleaner = subprocess.Popen([sys.executable, '-c', CLEANER, self.tmp, self.dir], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   env=self.env, start_new_session=True)
        self.addCleanup(cleaner.communicate, timeout=180)
        out = subprocess.run(['bash', os.path.join(SCRIPTS, 'new-coord.sh'), '--dir', self.dir, '--title', 'Shelves', '--objective', 'Relabel the shelves',
                              '--worktree', wt, '--port', str(self.port)], cwd=wt, env=self.env, capture_output=True, text=True, timeout=180)
        self.assertIn('NEW_COORD_OK', out.stdout, out.stdout + out.stderr)

    def coord(self, *args, ok=True):
        r = subprocess.run([sys.executable, os.path.join(self.dir, 'coord.py'), *args], cwd=self.dir, env=self.env, capture_output=True, text=True, timeout=180)
        if ok:
            self.assertEqual(r.returncode, 0, f'{args}\n{r.stdout}{r.stderr}')
        return r.stdout + r.stderr

    def state(self):
        with open(os.path.join(self.dir, 'dashboard', 'state.json'), encoding='utf-8') as f:
            return json.load(f)

    def ids(self, key):
        return [t['id'] for t in self.state().get(key) or []]

    def wait(self, test, what):
        deadline = time.time() + 60
        while time.time() < deadline:
            got = test()
            if got:
                return got
            time.sleep(0.3)
        self.fail(f'60 秒待っても {what} が起きない')

    def answer(self, **kw):
        def post():
            req = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/answer', json.dumps(kw).encode(), {'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return r.status == 200
            except OSError:
                return False
        self.wait(post, '画面のサーバーの受け付け')

    def mail(self, to):
        p = os.path.join(self.home, 'box', to + '.jsonl')
        if not os.path.isfile(p):
            return []
        with open(p, encoding='utf-8') as f:
            return [json.loads(x) for x in f]

    def test_loop(self):
        self.coord('child', 'add', 'docs', '--title', 'Shelf labels', '--session', 's-docs', '--stage', 'design')
        self.coord('ledger', 'add', '--section', 'unassigned', '--id', 'L-1', '--what', 'Relabel shelf B', '--from', 'notes', '--needs', 'a colour', '--status', 'new', '--to', self.MOVER)
        self.coord('todo', 'add', '--id', 'q-colour', '--kind', 'question', '--task', 'docs', '--new-task', 'Pick a label colour', '--title', 'Colour of the labels', '--decide', 'Which colour',
                   '--why', 'Shelf B is hard to find from the door.', '--why-owner', 'It is your taste', '--checked', 'Looked at shelves A to D', '--option', 'Red|Loud', '--option', 'Blue|Calm')
        self.assertIn('q-colour', self.ids('todo_drafts'))
        self.coord('todo', 'publish', 'q-colour')
        self.assertIn('q-colour', self.ids('todo'))
        self.assertIn('F-q-colour', json.dumps(self.state()['ledger']))  # 一覧に出すときに、結ぶタスクも作る
        # 秘密の値の入ったチケットは、どの組み立てでも一覧に出ない
        self.coord('todo', 'add', '--id', 'q-bad', '--kind', 'question', '--task', 'docs', '--title', 'Bad', '--decide', 'x', '--why', 'gh' + 'p_' + 'A1b2C3d4' * 5,
                   '--why-owner', 'x', '--checked', 'y', '--option', 'a|b', ok=False)
        self.assertNotIn('q-bad', self.ids('todo') + self.ids('todo_drafts'))
        # 本人の答え無しの、コミットの許しは送れない
        self.assertIn('commit', self.coord('send', 'docs', '--text', 'You may commit when done', ok=False))
        # 本人のコメント → 待ちへ移り、返事を書くと戻る
        self.answer(question_id='q-colour', choices=[], note='What does blue look like at night?')
        self.wait(lambda: 'q-colour' in self.ids('todo_waiting'), 'コメントしたチケットが待ちへ移ること')
        self.coord('todo', 'edit', 'q-colour', '--field', 'reply', '--value', 'Blue reads as black after 6pm.')
        self.assertIn('q-colour', self.ids('todo'))
        # 本人の答え
        self.answer(question_id='q-colour', choices=['Red'], note='')
        idx = self.wait(lambda: next((i for i, a in enumerate(self.answers()) if a.get('choices')), None), '答えの記録')
        self.deliver(idx)
        # 閉じる
        self.coord('answers', 'done', str(idx))
        if 'q-colour' in self.ids('todo'):
            self.coord('todo', 'close', 'q-colour', '--note', 'Chose red')
        self.coord('ledger', 'done', 'L-1', '--note', 'Labels are red', '--verified', 'Looked at shelf B')
        self.coord('child', 'archive', 'docs', '--note', 'done', '--no-retro', 'nothing to look back on here', '--decisions-checked', 'the labels are red')
        self.assertEqual(self.ids('todo'), [])
        self.assertNotIn('docs', [c['key'] for c in self.state()['children']])

    def answers(self):
        with open(os.path.join(self.dir, 'dashboard', 'answers.json'), encoding='utf-8') as f:
            return json.load(f)

    def deliver(self, idx):
        """実行環境が無ければ担当へは届かないので、届かなかったと言う"""
        self.assertIn('実行環境のアダプターが無い', self.coord('relay', str(idx), '--child', 'docs', ok=False))


class CleanerTest(unittest.TestCase):
    def test_cleans_up_when_the_test_is_killed(self):
        """後片付けの前にテストごと強制終了されても、立てたプロセスと一時のフォルダが残らない"""
        tmp = tempfile.mkdtemp(prefix='coord-loop-')
        body = ('import subprocess, sys, time\n'
                f'left = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", {tmp!r}], start_new_session=True)\n'
                f'subprocess.Popen([sys.executable, "-c", {CLEANER!r}, {tmp!r}, {tmp!r}], stdin=subprocess.PIPE, start_new_session=True)\n'
                'print(left.pid, flush=True)\ntime.sleep(300)\n')
        test = subprocess.Popen([sys.executable, '-c', body], stdout=subprocess.PIPE, text=True)
        left = int(test.stdout.readline())
        test.kill()
        test.wait()
        test.stdout.close()
        deadline = time.time() + 60
        while time.time() < deadline and os.path.exists(tmp):
            time.sleep(0.1)
        self.assertFalse(os.path.exists(tmp))
        with self.assertRaises(ProcessLookupError):
            os.kill(left, 0)


class CoreOnly(Loop, unittest.TestCase):
    LAYERS = {}


class OtherOwner(Loop, unittest.TestCase):
    LAYERS = {'personal': {'layer.json': OTHER_OWNER}}


class OtherRuntime(Loop, unittest.TestCase):
    LAYERS = {'runtime': {'impl.py': FILE_RUNTIME}}
    MOVER = 'child:docs'

    def deliver(self, idx):
        if not any('Red' in m for m in self.mail('s-docs')):
            self.coord('relay', str(idx), '--child', 'docs')
        text = '\n'.join(self.mail('s-docs'))
        self.assertIn('Red', text)
        # 担当へ届いた文にあるスクリプトと文書の道が、全部実在する
        paths = set(re.findall(r'(/[^\s`「」()（）<>"\']+/(?:scripts|references)/[\w.-]+)', text))
        self.assertTrue(paths, text)
        self.assertEqual([p for p in paths if not os.path.exists(p)], [])
        with open(os.path.join(self.dir, 'config.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['skill_dir'], SKILL)


if __name__ == '__main__':
    unittest.main()
