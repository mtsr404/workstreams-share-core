"""ダッシュボードの画像を、Orca のウィンドウいっぱいに Orca のセッションの画像と同じ見た目で出す補助のアプリ (image_window.d/main.swift。macOS) を、
ダッシュボードのサーバーの子として待たせる (インターフェース runtime.show_images)。ページの全画面は Mac の全画面になり、Orca の画像の表示を外から呼ぶエントリーポイントも無いので、
Orca のウィンドウに重なるウィンドウを出す。アプリは標準入力が閉じる (サーバーが終わる) と終わる。アプリが無い・死んでいるときは、ページが自分の中で広げる。
組み立て: python3 orca_image.py build"""
import json
import os
import queue
import subprocess
import sys
import threading
import time

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'image_window.d')
APP = os.path.join(DIR, 'orca-image')
WAIT_S = 1.5      # これより待たせるなら、タブの中で広げる
RESTART_S = 30    # 落ち続けるアプリを、続けて再開させない


def notes_text(n):
    """アプリが閉じたときに返した注釈を、チケットのコメント欄に足す文にする (Orca のセッションの画像の「閉じるとメッセージに足す」と同じ)"""
    head = f"図「{n.get('caption') or ''}」の注釈" + (f" (書き込みを入れた画像: {n['png']})" if n.get('png') else '')
    return head + '\n' + '\n'.join(f"{r.get('n')}. {' '.join(str(r.get('text') or '').split())}" for r in n.get('notes') or [])


def build():
    """swiftc で組み立て、置き換える。動いているアプリは次の起動から新しくなる"""
    tmp = APP + '.new'
    subprocess.run(['swiftc', '-O', os.path.join(DIR, 'main.swift'), '-o', tmp, '-Xlinker', '-sectcreate', '-Xlinker', '__TEXT', '-Xlinker', '__info_plist',
                    '-Xlinker', os.path.join(DIR, 'Info.plist')], check=True)
    os.replace(tmp, APP)


class OrcaImage:
    def __init__(self, app=APP, wait_s=WAIT_S):
        self.app, self.wait_s = app, wait_s
        self.proc, self.started, self.id = None, 0.0, 0
        self.notes, self.showing = [], False  # 閉じたときに返った注釈 (ページが取りに来る)・今出ているか
        self.lock = threading.Lock()

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        """待たせる (いれば何もしない)。組み立てた物が無い・落ちたばかりなら False"""
        if self.alive():
            return True
        if not os.access(self.app, os.X_OK) or time.time() - self.started < RESTART_S:
            return False
        self.started = time.time()
        for f in (self.proc.stdin, self.proc.stdout) if self.proc else ():  # 死んだアプリの入出力を閉じる
            try:
                f.close()
            except OSError:
                pass
        try:
            self.proc = subprocess.Popen([self.app], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            return False
        self.said = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.said), daemon=True).start()
        return True

    def _read(self, proc, said):
        for line in proc.stdout:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d.get('notes'), dict):
                self.notes.append({**d['notes'], 'text': notes_text(d['notes'])})
            elif 'closed' in d:
                self.showing = False
            elif 'id' in d:  # 出した・出せないの返事。出ているかはアプリの言った順で決める (閉じた通知と入れ替わらない)
                self.showing = bool(d.get('shown'))
                said.put(d)
        self.showing = False
        proc.wait()

    def take_notes(self):
        """閉じたときに返った注釈を渡して消す。今出ているかも返す (ページは閉じるまで取りに来る)"""
        out, self.notes = self.notes, []
        return {'open': self.showing and self.alive(), 'notes': out}

    def show(self, base, frames, at, item='', save_dir=''):
        """出せたら True。出せない・間に合わないなら False (ページがタブの中で広げる)。
        item は注釈の送信先のチケットの id (空ならアプリが注釈のボタンを出さない)、save_dir は書き込みを入れた画像を置く場所"""
        with self.lock:
            if not self.alive():
                self.start()  # 起きるのを待たせず、今回はタブの中で出す
                return False
            self.id += 1
            try:
                self._write({'id': self.id, 'base': base, 'frames': frames, 'at': at, 'item': item, 'save': save_dir})
                end = time.time() + self.wait_s
                while True:
                    d = self.said.get(timeout=max(0.01, end - time.time()))
                    if d.get('id') == self.id:
                        return bool(d.get('shown'))
            except queue.Empty:
                try:
                    self._write({'cancel': self.id})
                except OSError:
                    pass
            except OSError:
                pass
            return False

    def _write(self, d):
        self.proc.stdin.write(json.dumps(d, ensure_ascii=False) + '\n')
        self.proc.stdin.flush()


if __name__ == '__main__':
    if sys.argv[1:] != ['build']:
        sys.exit('python3 orca_image.py build')
    build()
