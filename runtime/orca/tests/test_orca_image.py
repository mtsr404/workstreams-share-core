"""orca_image.py のテスト: 画像を出すアプリとの受け答え。swift のアプリの代わりに、同じ形で答える小さなスクリプトを使う"""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', 'scripts', 'coord-template'))
import layers  # noqa: E402

oi = layers.module('runtime', 'orca_image')

FAKE = '''#!%s
import json, sys, time
print(json.dumps({'up': True}), flush=True)
for line in sys.stdin:
    d = json.loads(line)
    if 'cancel' in d:
        open(sys.argv[0] + '.cancel', 'w').write(str(d['cancel'])); continue
    cap = d['frames'][0]['caption']
    if cap == 'slow': continue
    if cap == 'die': sys.exit(1)
    if cap == 'notes':
        print(json.dumps({'id': d['id'], 'shown': True}), flush=True)
        print(json.dumps({'notes': {'id': d['id'], 'item': d['item'], 'png': d['save'] + '/x.png', 'caption': '図 1', 'notes': [{'n': 1, 'text': 'ここ\\n直す'}, {'n': 2, 'text': '色'}]}}), flush=True)
        print(json.dumps({'closed': 'user'}), flush=True); continue
    print(json.dumps({'closed': 'user'}), flush=True)
    print(json.dumps({'id': d['id'], 'shown': True} if cap != 'bad' else {'id': d['id'], 'error': 'x'}), flush=True)
''' % sys.executable


def frame(caption):
    return [{'src': '/api/img?path=/a.png', 'caption': caption}]


class OrcaImageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'app')
        with open(self.path, 'w') as f:
            f.write(FAKE)
        os.chmod(self.path, 0o755)
        self.o = oi.OrcaImage(self.path, wait_s=3)
        self.addCleanup(self.stop)

    def stop(self):
        if self.o.proc:
            self.o.proc.kill()
            self.o.proc.wait()
            for f in (self.o.proc.stdin, self.o.proc.stdout):
                try:
                    f.close()
                except OSError:
                    pass

    def test_shown_and_failed(self):
        self.assertTrue(self.o.start())
        self.assertTrue(self.o.show('http://x', frame('ok'), 0))
        self.assertFalse(self.o.show('http://x', frame('bad'), 0))
        self.assertTrue(self.o.show('http://x', frame('ok'), 0))

    def test_late_answer_is_cancelled(self):
        self.o.start()
        self.o.show('http://x', frame('ok'), 0)
        self.o.wait_s = 0.3
        self.assertFalse(self.o.show('http://x', frame('slow'), 0))
        for _ in range(50):
            if os.path.exists(self.path + '.cancel'):
                break
            time.sleep(0.05)
        self.assertTrue(os.path.exists(self.path + '.cancel'))

    def test_dead_app_falls_back_and_is_not_started_again_at_once(self):
        self.o.start()
        first = self.o.proc
        self.assertFalse(self.o.show('http://x', frame('die'), 0))
        first.wait(5)
        self.assertFalse(self.o.show('http://x', frame('ok'), 0))
        self.assertIs(self.o.proc, first)
        self.o.started = 0
        self.assertFalse(self.o.show('http://x', frame('ok'), 0))  # 落ちた次の 1 回は出せない
        self.assertTrue(self.o.show('http://x', frame('ok'), 0))

    def test_source_is_beside_the_module(self):
        # 組み立てたフォルダで、動くファイルの隣にアプリの元がある (無いと組み立てられない)
        self.assertEqual([f for f in ('main.swift', 'Info.plist') if not os.path.exists(os.path.join(oi.DIR, f))], [])

    def test_start_twice_keeps_one(self):
        self.o.start()
        p = self.o.proc
        self.o.start()
        self.assertIs(self.o.proc, p)

    def test_no_app(self):
        o = oi.OrcaImage('/nonexistent/app')
        self.assertFalse(o.start())
        self.assertFalse(o.show('http://x', frame('ok'), 0))

    def test_app_ends_when_server_is_killed(self):
        code = ("import sys, time; sys.path.insert(0, %r)\nimport orca_image as oi\no = oi.OrcaImage(%r); o.start(); print(o.proc.pid, flush=True); time.sleep(60)"
                % (os.path.dirname(oi.__file__), self.path))
        s = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True)
        pid = int(s.stdout.readline())
        s.send_signal(signal.SIGKILL)
        s.wait()
        s.stdout.close()
        for _ in range(100):
            if subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()[:1] in ('', 'Z'):
                return
            time.sleep(0.05)
        self.fail('親が終わったのに動いている')

    def test_notes_go_to_the_item_comment(self):
        # ウィンドウで付けた注釈は、ウィンドウを閉じるとチケットの id と文で返る (ページがコメント欄に足す)
        o = oi.OrcaImage(self.path, wait_s=3)
        self.addCleanup(lambda: (o.proc.kill(), o.proc.wait()))
        o.start()
        self.assertTrue(o.show('http://x', frame('notes'), 0, 'item-1', '/d/zoom-notes'))
        for _ in range(100):
            if o.notes:
                break
            time.sleep(0.02)
        time.sleep(0.1)
        got = o.take_notes()
        self.assertFalse(got['open'])
        self.assertEqual([n['item'] for n in got['notes']], ['item-1'])
        self.assertEqual(got['notes'][0]['text'], '図「図 1」の注釈 (書き込みを入れた画像: /d/zoom-notes/x.png)\n1. ここ 直す\n2. 色')
        self.assertEqual(o.take_notes()['notes'], [])


if __name__ == '__main__':
    unittest.main()
