"""閉じる担当のチケットが開くファイルの記録。

担当の worktree を後で消すと、一覧のチケット (閉じた物も) の開く先・図・動画が開けなくなる。作業メモの場所は
バージョン管理の外なので、消した後に取り戻せない。そこで担当を閉じるとき (child archive) に、その担当のチケットが
指すファイルを、入っているフォルダごと窓口のフォルダの kept/ へコピーしておく (HTML が隣の絵や動画を読むため)。
定期チェック (patrol) は、チケットが指すファイルが無く記録があれば、元の場所へ戻す。止めずに流れで直す。
"""
import json
import os
import re
import shutil

KEPT_DIR = 'kept'
MAX_DIR_BYTES = 300 * 1024 * 1024  # 1 フォルダの上限。大きなフォルダ (依存の場所など) は写さず、ファイルだけコピーする
ABS_PATH = re.compile(r'(?:file://)?(/(?:[^\s"\'#?)\]\\<>`、。]+))')


def item_paths(item):
    """チケットが指す絶対パス (開く先・図・動画・添付・証拠・本文の中の道)。ファイルかどうかは問わない"""
    out = []
    for key in ('open', 'images', 'videos', 'attachments', 'evidence', 'acts'):
        for e in item.get(key) or []:
            p = e.get('path') if isinstance(e, dict) else e
            if isinstance(p, str) and p.startswith('/'):
                out.append(p)
    for m in ABS_PATH.finditer(json.dumps(item, ensure_ascii=False)):
        out.append(m.group(1).rstrip('.,'))
    return list(dict.fromkeys(p for p in out if len(p.strip('/').split('/')) >= 3))


def child_items(state, child):
    """その担当のチケット (開いた・閉じた・待ち・下書き)。担当は child の欄、古いチケットは task の欄"""
    parts = ('questions', 'todo', 'todo_waiting', 'todo_drafts')
    return [i for p in parts for i in state.get(p) or [] if isinstance(i, dict) and str(i.get('child') or i.get('task')) == child]


def kept_path(coord_dir, path):
    return os.path.join(coord_dir, KEPT_DIR, path.lstrip('/'))


def _dir_bytes(d, limit):
    total = 0
    for root, _dirs, files in os.walk(d):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            if total > limit:
                return total
    return total


def keep_child_files(state, child, coord_dir):
    """閉じる担当のチケットが指すファイルを kept/ へコピーする。コピーしたフォルダ・ファイルの数を返す"""
    coord_real = os.path.realpath(coord_dir)
    done_dirs, files = set(), 0
    for p in {p for i in child_items(state, child) for p in item_paths(i)}:
        if not os.path.isfile(p):
            continue
        if os.path.commonpath([os.path.realpath(p), coord_real]) == coord_real:
            continue  # 窓口のフォルダの中は消えない
        d = os.path.dirname(p)
        if d in done_dirs:
            continue
        try:
            if _dir_bytes(d, MAX_DIR_BYTES) <= MAX_DIR_BYTES:
                shutil.copytree(d, kept_path(coord_dir, d), dirs_exist_ok=True, symlinks=True)
                done_dirs.add(d)
            else:
                os.makedirs(os.path.dirname(kept_path(coord_dir, p)), exist_ok=True)
                shutil.copy2(p, kept_path(coord_dir, p))
            files += 1
        except OSError:
            continue
    return len(done_dirs), files


def restore_missing(state, coord_dir):
    """チケットが指すファイルが無く、記録があるものを元の場所へ戻す。戻したパスの一覧"""
    restored = []
    items = [i for p in ('questions', 'todo', 'todo_waiting', 'todo_drafts') for i in state.get(p) or [] if isinstance(i, dict)]
    for p in dict.fromkeys(p for i in items for p in item_paths(i)):
        if os.path.exists(p):
            continue
        src = kept_path(coord_dir, p)
        if not os.path.isfile(src):
            continue
        d = os.path.dirname(p)
        try:
            shutil.copytree(os.path.dirname(src), d, dirs_exist_ok=True, symlinks=True)
            restored.append(p)
        except OSError:
            continue
    return restored
