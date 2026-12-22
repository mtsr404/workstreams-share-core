"""動画を GIF にする (動画を流せない画面でも、図と同じ通り道で出す)。

ダッシュボードの /api/img・出す前の動画のチェック・外側のレイヤーのアダプター (スマホで見る等) が同じ変換を使う。
ffprobe・ffmpeg を、入っていれば使う任意のコマンドとして使う (場所は layers.tool で替えられ、無ければ PATH から探す)。
入っていなければ available() が False を返す。video_seconds は 0 を返し、to_gif は OSError を上げる (呼ぶ側はその変換とチェックをしない)。
"""
import os
import re
import shutil
import subprocess
import tempfile

import layers

VIDEO_FILE = re.compile(r'\.(mp4|webm|mov|m4v)$', re.I)  # 動画のファイル (チケットに添える・再生の形を確認する・GIF にする。全部ここで見分ける)
GIF_WIDTH, GIF_MAX_FRAMES, GIF_FPS_MAX, GIF_FPS_MIN = 480, 200, 8.0, 2.0  # 全編を GIF にする。長い動画ほどコマを落とす (大きさを抑える)
GIF_VERSION = 'gif-full-1'  # 動画を GIF にする作り方を変えたら上げる (作り直しの目印に使う)


def available():
    """ffprobe と ffmpeg がどちらも見つかるか (layers.tool の場所か PATH)"""
    return all(shutil.which(layers.tool(name)) for name in ('ffprobe', 'ffmpeg'))


def video_seconds(path):
    """動画の長さ (秒)。読めない・ffprobe が無ければ 0"""
    try:
        r = subprocess.run([layers.tool('ffprobe'), '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', path], capture_output=True, text=True)
    except OSError:
        return 0.0
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def gif_fps(seconds):
    """全編を GIF_MAX_FRAMES コマに収める 1 秒あたりのコマ数 (GIF_FPS_MIN〜GIF_FPS_MAX)。
    頭だけを切り出すと、長い動画では流れの後半が切れる"""
    if seconds <= 0:
        return GIF_FPS_MAX
    return round(max(GIF_FPS_MIN, min(GIF_FPS_MAX, GIF_MAX_FRAMES / seconds)), 2)


def to_gif(path, workdir=None):
    """動画を全編 GIF にする。幅 GIF_WIDTH、コマ数は長さで決める。workdir は作業の一時ファイルのフォルダ (無ければ OS の既定)"""
    fd, out = tempfile.mkstemp(suffix='.gif', dir=workdir)
    os.close(fd)
    try:
        fps = gif_fps(video_seconds(path))
        subprocess.run([layers.tool('ffmpeg'), '-y', '-v', 'error', '-i', path, '-vf',
                        f'fps={fps},scale={GIF_WIDTH}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=bayer',
                        '-loop', '0', out], capture_output=True, check=True)
        with open(out, 'rb') as f:
            return f.read()
    finally:
        os.unlink(out)
