"""kill の相手に、全員が使うアプリやほかの担当のプロセスが入るコマンドを止める判定 (coord_kill_guard) のテスト"""
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord_kill_guard as kill_guard  # noqa: E402
import coord_send_guard  # noqa: E402

PROCS = {
    100: '/Applications/Boxes.app/Contents/MacOS/boxes.backend services', 101: '/Applications/Tabs.app/Contents/MacOS/Tabs',
    200: 'python3 -m http.server 18765', 201: 'python3 -m http.server 8791', 202: 'bash ./bin/check.sh', 203: 'bash ./bin/check.sh', 204: 'node mock.mjs', 205: 'node other.mjs'}
BY_PORT = [
    'kill $(lsof -ti tcp:8919 -sTCP:LISTEN)', 'cd x\nkill $(lsof -ti tcp:8919 -sTCP:LISTEN); f=1', 'kill -9 `lsof -t -i:8919`',
    'lsof -ti tcp:8919 | xargs kill', "lsof -nP -iTCP:1 -sTCP:LISTEN | awk 'NR>1{print $2}' | xargs -r kill -9",
    'P=$(lsof -ti tcp:1); [ -n "$P" ] && kill $P', 'P=$(lsof -ti tcp:1); ps -o command= -p $P; kill $P',
    'for p in $(lsof -ti tcp:1); do kill $p; done', 'P=$(lsof -ti tcp:1); for p in ${=P}; do kill $p; done',
    'lsof -ti :1 | while read p; do kill $p; done', 'fuser -k 8919/tcp', 'P=$(lsof -ti tcp:1); [ -n "$P" ] && ps -o command= -p $P | tail -1 && kill $P',
    'bash -c "kill $(lsof -ti tcp:1)"', 'sudo kill -9 $(sudo lsof -t -i tcp:1)', 'for n in 1 2; do lsof -ti tcp:567$n -sTCP:LISTEN | xargs kill; done']
SHARED = ['pkill boxes', 'pkill -f boxes', 'pkill Tabs', 'killall Tabs', 'kill 100', 'kill -9 204 101', 'kill -TERM 100 2>/dev/null']
OTHER = ['pkill -f "http.server 8791"', 'pkill -f "bin/check.sh"', 'kill $(pgrep -f check.sh)', 'pgrep -f check.sh | xargs kill', 'pkill -9 -f other.mjs']
PASS = [
    'kill $!', 'python3 -m http.server 1 & S=$!; kill $S', 'kill $(cat srv.pid)', 'kill 200', 'kill 202', 'kill -0 100', 'pkill -f "http.server 18765"',
    'pkill -f mock.mjs', 'pkill -f "$NAME"', 'pkill -P 200', 'kill %1', 'lsof -nP -iTCP:8919 -sTCP:LISTEN',
    'P=$(lsof -ti tcp:1); ps -o command= -p $P | grep -q "server.py 1" && kill $P', 'P=$(lsof -ti tcp:1); case "$(ps -o command= -p $P)" in *me*) kill $P;; esac',
    'for p in $(lsof -ti tcp:1); do c=$(lsof -a -p $p -d cwd -Fn); case "$c" in *me*) kill $p;; esac; done',
    'for p in $(pgrep -f check.sh); do [ "$(lsof -a -p $p -d cwd -Fn)" = "n$PWD" ] && kill $p; done', 'lsof -a -c node -t -iTCP:1 | xargs kill',
    'git commit -m "kill \\$(lsof -ti tcp:1) を使わない"', "cat > n.md <<'E'\nkill $(lsof -ti tcp:1)\npkill Tabs\nE", 'grep -rn "pkill -f boxes" .',
    'ssh h "pkill -f bin/check.sh"', "ssh h 'cd x\nkill $(lsof -ti tcp:1)'", "ssh h bash -s <<'E'\nkill $(lsof -ti tcp:1)\nE",
    'box compose exec -T web pkill -f check.sh', 'box kill web', 'box exec web sh -c "kill $(lsof -ti tcp:1)"', './x --kill 100', 'skill 100', 'ls']


class KillGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)
        self.mine, self.theirs = (os.path.join(self.tmp, n) for n in ('mine', 'theirs'))
        for d in (self.mine, self.theirs):  # 分けた worktree の .git はファイル
            os.makedirs(os.path.join(d, 'sub'))
            open(os.path.join(d, '.git'), 'w').close()
        os.makedirs(os.path.join(self.mine, 'copy', '.git'))  # worktree の中の clone
        slug = re.sub(r'[^A-Za-z0-9]', '-', self.mine)
        self.cwd = {200: self.mine + '/sub', 201: self.theirs, 202: self.theirs, 203: self.mine + '/copy', 204: f'/tmp/agent/{slug}/s1/work', 205: '/tmp/agent/-other/s2'}
        fake = FakeLayers(machine={'layer.json': {'shared_process_patterns': [r'^/Applications/Boxes\.app/'], 'container_command_names': ['box']}},
                          runtime={'layer.json': {'shared_process_patterns': [r'^/Applications/Tabs\.app/']}},
                          agent={'layer.json': {'agent_temp_patterns': [r'/tmp/agent/([^/]+)/']}})
        fake.__enter__()
        self.addCleanup(fake.__exit__, None, None, None)

    def kind(self, command, procs=PROCS):
        hit = kill_guard.found(command, self.mine, procs, self.cwd.get)
        return hit and hit[0]

    def test_kinds(self):
        for want, commands in (('port', BY_PORT), ('shared', SHARED), ('other', OTHER), (None, PASS)):
            for c in commands:
                with self.subTest(c):
                    self.assertEqual(self.kind(c), want)

    def test_without_process_list_only_the_written_form_is_judged(self):
        self.assertEqual(self.kind(BY_PORT[0], {}), 'port')
        self.assertIsNone(self.kind(SHARED[0], {}))

    def test_unknown_owner_is_not_stopped(self):
        self.assertIsNone(kill_guard.found(OTHER[0], self.tmp, PROCS, self.cwd.get))  # 自分がどの作業フォルダか分からない
        self.assertIsNone(kill_guard.found(OTHER[0], self.mine, PROCS, lambda pid: None))

    def test_the_command_check_stops_and_records(self):
        coord = os.path.join(self.tmp, 'coord')
        os.makedirs(os.path.join(coord, 'dashboard'))
        with mock.patch.object(coord_send_guard.coord_roles, 'coord_dir_of', return_value=coord), \
                mock.patch.object(coord_send_guard.coord_roles, 'dashboard_targets', return_value=[]):
            out = coord_send_guard.before_run(BY_PORT[0], 's1', self.mine)
            self.assertIsNone(coord_send_guard.before_run('kill $!', 's1', self.mine))
        self.assertIn('ポート番号', out)
        self.assertIn('$!', out)
        with open(os.path.join(coord, 'dashboard', kill_guard.LOG), encoding='utf-8') as f:
            rows = [json.loads(line) for line in f]
        self.assertEqual([(r['kind'], r['session']) for r in rows], [('port', 's1')])


if __name__ == '__main__':
    unittest.main()
