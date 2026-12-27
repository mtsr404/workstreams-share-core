# 夜の整理: 持ち主が寝ている間に、作業の記録や依存関係を整理する (眠っている間に記憶を整理するのと同じ考え)。
# 毎晩、夜の整理の時刻 (night_at) に sync_live が coord.py night run を流し、
#   1. 済んだものを片付ける (記録を取ってから。閉じた担当のカード・届かない決まり・閉じた質問の重い欄)
#   4. 寝ている担当のコンテナを止める (coord-resources reclaim。止めるだけで消さない。PC のアダプターがコンテナを使わなければ流さない)
# を機械で行い、読んで判断する 2 (拾い漏れと古いタスク) と 3 (依存をつなぐ) を作業の記録の担当へ送る。
# 担当は済んだら coord.py night record で結果を残す。朝の時刻 (report_at) に sync_live が結果のチケットを窓口へ渡す (夜は窓口を再開させない)
import glob
import os
import shutil
import time

import layers
import machine
import coord_chat_flags
import coord_closed
import runtime
import coord_common
from coord_common import CLOSED_STAGES, DASH, HEAVY_ITEM_KEYS, read_json, spaced, transcript_paths, work_stages, write_json_atomic

NIGHT_DIR = os.path.join(DASH, 'night')
DETAIL_FILE = 'questions-detail.jsonl'
KEEP_BACKUPS = 7
# 閉じた質問の重い欄は、最後に触ってから SLIM_AFTER_DAYS 日を過ぎたものから移す。
# 監査役の読み直し (coldread の時刻) と担当の質問の突き合わせ (from_child) は直近のチケットしか見ないので、古い質問から外してよい
SLIM_AFTER_DAYS = 3
STALE_ROW_DAYS = 7
OPEN_PARTS = ('todo', 'todo_waiting', 'todo_drafts')


# 夜の整理の時刻と朝に結果を渡す時刻 (HH:MM) は持ち主の予定なのでレイヤーの値 (使う時に読む)。config の night_tidy_at・night_report_at で窓口ごとにも変えられる。
# どこにも無ければ一般の既定 (夜中の 3 時に流し、朝 9 時に渡し、朝 6 時を過ぎたら流さない)。既定は時 (0〜23) で持ち、HH:MM にして返す
def _at(key, hour):
    return layers.value(key) or f'{hour:02d}:00'


def night_at():
    """夜の整理を流す時刻 (値 night_tidy_at)"""
    return _at('night_tidy_at', 3)


def report_at():
    """夜の整理の結果を朝に窓口へ渡す時刻 (値 night_report_at)"""
    return _at('night_report_at', 9)


def night_until():
    """これを過ぎて始まっていなければ、その夜の分は流さない (朝の作業と重ねない。値 night_until)"""
    return _at('night_until', 6)


def night_day(now_tm):
    """夜の回の日付 (日付が変わってから始まる回はその日の日付)"""
    return time.strftime('%Y-%m-%d', now_tm)


def report_path(day, base=None):
    return os.path.join(base or NIGHT_DIR, f'{day}.json')


def read_report(day, base=None):
    return read_json(report_path(day, base), {}) or {}


def write_report(day, report, base=None):
    os.makedirs(base or NIGHT_DIR, exist_ok=True)
    write_json_atomic(report_path(day, base), report)


def item_last_at(q):
    """チケットに最後に手が入った時刻の文字列 (無ければ空)"""
    return max(str(q.get(k) or '') for k in ('revised_at', 'drafted_at', 'reply_at', 'published_at'))


def slim_questions(state, now_s, days=SLIM_AFTER_DAYS):
    """閉じた質問のうち古いものから重い欄を外し、[{'id', 'fields'}] を返す (state は書き換える)。最後の時刻が分からない質問は外さない"""
    cutoff = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s - days * 86400))
    moved = []
    for q in state.get('questions') or []:
        if not isinstance(q, dict):
            continue
        last = item_last_at(q)
        fields = {k: q[k] for k in HEAVY_ITEM_KEYS if k in q}
        if not fields or not last or last[:16] >= cutoff:
            continue
        for k in fields:
            del q[k]
        q['detail_moved'] = time.strftime('%Y-%m-%d', time.localtime(now_s))
        moved.append({'id': q.get('id'), 'fields': fields})
    return moved


ACTIVE_WITHIN_S = 86400


def last_spoke_s(key, paths_of=transcript_paths):
    """担当の会話記録に最後に書いた時刻 (ファイルの更新時刻)。無ければ 0"""
    return max((os.path.getmtime(p) for p in paths_of(key)), default=0)


