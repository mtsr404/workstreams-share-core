"""ダッシュボードの上のバーに小さく出す、CI の費用 (日ごとの額・今の合計・月末の見込み・上限・前の月の合計)。

- どの組織の費用を出すかはレイヤーの値 ci_cost。無ければ何も取らず、画面にも出さない
- 額と上限はコードホストのアダプター (codehost.ci_cost・codehost.ci_budget) から、監視が 1 時間に 1 回だけ別のスレッドで取り、dashboard/ci-cost.json に置く。
  画面はこのファイルだけを読む (画面を開くたびに API を呼ばない)。取れなければ前に取れた物を残し、取れた時刻を画面に出す
- 日と月は、コードホストが額を数える世界標準時で切る
"""
import calendar
import datetime
import math
import os
import threading
import time

import codehost
import layers
from coord_common import DASH, read_json, write_json_atomic

FILE = 'ci-cost.json'  # {tried_s, got_s, days: {日: 額}, prev: {日: 額}, month: 'YYYY-MM', limit}
POLL_S = 3600
STALE_S = 2 * POLL_S + 600  # これより古ければ、取れた時刻を画面に出す
AVERAGE_DAYS = 7
_RUNNING = threading.Lock()


def _path():
    return os.path.join(DASH, FILE)


def _utc(now_s):
    return datetime.datetime.fromtimestamp(now_s, datetime.timezone.utc).date()


def _before(first):
    """月の初めの日 first の、前の月の終わりの日"""
    return first - datetime.timedelta(days=1)


def fetch(now_s, owner):
    """今の月と前の月の日ごとの額と、上限。どれかの額が読めなければ None (上限だけ読めないときは limit が None)"""
    today = _utc(now_s)
    last = _before(today.replace(day=1))
    days, prev = codehost.ci_cost(owner, today.year, today.month), codehost.ci_cost(owner, last.year, last.month)
    if days is None or prev is None:
        return None
    return {'month': today.strftime('%Y-%m'), 'days': days, 'prev': prev, 'limit': codehost.ci_budget(owner)}


def refresh(now_s=None):
    """費用を取り直してファイルに置く。読めなければ前の額を残し、試した時刻だけを書く"""
    now_s = time.time() if now_s is None else now_s
    old, owner = read_json(_path(), {}), (layers.value('ci_cost') or {}).get('owner')
    got = fetch(now_s, owner) if owner else None
    if got and got['limit'] is None and old.get('limit') is not None:
        got['limit'] = old['limit']
    write_json_atomic(_path(), {**old, **({**got, 'got_s': now_s} if got else {}), 'tried_s': now_s})


def refresh_due(now_s=None, start=None):
    """監視が 1 周ごとに呼ぶ。前に試してから 1 時間たっていれば、別のスレッドで取り直す (監視は待たない)。始めたら True"""
    now_s = time.time() if now_s is None else now_s
    if not (layers.value('ci_cost') or {}).get('owner') or now_s - (read_json(_path(), {}).get('tried_s') or 0) < POLL_S:
        return False
    if not _RUNNING.acquire(blocking=False):
        return False

    def run():
        try:
            refresh(now_s)
        except Exception as e:  # noqa: BLE001  取れなくても監視は続ける
            print('ci cost error', e, flush=True)
        finally:
            _RUNNING.release()
    (start or (lambda fn: threading.Thread(target=fn, daemon=True).start()))(run)
    return True


def outlook(days, prev, limit, today):
    """今の合計・直近 7 日の平均・月末の見込み・上限に達する日 (この月に達しなければ None)。
    今日の額は反映が遅れるので、平均から外す。見込みは 今の合計 + 平均 × 明日から月末までの日数"""
    total = sum(days.values())
    past = [today - datetime.timedelta(days=n) for n in range(1, AVERAGE_DAYS + 1)]
    average = sum({**prev, **days}.get(d.isoformat(), 0) for d in past) / AVERAGE_DAYS
    left = calendar.monthrange(today.year, today.month)[1] - today.day
    forecast, reach = total + average * left, None
    if limit is not None and total >= limit:
        reach = today
    elif limit is not None and forecast > limit:
        reach = today + datetime.timedelta(days=math.ceil((limit - total) / average))
    return {'total': total, 'average': average, 'left': left, 'forecast': forecast, 'reach': reach}


def view(now_s=None):
    """画面に渡す形 (文は出来上がった物)。値 ci_cost が無い・まだ 1 回も取れていなければ None。
    月が替わった直後で新しい月をまだ取れていなければ、取れた月の終わりの日で計算する"""
    now_s = time.time() if now_s is None else now_s
    value, d = layers.value('ci_cost') or {}, read_json(_path(), {})
    if not value.get('owner') or not d.get('got_s'):
        return None
    rate, unit = value.get('rate') or 1, value.get('unit') or ''
    step = value.get('round') or 1

    def money(amount):
        return f'{int(amount * rate / step + 0.5) * step:,}{unit}'
    today = _utc(d['got_s'])  # 額を取った日。取れない日が続いても、額の無い日を 0 と数えない
    days, prev, limit = d.get('days') or {}, d.get('prev') or {}, d.get('limit')
    o = outlook(days, prev, limit, today)
    end = calendar.monthrange(today.year, today.month)[1]
    dates = [today.replace(day=n) for n in range(1, end + 1)]
    before, prev_total = _before(today.replace(day=1)), sum(prev.values())
    change = round((o['forecast'] / prev_total - 1) * 100) if prev_total else None
    got = time.strftime('%-m/%-d %H:%M', time.localtime(d['got_s']))
    lines = [f"{value.get('name') or 'CI'} の費用 ({today.month} 月)",
             f"今の合計 {money(o['total'])}",
             f"月末の見込み {money(o['forecast'])} = 今の合計 {money(o['total'])} + 直近 {AVERAGE_DAYS} 日の平均 {money(o['average'])} × 残り {o['left']} 日",
             '今日の分は反映が遅れるので、平均に入れない'] + (
            [f'上限 {money(limit)}' + (f" (この平均のままなら {o['reach'].month}/{o['reach'].day} に達する)" if o['reach'] else '')] if limit is not None else ['上限は読めない']) + [
            f'{before.month} 月の合計 {money(prev_total)}' + (f' (月末の見込みは {abs(change)}% {"多い" if change > 0 else "少ない"})' if change else ''),
            f"{'1 ドル ' + str(rate) + unit + 'で換算。' if value.get('show_rate') else ''}額は {step:,}{unit}に丸めて出す。日は世界標準時で区切る。{got} に取得 (1 時間ごと)"]
    return {'label': value.get('label') or 'CI', 'title': '\n'.join(lines),
            'days': [{'amount': days.get(x.isoformat(), 0), 'text': f'{x.month}/{x.day} {money(days.get(x.isoformat(), 0))}', 'today': x == today, 'future': x > today} for x in dates],
            'total': money(o['total']), 'forecast': money(o['forecast']), 'limit': money(limit) if limit is not None else '',
            'over': bool(o['reach']), 'reach': f"{o['reach'].month}/{o['reach'].day}" if o['reach'] else '',
            'prev_label': f'{before.month}月', 'prev': money(prev_total), 'change': f"{abs(change)}%{'増' if change > 0 else '減'}" if change else '',
            'stale': f'{got} の額' if now_s - d['got_s'] > STALE_S else ''}
