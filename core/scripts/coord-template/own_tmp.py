"""テストの一時フォルダを、プロセスごとの 1 つ (ws-tmp-<pid>-…) にまとめて、終わりに消す。
作る所ごとに消す処理を書く形だと、書き忘れた 1 か所から何千個も残る。強制終了では終わりの処理が動かないので、
次に作るときに、作ったプロセスがもう居ない物を消す。シェルのスクリプトは同じ名前と決まりの scripts/owned-tmp.sh を使う"""
import atexit
import os
import re
import shutil
import tempfile
import time

NAME = re.compile(r'ws-tmp-(\d+)-')
KEEP = '.keep'  # 落ちた回の記録を残すフォルダに置く。KEEP_DAYS を過ぎたら消す
KEEP_DAYS = 2
_made = {}


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # ほかの利用者のプロセス
        pass
    return True


def sweep(parent):
    """parent の中の、作ったプロセスがもう居ない ws-tmp-… を消す。ほかの名前の物には触らない"""
    with os.scandir(parent) as entries:
        found = [(e.path, NAME.match(e.name)) for e in entries if NAME.match(e.name) and e.is_dir(follow_symlinks=False)]
    for path, m in found:
        try:
            if time.time() - os.lstat(os.path.join(path, KEEP)).st_mtime < KEEP_DAYS * 86400:
                continue
        except OSError:
            pass
        if not alive(int(m.group(1))):
            shutil.rmtree(path, True)


def make():
    """前の残りを片付けて、このプロセスのフォルダを作る。終わりに消える"""
    parent, pid = tempfile.gettempdir(), os.getpid()
    sweep(parent)
    path = tempfile.mkdtemp(prefix=f'ws-tmp-{pid}-', dir=parent)

    def clean():
        if os.getpid() == pid:  # fork で分かれたプロセスが、元のプロセスのフォルダを消さない
            shutil.rmtree(path, True)
    atexit.register(clean)
    return path


def start():
    """この後にこのプロセスと、ここから起動したプロセスが作る一時フォルダを、全部そのフォルダの中にする (何度呼んでも 1 回だけ)"""
    if not _made:
        _made['path'] = tempfile.tempdir = os.environ['TMPDIR'] = make()
    return _made['path']