def closed_children(state, live=None, now_s=None, keep_keys=(), spoke=last_spoke_s):
    """外してよい担当 (閉じた・本人が消した・phase が done) と、外さない担当。
    まだ一覧などにチケットがある担当と、カードは閉じていても直近 24 時間に話した担当 (窓口が呼び戻した担当) は外さない。
    外すと config の children からも外れ、窓口がその担当へ送れなくなる (呼び戻されて作業中の担当や、常設なのに phase が done の担当を外さないため。
    live.json は端末が読めず error のことがあるので、会話記録の更新時刻も見る)。
    keep_keys (config の作業の記録・議事録の担当と監査役) は外さない"""
    now_s = now_s or time.time()
    kids = [c for c in state.get('children') or [] if isinstance(c, dict)]
    closed = [c['key'] for c in kids if c.get('phase') == 'done' or str(c.get('stage') or '').startswith(CLOSED_STAGES)]
    busy = {str(i.get('child') or i.get('task')) for part in OPEN_PARTS for i in state.get(part) or [] if isinstance(i, dict)}

    def recent(key):
        lv = (live or {}).get(key) or {}
        try:
            last = time.mktime(time.strptime(str(lv.get('last_at') or '')[:16], '%Y-%m-%d %H:%M'))
        except ValueError:
            last = 0
        return bool(lv.get('working')) or now_s - max(last, spoke(key)) < ACTIVE_WITHIN_S
    keep = [k for k in closed if k in busy or k in keep_keys or recent(k)]
    return [k for k in closed if k not in keep], keep


def drop_unreachable_rules(state, active):
    """閉じた担当・外した担当宛ての、もう届かない決まりの宛先を外す。全部の宛先に届いた決まりは rules_done へ移す。返す: (宛先を外した数, 閉じた決まりの数)"""
    dropped, closed, keep = 0, 0, []
    now = time.strftime('%Y-%m-%d %H:%M')
    for r in state.get('pending_rules') or []:
        gone = [t for t in r.get('targets') or [] if t not in active and t not in (r.get('delivered') or [])]
        if gone:
            r['targets'] = [t for t in r['targets'] if t not in gone]
            r.setdefault('unreachable', []).extend(gone)
            dropped += len(gone)
        if all(t in (r.get('delivered') or []) for t in r.get('targets') or []):
            if r.get('note'):  # 1 回読めば済む記録は、届いた後に残さない
                continue
            state.setdefault('rules_done', []).append({**r, 'closed_at': now})
            closed += 1
        else:
            keep.append(r)
    state['pending_rules'] = keep
    return dropped, closed


def stale_rows(state, now_s, days=STALE_ROW_DAYS):
    """作業の記録の開いているタスクのうち、足してから days 日以上たったもの (足した日の無いタスクも) [(区分, id)]。
    出したタスクには night_seen_at を残し、同じタスクは days 日に 1 回だけ担当に見せる (state を書き換える)。
    見直しの時刻 (revisit_at) では外さない。LEDGER-DUE のたびに先へ送られるので、開いているタスクのどれも過ぎていないことがある"""
    cutoff = time.strftime('%Y-%m-%d', time.localtime(now_s - days * 86400))
    today = time.strftime('%Y-%m-%d', time.localtime(now_s))
    out = []
    for sec, rows in (state.get('ledger') or {}).items():
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            old = not r.get('added_at') or str(r['added_at'])[:10] <= cutoff
            seen = str(r.get('night_seen_at') or '')
            if old and (not seen or seen <= cutoff):
                r['night_seen_at'] = today
                out.append((sec, r.get('id')))
    return out


def overdue_checks(state, now_str):
    return [c.get('id') for c in state.get('scheduled_checks') or [] if isinstance(c, dict) and not c.get('done') and str(c.get('due') or '') < now_str]


def linked_rows(state):
    """依存 (blocked_by) を書いた作業の記録の開いているタスクの数と、開いているタスクの数"""
    rows = [r for rows in (state.get('ledger') or {}).values() for r in rows or [] if isinstance(r, dict)]
    return sum(1 for r in rows if r.get('blocked_by')), len(rows)


