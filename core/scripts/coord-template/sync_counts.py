"""数えるだけの重い手順を、監視 (sync_live) とは別のプロセスで流す。

監視の 1 周は、本人のコメントの渡しと通知を順に送る。記録を全部読み直して数える手順をその中で流すと、数えている間は何も届かない。
- 監視は Counter.tick で、COUNTS_EVERY_S ごとにこのファイルを 1 回分だけ起動し、終わりを待たない。前の 1 回が終わっていなければ起動しない
- 見つけた通知は送り箱 (counts-outbox.json) に置く。送るのは監視 (notify_due) で、次の周に取り出す
- 前に数えた時刻と通知した物は counts-notified.json に残す。監視の due-notified.json とは分ける (2 つのプロセスが同じファイルを書き戻し合わない)
- 流すのは: 本人の言葉を集める・要求の抜けと止まりを数える・PR が入ったタスクを閉じる・レイヤーの監視の手順のうち属性 apart が真の物
- 手順ごとの秒は counts-run.json に残し、SLOW_S を超えた手順は sync_live.log にも書く
"""
import fcntl
import os
import subprocess
import sys
import time

COUNTS_EVERY_S = 120
COUNTS_STUCK_S = 20 * 60  # これを超えても終わらない 1 回は止めて、次の回に流し直す
SLOW_S = 10
OUTBOX = 'counts-outbox.json'
NOTIFIED = 'counts-notified.json'
RUN = 'counts-run.json'
# 監視の due-notified.json から引き継ぐ欄 (最初の 1 回だけ。引き継がないと、通知済みの物をもう一度全部通知する)
CARRIED = ('words_s', 'request_s', 'request_gaps', 'request_gaps_s', 'request_unsorted', 'request_unsorted_s', 'request_stalled', 'request_stalled_s',
           'request_waits', 'request_stall_n', 'request_stall_task')


class Counter:
    """監視の側: 数えるプロセスを起動し、戻らなければ止める"""

    def __init__(self, popen=subprocess.Popen):
        self.popen, self.proc, self.started = popen, None, 0

    def tick(self, now_s, notify=None):
        """起動したら True。終わりは待たない"""
        if self.proc is not None and self.proc.poll() is None:
            if now_s - self.started >= COUNTS_STUCK_S:
                self.proc.kill()
                self.proc.wait(timeout=10)
                self.proc = None
                if notify:
                    notify('COUNTS-STUCK', f'数えるだけの手順 (sync_counts.py) が {COUNTS_STUCK_S // 60} 分で終わらず止めた。次の回に流し直す。'
                                           '本人のコメントの渡しと通知は止まっていない。どの手順かは dashboard/counts-run.json の now')
            return False
        if now_s - self.started < COUNTS_EVERY_S:
            return False
        self.started = now_s
        self.proc = self.popen([sys.executable, os.path.abspath(__file__)], cwd=os.path.dirname(os.path.abspath(__file__)))
        return True


def post(dash, notices):
    """通知 [(件名, 本文)] を送り箱に足す"""
    import coord_common
    if not notices:
        return
    path = os.path.join(dash, OUTBOX)
    with coord_common.file_lock(path):
        coord_common.write_json_atomic(path, (coord_common.read_json(path, []) or []) + [[subject, body, None] for subject, body in notices])


def take(dash):
    """監視の側: 送り箱の通知 [(件名, 本文)] を取り出して空にする"""
    import coord_waits
    path = os.path.join(dash, OUTBOX)
    return [(subject, body) for subject, body, _ in coord_waits.take_outbox(path)] if os.path.exists(path) else []


def steps(notified, now_s, put):
    """流す手順 [(名前, 引数なしの関数)]。put(件名, 本文) で通知を送り箱に置く"""
    import sync_live
    import sync_notices
    import sync_watches

    def requests():
        for subject, body in sync_notices.request_notifications(notified, now_s):
            put(subject, body)

    def pr_rows():
        sync_watches.PR_ROWS_SEEN['at'] = notified.get('pr_rows_s', 0)
        sync_watches.close_merged_pr_rows(now_s, notify=put)
        notified['pr_rows_s'] = sync_watches.PR_ROWS_SEEN['at']
    return [('collect_owner_words', lambda: sync_notices.collect_owner_words(notified, now_s)),
            ('request_notifications', requests),
            ('close_merged_pr_rows', pr_rows)] + [(getattr(fn, '__name__', str(fn)), fn) for fn in sync_live.layer_steps(apart=True)]


def run_once(dash, now_s=None, make_steps=steps):
    """1 回分を流す。手順ごとの秒 {名前: 秒} を返す。前の 1 回がまだ動いていれば何もせず None"""
    import coord_common
    now_s = time.time() if now_s is None else now_s
    with open(os.path.join(dash, 'counts.lock'), 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return None
        path, run_path = os.path.join(dash, NOTIFIED), os.path.join(dash, RUN)
        notified = coord_common.read_json(path, None)
        if notified is None:
            before = coord_common.read_json(os.path.join(dash, 'due-notified.json'), {}) or {}
            notified = {k: before[k] for k in CARRIED if k in before}
        started, took = time.time(), {}
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(started))
        for name, fn in make_steps(notified, now_s, lambda subject, body: post(dash, [(subject, body)]) or True):
            coord_common.write_json_atomic(run_path, {'at': at, 'now': name, 'steps': took})
            t = time.time()
            try:
                fn()
            except Exception as e:  # noqa: BLE001  1 つが落ちても残りを数える
                print('counts step error', name, repr(e)[:300], flush=True)
            took[name] = round(time.time() - t, 1)
            coord_common.write_json_atomic(path, notified)
        total = round(time.time() - started, 1)
        coord_common.write_json_atomic(run_path, {'at': at, 'now': None, 'steps': took, 'total': total})
        slow = {n: s for n, s in took.items() if s > SLOW_S}
        if slow:
            print(f'{at} 数えるだけの手順 (別のプロセス) {total:.0f} 秒: ' + '・'.join(f'{n} {s:.0f} 秒' for n, s in sorted(slow.items(), key=lambda x: -x[1])), flush=True)
        return took


if __name__ == '__main__':
    os.environ['COORD_AUTO_SEND'] = '1'
    os.nice(5)  # 監視と担当の作業を先に通す
    from coord_common import DASH
    run_once(DASH)
