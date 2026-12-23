"""一覧のチケットの「開く」(open) の先の記録。ダッシュボード (server.py の /api/open) が、本人が押した結果を残して読む。"""
import json
import os

from coord_common import read_jsonl

OPEN_LOG = 'open-log.jsonl'
OPEN_LOG_TAIL_BYTES = 512 * 1024  # 1 回の押下で 300 字ほど。数千回分を読めば足りる (記録は伸び続けるので全部は読まない)
REFUSED_CODES = (403,)  # 一覧に載っていない先 (古い画面から押した) は、開く先の失敗でない


def target_of(o):
    """開く先。古いチケットは url の欄に書いたものがある"""
    return str(o.get('path') or o.get('url') or '').strip()


def looks_like_disk_path(target):
    """ホームのフォルダ (/<ホームの親>/…) のように、先頭の段階がディスクにある道か (無いのは、 worktree の中の画面の道 /<画面>/… のようなもの)"""
    first = target.strip('/').split('/', 1)[0]
    return bool(first) and os.path.isdir('/' + first)


def record_open(dash, row):
    with open(os.path.join(dash, OPEN_LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')


def read_open_log(dash, tail_bytes=OPEN_LOG_TAIL_BYTES):
    return [r for r in read_jsonl(os.path.join(dash, OPEN_LOG), tail_bytes) if r.get('path') and isinstance(r.get('t'), (int, float))]


def open_key(path, worktree):
    """記録のキー。 worktree の中の画面の道 (/<画面>/…。ローカルで動かす画面の URL の道) は worktree ごとに別の先。ファイルの絶対パスと URL は先だけで決まる"""
    if path.startswith(('http://', 'https://')) or os.path.isabs(path) and looks_like_disk_path(path):
        return path
    return f'{worktree or ""}::{path}'


def lost_streak(rows):
    """同じ開く先の記録 (古い順) の終わりに、開いた後にタブが無くなった回 (lost) が何回続いているか"""
    n = 0
    for r in reversed(rows):
        if not r.get('lost'):
            break
        n += 1
    return n


# 動画を本人の画面で流せなかった記録の種類 (how) と、窓口への通知の頭の文。ダッシュボードの /api/media-error が残し、チケットの動画のチェックが読む
VIDEO_FAILURE_KINDS = {'phone-video': '本人のスマホのアプリで一覧の動画を流せなかった',
                       'relay-video': 'スマホへの中継に動画を置けなかった (スマホには GIF だけが出る)'}


def file_print(path):
    """動画の指紋 (大きさと更新時刻)。作り直したかを見分ける。無ければ None"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return f'{st.st_size}:{st.st_mtime_ns}'


def video_failures(dash, tail_bytes=OPEN_LOG_TAIL_BYTES):
    """動画を流せなかった記録 {道: 最後の行}。その後に作り直した (指紋が変わった) 動画は外す"""
    out = {}
    for r in read_open_log(dash, tail_bytes):
        if r.get('how') in VIDEO_FAILURE_KINDS and not r.get('ok'):
            out[r['path']] = r
    return {p: r for p, r in out.items() if r.get('file') and r.get('file') == file_print(p)}