def backup_state(state_path, day, base=None):
    """state.json と config.json を夜の記録にコピー、古い記録は KEEP_BACKUPS 夜分だけ残す"""
    dest = os.path.join(base or NIGHT_DIR, 'backup', day)
    os.makedirs(dest, exist_ok=True)
    coord_closed.backup(state_path, os.path.join(dest, 'state.json'))
    config = os.path.join(os.path.dirname(os.path.dirname(state_path)), 'config.json')
    if os.path.exists(config):
        shutil.copy2(config, os.path.join(dest, 'config.json'))
    for old in sorted(glob.glob(os.path.join(base or NIGHT_DIR, 'backup', '*')))[:-KEEP_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)
    return dest


def due(now_tm, notified, config, key, at, until=None):
    """その日の回をまだ流しておらず、時刻を過ぎていれば True (until を過ぎたら流さない)"""
    hm = time.strftime('%H:%M', now_tm)
    return notified.get(key) != night_day(now_tm) and hm >= at and not (until and hm >= until)


def steward_text(day, coord_py, report, row_days=STALE_ROW_DAYS):
    """作業の記録の担当に送る、読んで判断する段階の依頼 (2 と 3)"""
    t = report.get('tidy') or {}
    # 窓口のスクリプトの呼び名 (layers.scripts_word)・コンテナの整理の呼び名 (PC のアダプターの container_tidy)・
    # 担当が窓口へ質問を送るメッセージの種類 (実行環境の言葉。既定はインターフェースの表 runtime.WORD_DEFAULTS)
    scripts = layers.scripts_word()
    box = f"と{spaced(machine.word('container_tidy'))}" if machine.has_containers() else ''  # コンテナを使わない PC では流していない段階を言わない
    ask = runtime.word('ask_kind')
    rules = ''.join(f'\nこの窓口の決まり: {p}' for p in layers.rule_files('night-tidy.md'))
    return f"""夜の整理 ({day})。片付け{box}は{scripts}が済ませた (結果: {report_path(day)})。残りの 2 つを読んで判断する。本人と窓口は寝ている。窓口には送らない。
手順の全文: {layers.skill_path('references', 'night-tidy.md')}{rules}

2. 拾い漏れを足し、古いタスクを見直す
- 今日と昨日の議事録・{coord_common.chat_name()} の拾い (dashboard/intake.jsonl と議事録の担当の報告) に出た作業が、作業の記録か一覧に載っているかを確認する。漏れは {coord_py} ledger add で足す
- 足してから {row_days} 日以上たったタスク・足した日の無いタスク ({len(t.get('stale_rows') or [])} 件) を 1 件ずつ読み、済み ({coord_py} ledger done) か、待ち ({coord_py} ledger set --revisit) か、本人が決める件かに分ける
- 期限を過ぎた点検 ({', '.join(t.get('overdue_checks') or []) or 'なし'}) は、済んでいれば {coord_py} check done、まだなら check add で期限を引き直す
- 本人の決定のうち .scratch の計画のメモに入れただけで、確認する時刻を過ぎたもの ({', '.join(t.get('due_plans') or []) or 'なし'}): {coord_py} decisions list --all で開き、PR か git のファイルに入っていれば {coord_py} decisions mark <id> --in <ファイル:行> --quote で付け直す。入っていなければ {coord_py} ledger add で担当と見直しの時刻つきの行を再開させる
3. 依存をつなぐ
- 作業の記録の開いているタスクと、動いている担当を全部読み、「何が済めば始められるか」を {coord_py} ledger link <タスクの id> --on <タスク・担当・出来事> --what "<何が済むと>" で書く。済んだ依存は ledger unlink で外す
- 今つながっているタスク: {t.get('linked_rows', 0)} / {t.get('open_rows', 0)}

本人が決める件は、件ごとに coord-checkpoint list でチケットの下書きを作る ({ask} で送らない。朝に{scripts}が窓口へ渡す)。
済んだら: {coord_py} night record --picked <足したタスクの数> --closed-rows <閉じたタスクの数> --linked <つないだタスクの数> --note "<一言>" [--item <下書きの .json>]...
"""


