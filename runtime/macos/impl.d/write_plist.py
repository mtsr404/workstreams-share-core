"""impl.sh の write_plist が呼ぶ: launchd の plist を書く。

  python3 write_plist.py <plist の道> <ラベル> <cwd> <記録> <python> <セッションの環境変数=値> <PATH> <HOME> <スクリプト> [引数...]

シェルのヒアドキュメントで渡さない: macOS の bash 3.2 はヒアドキュメントの一時ファイルを TMPDIR でなく /tmp に作り、
書ける所を限った囲いの中で落ちる。
"""
import plistlib
import shlex
import sys


def main(path, label, cwd, log, py, session_env, pth, home, *args):
    cmd = (f"cd {shlex.quote(cwd)} && exec /usr/bin/env COORD_SERVICE_LABEL={shlex.quote(label)} {shlex.quote(session_env)} "
           f"PATH={shlex.quote(pth)} HOME={shlex.quote(home)} {shlex.quote(py)} " + ' '.join(shlex.quote(a) for a in args))
    with open(path, 'wb') as f:
        plistlib.dump({'Label': label, 'ProgramArguments': ['/bin/sh', '-c', cmd], 'RunAtLoad': True, 'KeepAlive': True,
                       'StandardOutPath': log, 'StandardErrorPath': log, 'ProcessType': 'Interactive'}, f)


if __name__ == '__main__':
    main(*sys.argv[1:])