def summary_lines(report):
    """夜の整理の結果の行 (窓口が読む報告。作業の記録・コンテナなど窓口の言葉で書く)"""
    t, d, s = report.get('tidy') or {}, (report.get('containers') or {}), report.get('steward') or {}
    lines = [f"- 外した担当のカード: {len(t.get('archived_children') or [])} 枚" + (f" ({', '.join(t['archived_children'])})" if t.get('archived_children') else ''),
             f"- 届かない決まり: 宛先 {t.get('rules_dropped', 0)} 件を外し、{t.get('rules_closed', 0)} 件を閉じた",
             f"- ダッシュボードの元のファイル: {t.get('state_kb_before', 0)} KB → {t.get('state_kb_after', 0)} KB (閉じた質問 {t.get('slimmed_questions', 0)} 件の、使わない欄を別のファイルへ移した)"]
    wt = t.get('worktrees') or {}
    if wt:
        lines.append(f"- 消した閉じた担当の worktree: {len(wt.get('removed') or [])} 件" + (f" ({', '.join(wt['removed'])})" if wt.get('removed') else '')
                     + (f"。消さずに残した: {'; '.join(f'{n} ({why})' for n, why in wt['kept'])}" if wt.get('kept') else '')
                     + (f"。一覧が読めなかった: {wt['error']}" if wt.get('error') else ''))
    rw = t.get('route_warned') or {}
    if rw:
        lines.append(f"- 送り先の決まりに当たったのに積んだ依頼 ({str(rw.get('day', ''))[5:].replace('-', '/')}): {rw.get('count', 0)} 件"
                     + (f" ({', '.join(f'{k} {v}' for k, v in sorted((rw.get('by') or {}).items()))})" if rw.get('by') else ''))
    cf = t.get('chat_flags') or {}
    line = coord_chat_flags.report_line(cf.get('day'), cf.get('counts')) if cf else None
    if line:
        lines.append(line)
    if machine.has_containers():  # コンテナを使わない PC では、流していない段階の行を出さない
        lines.append(f"- 止めた{machine.word('container')}の{machine.word('container_group')}: {len(d.get('stopped') or [])} 本" + (f" ({', '.join(d['stopped'])})" if d.get('stopped') else '') + (f"。止められなかった: {d['error']}" if d.get('error') else ''))
    if s.get('done_at'):
        lines += [f"- 拾い漏れで足したタスク: {s.get('picked', 0)} 件・見直して閉じたタスク: {s.get('closed_rows', 0)} 件",
                  f"- 依存をつないだタスク: {s.get('linked', 0)} 件 (開いているタスク {t.get('open_rows', 0)} 件のうち)"]
        if s.get('note'):
            lines.append(f"- 担当の一言: {s['note']}")
    else:
        lines.append('- 拾い漏れの突き合わせと依存つなぎは、作業の記録の担当が朝までに終えなかった' + (f" ({s.get('error')})" if s.get('error') else ''))
    return lines


def summary_item(day, report):
    """朝に一覧へ出す「夜の整理の結果」のチケット (todo add --from-child で読める形)。
    本人が決める件 (作業の記録の担当の下書き) があるときだけ作り、無ければ None (窓口への報告だけにする)。
    本人が答えることの無い報告を一覧に出さない。チケットの文に内輪の言葉 (届かない決まり・コンテナ・依存) を使わない"""
    t, s = report.get('tidy') or {}, report.get('steward') or {}
    decide = len(s.get('items') or [])
    if not decide:
        return None
    done = [f"終わった仕事の担当を {len(t.get('archived_children') or [])} つ片付けた"] if t.get('archived_children') else []
    if s.get('done_at'):
        done.append(f"議事録や {coord_common.chat_name()} から拾い漏れていた仕事を {s.get('picked', 0)} 件足し、済んだ仕事を {s.get('closed_rows', 0)} 件閉じた")
    return {
        'kind': 'action',
        'title': f"夜の整理で、あなたが決める件を {decide} 件出しました ({day[5:].replace('-', '/')})",
        'task': 'night-tidy',
        'why': f"寝ている間に、仕事の一覧を整えました。その中で、あなたが決める件を別に {decide} 件出しました。"
               + (('\n' + '\n'.join(f'- {x}' for x in done)) if done else ''),
        # なぜ本人に出すか。持ち主がこの形を決めた経緯があれば、その言い方をレイヤーの値 night_item_why_owner に置く
        'why_owner': layers.value('night_item_why_owner') or '夜の整理の結果のうち、あなたが決める件だけを朝に 1 件にまとめて出すので。決める件が無い朝は出さない',
        # 記録の場所は長いパスなので、根拠の欄 (evidence) に置く
        'checked': '片付けの前に、一覧の元のファイルの記録を取った (保存先は根拠の欄)',
        'evidence': [os.path.join(NIGHT_DIR, 'backup', day)],
        'how': '読んだら閉じる',
        **({'work_stage': '連絡'} if '連絡' in work_stages() else {}),  # 段階の並び (WORK_STAGES) にあるときだけ
        'purpose': '作業の記録と依存を毎晩整え、タスクの拾い漏れと PC の重さを減らす',
    }
