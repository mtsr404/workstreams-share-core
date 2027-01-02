# coord.py・dashboard/server.py・sync_live.py が共有する、設定・JSON の読み書き・名前の扱い・通知
import contextlib, datetime, fcntl, hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.request
from urllib.parse import urlparse

import agent
import coord_closed
import coord_cut
import coord_lang
import codehost
import coord_findings
import layers
import coord_trials
import machine
import runtime

HERE = os.path.dirname(os.path.abspath(__file__))
# 'YYYY-MM-DD HH:MM:SS' の切り出し: 月日と時分・時分・月日と時分秒
_MD_HM, _HM, _MD_HMS = slice(5, 16), slice(11, 16), slice(5, 19)


def _layer_hooks(name):
    """どのレイヤーのアダプター (impl.py) にもある登録 name (関数の並び) を、レイヤーの順につないだもの"""
    out = []
    for kind in layers.KINDS:
        mod = layers.impl(kind)
        out += list(getattr(mod, name, None) or ()) if mod else []
    return out


# ---- レイヤーが決める値 ----
# 次の名前は、レイヤーのアダプター (impl.py) が値を置ける (後のレイヤーが勝つ)。どのレイヤーにも無ければ一般の既定で動く
# - WORK_STAGES: 一覧のチケットの上に出す作業の段階のタグ (work_stages())
# - SHARED_BRANCHES: みんなで使うブランチ (担当のブランチに数えない。入れた場所を引くリモートのブランチ。並びは確認する順)
# - BASE_BRANCH: 担当がブランチを切る元のブランチ (リポジトリの既定のブランチと違うとき)
# - PR_WAIT_EXTRA: タスクが PR を待っている言い方 (正規表現) のうち、一般の言い方に足すもの
# 製品の流れが答え・監視・一覧の並びに続けてすることは、登録の並び (ON_ANSWERS_PROCESSED・DUE_NOTICES・ITEM_PINNED・
# ROW_KEEPS_WAITING など) に関数を並べる
def layer_value(name, default):
    return layers.impl_value(name, default)


# COORD_DASH_DIR はテスト用 (コピーの上で coord.py の書き込みを試す)。普段は付けない
# unittest の中で COORD_DASH_DIR が無ければ、一時ディレクトリにする (テストがスキルの dashboard/ に記録を書き残さない)
def _test_dash():
    import atexit, shutil, sys
    if 'unittest' not in sys.modules:
        return None
    d = tempfile.mkdtemp(prefix='coord-test-dash-')
    atexit.register(shutil.rmtree, d, True)
    return d


DASH = os.environ.get('COORD_DASH_DIR') or _test_dash() or os.path.join(HERE, 'dashboard')
# unittest の中では、中央の記録 (core/central) も一時のフォルダと空きポートで起動する (本物の中央・本物の記録に触れない)。
# 子プロセス (テストが起動する coord.py など) も同じ中央を使うよう、ここで起動して環境変数に保存先を書く
if 'unittest' in sys.modules:
    import ledger_central
    ledger_central.start_test_central()
CONFIG = os.path.join(HERE, 'config.json')
STATE, ANSWERS, LIVE = (os.path.join(DASH, f) for f in ('state.json', 'answers.json', 'live.json'))
# 本人がダッシュボードで優先度を下げたチケット ({id: {at}})。本人だけが書く。窓口のスクリプトは読むだけ
LOWERED = os.path.join(DASH, 'lowered.json')
PRIORITY = os.path.join(DASH, 'priority.json')  # 本人がチケットごとに付けた優先の段階 {チケットの id: {level: high|low, at}}。中 (既定) は書かない
PRIORITY_LEVELS = ('high', 'mid', 'low')
LOWERED_LONG_HOURS = 24  # 下げたままこれを超えたら audit で目立たせる (窓口は戻さず本人に通知するだけ)


# ---- 本人のフラグ (下げた状態・高中低) はタスクに付ける ----
# 本人がどのチケットで高・下げにしても、同じタスク (チケットの task) の今と後のチケット全部に効かせる。チケットを作り直してもフラグは消えない。
# ファイル (lowered.json・priority.json) には task:<タスクの id> のキーで持つ。タスクの無いチケットだけチケットの id。
# 前の版がチケットの id で付けたフラグも、同じタスクのチケットに広げて読む (移し替えなしで効く)
MARK_TASK = 'task:'
MARK_KINDS = ('todo', 'todo_drafts', 'todo_waiting', 'questions')


def child_names():
    """窓口の config の担当の名前。読めなければ空"""
    try:
        return set((load_config() or {}).get('children') or {})
    except (OSError, ValueError):
        return set()


def item_task(item, children=None):
    """チケットが結ぶ作業の記録のタスクの id。task の欄が空・担当の名前なら None"""
    t = str((item or {}).get('task') or '').strip()
    names = child_names() if children is None else children
    if not t or t == str((item or {}).get('child') or '') or t in names:
        return None
    return t


def open_tasks(state):
    """作業の記録の開いたタスク {id: タスク}"""
    return {str(r['id']): r for rows in ((state or {}).get('ledger') or {}).values() for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and r.get('id')}


def items_without_task(state, children=None):
    """一覧と待ちのチケットのうち、開いたタスクに結ばれていないもの [(チケット, 理由)]。作業の記録を使わない窓口では空。
    一覧を送る所 (server.state_view) と監視 (sync_watches.watch_item_tasks) が、同じ関数で数える"""
    tasks, names = open_tasks(state), child_names() if children is None else children
    if not tasks and not (state or {}).get('ledger_done'):
        return []
    done = {str(r.get('id')) for r in (state or {}).get('ledger_done') or [] if isinstance(r, dict)}
    out = []
    for t in [t for k in ('todo', TODO_WAITING) for t in (state or {}).get(k) or [] if isinstance(t, dict)]:
        task = item_task(t, names)
        if task not in tasks:
            out.append((t, 'タスクの欄が空か担当の名前' if not task else f'{task} は済んだタスク' if task in done else f'{task} は作業の記録に無い'))
    return out


def move_marks(state, item, before):
    """チケット item のタスクを before から替えたとき、本人のフラグ (下げた・高低) を新しいタスクへ写す。フラグはタスクに付くので、
    写さないと、下げたチケットが一覧に戻る。新しいタスクにフラグがあれば、そちらを残す。写したファイルの名前"""
    names, moved = child_names(), []
    old, new = mark_key({**item, 'task': before}, names), mark_key(item, names)
    for path in (LOWERED, PRIORITY) if old != new else ():
        with file_lock(path):
            rows = read_json(path, {}) or {}
            if old in rows and new not in rows:
                rows[new] = rows[old]
                if not any(mark_key(t, names) == old for t in _mark_items(state) if t.get('id') != item.get('id')):
                    rows.pop(old)
                write_json_atomic(path, rows)
                moved.append(os.path.basename(path))
    return moved


def child_open_task_ids(state, child):
    """担当 child が進める開いたタスクの id (作業の記録の進める人が child:<担当>)"""
    out = []
    for rows in ((state or {}).get('ledger') or {}).values():
        for r in rows if isinstance(rows, list) else []:
            m = r.get('mover') if isinstance(r, dict) else None
            if isinstance(m, dict) and m.get('kind') == 'child' and m.get('name') == child and r.get('id'):
                out.append(r['id'])
    return out


def belongs_to_child(item, child, tasks=None, state=None):
    """チケットが担当 child のものか。担当の欄があればそれで、無ければ task が担当の名前か、その担当の開いたタスク (tasks) か。
    窓口が手で足したチケットは task にタスクの id だけを持ち、担当の欄が空のことがある"""
    c = str((item or {}).get('child') or '')
    if c:
        return c == child
    t = str((item or {}).get('task') or '')
    return bool(t) and (t == child or t in (child_open_task_ids(state, child) if tasks is None else tasks))


def mark_key(item, children=None):
    """本人のフラグを持つキー: タスクがあれば task:<タスクの id>、無ければチケットの id"""
    task = item_task(item, children)
    return MARK_TASK + task if task else str((item or {}).get('id') or '')


def _mark_items(state):
    return [t for k in MARK_KINDS for t in (state or {}).get(k) or [] if isinstance(t, dict) and t.get('id')]


def marks_by_item(rows, state, children=None):
    """フラグのファイルの内容 rows を {チケットの id: フラグ} に広げる。タスクのキーのフラグと、同じタスクのほかのチケットに付いた前の案のフラグの
    いちばん新しいものを、そのタスクのチケット全部に付ける。タスクの無いチケットはチケットの id のフラグのまま"""
    rows = rows or {}
    names = child_names() if children is None else children
    items = _mark_items(state)
    out = {k: v for k, v in rows.items() if not str(k).startswith(MARK_TASK)}
    by_task = {}
    for t in items:
        key = mark_key(t, names)
        if key.startswith(MARK_TASK):
            by_task.setdefault(key, []).append(t['id'])
    at = lambda v: str((v or {}).get('at') or '') if isinstance(v, dict) else ''  # noqa: E731
    for key, ids in by_task.items():
        got = [rows[k] for k in [key, *ids] if k in rows]
        if got:
            best = max(got, key=at)
            for i in ids:
                out[i] = best
    return out


def set_mark(path, state, item_id, row, children=None):
    """チケット item_id のフラグを、そのタスクのキーに書く (row が None なら外す)。同じタスクのチケットに前の案が付けたフラグは消す。書いたキーを返す"""
    names = child_names() if children is None else children
    items = _mark_items(state)
    item = next((t for t in items if t['id'] == item_id), {'id': item_id})
    key = mark_key(item, names)
    same = [t['id'] for t in items if key.startswith(MARK_TASK) and mark_key(t, names) == key]
    with file_lock(path):
        rows = read_json(path, {}) or {}
        for k in [key, item_id, *same]:
            rows.pop(k, None)
        if row is not None:
            rows[key] = row
        write_json_atomic(path, rows)
    return key


def read_marks(path, state=None):
    """フラグのファイルを {チケットの id: フラグ} に広げて読む。state が無ければ窓口の state を読む"""
    return marks_by_item(read_json(path, {}) or {}, read_json(STATE, {}) if state is None else state)


def morning_hour():
    """朝の始まりの時 (レイヤーの値 morning_hour。既定 9)"""
    return int(layers.value('morning_hour', 9))


def next_morning(now):
    """「朝まで下げる」の戻る時刻。次に来る朝の morning_hour() 時ちょうど (その時より前に押したら当日)"""
    t = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, morning_hour(), 0, 0, 0, 0, -1))
    if time.mktime(now) >= t:
        t = time.mktime((now.tm_year, now.tm_mon, now.tm_mday + 1, morning_hour(), 0, 0, 0, 0, -1))
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))


FOLDED_WAIT_HOURS = 6


def lowered_in_effect(row, now_str):
    """下げた記録が今も効いているか (朝まで下げたものは戻る時刻を過ぎたら効かない)"""
    return isinstance(row, dict) and not (row.get('until') and str(row['until']) <= now_str)


def unfold_lowered(item_id, why, path=None, log_path=None, state=None):
    """本人が下げて畳んだチケットの下げた記録を外す (タスクに付いたフラグなら、同じタスクのチケット全部の分)。外した記録 (下げた時の内容) を返し、
    記録が無ければ None。呼ぶのは、下げた後に本人が答え・コメントしたとき (answered_after_lowered) と、窓口が todo edit --unfold か todo move で明示したときだけ"""
    path = path or LOWERED
    st = read_json(STATE, {}) if state is None else state
    row = marks_by_item(read_json(path, {}) or {}, st).get(item_id)
    if row is None:
        return None
    set_mark(path, st, item_id, None)
    try:
        with open(log_path or os.path.join(os.path.dirname(path), 'lowered-unfolded.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': item_id, 'why': why, 'lowered': row}, ensure_ascii=False) + '\n')
    except OSError:
        pass
    return row


def answered_after_lowered(lowered, answers):
    """下げた後に本人が答え・コメントしたチケットの id (本人が触った = 見たい)"""
    last = {}
    for a in answers or []:
        if isinstance(a, dict) and a.get('question_id'):
            last[a['question_id']] = max(last.get(a['question_id'], ''), str(a.get('at') or ''))
    return [k for k, v in (lowered or {}).items() if isinstance(v, dict) and last.get(k, '') > str(v.get('at') or '')]


def work_waiting_on_item(state, item_id):
    """そのチケットの本人の答えを待って止まっている担当の作業 (タスク・担当のカード・点検)。1 件 1 行"""
    out = []
    pat = re.compile(r'(?<![\w-])' + re.escape(item_id) + r'(?![\w-])')
    for sec, r in rows_for_item(state, item_id):
        m = r.get('mover') or {}
        out.append(f"タスク [{sec}] {r['id']} (動かす人 {m.get('kind', '-')}:{m.get('name', '')}): {str(r.get('status') or '')[:70]}")
    for c in state.get('children') or []:
        text = ' '.join(str(c.get(k) or '') for k in ('stage', 'now', 'next'))
        if pat.search(text):
            out.append(f"担当 {c.get('key')} のカード: {text[:90]}")
    for c in state.get('scheduled_checks') or []:
        if not c.get('done') and pat.search(str(c.get('what') or '')):
            out.append(f"点検 {c.get('id')} ({c.get('due')}): {str(c.get('what'))[:70]}")
    return out


def folded_waiting_items(state, lowered, now_s, hours=FOLDED_WAIT_HOURS):
    """本人の答え待ちで一覧にあるのに、本人が下げて畳まれたまま hours 時間を超えたチケット [(チケット, 畳まれた時間)]"""
    now_str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    out = []
    for t in state.get('todo') or []:
        row = (lowered or {}).get(t.get('id'))
        if not lowered_in_effect(row, now_str):
            continue
        try:
            h = (now_s - time.mktime(time.strptime(str(row.get('at') or '')[:19], '%Y-%m-%d %H:%M:%S'))) / 3600
        except ValueError:
            continue
        if h >= hours:
            out.append((t, h))
    return out


# ---- 本人に見えるチケットの本文の修正 ----
# 本人に見える本文の修正 (タスクの id の書き込みを外すなど) は、本人の好みを知っているレイヤーが持つ。
# レイヤーの impl.py の OWNER_TEXT_FIXES に、チケットを受けて (直した欄の 1 行ずつ, 直せない語の注意) を返す関数を並べる。
# 窓口のスクリプトが書き込むたびに、一覧・待ち・下書きのチケットに掛ける。止めるチェックにしない
def plain_owner_items(state):
    """一覧・待ち・下書きのチケットに、レイヤーの OWNER_TEXT_FIXES を順に掛ける。(直した欄の 1 行ずつ, 注意)。登録が無ければ何もしない"""
    fixes = [layers.guarded(f, '本人に見せる文の直し', lambda *a: ([], [])) for f in _layer_hooks('OWNER_TEXT_FIXES')]
    changes, warns = [], []
    for part in ('todo', 'todo_waiting', 'todo_drafts'):
        for t in state.get(part) or []:
            if isinstance(t, dict):
                for fix in fixes:
                    c, w = fix(t)
                    changes += c
                    warns += w
    return changes, warns


_REPO_CACHE = {}


def repo_of_worktree(worktree):
    """worktree の origin から、コードホストの「持ち主/リポジトリ」を返す。読めなければ None。
    git を使う (git -C < worktree > remote get-url origin。git はコアの前提)。URL の読み方はコードホストのインターフェース (codehost.repo_of_remote)"""
    if not worktree:
        return None
    if worktree not in _REPO_CACHE:
        try:
            url = subprocess.run(['git', '-C', worktree, 'remote', 'get-url', 'origin'], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            url = ''
        _REPO_CACHE[worktree] = codehost.repo_of_remote(url)
    return _REPO_CACHE[worktree]


def add_pr_links(state, repo):
    """PR の番号 (pr) があるチケットに PR を開くリンクが無ければ足す (本人に PR のマージを頼むチケットに、開く先が無いと本人が探すことになる)"""
    if not repo:
        return []
    added = []
    for part in ('todo', 'todo_waiting', 'todo_drafts'):
        for t in state.get(part) or []:
            if not isinstance(t, dict):
                continue
            refs = pr_field_refs(t.get('pr'))
            opens = t.get('open') if isinstance(t.get('open'), list) else ([] if not t.get('open') else [t['open']])
            have = ' '.join(json.dumps(o, ensure_ascii=False) for o in opens)
            # 番号の部分 (URL のリポジトリより後ろ) がどこかの開く先にあれば足さない。別のリポジトリの同じ番号の PR を開く先を持つチケットに、
            # 窓口のリポジトリの同じ番号の PR を足してしまわない
            new = []
            for ref in refs:
                prefix, _, n = ref.rpartition('#')
                to = pr_repos().get(prefix) if prefix else repo
                url = codehost.pr_url(to, n) if to else None
                part = url if prefix else (url or '').split(repo, 1)[-1]
                if url and not re.search(re.escape(part) + r'(?!\d)', have):
                    new.append({'kind': 'url', 'path': url, 'label': f'PR {pr_shown(ref)} を開く'})
            if new:
                t['open'] = opens + new
                added.append(f"{t.get('id')}: " + ' '.join(o['label'] for o in new))
    return added


def add_pr_rows(state, now):
    """PR の番号がある一覧・待ちのチケットで、その PR を持つタスクが無ければ、チケットの担当を動かす人にしたタスクを足す (止めない)。
    タスクの無い開いた PR を、定期チェックで 1 本ずつ手で足さずに済むようにする。見直しの日時は置かず、その PR が入るのを待つ"""
    import coord_waits
    led = state.setdefault('ledger', {})
    if not isinstance(led, dict):
        return []
    have = {pr_ref(r.get('pr')) for rows in led.values() if isinstance(rows, list) for r in rows if isinstance(r, dict)}
    ids = {str(r.get('id')) for rows in led.values() if isinstance(rows, list) for r in rows if isinstance(r, dict)}
    # 閉じたタスク (ledger_done) の PR も足し直さない。PR が入って監視が閉じたタスクを、チケットに番号が残っているせいで次の書き込みで足し直し、
    # 閉じる・足すを繰り返す。開いたままの PR にタスクが無ければ毎朝の PR-NO-ROW が拾う
    done = [r for r in state.get('ledger_done') or [] if isinstance(r, dict)]
    have |= {pr_ref(r.get('pr')) for r in done}
    ids |= {str(r.get('id')) for r in done}
    # pr の欄の無いタスクでも、文に「<別名> #<番号>」や PR の URL があればその PR のタスクとみなす (pr の欄なしで立て直したタスクに、同じ PR のタスクを足し直さない)
    others = [(p, re.compile('(?:' + '|'.join(re.escape(x) for x in sorted(names, key=len, reverse=True)) + r')\s*' + pr_mark_re() + r'\s*(\d{1,6})\b'))
              for p, names in _other_repos()]
    for r in [r for rows in led.values() if isinstance(rows, list) for r in rows if isinstance(r, dict)] + done:
        text = ' '.join(str(r.get(k) or '') for k in ('what', 'from', 'needs', 'status'))
        for p, rx in others:
            have |= {p + '#' + n for n in rx.findall(text)}
        have |= {(p + '#' if p else '#') + n for p, n in pr_urls(text)}
    added = []
    for part in ('todo', 'todo_waiting'):
        for t in state.get(part) or []:
            child = t.get('child') if isinstance(t, dict) else None
            if not child:
                continue
            # リポジトリ付きで拾う (別のリポジトリの PR を主のリポジトリの同じ番号として足すと、監視が主の PR のマージで閉じる)
            for ref in item_pr_refs(t):
                prefix, _, n = ref.rpartition('#')
                rid = f'P-{prefix}{n}' if prefix else f'P-pr{n}'
                if not ref or ref in have or rid in ids:
                    continue
                led.setdefault('unassigned', []).append({
                    'id': rid, 'what': f"{ref} {str(t.get('title') or '')[:80]}", 'from': f"一覧のチケット {t.get('id')} の PR",
                    'needs': f'{child} が本人の答えの範囲でマージまで渡す', 'status': f"{now} チケット {t.get('id')} に PR があり、タスクが無かったので足した (自動)",
                    'pr': ref, 'added_at': now, **coord_waits.until_pr(ref, child, time.time()), 'mover': {'kind': 'child', 'name': child, 'at': now, 'auto_from_item': t.get('id')}})
                have.add(ref)
                ids.add(rid)
                added.append(f'{rid} (担当 {child}・チケット {t.get("id")})')
    return added


def lowered_rows(lowered, titles, now_s):
    """今効いている下げた記録を (下げた時刻, id, 題, 下げてからの時間, 戻る時刻) で返す。朝に戻る記録は時刻を過ぎたら外す"""
    now = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    out = []
    for k, v in lowered.items():
        if k not in titles or (v.get('until') and v['until'] <= now):
            continue
        try:
            hours = (now_s - time.mktime(time.strptime(v.get('at') or '', '%Y-%m-%d %H:%M:%S'))) / 3600
        except ValueError:  # 手で直して時刻が欠けた記録で、監査全体を止めない
            hours = 0
        out.append((v.get('at') or '', k, titles[k], hours, v.get('until')))
    return sorted(out)


# 窓口が返していない担当の質問 (監視が毎分書き、担当が応答を終えるときのフックが読む。フックが名前で読むので変えない)
OPEN_ASKS_FILE = 'dep-asks.json'
NOTIFY_LOG = os.path.join(DASH, 'notify.log')
# 報告に書いた依頼のうち、窓口がほかの道 (送り・一覧) で片付けたもの {報告のキー: 片付いた理由}。報告は未読のまま残し、処理待ち (BUSY-DUE) にだけ数えない
REPORTS_ANSWERED = os.path.join(DASH, 'reports-answered.json')
AUDIT_READ = os.path.join(DASH, 'audit-read.json')

OWNER_REPLACEMENT = 'あなた'


# 窓口どうしでメモリを融通する共通のスクリプト (スキルに 1 本。窓口ごとに写さない)。config.json の coord_resources で差し替えられる
def coord_resources_cli():
    default = layers.skill_path('scripts', 'coord-resources')  # 使う時に読む (スキルのフォルダは環境変数とレイヤーの値で変わる)
    try:
        return os.path.expanduser(load_config().get('coord_resources') or default)
    except (FileNotFoundError, ValueError):
        return default


def stoppable_stacks():
    """coord-resources で止めてよいコンテナのまとまり (止めない理由が無いもの)。この PC がコンテナを使わなければ (machine.has_containers) 空。
    読めなければ例外"""
    if not machine.has_containers():
        return []
    r = subprocess.run([coord_resources_cli(), 'status', '--json'], capture_output=True, text=True, timeout=180)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout)[-200:])
    return [x for x in json.loads(r.stdout).get('stacks') or [] if not x.get('reasons')]


def _owner_names_pattern():
    """表示に出してはいけない本人の名前 (config.json の owner_names)。パスやブランチ名の中のもの (ホームのフォルダの <名前>/、ブランチの <名前>/xxx) は除く"""
    try:
        with open(CONFIG, encoding='utf-8') as f:
            names = json.load(f).get('owner_names') or []
    except (FileNotFoundError, ValueError):
        names = []
    if not names:
        return re.compile(r'(?!x)x')  # 何にも当たらない
    # 境界の確認は英数字の名前だけ (\w は日本語にも当たるので、日本語の名前に付けると「甲さん」等を拾えない)
    alts = [rf'(?<![/\w]){re.escape(n)}(?![/\w])' if n.isascii() else re.escape(n)
            for n in sorted(names, key=len, reverse=True)]
    return re.compile('|'.join(alts))


OWNER_NAMES = _owner_names_pattern()


def session_key(sid):
    """セッションの id を比べられる形にする (実行環境が同じ id を別の書き方で出すことがある。登録簿・config に別の書き方で載った担当を、
    完全一致の比べ方では見抜けない)。そろえ方は実行環境のアダプターが持つ"""
    return runtime.session_key(sid)


def open_session_keys(ps):
    """worktree の一覧の答えから、開いている担当のセッション (session_key の形) の集合。読めなければ None"""
    return runtime.open_session_keys(ps)


def read_open_session_keys(cfg=None):
    """今開いているセッションの集合 (cfg は窓口の設定)。実行環境が答えなければ None (届くかどうか分からないので、呼ぶ側は送る)"""
    return runtime.read_open_session_keys(cfg)


def session_gone(sid, open_keys):
    """担当のセッションがどこにも開いていないか。開いている集合が読めない・空なら判断しない (False)。
    実行環境によっては、 worktree を閉じた担当へも送りが「送れた」と返る。届かない先は送らずに送信キュー、窓口へ通知する"""
    return bool(open_keys) and session_key(sid) not in open_keys


def load_config():
    with open(CONFIG, encoding='utf-8') as f:
        return json.load(f)


def read_json(path, default):
    try:
        return coord_closed.load(path)
    except FileNotFoundError:
        return default


def write_json_atomic(path, obj):
    # 閉じたチケットを分けた state.json は、閉じた分を先に別のファイルへ追記してから書く (coord_closed)
    if not coord_closed.write(path, obj):
        coord_closed.replace(path, obj)


def read_jsonl(path, tail_bytes=None):
    """jsonl の dict の行。ファイルが無ければ []、壊れた行 (書き込みの途中で落ちた行) は飛ばす。tail_bytes なら後ろだけ読む"""
    try:
        with open(path, 'rb') as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - tail_bytes) if tail_bytes else 0)
            lines = f.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return []
    if tail_bytes and size > tail_bytes:
        lines = lines[1:]  # 途中から読んだ最初の行は欠けている
    rows = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    return rows


@contextlib.contextmanager
def file_lock(path):
    """読んで書き戻すまでの間、別のプロセス (server.py の回答の追記と coord.py) と重ならないようにする"""
    with open(path + '.lock', 'w') as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def registered_coord(here=None, registry_glob=None):
    """このフォルダ (既定は窓口のフォルダ HERE) が窓口の登録簿 (layers.registry_dir()) に載った窓口か。
    コピー・試験のフォルダは登録簿に載らないので、PC 全体で共有する記録を書いてよいかをこれで見分ける。registry_glob はテストで登録簿を差すとき"""
    import glob as _glob
    here = os.path.realpath(here or HERE)
    for p in (_glob.glob(registry_glob) if registry_glob else layers.registry_files()):
        d = (read_json(p, {}) or {}).get('coord_dir')
        if d and os.path.realpath(d) == here:
            return True
    return False


def replace_owner_names(obj):
    """表示用に、文字列の中の本人の名前を「あなた」に置き換えたコピーを返す"""
    if isinstance(obj, dict):
        return {k: replace_owner_names(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [replace_owner_names(v) for v in obj]
    if isinstance(obj, str):
        return OWNER_NAMES.sub(OWNER_REPLACEMENT, obj)
    return obj


def notify_coordinator(subject, body, log_path=NOTIFY_LOG):
    """窓口の inbox へ通知を送る。宛先は config.json の run_id (実行環境で窓口を指す id。コアの設定のキー)。
    失敗しても例外は投げず、結果をログに残して真偽を返す"""
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    try:
        cfg = load_config()
        ok, detail = runtime.notify(cfg.get('run_id') or '', subject, body, cfg=cfg)
        detail = (detail or ('' if ok else f'{runtime.name()} へ送れない'))[-300:].replace('\n', ' ')
    except Exception as e:  # noqa: BLE001  通知の失敗で保存を失敗させない
        ok, detail = False, repr(e)[:300]
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(f"{stamp} {'OK' if ok else 'NG'} {subject} :: {detail}\n")
    return ok


def children_with_open_items(state):
    # 一覧に載っている担当。載っていれば本人を待っているのが見えている
    keys = set()
    for item in (state.get('todo') or []) + (state.get('todo_drafts') or []):
        for field in ('child', 'task'):
            if item.get(field):
                keys.add(item[field])
        keys.update(a['child'] for a in item.get('acts') or [] if a.get('child'))
    return keys


CARD_WAITS_OWNER = coord_lang.pattern('card_waits_owner')
LAST_TEXT_WAITS_OWNER = coord_lang.pattern('text_waits_owner')
IDLE_WORKING_AFTER_S = 2 * 3600  # phase が working のまま手が止まって 2 時間たったら実態と違うとみなす


def standing_children():
    """窓口を閉じるまで続く担当 (監査役・作業の記録の担当)。普段は手が止まっているのが正常なので、止まり・閉じる候補の判定から外す"""
    try:
        config = load_config()
    except (FileNotFoundError, ValueError):
        return set()
    return {config[k] for k in ('auditor', 'ledger_steward') if config.get(k)} | quiet_children(config)


def quiet_children(config):
    """窓口のスクリプトが口を出さない担当 (config の quiet_children = {担当: 理由})。本人が直接やり取りする担当・本人の保留で止まっている担当など。
    再開させず、手の空いた通知・worktree の形・閉じる候補にも出さない。本人が戻してよいと言ったら config から消す"""
    return set((config or {}).get('quiet_children') or {})


def waits_shown(state):
    """(一覧に載っている担当, 開いている点検の文)。どちらかに載っていれば、担当が待っているのは見えている"""
    return children_with_open_items(state), ' '.join(f"{c.get('id')} {c.get('what')}" for c in state.get('scheduled_checks') or [] if not c.get('done'))


def audit_findings(state, live_children, now_s):
    """「終わった」「手は要らない」と言う前の突き合わせ。カード・担当の最後の発言・一覧・点検を比べ、(担当, 内容) を返す"""
    (listed, checks), out, standing = waits_shown(state), [], standing_children()
    for c in state.get('children') or []:
        key, phase = c.get('key'), c.get('phase')
        if key in standing:
            continue
        if phase == 'done':
            if (live_children.get(key) or {}).get('working'):
                out.append((key, 'カードは完了なのに動いている'))
            continue
        if key in listed or key in checks:
            continue
        card = ' '.join(str(c.get(f) or '') for f in ('stage', 'now', 'next'))
        live = live_children.get(key) or {}
        if CARD_WAITS_OWNER.search(card):
            out.append((key, f"カードは本人待ちなのに一覧にも点検にも無い: {str(c.get('stage'))[:40]}"))
        elif not live.get('working') and LAST_TEXT_WAITS_OWNER.search(live.get('last_text') or ''):
            out.append((key, f"{layers.child_word()}の最後の発言が待っているのに一覧にも点検にも無い: {(live.get('last_text') or '')[-60:]}"))
        elif phase == 'working' and live.get('last_at_ms') and not live.get('working') and now_s - live['last_at_ms'] / 1000 >= IDLE_WORKING_AFTER_S:
            out.append((key, 'カードは作業中なのに 2 時間以上手が止まっている'))
    return out


CLOSE_GRACE_S = 10 * 60  # 最後の動きから 10 分のうちは数えない (受け渡しの合間の担当を仕事が無いと数えない)
CLOSE_KEEP_STAGES = ('一時停止',)


def child_task_holders(state):
    """開いたタスク (保留の欄も含む) の動かす人になっている担当の集合"""
    return {str(r['mover']['name']) for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows
            if isinstance(r, dict) and isinstance(r.get('mover'), dict) and r['mover'].get('kind') == 'child' and r['mover'].get('name')}


def has_work(state):
    """担当に残りの仕事があるかを答える関数: 開いたタスクの動かす人か、一覧・待ち・下書きのチケットか点検に載っていれば True"""
    (listed, checks), holders = waits_shown(state), child_task_holders(state)
    listed = listed | {t.get('child') for t in state.get(TODO_WAITING) or [] if isinstance(t, dict) and t.get('child')}
    return lambda key: key in holders or key in listed or key in checks


def close_candidates(state, live_children, now_s, open_heads=None, branches=None):
    """仕事の無い担当 (= 閉じる候補) を名前の順で返す。live_children は config.json の children (まだ閉じていない担当) の状態。
    仕事の無い担当: 開いたタスクの動かす人でなく、一覧・待ち・下書きのチケットにも点検にも無く、開いた PR も無い担当。
    open_heads: 開いた PR の head のブランチの集合、branches: 担当 → worktree のブランチ。open_heads が None (読めなかった) なら PR は見ない。
    外す担当 (安全な側): 常駐の担当・口を出さない担当・動いている・許可を待っている・10 分以内に動いた・カードが本人待ち・一時停止。
    未コミット・push していないコミットは coord.py audit (close_report) が閉じる前に確認する"""
    busy, standing = has_work(state), standing_children()
    cards, out = {c.get('key'): c for c in state.get('children') or [] if isinstance(c, dict)}, []
    for key in sorted(live_children or {}):
        live, card = live_children.get(key) or {}, cards.get(key) or {}
        if key in standing or not live or live.get('error') or live.get('working') or live.get('blocked') or layers.renamed_fields('live', live).get('pending_in_session'):
            continue
        if now_s - (live.get('last_at_ms') or now_s * 1000) / 1000 < CLOSE_GRACE_S:
            continue
        if busy(key):
            continue
        stage = str(card.get('stage') or '')
        if stage.startswith(CLOSE_KEEP_STAGES) or card.get('phase') == 'human_waiting' or CARD_WAITS_OWNER.search(stage):
            continue
        branch = str((branches or {}).get(key) or '').removeprefix('refs/heads/')
        if open_heads is not None and branch and branch in open_heads:
            continue
        out.append(key)
    return out


def close_blockers(phase, facts):
    """候補の担当を閉じられない理由を返す。facts は未コミット (dirty)・push していないコミット (unpushed)・PR の状態の一覧 (prs)。確認できなかった値は None"""
    reasons = []
    if facts.get('dirty') is not False:
        reasons.append('未コミットがある' if facts.get('dirty') else '未コミットを確認できない')
    if facts.get('unpushed') is not False:
        reasons.append('push していないコミットがある' if facts.get('unpushed') else 'push の状態を確認できない')
    prs = facts.get('prs')
    if prs is None:
        reasons.append('PR の状態を確認できない')
    elif 'open' in prs:
        reasons.append('開いている PR がある')
    elif 'merged' not in prs and (phase == 'pr_waiting' or (phase != 'done' and prs)):
        reasons.append('PR がマージされていない')
    if facts.get('unread_reports'):
        reasons.append('未読の報告がある')
    return reasons


def answer_stats(answers):
    """本人の回答のうち、コメントが付いた割合 (選択肢を押すだけでは済まなかったチケット。一覧の質の目安)"""
    def rate(rows):
        return (sum(1 for x in rows if (x.get('note') or '').strip()), len(rows))
    return {'all': rate(answers), 'recent': rate(answers[-50:])}


# 遅れる案でも、待つ理由を選択肢の説明に書けば通す: 「待つ理由: <10 字以上>」
DEFER_REASON = re.compile(r'待つ理由\s*[:：]\s*\S.{9,}')


# 一覧のチケットの上に出す、作業の段階のタグ。語は本人が画面で分かるものに限る。レイヤーが段階を持てばそれを使う
def work_stages():
    return tuple(layer_value('WORK_STAGES', ('調査', '設計', '実装', 'テスト', 'PR', '確認待ち', '完了', '連絡')))


# 一覧のチケットのうち、窓口の突き合わせの記録で画面が使わない重い欄 (画面へ送らない・夜の整理で閉じた質問から外す)
HEAVY_ITEM_KEYS = ('scenario_answers', 'scenario_record', 'coldread', 'judge_record', 'owner_basis', 'evidence', 'from_child')


UNANSWERED_COMMENT_HOURS = 6


def unanswered_comment_items(todo, answers, now_s, hours=UNANSWERED_COMMENT_HOURS):
    """本人がコメント (選択なし) をした後、返事 (reply) も閉じもないまま hours 時間を過ぎた開いたチケット [(チケット, 最後のコメント)]。
    担当へは渡され、担当は決定をどこに入れたかを記録したのに、一覧のチケットは返事も閉じもないまま残ることがある"""
    limit = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s - hours * 3600))
    last = {}
    for x in answers:
        if (x.get('note') or '').strip() and not x.get('choices'):
            last[x.get('question_id')] = x
    out = []
    for t in todo:
        c = last.get(t.get('id'))
        if t.get('status', 'open') != 'open' or not c or str(c.get('at')) > limit:
            continue
        if str(t.get('reply_at') or '') > str(c.get('at')) or str(t.get('revised_at') or '') > str(c.get('at')):
            continue
        out.append((t, c))
    return out


PATROL_IDLE_S = 20 * 60
PATROL_INTERVAL_S = 60 * 60
STALE_ITEM_S = 48 * 3600
UNMARKED_DECISION_S = 24 * 3600


IMPROVE_WINDOW_S = 24 * 3600
IMPROVE_STALL_S = 12 * 3600


def _ts(at):
    try:
        return time.mktime(time.strptime(str(at)[:16], '%Y-%m-%d %H:%M'))
    except ValueError:
        return None


def improvement_effects(improvements, rejections, published_at, now_s, window_s=IMPROVE_WINDOW_S):
    """入れた改善ごとに、同じ種類の本人の差し戻しの率 (出したチケット 100 件あたり) を、入れる前の window と入れた後で比べる。
    improvements: [{at, kind, what}]、rejections: 本人の差し戻し [{at, kind}]、published_at: 一覧に出した時刻の一覧"""
    pub = [t for t in (_ts(x) for x in published_at) if t]
    rej = [(t, r.get('kind')) for t, r in ((_ts(r.get('at')), r) for r in rejections) if t]
    out = []
    for imp in improvements:
        t0 = _ts(imp.get('at'))
        if not t0:
            continue
        before = (t0 - window_s, t0)
        after = (t0, min(now_s, t0 + window_s))
        def rate(lo, hi):
            n = sum(1 for t in pub if lo <= t < hi)
            k = sum(1 for t, kind in rej if lo <= t < hi and kind == imp.get('kind'))
            return k, n, (round(100 * k / n, 1) if n else None)
        out.append({**imp, 'before': rate(*before), 'after': rate(*after), 'after_hours': round((after[1] - after[0]) / 3600, 1)})
    return out


CATCH_ALL_KINDS = ('その他',)  # 差し戻しの分け役の受け皿。仕組みで止める候補にしない


def next_improvement_candidates(rejections, improvements, effects, now_s, window_s=IMPROVE_WINDOW_S):
    """直近 window の本人の差し戻しの種類のうち、改善が入っていない・入れても下がっていないものを多い順に [(種類, 件数, 理由)]"""
    recent = {}
    for r in rejections:
        t = _ts(r.get('at'))
        if t and now_s - t < window_s:
            recent[r.get('kind')] = recent.get(r.get('kind'), 0) + 1
    out = []
    for kind, n in sorted(recent.items(), key=lambda x: -x[1]):
        if kind in CATCH_ALL_KINDS:
            continue  # 受け皿の種類は内容がばらばらで、1 つの仕組みで止められない (定期チェックのたびに同じ候補で出続ける)
        mine = [e for e in effects if e.get('kind') == kind]
        if not mine:
            out.append((kind, n, '改善がまだ入っていない'))
            continue
        last = mine[-1]
        b, a = last['before'][2], last['after'][2]
        if a is not None and b is not None and a >= b and last['after_hours'] >= 6:
            out.append((kind, n, f"入れた改善「{last.get('what')}」の後も下がっていない ({b} → {a} / 100 件)"))
    return out


def off_rows_with_merged_prs(off_rows, pr=None):
    """開いた範囲の外の件のうち、文に出る PR (#n) が 1 本以上あって全部マージ済みのもの。済んだ見込みなので、確認して off-area done で閉じる。
    担当が入れ終えた件が開いたまま残ると、窓口が同じ依頼を出し直す"""
    pr = pr or pr_state
    out = []
    for r in off_rows or []:
        if r.get('status') != 'open' or r.get('keep'):
            continue
        text = ' '.join(str(r.get(k) or '') for k in ('head', 'what', 'note'))
        if re.search(r'作業メモ|カード', text):
            continue  # カードの書き換えの依頼は、PR が入っても書き換えが済んだとは限らない
        nums = sorted(set(pr_num_re().findall(text)))
        states = [pr(n) for n in nums]
        if nums and all(p and p.get('state') == 'merged' for p in states):
            out.append(f"{r['id']} ({', '.join(codehost.pr_mark() + n for n in nums)} はマージ済み) {str(r.get('head') or r.get('what') or '')[:50]}")
    return out


def patrol_findings(state, answers, decisions, off_rows, now_s, auditor=None):
    """監査役の定期チェックで見るもの [(見出し, [行])]。通知が無い間も手を止めず、定期チェック自体を人の記憶でなく仕組みにするため"""
    def ago(at):
        try:
            return now_s - time.mktime(time.strptime(str(at)[:19], '%Y-%m-%d %H:%M:%S'))
        except ValueError:
            return 0
    todo = [t for t in state.get('todo', []) if t.get('status', 'open') == 'open']
    out = []
    rows = [f"{t['id']} ({item_child(t)}) {coord_cut.cut(c.get('note'), 60, coord_cut.item_how(t['id']))}" for t, c in unanswered_comment_items(todo, answers, now_s)]
    out.append(('本人のコメントの後、返事も閉じも無い開いたチケット', rows))
    mine = [f"{t['id']} {t.get('title', '')[:50]}" for t in todo if auditor and item_child(t) == auditor]
    out.append(('監査役が出した開いたチケット (閉じ忘れていないか)', mine))
    stale = []
    # 本人が一覧で下げて畳んだチケットは、本人が動かないと決めたもの。毎回並べると定期チェックが同じ件で埋まる
    now_str = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s))
    lowered = {k for k, v in marks_by_item(read_json(LOWERED, {}) or {}, {'todo': todo}).items() if not (isinstance(v, dict) and v.get('until') and str(v['until']) <= now_str)}
    for t in todo:
        if t.get('id') in lowered:
            continue
        last = max(str(t.get(k) or '') for k in ('published_at', 'revised_at', 'reply_at'))
        if last and ago(last) > STALE_ITEM_S:
            stale.append(f"{t['id']} ({item_child(t)}) 最後の動き {last[_MD_HM]}")
    out.append(('48 時間動きの無い開いたチケット', stale))
    old, closed = {}, {}
    active = {c.get('key') for c in state.get('children') or []}
    for d in decisions or []:
        if not d.get('mark') and d.get('relayed_at') and ago(d['relayed_at']) > UNMARKED_DECISION_S:
            bucket = old if d.get('child') in active else closed
            bucket[d.get('child')] = bucket.get(d.get('child'), 0) + 1
    out.append((f'24 時間を過ぎて記録の無い決定 (今の{layers.child_word()}ごと)', [f'{c}: {n} 件' for c, n in sorted(old.items(), key=lambda x: -x[1])]))
    # 閉じた担当は自分で記録できない。窓口か監査役が成果物を見て coord.py decisions mark --by-coord で記録する
    out.append((f'閉じた{layers.child_word()}に残った記録の無い決定 (窓口か監査役が --by-coord で記録する)', [f'{c}: {n} 件' for c, n in sorted(closed.items(), key=lambda x: -x[1])]))
    out.append(('範囲の外で、続けるフラグ (keep) の無い件', [f"{r['id']} {r.get('head', '')[:50]}" for r in off_rows or [] if r.get('status') == 'open' and not r.get('keep')]))
    out.append(('範囲の外の件のうち、書いた PR が全部マージ済みのもの (済んだ見込み。確認して off-area done で閉じる)', off_rows_with_merged_prs(off_rows)))
    out.append(('要るものの欄が閉じた担当を指したままのタスク (ledger set --needs で今の待ちに直す)', rows_needing_closed_child(state)))
    out.append(('条件を確認せずに「変化なし」と書いたタスク (条件が満ちていないかを確認する)', unchecked_condition_rows(state)))
    out.append(('担当のカードの次が過ぎた日時を指したまま (担当に次を直させるか、待つ出来事が起きたかを確認する)', past_card_next(state, now_s)))
    out.append(('担当のカードの段階が過ぎた日時を待ったまま (担当に段階を今の待ちへ直させる)', past_card_next(state, now_s, field='stage')))
    out.append(('担当のカードが、答え済みで閉じたチケットをまだ待っている (担当にカードを今の待ちへ書き換えさせる)', card_waits_on_answered_item(state, answers, now_s)))
    out.append(('担当が一覧にチケットを出しているのに、カードがまだ作業中と書いている (担当にカードをチケットの答え待ちへ書き換えさせる)', card_working_while_item_open(state)))
    out.append(('担当のカードが別の担当を待っているのに、待たれる側のカードにその作業が無い (互いの待ち。窓口がどちらがやるかを決める)', card_waits_on_child_without_mention(state)))
    out.append(('担当なしと書いたままのタスク (未割り当て・保留の外。窓口に担当を決めさせるか、未割り当てへ移させる)', ledger_rows_without_owner(state)))
    out.append(('見直しの時刻が無く、本文の日付が過ぎたタスク (待つ出来事が起きたかを確認、まだなら due を入れる)', past_date_ledger_rows(state, now_s)))
    return out


def same_child_open_items(todo, item):
    """一覧に出したチケットと同じ担当の、ほかの開いたチケット (古い順)。作り直しで置き換わったものを閉じ忘れないよう、出した窓口に見せる
    (置き換わった古いチケットが朝の一覧に残る)"""
    who = item.get('child') or item.get('task')
    if not who:
        return []
    return [t for t in todo if t is not item and t.get('id') != item.get('id') and t.get('status') != 'closed'
            and (t.get('child') or t.get('task')) == who]


DECISION_NUDGE_GAP_S = 20 * 3600
OWNER_CHAT_QUIET_S = 30 * 60


def decision_nudges(decisions, children, events, nudged, now_s):
    """24 時間を過ぎて記録の無い決定を持つ今の担当へ送る通知 {担当: [決定の id]}。
    前の通知から 20 時間たっていない担当と、30 分以内に本人がその担当の会話で話した担当は外す (本人が話している担当に別件を送らない)。
    定期チェックで見つけて手で送る代わりに、窓口のスクリプトが送る"""
    active = {c.get('key') for c in children or []}
    talking = set()
    for e in events or []:
        if e.get('kind') == 'owner_child_chat' and e.get('at'):
            try:
                if now_s - time.mktime(time.strptime(e['at'][:19], '%Y-%m-%d %H:%M:%S')) < OWNER_CHAT_QUIET_S:
                    talking.add(e.get('child'))
            except ValueError:
                pass
    out = {}
    for d in decisions or []:
        c = d.get('child')
        if d.get('mark') or not d.get('relayed_at') or c not in active or c in talking:
            continue
        try:
            age = now_s - time.mktime(time.strptime(str(d['relayed_at'])[:19], '%Y-%m-%d %H:%M:%S'))
        except ValueError:
            continue
        if age > UNMARKED_DECISION_S and now_s - float((nudged or {}).get(c) or 0) > DECISION_NUDGE_GAP_S:
            out.setdefault(c, []).append(d.get('id'))
    return out


OWNER_WAIT = re.compile(r'(本人の答え待ち|本人待ち|あなたの答え待ち)(?!では|でな|じゃな)')  # 「本人の答え待ちではない」は外す


OWNER_WAIT_DENIED = re.compile(r'(本人の答え待ち|本人待ち|あなたの答え待ち)(では|でな|じゃな)')  # 打ち消しが 1 つでもあれば外す (同じ状態の後ろに打ち消さない「本人の答え待ちの項目」が続いても)


def rows_needing_closed_child(state):
    """要るもの (needs) の欄が「<閉じた担当> が〜する」と書いたままのタスク (保留は外す)。
    残ると、進める人がカードをこの行から書き直すたびに古い待ちへ戻る"""
    live = {c.get('key') for c in state.get('children') or [] if isinstance(c, dict)}
    gone = {str(c['key']) for c in state.get('children_archived') or [] if isinstance(c, dict) and c.get('key')} - live
    out = []
    for sec, rows in (state.get('ledger') or {}).items():
        if sec == 'on_hold':
            continue
        for r in rows if isinstance(rows, list) else []:
            needs = str(r.get('needs') or '') if isinstance(r, dict) else ''
            hit = sorted(k for k in gone if len(k) > 7 and re.search(r'(?<![\w-])' + re.escape(k) + r'(?![\w-])\s*(が|の設計|に)', needs))
            if hit:
                out.append(f"[{sec}] {r.get('id')}: {' '.join(hit)} — {needs[:70]}")
    return out


REPLACED_NOTE = '{} で置き換えた (todo publish --closes)'  # 置き換えて閉じたチケットの closed_note。replaced_items が読む


def replaced_items(state):
    """置き換えて閉じたチケットの {古い id: 次の案の id}"""
    pat = re.compile(r'(\S+)' + re.escape(REPLACED_NOTE.format('')))
    hits = [(t.get('id'), pat.match(str(t.get('closed_note') or ''))) for t in state.get('questions') or [] if isinstance(t, dict)]
    return {i: m.group(1) for i, m in hits if i and m}


def item_versions(iid, replaced):
    """チケット iid と、その後の案の id を新しいほうへ順に返す。担当のタスクの今の文には、担当が書いた時の古い id が残る"""
    out = [iid]
    while replaced.get(out[-1]) and replaced[out[-1]] not in out:
        out.append(replaced[out[-1]])
    return out


def retarget_owner_waits(state, old_ids, new_id):
    """本人のチケット old_ids を待つタスク (mover が owner:<old>) を、new_id を待つ形に付け替える。付け替えたタスクの id を返す"""
    old = set(old_ids or [])
    out = []
    for rows in (state.get('ledger') or {}).values():
        for r in rows if isinstance(rows, list) else []:
            mover = r.get('mover') if isinstance(r, dict) else None
            if isinstance(mover, dict) and mover.get('kind') == 'owner' and mover.get('name') in old:
                r['mover'] = dict(mover, name=new_id, replaced=mover.get('name'))
                out.append(r.get('id'))
    return out


CARD_FIELDS = ('stage', 'now', 'next', 'note', 'wait_until')


def retarget_card_ids(state, child, old_ids, new_id):
    """担当のカードの欄 (CARD_FIELDS) に出る古いチケットの id を、新しい id に書き換える。書き換えた欄の名前を返す。
    id は前後が英数字・ハイフンでない所だけを当てる (古い id map-a が新しい id map-ab の頭に当たらないように)。"""
    card = next((c for c in state.get('children') or [] if isinstance(c, dict) and c.get('key') == child), None)
    if not card or not new_id:
        return []
    pats = [re.compile(r'(?<![\w-])' + re.escape(o) + r'(?![\w-])') for o in old_ids or [] if o and o != new_id]
    changed = []
    for f in CARD_FIELDS:
        v = card.get(f)
        if not isinstance(v, str):
            continue
        w = v
        for pat in pats:
            w = pat.sub(new_id, w)
        if w != v:
            card[f] = w
            changed.append(f)
    return changed


def retarget_all_cards(state, child, old_ids, new_id):
    """全部の担当のカードで、古いチケットの id を新しい id に書き換える。返す: [(担当, 書き換えた欄)]。
    新しいチケットに担当の欄が無い・閉じたチケットの担当が別のときも、待っている担当のカードに古い id を残さない。
    担当の名前と同じ id は、child (そのチケットの担当) 以外のカードでは担当を指すことがあるので書き換えない"""
    keys = [c.get('key') for c in state.get('children') or [] if isinstance(c, dict)]
    out = []
    for key in keys:
        fields = retarget_card_ids(state, key, [o for o in old_ids or [] if key == child or o not in keys], new_id)
        if fields:
            out.append((key, fields))
    return out


def owner_wait_rows_without_item(state):
    """状態に「本人の答え待ち」とあるのに、開いたチケットが 1 つも結び付いていないタスク [(区分, id, 状態)]。
    タスクの文に開いたチケットの id が出るか、チケットの ledger_row がそのタスクなら結び付いているとみなす。
    窓口のチャットの質問のまま止まったタスク・閉じたチケットの答えを待ち続けるタスクを見つける"""
    # 本人のコメントで作り直し中のチケット (待ち) も開いたチケットに数える。数えないと、作り直しの間は結び付いたタスクが全部拾われる
    todo = [t for k in ('todo', TODO_WAITING) for t in state.get(k) or [] if isinstance(t, dict) and t.get('status', 'open') == 'open']
    ids = [t['id'] for t in todo if t.get('id')]
    by_row = {t.get('ledger_row') for t in todo}
    out = []
    for sec, rows in (state.get('ledger') or {}).items():
        for r in rows if isinstance(rows, list) else []:
            st = str(r.get('status') or '')
            if not OWNER_WAIT.search(st) or OWNER_WAIT_DENIED.search(st) or r.get('id') in by_row:
                continue
            if (r.get('mover') if isinstance(r.get('mover'), dict) else {}).get('from_owner_item'):
                continue  # 本人の答えが届いて待ちを外したタスク。状態の文は前の記録で、今は窓口が次を決める番
            text = json.dumps(r, ensure_ascii=False)
            if not any(i in text for i in ids):
                out.append((sec, r.get('id'), st[:80]))
    return out


def pr_waits_beyond():
    """入っても、まだ届けた先でないブランチと、その先へ届くのを待つ言い方 [(ブランチ, 型)]。レイヤーの値 pr_waits_beyond:
    [{"base": ブランチ, "wait": 正規表現}] (例: 確認の環境のブランチに入った PR を「本番のブランチに入るのを待つ」と書いた待ちは、まだ正しい待ち)"""
    out = []
    for x in layers.value('pr_waits_beyond') or []:
        try:
            out.append((str(x['base']), re.compile(str(x['wait']))))
        except (KeyError, TypeError, re.error):
            continue
    return out


def card_waits_on_merged_pr(state, pr=None):
    """担当のカード (stage・now・next) の「待ち」に書いた PR が、もうマージ済みのもの [(担当, PR, 入った先)]。
    待ちに書いた PR が入った後も、カードが待ちのまま残ることがある。
    途中のブランチに入っただけの PR を、その先へ届くのを待つと書いた待ち (pr_waits_beyond) は、まだ正しい待ちなので出さない"""
    pr = pr or pr_state
    beyond = pr_waits_beyond()
    out = []
    for c in state.get('children') or []:
        text = '。'.join(str(c.get(k) or '') for k in ('stage', 'now', 'next'))  # 欄どうしを 1 つの文につながない
        # 1 つの文に並べた待ちは、全部が入るまで待ちが続く。1 本だけ入った所で拾うと、まだ正しい待ちを古いと言ってしまう
        merged = {}
        for seg in re.split(r'[。\n]', text):
            if '待' not in seg:
                continue
            states = {ref: pr(ref) for ref in text_pr_refs(seg, c.get('repo'), pr) if not pr_said_in(seg, ref.rpartition('#')[2])}
            for ref, p in states.items():
                if p and any(p.get('base') == base and wait.search(seg) for base, wait in beyond):
                    states[ref] = None
            if states and all(p and p.get('state') == 'merged' for p in states.values()):
                merged.update(states)
        for ref in sorted(merged):
            out.append((c.get('key'), pr_shown(ref), merged[ref].get('base')))
    return out


# 本人の指摘で、答えも作業もまだのものを置く作業の記録の区分
OWNER_ASKS = 'owner_asks'
OWNER_ASK_NOT_STARTED = '答えも作業もまだ'
OWNER_ASK_FIRST_CHECK_S = 2 * 3600


def pending_rules_for(state, child):
    """待機中で受け取っていない決まり (次の連絡に添える)"""
    return [r for r in state.get('pending_rules', []) if child in r.get('targets', []) and child not in r.get('delivered', [])]


def with_pending_rules(rules, text):
    if not rules:
        return text
    notes = '\n'.join(f"- {str(r.get('at') or '')[_MD_HM]} {r['text']}" for r in rules if r.get('note'))
    lines = '\n'.join(r['text'] for r in rules if not r.get('note'))
    return (f'【待機中に増えた決まり。今の作業から従ってください】\n{lines}\n\n' if lines else '') + (f'【記録。返事は要らない】\n{notes}\n\n' if notes else '') + text


def set_note(state, child, key, text, now):
    """返事の要らない記録を、担当 child への次の連絡に添える (担当を起こさない)。同じ key のまだ届いていない記録は、新しい物に替える。
    text が空なら消すだけ。state を変えたか (保存は呼ぶ側)"""
    rules = state.get('pending_rules') or []
    keep = [r for r in rules if not (r.get('note') == key and child in (r.get('targets') or []) and child not in (r.get('delivered') or []))]
    if text:
        keep.append({'id': f'note-{key}-{child}-{now}', 'note': key, 'text': text, 'at': now, 'targets': [child], 'delivered': []})
    if keep == rules:
        return False
    state['pending_rules'] = keep
    return True


def mark_rules(state, child, rules):
    """決まり rules が担当 child に届いたと state に書く (保存は呼ぶ側)。担当へ文を渡す道は、どれもこれで届いたことを残す"""
    ids = {r['id'] for r in rules}
    for r in state.get('pending_rules', []):
        if r['id'] in ids and child not in r.setdefault('delivered', []):
            r['delivered'].append(child)


def add_to_open_ask(rows, what, source, now_s):
    """同じチケットの指摘 (source が同じ audit <チケット>) の追跡が開いていれば、新しく足さずにその 1 件へ書き足す。書き足したタスクか None。
    担当が済んだと返した後の指摘なら、済みの扱いを外して見直しの時刻を決め直す (前の報告のまま閉じると、後の指摘が埋もれる)"""
    import coord_movers
    row = next((r for r in rows if str(source).startswith('audit ') and r.get('from') == source and str(r.get('id') or '').startswith('ask-')), None)
    if row is None:
        return None
    now = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s))
    was_done = coord_movers.status_says_done(row)
    row['what'] = f"{row.get('what')} / {now[5:]} の指摘: {what}"
    row.setdefault('added_words', []).append({'at': now, 'what': what})
    if str((row.get('mover') or {}).get('reported_at') or ''):
        row['reopened_at'] = now
        row['mover'].pop('reminded', None)
        row['revisit_at'] = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s + OWNER_ASK_FIRST_CHECK_S))
    if was_done:
        row['status_before'] = row.get('status')
        row['status'] = f'作業中: {now[5:]} に同じチケットの指摘が足された (前の報告は status_before)'
    return row


QUESTION_ANSWERED = '質問への返事:'


def both_how(item_id):
    """担当も窓口も読む文 (待つ理由など) に付ける、答えの全文の読み方"""
    return f'coord-decision find {item_id}。窓口は {coord_cut.item_how(item_id)}'


def owner_question_left(row, state, answers):
    """本人の指摘の追跡のタスクで、元のチケットへの本人の最後のコメントが質問なのに、返事の記録が無ければその質問の文。無ければ None。
    返事は、元のチケットか置き換えた先のチケットの返事の欄 (作業中の通知と定型の文は数えない)。窓口のチャットなどほかの所で答えたものは、
    タスクの今の文に「質問への返事: <どこ>」と書いてあれば答えたとみなす"""
    if QUESTION_ANSWERED in str(row.get('status') or ''):
        return None
    m = re.match(r'audit (\S+)', str(row.get('from') or ''))
    asked = latest_comment(m.group(1), answers) if m else None
    if not asked or not OWNER_ASKING.search(str(asked.get('note') or '')):
        return None
    items = {t.get('id'): t for k in ('questions', TODO_WAITING, 'todo') for t in state.get(k) or [] if isinstance(t, dict)}
    for t in (items.get(i) or {} for i in item_versions(m.group(1), replaced_items(state))):
        if str(t.get('reply_at') or '') >= str(asked.get('at') or '') and not is_progress_reply(t.get('reply')) and not template_reply(t.get('reply'), t):
            return None
    parts = [x.strip() for x in re.split(r'(?<=[。？?！!])|\n', str(asked.get('note'))) if x.strip()]
    return coord_cut.cut(' '.join(x for x in parts if OWNER_ASKING.search(x)), 160, coord_cut.item_how(m.group(1)))  # 質問の文だけをつなぐ (長いコメントでは後ろにある)


def owner_ask_row(what, source, now_s):
    return {'id': 'ask-' + time.strftime('%m%d-%H%M%S', time.localtime(now_s)), 'what': what, 'from': source,
            'needs': f'結果を読んだら、埋める作業を{layers.child_word()}へ返すか、入るかを一覧で聞く', 'status': OWNER_ASK_NOT_STARTED,
            'added_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)),
            'revisit_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s + OWNER_ASK_FIRST_CHECK_S))}


# チケットの id は q・act か、窓口ごとの頭を付けた <頭>-q で始まる。頭はレイヤーの値 item_id_heads (無ければ英小文字 1〜4 字のどれでも)
def owner_ask_source_item():
    return re.compile(r'^(?:relay|audit)\s+((?:q|act|'
                      + ('|'.join(re.escape(h) + '-q' for h in layers.value('item_id_heads') or ()) or '[a-z]{1,4}-q') + r')[\w-]*)')


OWNER_ASK_SOURCE_CHILD = re.compile(r'^send\s+([\w-]+)')


def owner_ask_event(row, items, answers, reports, inbox):
    """本人の指摘の追跡の行 (まだの行) に、その行を作った後に起きたことの 1 文。無ければ None。
    出所がチケット (relay q-x・audit q-x) なら、そのチケットへの本人の答え・担当へ渡した記録・担当の報告と連絡、
    出所が担当への送り文 (send <担当>) なら、その担当の報告と連絡を見る。窓口のチャット (chat …) は自動では動かさない。"""
    since = str(row.get('added_at') or '')
    source = str(row.get('from') or '')
    item_id = (owner_ask_source_item().match(source) or [None, None])[1]
    child = (OWNER_ASK_SOURCE_CHILD.match(source) or [None, None])[1]
    events = []
    if item_id:
        item = items.get(item_id) or {}
        child = item.get('child') or item.get('task')
        for a in answers:
            if a.get('question_id') != item_id:
                continue
            if str(a.get('at') or '')[:16] > since:
                events.append((str(a['at'])[:16], f"本人が {item_id} に答えた ({' / '.join(a.get('choices') or []) or 'コメント'})"))
            if str(a.get('relayed_at') or '')[:16] > since:
                events.append((str(a['relayed_at'])[:16], f"{', '.join(a.get('relayed_to') or []) or layers.child_word()} へ渡した"))
    for r in (reports.get(child) or []) if child else []:
        if str(r.get('at') or '') > since:
            events.append((str(r['at']), f"{child} から報告「{' '.join(str(r.get('text')).split())[:40]}」"))
    for at, subject in (inbox.get(child) or []) if child else []:
        if at > since:
            events.append((at, f"{child} から連絡「{str(subject)[:40]}」"))
    if not events:
        return None
    at, what = min(events)
    return f'作業中: {at[5:]} {what}'


# 一覧の優先の種類と期限の書き方 (coord.py の sort_todo・担当の coord-checkpoint check が使う)
# 優先の種類はレイヤーの値 priority_order (config.json の priority_order で差し替えられる)。
# 急ぐ (due) は重要の並びに入れない: 急ぎの軸と重要の軸は別 (4 象限)
def priority_order():
    return tuple(layers.value('priority_order') or ())


DUE_FORM = re.compile(r'^\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?$')


def spaced(word):
    """日本語の文の中に置く語。英字の語は前後を 1 字空ける (日本語の文に英字の語を挟むときの書き方。アダプターの言葉が英字のときに使う)"""
    return f' {word} ' if str(word).isascii() else str(word)


# ---- 一覧の本文を塊で出さない ----
# ダッシュボードは本文の 1 行を 1 段落で描く。止めると窓口の手間が増えるので、保存するときに文の終わりで改行する
WRAP_MIN_CHARS = 150
WRAPPED_FIELDS = ('why', 'checked', 'reply', 'how')
LIST_LINE = re.compile(r'^\s*([-*・•]|\d+[.)．])\s')
OPEN_BRACKETS, CLOSE_BRACKETS = '「『（(【［[', '」』）)】］]'


def unwrapped_line_head():
    """折らない行の頭 (1 行で読む形の行。レイヤーの値 UNWRAPPED_LINE_HEADS の正規表現の並び)。無ければ何にも当たらない。使うときに読む"""
    heads = tuple(layer_value('UNWRAPPED_LINE_HEADS', ()) or ())
    return re.compile(r'\s*(' + '|'.join(heads) + ')' if heads else r'(?!x)x')


def break_sentences(text):
    """150 字を超える行を、括弧の外の「。」で改行する。表の行・箇条書きの行 (切ると 2 文目から箇条を外れる)・コードの囲みの中は触らない"""
    if not isinstance(text, str):
        return text
    out, fenced, head = [], False, unwrapped_line_head()
    for line in text.split('\n'):
        if line.lstrip().startswith('```'):
            fenced = not fenced
        # レイヤーが 1 行で読む形と決めた行 (unwrapped_line_head) は折らない
        # (折ると、続きの行が別の欄の長さに数えられる)
        if fenced or len(line) <= WRAP_MIN_CHARS or line.lstrip().startswith('|') or LIST_LINE.match(line) or head.match(line):
            out.append(line)
            continue
        depth, start, parts = 0, 0, []
        for i, ch in enumerate(line):
            if ch in OPEN_BRACKETS:
                depth += 1
            elif ch in CLOSE_BRACKETS:
                depth = max(0, depth - 1)
            elif ch == '。' and depth == 0:
                parts.append(line[start:i + 1])
                start = i + 1
        parts.append(line[start:])
        indent = line[:len(line) - len(line.lstrip())]
        out += [indent + p.strip() for p in parts if p.strip()]
    return '\n'.join(out)


def wrap_item_text(item):
    """一覧のチケットの本文の欄を改行してから保存する"""
    for k in WRAPPED_FIELDS:
        if isinstance(item.get(k), str):
            item[k] = break_sentences(item[k])
    return item


# ---- 答え済みのチケットを一覧に戻さない ----
# 選択肢の頭が済んだ・送った、または末尾が要らない・やめる。「不要な列を消して A案で進める」は進める答え (途中の「不要」で当てない)
# 「いらない。閉じる」「もう不要になった」も済み。「いらない欄を外して」「不要な列を消して」は語の後ろが続くので当てない
DONE_ANSWER = re.compile(r'^(済んだ|送った|貼った)|(いらない|要らない|不要(に(なった|なる))?|やめる|取り下げる?)(?=$|[。、,，\s])')
ANSWER_NOTE = re.compile(r'\s*[\(（][^)）]*[\)）]?\s*$')  # 選択肢の末尾の「(推奨)」「(おすすめ)」


def is_decided_answer(a):
    """選択肢を押した答え (コメントだけの答えでない)"""
    return bool(a.get('choices')) and a['choices'][0] != 'コメント'


def latest_answer_is_decision(item_id, answers):
    """チケットへの最後の答えが選択肢の答えか (後からコメントが来ていれば、窓口が直して出し直してよい)"""
    mine = [a for a in answers if a.get('question_id') == item_id]
    return bool(mine) and is_decided_answer(max(mine, key=lambda a: str(a.get('at') or '')))


def choice_with_request(a):
    """選択肢を押し、文も添えた答えか。添えた文は依頼・質問・指摘のことが多く、語で見分けると取りこぼすので文の有無で見る"""
    return is_decided_answer(a) and bool(str(a.get('note') or '').strip())


def latest_answer_is_done(item_id, answers):
    """チケットへの最後の答えが「済んだ」「いらない」か。「担当に見積もらせて」のような答えは、結果を返す出し直しが続くので含めない"""
    mine = [a for a in answers if a.get('question_id') == item_id]
    if not mine:
        return False
    last = max(mine, key=lambda a: str(a.get('at') or ''))
    return is_decided_answer(last) and is_done_choice(last['choices'][0])


def is_done_choice(label):
    return bool(DONE_ANSWER.search(ANSWER_NOTE.sub('', str(label or '')).strip()))


# 返事が答えでなく作業中の通知か (「調査させています」「担当に頼んでいます」「結果が来たら答えます」)。
def progress_reply():
    """作業中の通知の言い方の正規表現 (担当の呼び名は使う時に読む)"""
    return re.compile(r'(調べ|調査|確かめ|確認|聞か|作ら|直さ|試さ|見せ|洗い出さ)させ(て|る)|' + re.escape(layers.child_word()) + r'に.{0,30}(頼ん|頼みま|送っ|渡し|させ)|'
                      r'(調べ|調査し|確かめ|確認し|問い合わせ|探し)て(い|お)ます|結果が(来|出|届)たら|分かり次第|返事を待|待っています|追って(答え|知らせ|通知|返)|後で答え')


# 使役の作業中の形を一般の形で拾う (「見積もらせています」「測らせています」「まとめさせています」)。動詞を並べると言い換えで抜ける。
# 「合わせています」「通知しています」「済ませています」は使役でない
CAUSATIVE_IN_PROGRESS = re.compile(r'(?<!合)(?<!知)(?<!済)(?<!任)(させ|[さらわかまたなばが]せ)て(い|お)ます')
# 待たせる言い方。「お待たせしました」は答えの頭なので入れない
WAIT_REPLY = re.compile(r'お待ちください|お待ち下さい|お待たせして(い|お)ます|しばらく(お待ち|かかり|時間)')
# 先の約束 (「できたらこのチケットを書き直して出します」)
PROMISE_REPLY = re.compile(r'(でき|終わ|揃|そろ|届い|来|仕上が)(たら|次第).{0,60}(出し|出します|書き直|答え|知らせ|通知|戻し|返し)')
# これからする予定の言い方 (「作り直させます」「出し直します」「聞き直します」「<人>に頼む形に変えます」)。答えが書かれていても、
# 「更新日時で代用します」「0.15% です」のような答えの言い方は入れない
PLAN_REPLY = re.compile(r'(?<!合)(?<!知)(?<!済)(させ|[さらわかまたなばが]せ)ます|'
                        r'(作り|出し|聞き|書き|撮り|調べ|やり|見積もり|組み|測り|調査し|構築し|確認し)直(します|させ)|(直|調べ|調査|確かめ|確認|見積も|洗い出)(します|ります)(?!か)|'
                        r'(形|案|方針|やり方)に変えます')
# 言い切った答えの文 (「<タスク管理> は動かしていません。」)。これで始まる返事は、後ろの作業中の一言 (「本文に戻させています」) で待ちへ移さない
ANSWER_SENTENCE = re.compile(r'(ません|でした|ました|です|ある|ない|いる)$')
# 済んだことを書いて終わる返事 (「担当に確認させ、結果は本文に足しました」) は答え
REPLY_DONE = re.compile(r'(足し|直し|書き|入れ|反映し|まとめ)ました[。.]?\s*$')


# 本人が選択なしのコメントだけを返したら、球は AI の側にある (作り直し・調査・言い直し・閉じる)。
# そのまま「あなたがやること」に残すと、本人はやることの無いチケットを見続ける。
# 語で拾う形は、短い感想のような作り直し・閉じる待ちを多く取りこぼすのでやめた


def owner_hands_back(entry):
    """球が AI の側にある答えか: 選択なしのコメントだけか、替わる前の内容を見て選んだ物 (late。窓口が合わせる)。(「あなたの作業」のチケットのコメントは choices に「コメント」が入って届く。それは選択に数えない)"""
    if not isinstance(entry, dict) or [c for c in entry.get('choices') or [] if c != 'コメント']:
        return False
    return bool(str(entry.get('note') or '').strip() or entry.get('late'))


def hide_while_ai_works(state, entry, now_str):
    """球を返したコメントのチケットを、一覧 (todo) から本人に見えない待ち (todo_waiting) へ移す。移したら True。
    窓口が返事 (todo edit --field reply) を書くと、今までどおり一覧へ戻る。
    「今週はやらない」のような見送りは AI の作業ではないので、先に coord_hold.take_answer が保留として閉じ、言った時期の点検を足す (ここには来ない)"""
    if not owner_hands_back(entry):
        return False
    todo = state.get('todo') or []
    i = next((k for k, t in enumerate(todo) if isinstance(t, dict) and t.get('id') == entry.get('question_id')), None)
    if i is None:
        return False
    t = todo.pop(i)
    t['waiting_since'] = t.get('waiting_since') or now_str
    t['waiting_reason'] = '本人のコメントで AI の側の作業に戻った (窓口のスクリプトが一覧から外した): ' + coord_cut.cut(entry.get('note') or ' / '.join((entry.get('late') or {}).get('choices') or []), 120, both_how(entry.get('question_id')))
    state.setdefault(TODO_WAITING, []).append(t)
    return True


# 文の区切り (小数の点は区切らない)
SENTENCE_END = r'[。！？!?\n]'
# 最初の文で、このチケットを直したと言い切る言い方 (「受け入れました」「取り入れました」は直したことの言い切りでない)
REPLY_DONE_FIRST = re.compile(r'(?<!受け)(?<!申し)(?<!取り)(足し|直し|書き|入れ|反映し|まとめ)ました$')
# 別の件の一言 (「開く先の動画が再生されない件は、担当が原因を調査しています」)
SIDE_NOTE = re.compile(r'(件|話)(は|も|について)')


def _earliest(matches):
    hits = [m for m in matches if m]
    return min(hits, key=lambda m: m.start()).group(0) if hits else None


def progress_hit(text):
    """返事を作業中の通知と読んだ言い回し (読まなければ None)。窓口に、なぜ一覧へ戻さなかったかを見せるのに使う"""
    text = str(text or '')
    if REPLY_DONE.search(text):
        return None
    sentences = [x.strip() for x in re.split(SENTENCE_END, text.strip()) if x.strip()]
    first = sentences[0] if sentences else ''
    if REPLY_DONE_FIRST.search(first):
        # 最初の文でこのチケットを直したと言い切った返事は、最初の文の中の使役 (「担当に確認させ、…足しました」) を見ず、
        # 後ろの文のうち別の件の一言も見ない。同じチケットの残り (「合計の行はまだで、作り直させています」「お待ちください」) は拾う
        # (後ろの別の件の「調査しています」でチケットを待ちに残し、担当に同じ下書きを送り直させた)
        rest = '。'.join(x for x in sentences[1:] if not SIDE_NOTE.search(x))
        return _earliest((progress_reply().search(rest), PROMISE_REPLY.search(rest), PLAN_REPLY.search(rest),
                          CAUSATIVE_IN_PROGRESS.search(rest), WAIT_REPLY.search(rest))) if rest else None
    # 使役・待たせる言い方は、言い切った答えで始まる返事なら最初の文だけで見る。
    # 「<タスク管理> は動かしていません。…本文に戻させています。」は答えの後に作業中の一言を足した返事。
    scope = first if ANSWER_SENTENCE.search(first) else text
    return _earliest((progress_reply().search(text), PROMISE_REPLY.search(text), PLAN_REPLY.search(text),
                      CAUSATIVE_IN_PROGRESS.search(scope), WAIT_REPLY.search(scope)))


def is_progress_reply(text):
    return progress_hit(text) is not None


TODO_WAITING = 'todo_waiting'  # 本人に見えない待ち。担当の結果が来て本文を直すか、答えを返事に書くと一覧へ戻る
TODO_WAITING_DUE_S = 2 * 3600


def why_with_decide(item):
    """本人に見せる説明。何を決める・何をするチケットかを先頭に出す"""
    heading = '決めること' if item.get('kind') == 'question' else 'やること'
    mark = layers.heading_mark()
    lead = f"{mark} {heading}: {item.get('decide', '')}"
    why = str(item.get('why') or '')
    # 一度公開したチケットを下書きに戻して出し直すと重なる。もう付いていれば足さない
    if why.startswith(f'{mark} 決めること:') or why.startswith(f'{mark} やること:'):
        return why
    # 下書きが本文の途中に同じ文の行を書いていると 2 回出る。同じ文だけ除く (違う文は中身があるかもしれないので残す)
    lines = why.split('\n')
    rest = [x for x in lines if x.strip() != lead.strip()]
    if len(rest) < len(lines):
        why = re.sub(r'\n{3,}', '\n\n', '\n'.join(rest)).strip('\n')
    return f"{lead}\n\n{why}"


AUDIT_KINDS = ('見出し・文脈が分からない', '長い・重い', '図がない', '質問でも作業でもない', '本人の手間', '聞かなくてよいことを聞いた', '後回しの案',
               '手段の比較', '確認せずに載せた', '抜け・埋もれ', '言葉の読み替え', '言葉の向き先の読み違い', 'item_reader を省いた', '手順を守らない', '権限の境界')


def audit_kinds():
    """監査役がチケットの差し戻しを分ける種類 (audit-log --kind)。レイヤーの値 audit_kinds (並び) で替える。既定は AUDIT_KINDS"""
    return tuple(layers.value('audit_kinds') or AUDIT_KINDS)


# 本人の差し戻しが続く担当の見た目のチケットは、作った担当とは別の目で見比べてから出す
# (差し戻しを渡すだけでは、出す前に作った担当以外が見た目の質を見ない。別の目は経緯を知らない別の判定役)
SECOND_EYE_HOURS = 12


def item_child(item):
    return (item or {}).get('child') or (item or {}).get('task')


def recent_owner_rejections(rows, items, child, now_s, hours=SECOND_EYE_HOURS):
    """その担当のチケットへの本人の差し戻しで、直近 hours 時間のもの (rows は取り消しを除いた audit-log)"""
    since = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s - hours * 3600))
    owner_of = {i.get('id'): item_child(i) for i in items}
    return [r for r in rows if r.get('by', 'owner') == 'owner' and str(r.get('at'))[:16] >= since
            and owner_of.get(r.get('item')) == child]


# 窓口から担当へ本人の言葉を渡す文の欄。relay_text と send --owner-words が同じ見出しを使う
OWNER_WORDS_HEADING = '【本人の言葉 (原文のまま)】'
# 本人の言葉の欄の見出しの下に付ける 1 行
OWNER_WORDS_NO_COPY = '(この欄はリポジトリに写さない。PR・commit・コード・文書には決定の番号と言い換えた要約で書く)'
COORD_NOTE_HEADING = '【窓口の補足 (本人の言葉ではない)】'
# 窓口が足した作業を補足と分けて届ける見出し (本人が言っていない作業を本人の意図のように書かない)
COORD_ADDED_HEADING = '【窓口が足した作業とその理由 (本人は言っていない)】'


def owner_words_text(words, note, added=''):
    """本人の原文・窓口の補足・窓口が足した作業を欄に分けた send の本文"""
    lines = [OWNER_WORDS_HEADING, OWNER_WORDS_NO_COPY] + [f'> {line}' for line in words.strip().splitlines()] + ['', COORD_NOTE_HEADING, note.strip()]
    if str(added or '').strip():
        lines += ['', COORD_ADDED_HEADING, added.strip()]
    return '\n'.join(lines)


# 窓口から担当へ送る本文の頭書き。担当の会話では利用者の発言と同じ形で届くので、無いと本人の指示と取り違える。
# COORD_HEAD・AUTO_HEAD は頭書きの頭 (届いた文の見分けは startswith でこれを見る。coord_chat.other_prefixes)
COORD_HEAD = '窓口から'
COORD_HEADER = COORD_HEAD + 'です。'
# 監視・ダッシュボードが自動で送る文の頭書き。本人の指示でないと分かる書き方にする
AUTO_HEAD = 'ダッシュボードからの自動通知'
AUTO_HEADER = AUTO_HEAD + 'です (本人の指示ではありません)。'


def with_coord_header(text):
    """窓口からの頭書きを先頭に付ける。もう付いていれば付けない"""
    return text if text.lstrip().startswith((COORD_HEAD, *layers.scripts_heads(), AUTO_HEADER)) else f'{COORD_HEADER}\n{text}'


def picked_late(answer):
    import coord_press  # 向こうがこのファイルを読むので、使う時に読む
    return coord_press.picked_late(answer)


def relay_text(title, answer, note, added=''):
    """本人の答えを担当へ渡す文。原文・窓口の補足・窓口が足した作業を分け、窓口の読みが本人の決定に見えないようにする"""
    lines = [f'【本人の答え (原文のまま)。{layers.child_word()}の成果物についての言葉として窓口が確認した】', OWNER_WORDS_NO_COPY]
    if title:
        lines.append(f'チケット: {title}')
    if answer.get('choices'):
        lines.append('選択: ' + ' / '.join(answer['choices']))
    if picked_late(answer):
        lines.append('選んだ物: ' + picked_late(answer))
    if (answer.get('note') or '').strip():
        lines += ['コメント:'] + [f'> {line}' for line in answer['note'].splitlines()]
    if note:
        lines += ['', COORD_NOTE_HEADING, note]
    if str(added or '').strip():
        lines += ['', COORD_ADDED_HEADING, added.strip()]
    return '\n'.join(lines)


def auto_relay_child(item, answer, children, moments):
    """窓口のスクリプトが担当へ渡してよい本人の答えなら渡す先の担当、だめなら None。
    渡すのは、選択だけの答えもコメントつきの答えも、チケットが question・担当がある・担当の画面に出た選択肢 (reply_choice) でないとき。
    承認の時点に当たるチケット (moments が空でない。どの承認かはレイヤーが決める)・外へ送る文のチケット・action のチケットは窓口が渡す。moments は coord_ask_gates.coordinator_moments(item)。
    how (答えた後の動き) の無いチケットも渡す: 本人の答えは窓口の作業列を通さず担当へその場で届ける。
    コメント付きの答えも渡す。本人の原文と、どのチケットへの答えか (題と決めること) だけを付け、窓口の補足は付けない (要れば窓口が後から send で送る)"""
    choices = answer.get('choices') or []
    if answer.get('relayed_at') or answer.get('processed_at') or (answer.get('late') and not answer['late'].get('adopted')):
        return None  # 替わる前の内容への答えは、窓口が今の内容に合わせてから渡す
    if is_comment_answer(answer) and not (answer.get('note') or '').strip():
        return None  # 文の無いコメントは渡す内容が無い
    if not item or item.get('kind') != 'question' or layers.renamed_fields('item', item).get('reply_choice') or moments or is_outgoing(item):
        return None
    child = item.get('child')
    return child if child in (children or {}) else None


NOTE_LENGTHS = 'note-lengths.jsonl'  # 窓口が担当へ本人の言葉を渡すたびの、本人の言葉と窓口の補足の字数 (統計の画面に日ごとに出す)


def record_note_length(kind, child, owner_text, note_text, dash=None):
    """本人の言葉と窓口の補足の字数を 1 行残す (統計の画面)"""
    dash = dash or DASH
    if not os.path.isfile(os.path.join(os.path.dirname(dash), 'config.json')):
        return  # 窓口のフォルダでない (スキルの雛形をテストで動かしたときなど) には書かない
    row = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'kind': kind, 'child': child,
           'owner_chars': len(str(owner_text or '').strip()), 'note_chars': len(str(note_text or '').strip())}
    try:
        with open(os.path.join(dash, NOTE_LENGTHS), 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
    except OSError:
        pass  # 記録が書けなくても送った連絡は取り消さない


def note_lengths_by_day(dash=None):
    """日ごとの {day: {sends, owner_chars, note_chars}}"""
    out = {}
    for r in read_jsonl(os.path.join(dash or DASH, NOTE_LENGTHS)):
        try:
            day = str(r['at'])[:10]
            d = out.setdefault(day, {'sends': 0, 'owner_chars': 0, 'note_chars': 0})
            d['sends'] += 1
            d['owner_chars'] += int(r.get('owner_chars') or 0)
            d['note_chars'] += int(r.get('note_chars') or 0)
        except (ValueError, TypeError):
            continue
    return out


def is_comment_answer(answer):
    """選択肢を選ばずに文で答えたか、選択に文を添えたか"""
    choices = answer.get('choices') or []
    return not choices or choices[0] == 'コメント' or bool((answer.get('note') or '').strip())


def closed_item_comment_note():
    """閉じたチケットへのコメントを渡す文に添える案内。閉じたチケットは返事の欄に書けないので、
    担当が自分のセッションに答えを書くだけでは本人に届かない"""
    return (f"このチケットはもう閉じていて、返事の欄に書けない。本人への答えは自分の{runtime.word('session_place')}に書いて終えず、"
            "作り直したチケットで出すか、窓口へ「本人へチャットで返して」と答えの文を添えて送る")


def reject_guide(note):
    """一覧のカードの差し戻し (「差し戻し: <理由>」で始まるコメント) の理由に、持ち主が決めた読み方 (値 reject_guides {理由: 文}) があればその文"""
    head = str(note or '').split('\n', 1)[0].strip()
    if not head.startswith('差し戻し: '):
        return ''
    return str((layers.value('reject_guides') or {}).get(head[len('差し戻し: '):].strip()) or '')


def auto_relay_comment_text(item, answer, decisions=None):
    """窓口のスクリプトが渡すコメントの文。本人の原文と、どのチケットへの答えか (題と決めることの 1 行) だけ。窓口の読みは足さない"""
    decide = next((ln.strip() for ln in str(item.get('decide') or '').splitlines() if ln.strip()), '')
    lines = [f'【本人のコメント (原文のまま)。{layers.scripts_word()}が渡した。窓口の補足は付いていない (要るときは窓口が後から送る)】', OWNER_WORDS_NO_COPY,
             f"チケット: {item.get('id') or '-'} {str(item.get('title') or '').strip()}"]
    if decide:
        lines.append(f'決めること: {decide}')
    picked = [c for c in (answer.get('choices') or []) if c != 'コメント']
    if picked:
        lines.append('選択: ' + ' / '.join(picked))
    lines += ['コメント:'] + [f'> {line}' for line in str(answer.get('note') or '').splitlines()]
    guide = reject_guide(answer.get('note'))
    if guide:
        lines += ['', f'差し戻しの理由の読み方 (持ち主が理由のボタンごとに決めた文。{layers.scripts_word()}が添えた): {guide}']
    if str(item.get('status') or '') == 'closed':
        lines += ['', closed_item_comment_note()]
    if decisions is None:
        decisions = read_json(os.path.join(DASH, 'decisions.json'), []) + owner_words_as_notes()
    past = past_owner_words(answer.get('note'), decisions, exclude_question=answer.get('question_id'))
    if past:
        lines += ['', f'同じ言葉が出た本人の前の言葉 ({layers.scripts_word()}が探した。当てはまるかは担当が読む。答える前に、この言葉と食い違う推しや理由を書いていないかを見る):'] + past
    return '\n'.join(lines)


# 本人のコメントの語で、前の本人の言葉を探すときに外す語 (どの話にも出るので手がかりにならない)
PAST_WORDS_COMMON = {'本人', 'チケット', 'チケット', '機能', '画面', '確認', '必要', '今回', '自分', '担当', '窓口', '時間', '場合', '感じ', '意味', '全部', '最初'}
PAST_WORDS_MAX = 5


def comment_terms(text):
    """本人のコメントから探す語: 漢字 2 字以上・カタカナ 2 字以上・英数 3 字以上の続き。
    カタカナ 2 字 (「メモ」など) は、前の言葉に少ししか出ないときだけ当てる (past_owner_words が数える)"""
    terms = set(re.findall(r'[一-龥々]{2,}|[ァ-ヴー]{2,}|[A-Za-z0-9]{3,}', str(text or '')))
    return {t for t in terms if t not in PAST_WORDS_COMMON}


SHORT_KANA_MAX_HITS = 5  # カタカナ 2 字の語は、前の言葉のこの数までにしか出ないときだけ手がかりにする (「ログ」「メモ」は外れる)


def owner_words_as_notes(path=None):
    """窓口のチャットの本人の発言 (owner-words.jsonl) を、決定のタスクと同じ形にする。
    チャットだけで言った本人の前の言葉は、決定の記録の文に無い"""
    out = []
    for r in (layers.renamed_fields('owner_words', x) for x in read_jsonl(path or os.path.join(DASH, 'owner-words.jsonl'))):
        # 一覧のチケットへの答えのコピー ([チケット … への答え]) は決定の記録に同じ物があるので外す
        if str(r.get('text') or '').strip() and not str(r.get('text')).lstrip().startswith('[チケット '):
            out.append({'id': r.get('id'), 'child': f"窓口のチャット ({r.get('place') or '-'})", 'answered_at': r.get('at'), 'note': r.get('text')})
    return out


def past_owner_words(note, decisions, exclude_question=None, limit=PAST_WORDS_MAX):
    """本人のコメントと語が重なる、前の本人の言葉 (決定の記録の note) を新しい順に最大 limit 行。
    前に本人が決めたことが担当に届かず、担当がそれと食い違う案を推すのを防ぐ"""
    terms = comment_terms(note)
    if not terms:
        return []
    texts = ['\n'.join(ln for ln in str(d.get('note') or '').splitlines() if not ln.lstrip().startswith('>'))
             for d in decisions or [] if isinstance(d, dict)]
    terms = {t for t in terms if not re.fullmatch(r'[ァ-ヴー]{2}', t) or sum(t in x for x in texts) <= SHORT_KANA_MAX_HITS}
    if not terms:
        return []
    hits = []
    for d in decisions or []:
        if not isinstance(d, dict):
            continue
        # 「> 」で始まる行は本人が引いた AI の文なので、本人の言葉として当てない
        text = '\n'.join(ln for ln in str(d.get('note') or '').splitlines() if not ln.lstrip().startswith('>')).strip()
        if not text or (exclude_question and d.get('question_id') == exclude_question) or text.strip() == str(note or '').strip():
            continue
        shared = {t for t in terms if t in text}
        # 長い語 (4 字以上) なら 1 つ、短い語だけなら 2 つ重なったときに拾う
        if not shared or (len(shared) < 2 and max(len(t) for t in shared) < 4 and not any(re.fullmatch(r'[ァ-ヴー]{2}', t) for t in shared)):
            continue
        at = str(d.get('answered_at') or d.get('chat_at') or '')
        hits.append((len(shared), at, d, text))
    hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
    out = []
    for _, at, d, text in hits[:limit]:
        one = ' '.join(text.split())
        one = one if len(one) <= 140 else one[:139] + '…'
        out.append(f"- {at[_MD_HM].replace('-', '/')} {d.get('id') or '-'} (担当 {d.get('child') or '-'}): 「{one}」")
    return out


def auto_relay_note(item):
    """窓口のスクリプトが渡す文の窓口の補足。根拠は答えたチケットで、目的は推して書かない"""
    return (f"根拠: チケット {item.get('id') or '-'} ({str(item.get('title') or '').strip()}) への本人の答え\n"
            f"答えた後の動き: {str(item.get('how') or '').strip() or '担当がチケットの説明どおり決める'}\n({layers.scripts_word()}が渡した。窓口は読んでいるが、この文は窓口が書いていない)")


def child_for_branch(head, config):
    """PR のブランチを今持っている担当の名前。担当の worktree の今のブランチと確認する。見つからなければ None。
    git を使う (担当の worktree で git branch --show-current を読む。git はコアの前提)"""
    for child in (config or {}).get('children') or {}:
        wt = resolve_worktree(child, config)
        if not wt:
            continue
        try:
            br = subprocess.run(['git', '-C', wt, 'branch', '--show-current'], capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if br and br == head:
            return child
    return None


def worktree_parent(config):
    """担当の worktree を並べるフォルダ (レイヤーの値 child_worktree_parent。既定は窓口の worktree と同じフォルダ)。分からなければ ''"""
    root = str((config or {}).get('coordinator_worktree') or '').rstrip('/')
    return os.path.expanduser(str(layers.value('child_worktree_parent') or '')) or (os.path.dirname(root) if root else '')


def resolve_worktree(value, config):
    """一覧のチケットの open の worktree を絶対パスにする。名前 (<担当の名前>) は担当の worktree を並べるフォルダの中
    (レイヤーの値 child_worktree_parent。既定は窓口の worktree と同じフォルダ = 担当の worktree は窓口の隣に作る)、空なら窓口の worktree。無ければ None"""
    v = str(value or '').strip()
    root = str((config or {}).get('coordinator_worktree') or '').rstrip('/')
    if v.startswith('/'):
        return v
    if not v:
        return root if root and os.path.isdir(root) else None
    if root and os.path.basename(root) == v:
        return root
    parent = worktree_parent(config)
    sibling = os.path.join(parent, v) if parent else ''
    return sibling if sibling and os.path.isdir(sibling) else None


def busy_load_per_cpu():
    """1 分平均が CPU の数のこの倍を超えたら「PC が混んでいる」(混んでいる時に生きている server.py を止めない)。
    レイヤーの値 busy_load_per_cpu で替える (既定 2.0)。監視 (sync_live) と server.py はここから読む"""
    return float(layers.value('busy_load_per_cpu', 2.0))


def draft_due_s():
    """下書きに置いた (直した) 時刻からこの秒数を過ぎたら、窓口の待ちに数えて通知する (DRAFT-DUE と詰まりのグラフの両方)。
    置いた直後の下書きは窓口が item_reader に回している途中。レイヤーの値 draft_due_s で替える (既定 1800)"""
    return int(layers.value('draft_due_s', 1800))


def machine_busy(load=None, cpus=None, per_cpu=None):
    """(PC が混んでいるか, 1 分平均)。監視 (sync_live) と server.py の両方が、混んでいる時に待ちを延ばすのに使う。
    per_cpu を渡さなければ busy_load_per_cpu()"""
    per_cpu = busy_load_per_cpu() if per_cpu is None else per_cpu
    try:
        load1 = os.getloadavg()[0] if load is None else load
    except OSError:
        return False, 0.0
    return load1 > (cpus or os.cpu_count() or 1) * per_cpu, load1


def probe_server(port, timeout=5):
    """(答えたか, 内容)。内容は HTTP の番号か例外の名前"""
    import urllib.error
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=timeout) as r:
            return r.status == 200, f'HTTP {r.status}'
    except urllib.error.HTTPError as e:
        return False, f'HTTP {e.code}'
    except Exception as e:  # noqa: BLE001  落ちた・答えない・つながらない を区別して残す
        return False, type(e).__name__ + (f' {e}' if str(e) else '')


def service_pid(cfg, name):
    """restart.sh が常駐の仕組みに載せた <name> の今の pid。載っていない・読めない・仕組みが無ければ None"""
    return machine.service_pid(cfg, name)


def pid_alive(pidfile):
    """dashboard/<pidfile> の pid が生きていればその pid、無いか死んでいれば None"""
    try:
        pid = int(open(os.path.join(DASH, pidfile)).read().strip())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def needs_handoff(url):
    """実行環境の handoff スクリプトを経由して開く URL か。形はプロジェクトのレイヤーの値 handoff_urls (正規表現。PR 環境など)。
    本人のブラウザで URL をそのまま開く種類 browser では、ログインも Basic 認証も通らない"""
    pat = layers.value('handoff_urls')
    return bool(pat) and bool(re.search(str(pat), str(url or '').split('|', 1)[0].strip()))


def opens_in_view(url):
    """本人のブラウザでなく、実行環境の画面 (窓口の worktree のタブ) で開く URL か。ログインの引き渡しが要る形 (handoff_urls) と、
    プロジェクトのレイヤーの値 view_urls (正規表現。本人が実行環境の画面で読むと決めた外のサイト。PR のページなど) に当たるもの。
    チケットの open に kind browser で書かれていても、本人のブラウザには回さない"""
    if needs_handoff(url):
        return True
    pat = layers.value('view_urls')
    return bool(pat) and bool(re.search(str(pat), str(url or '').split('|', 1)[0].strip()))


def is_outside_site(url):
    """この PC の外のサイトの URL か (http・https で、localhost でない)"""
    u = str(url or '').split('|', 1)[0].strip()
    try:
        return u.startswith(('http://', 'https://')) and urlparse(u).hostname not in (None, 'localhost', '127.0.0.1', '::1', '0.0.0.0')
    except ValueError:  # URL として読めない
        return False


def opens_without_login(url, timeout=2):
    """ログインも Basic 認証も要らないページか。ローカルの HTML と、localhost で同じパスのまま 200 を返すページ (モックや文書のビューア)と、
    実行環境の画面で読むと決めた外のサイト (値 view_urls。PR のページなど) のうちログインの引き渡し (handoff_urls) の要らないもの。
    外のサイトのログインは実行環境の画面が持っていて引き渡しはしないので、引き渡しのスクリプトを通すと起動と読み込みの待ち (5〜30 秒) だけが増える。
    プロジェクトのレイヤーの値 login_urls (正規表現。引き渡しでログインするサイト) があれば、それに当たらない外のサイトは全部、引き渡しを通さない。無ければ、外のサイトは view_urls のほか引き渡しを通す。
    ログインが切れていれば、開いた後の確認 (パスワード欄のある別のパス) が開けなかったと返す"""
    if not needs_handoff(url) and layers.value('view_urls') and opens_in_view(url):
        return True
    if is_outside_site(url) and not needs_handoff(url):
        pat = layers.value('login_urls')
        return bool(pat) and not re.search(str(pat), url.split('|', 1)[0].strip())
    if url.startswith('/'):
        return url.lower().endswith(('.html', '.htm')) and os.path.isfile(url)
    if not url.startswith(('http://localhost:', 'http://127.0.0.1:')):
        return False
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200 and urlparse(r.geturl()).path == urlparse(url).path
    except Exception:  # noqa: BLE001  確認できなければ、ログインが要るページとして扱う
        return False


OWNER_WORK_SECTION = 'human'  # 作業の記録の「本人にしかできないこと」。どの窓口でも同じキー
ANSWER_PENDING_S = 600  # 本人の答えが処理されないまま 10 分たったら通知する


def owner_work_due(state, now, lowered=None, answers=None):
    """本人の作業のタスクのうち、約束の時刻を過ぎても一覧に見えていないもの [(タスク, 理由)]。時刻の無いタスクも出す。now は 'YYYY-MM-DD HH:MM'。
    閉じたチケットは、本人が答えた記録 (answers) があるときだけ済んだとみなす"""
    now_full = now + ':59' if len(now) == 16 else now
    lowered = marks_by_item(read_json(LOWERED, {}) if lowered is None else lowered, state)  # 下げた状態はタスクに付く
    answers = read_json(ANSWERS, []) if answers is None else answers
    down = {k for k, v in lowered.items() if not v.get('until') or v['until'] > now_full}
    answered = {a.get('question_id') for a in answers}
    items = state.get('todo', []) + state.get('questions', [])
    is_open = lambda t: t in state.get('todo', []) and t.get('status', 'open') not in ('closed', 'done')  # noqa: E731
    listed = {t['ledger_row'] for t in items if t.get('ledger_row') and is_open(t) and t.get('id') not in down}
    listed |= {t['ledger_row'] for t in items if t.get('ledger_row') and not is_open(t) and t.get('id') in answered}
    out = []
    for r in (state.get('ledger') or {}).get(OWNER_WORK_SECTION, []):
        if str(r['id']) in listed:
            continue
        if not r.get('show_at'):
            out.append((r, '一覧に出す約束の時刻が無い (ledger set --show-at)'))
        elif r['show_at'] <= now:
            hidden = any(t.get('ledger_row') == str(r['id']) for t in state.get('todo', []))
            out.append((r, f"{r['show_at']} に一覧に出す約束" + (' (本人が下げていて見えていない)' if hidden else '')))
    return out


def answers_pending(answers, now_s, wait_s=ANSWER_PENDING_S):
    """処理されないまま wait_s たった本人の答え [(番号, 答え)]"""
    cutoff = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s - wait_s))
    return [(i, a) for i, a in enumerate(answers) if not a.get('processed_at') and (a.get('at') or '') <= cutoff]


def pr_waits(row):
    """タスクが待っている最中の PR (coord_waits の pr: の待ち)。「#<番号>」か「<別名>#<番号>」の並び"""
    return [str(w.get('check'))[3:] for w in row.get('waits') or [] if isinstance(w, dict) and w.get('state') == 'waiting' and str(w.get('check')).startswith('pr:')]


def ledger_due_rows(state, now):
    """見直しの時刻が来たタスクを、古い順に返す。now は 'YYYY-MM-DD HH:MM'。時刻のないタスクは期限切れとして扱う。
    ただし PR が入るのを待つタスクは、入れば監視が担当を再開させ、期限が過ぎれば窓口へ出す (coord_waits) ので、時刻が無くても出さない"""
    rows = [(sec, r) for sec, items in (state.get('ledger') or {}).items() for r in items
            if (r['revisit_at'] <= now if r.get('revisit_at') else not pr_waits(r))]
    return sorted(rows, key=lambda x: x[1].get('revisit_at') or '')


CHILD_ASK_NOTE_MIN = 15


CLOSED_STAGES = ('閉じた', '本人が消した')  # 閉じた担当のカードの段階の書き出し 


# ---- 毎日の材料の読み直し (INTAKE-DUE) ----
# 入口を読むのは取り組みの始めの 1 回だけにしない (SKILL.md の入口の決まり)。毎日決まった時刻に、その日の入口 (議事録・チャット) を読み、地図に足したかを残す
# 時刻はレイヤーの値 intake_times (config.json の intake_times で差し替えられる)
INTAKE_LOG = 'intake.jsonl'


def intake_times():
    return tuple(layers.value('intake_times') or ())


INTAKE_RENOTIFY_S = 3600


def intake_rows(dash=None):
    return read_jsonl(os.path.join(dash or DASH, INTAKE_LOG))


def intake_due_slot(rows, times, now_tm):
    """今日の時刻のうち、過ぎていて、その後に読み直しの記録が無い最後のもの (「YYYY-MM-DD HH:MM」)。無ければ None"""
    today = time.strftime('%Y-%m-%d', now_tm)
    now = time.strftime('%H:%M', now_tm)
    passed = [f'{today} {t}' for t in sorted(times) if t <= now]
    if not passed:
        return None
    slot = passed[-1]
    return None if any(str(r.get('at') or '') >= slot for r in rows) else slot


def _squash(text):
    return re.sub(r'\s+', '', str(text or ''))


# 本人が窓口へ返すもの (補足欄に貼る) と、AI がするコピーは当たらない
PASTE_NOT_FOR_OTHERS = re.compile(r'補足欄?に.{0,6}貼|AI\s*が.{0,12}コピー')


OUTGOING_ACTION = re.compile(r'送る|送って|送り|返事|返信|文面|への文|宛ての?文|に出す文|メールの文')


def outgoing_target():
    """相手に送る文の宛先の言い方。一般の言い方に、チャットの呼び名 (値 chat_words) と、ほかのやりとりの場の名前 (値 outgoing_channels) を足す"""
    words = list(layers.value('chat_words') or ['チャット']) + list(layers.value('outgoing_channels') or ())
    return re.compile(r'さん|様|宛|お客|先方|社(?!員)|チーム|メール' + ''.join('|' + re.escape(w) for w in words))


OUTGOING_OVERRIDE = re.compile(r'人に送る文ではない\s*[:：]\s*\S')
CROSS_CHECK_MODEL = 'strong'  # 人に送る文は数が少ない。読み落としの方が高くつく


def run_reading(prompt, model=None, timeout=None):
    """材料だけを渡して LLM に 1 回読ませる (coord_item_checks の読み手。試験はここを差し替える)"""
    import coord_item_checks
    return coord_item_checks.run_reading(prompt, model, timeout)


def chat_name():
    """チャットの呼び名 (レイヤーの値 chat_name。無ければ「チャット」。使うときに読む)。呼び名を読むのはここだけ"""
    return layers.value('chat_name') or 'チャット'


def cross_check_prompt():
    return """あなたは、この文の経緯を何も知らない item_reader です。ローカルにあるのは「事実の表」(事実・出典・確かさ) と、ある人が相手に送る「文」だけです。
文の中の事実の主張 (誰が・いつ・何をした・どういう状態か・数・日付) を 1 つずつ表と突き合わせ、次に当たるものだけを返す。挨拶・お願い・言い回しの好みは対象外。
1. 表に無い: 文が事実として書いているのに、表のどの行にも無い
2. 確かさの格上げ: 表で「推測」か「未確認」の事実を、文が確かなこととして書いている (「〜と思います」「〜でしょうか」と書いていれば格上げではない)
3. 食い違い: 文と表で内容 (日付・数・誰が・何をした・状態) が違う
4. 出典が弱い: 表の行の出典が、誰の・いつの・どこの言葉か辿れない (「""" + chat_name() + """」「本人」だけで日時もやりとりの場所も無い等)
当たらなければ {"mismatches": []}。
形: {"mismatches": [{"kind": "表に無い|確かさの格上げ|食い違い|出典が弱い", "quote": "<文か表からそのまま引いた部分>", "why": "<40 字以内>"}]}
"""


def mark_outgoing_shown(item):
    """人に送る文のチケットを本人に見せたとき (一覧に出した・出ているチケットを直した)、今の文と表の指紋を突き合わせの記録の shown に足す"""
    path = item.get('cross_check')
    result = read_json(path, None) if path else None
    if not is_outgoing(item) or not isinstance(result, dict):
        return
    text, table = outgoing_text(item), _read(item.get('facts_table'))
    if not text or table is None:
        return
    h = outgoing_hash(text, table)
    if h not in (result.get('shown') or []):
        result['shown'] = list(result.get('shown') or []) + [h]
        write_json_atomic(path, result)


# item_reader・チェックへの「当たらない」の返し (チェックを通すための言葉) は、本人の画面に出ない欄 reader_reply へ移す。
# 確認したこと (checked) は本人の画面に出るため、チェックに向けた内部の言葉が本人に見えていた。チェックは checked と reader_reply の両方を読む (override_text)。
# 行の途中に書いた返しは、返しの所から行末までを移し、前の文は checked に残す
OVERRIDE_PHRASE = re.compile(r'(?:[^\s。、:：・「」()（）]{1,14}は当たらない|人に送る文ではない)\s*[:：]')


def split_reader_reply(item):
    """item の checked から「当たらない」の返しを reader_reply へ移す (item をその場で書き換えて返す)"""
    checked = str(item.get('checked') or '')
    keep, moved = [], []
    for line in checked.splitlines():
        m = OVERRIDE_PHRASE.search(line)
        if not m:
            keep.append(line)
            continue
        moved.append(line[m.start():].strip())
        head = line[:m.start()].rstrip()
        if head.strip(' -・*'):
            keep.append(head)
    if not moved:
        return item
    rest = '\n'.join(x.rstrip() for x in keep if x.strip())
    if rest:
        item['checked'] = rest
    else:
        item.pop('checked', None)
    item['reader_reply'] = '\n'.join(([str(item['reader_reply'])] if item.get('reader_reply') else []) + moved)
    return item


def override_text(item):
    """チェックを通す返しを探す文 (確認したこと と 本人の画面に出ない reader_reply)"""
    return str(item.get('checked') or '') + '\n' + str(item.get('reader_reply') or '')


def is_outgoing(item):
    """本人が相手に貼る・送る文を渡すチケットか (コピーのボタンがある・題か決めることが相手へ送る文のもの)"""
    if OUTGOING_OVERRIDE.search(override_text(item)):
        return False
    if any(isinstance(a, dict) and a.get('kind') == 'copy' for a in item.get('acts') or []):
        return True
    text = ' '.join(str(item.get(k) or '') for k in ('title', 'decide'))
    return bool(OUTGOING_ACTION.search(text) and outgoing_target().search(text) and not PASTE_NOT_FOR_OTHERS.search(text))


def outgoing_text(item):
    """コピーのボタンの文 (読めたものだけ)"""
    out = []
    for a in item.get('acts') or []:
        if isinstance(a, dict) and a.get('kind') == 'copy' and a.get('path'):
            try:
                with open(a['path'], encoding='utf-8') as f:
                    out.append(f.read())
            except OSError:
                continue
    return '\n\n'.join(t for t in out if t.strip())


def outgoing_hash(text, table):
    return hashlib.sha1((str(text) + '\n----\n' + str(table)).encode('utf-8')).hexdigest()


def _read(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read()
    except (OSError, TypeError):
        return None


@coord_trials.judged  # LLM を呼ぶ判定。試しの間は時間とトークンを残す
def cross_check_outgoing(item, out_path, run=None, now=None):
    """経緯を知らない item_reader (ツールを持たない LLM の 1 回の呼び出し) に事実の表と文を突き合わせさせ、結果を out_path に書く。結果の dict を返す"""
    text, table = outgoing_text(item), _read(item.get('facts_table'))
    if not text or table is None:
        raise ValueError('文のファイル (acts の copy) と事実の表 (facts_table) が要る')
    run = run or (lambda prompt: run_reading(prompt, CROSS_CHECK_MODEL))
    raw = re.sub(r'^```(?:json)?|```$', '', str(run(cross_check_prompt() + '\n事実の表:\n' + table[:8000] + '\n\n文:\n' + text[:8000])).strip()).strip()
    found = json.loads(raw).get('mismatches') or []
    hits = [m for m in found if isinstance(m, dict) and str(m.get('quote') or '').strip() and (str(m['quote']).strip() in text or str(m['quote']).strip() in table)]
    prev = read_json(out_path, {}) or {}
    h = outgoing_hash(text, table)
    versions = list(prev.get('versions') or [])
    if not versions or versions[-1].get('hash') != h:
        versions.append({'hash': h, 'at': now or time.strftime('%Y-%m-%d %H:%M')})
    result = {'hash': h, 'at': now or time.strftime('%Y-%m-%d %H:%M'), 'model': agent.model_of(CROSS_CHECK_MODEL), 'mismatches': hits, 'versions': versions,
              'shown': list(prev.get('shown') or [])}  # 本人に見せた案は突き合わせ直しても引き継ぐ
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    write_json_atomic(out_path, result)
    return result


def outgoing_rejection_counts(items, answers, classified, gate):
    """人に送る文のチケット (is_outgoing) と、そのチケットへの本人の差し戻しを日ごとに数え、gate (チェックを入れた時刻) の前後で率を出す。
    items: {id: チケット}、answers: answers.json、classified: rejections.json の classified ({答えの番号: {rejection, …}})"""
    out_items = {i: t for i, t in items.items() if is_outgoing({**t, 'checked': ''})}  # 「人に送る文ではない」と書いて通したものも数える
    days = {}
    side = {'before': {'items': 0, 'rejections': 0}, 'after': {'items': 0, 'rejections': 0}}
    for t in out_items.values():
        at = str(t.get('published_at') or t.get('drafted_at') or '')[:16]
        if not at:
            continue
        days.setdefault(at[:10], [0, 0])[0] += 1
        side['after' if at >= gate else 'before']['items'] += 1
    for k, c in (classified or {}).items():
        if not (isinstance(c, dict) and c.get('rejection')) or not str(k).isdigit() or int(k) >= len(answers):
            continue
        ans = answers[int(k)]
        if ans.get('question_id') not in out_items:
            continue
        at = str(ans.get('at') or '')[:16]
        days.setdefault(at[:10], [0, 0])[1] += 1
        side['after' if at >= gate else 'before']['rejections'] += 1
    for v in side.values():
        v['rate'] = f"チケット 1 件あたり {v['rejections'] / v['items']:.2f}" if v['items'] else 'チケットなし'
    return {'days': [(d, n[0], n[1]) for d, n in sorted(days.items())], **side}


OWNER_ASKING = re.compile(r'[?？]|って(何|なん)|なんだ|どこ|どう(なって|いう|する)|教えて')


def latest_comment(item_id, answers):
    """チケットへの答えのうち、本人がコメントを書いた最後のもの (無ければ None)"""
    mine = [a for a in answers if a.get('question_id') == item_id and str(a.get('note') or '').strip()]
    return max(mine, key=lambda a: str(a.get('at') or '')) if mine else None


# 担当が下書きを出し直しても、チケットに残す欄: 窓口とスクリプトが付ける物 (本人とのやりとり・出した時刻・持ち主と結び付き・閉じ方)。
# これ以外の欄は、下書きの物に全部置き換える。置き換える欄の方を並べると、後から足した欄が抜けて古いまま残り、
# 計画の指紋が古いままだと、本人の承認が前の計画に結び付く
KEPT_ITEM_FIELDS = frozenset((
    'id', 'status', 'source', 'from_child', 'draft_fields', 'child', 'task', 'new_task', 'ledger_row', 'thread', 'models',
    'drafted_at', 'draft_at', 'published_at', 'replaced_at', 'revised_at', 'revised_fields', 'quoted_comment_at', 'edited_by_coord', 'detail_moved',
    'reply', 'reply_at', 'reply_to', 'answers', 'answered_in', 'history', 'pr_head', 'pr_lines',
    'waiting_since', 'waiting_reason', 'wait_reason', 'flag_wait', 'held', 'closed_note', 'reissue_of', 'reask_of', 'closes', 'keeps', 'keep_reason', 'keep_off_area'))


# 窓口が決めたら残す欄 (何の承認か・優先の種類・期限・重要さ)。担当の下書きから来た値 (draft_fields にある) なら、新しい下書きに合わせる
WINDOW_DECIDES = ('approval', 'priority', 'due', 'important')


def draft_content(item):
    """担当の下書きのうち、チケットの内容になる欄 (空の欄と、チケットの側に残す欄を除く)"""
    return {k: v for k, v in layers.renamed_fields('item', item).items() if v not in (None, '', []) and k not in KEPT_ITEM_FIELDS}


def never_shown(item):
    """担当の下書きを一覧に出そうとして、出す前のチェックで閉じたチケットか (本人は 1 度も見ていない)"""
    return item.get('source') == 'child_item' and item.get('status') == 'closed' and not item.get('published_at')


REMADE = '作り直した: '  # コメントで作り直したチケットを一覧へ戻すとき、下書きに返事が無ければ入れる文の頭 (coord_route.replace_item)


def template_reply(reply, item):
    """返事が、作り直したことと題だけの定型の文か (空も含む)"""
    text = re.sub(r'^作り直し(た|ました)\s*[:：。]?\s*', '', str(reply or '').strip())
    return _squash(text) in _squash(item.get('title')) if text else True


def unanswered_question_errors(item, reply, answers, before=None):
    """本人のコメントが質問なのに、返事が定型の文か、その質問より前に書いた返事のままなら、一覧へ戻さない理由。
    本人は返事の欄で答えを読むので、答えが本文と図にあるだけでは「答えになっていない」と返ってくる。before は書き換える前のチケット"""
    before = before or item
    # 作業中の通知 (「担当に確認させています」) は答えでないので、その前の質問もまだ返していない
    since = str((None if is_progress_reply(before.get('reply')) else before.get('reply_at')) or before.get('published_at') or '')
    asked = [a for a in answers if a.get('question_id') == item.get('id') and str(a.get('at') or '') > since
             and coord_lang.pattern('asks_back').search(str(a.get('note') or ''))]
    same = str(reply or '').strip() == str(before.get('reply') or '').strip()
    if not asked or not (same or template_reply(reply, item)):
        return []
    at = str(max(str(a.get('at')) for a in asked))
    return [f"本人の {at[slice(5, 16)].replace('-', '/')} のコメントは質問なのに、返事の欄に答えが無い ("
            + ('前の返事のまま' if same and not template_reply(reply, item) else '「作り直した: <題>」のような定型の文では戻さない') + ')。'
            '返事の 1 文目に質問への答えそのものを書く (本文と図に答えがあっても、返事の欄だけで分かるように書く)']


def closed_question_errors(item, closing, answers):
    """置き換えて閉じるチケット closing に、まだ返していない本人の質問があるのに、新しいチケット item の返事に答えが無ければ止める理由。
    閉じると質問ごと本人の一覧から消えるので、同じ名前で戻すときと同じく、答えを新しいチケットの返事に書かせる"""
    reply = '' if is_progress_reply(item.get('reply')) else item.get('reply')
    return [f"置き換える {o['id']}: {e}" for o in closing for e in unanswered_question_errors({**o, 'title': item.get('title')}, reply, answers, o)]


# 出来事を待つタスクで、見直しの時刻が無く、状態が「変化なし」のもの。夜の整理が条件を確認せずに転記していないかを出す
# (待つ出来事がもう起きたのに「変化なし」が書き写され続ける)
CONDITION_WAIT = re.compile(r'(でき|入っ|終わっ|済ん|決まっ|立っ|出)た(ら|後)|の後(で|に)?(出|入|見|やる|進|再開)|まで(止め|待|置)|の後$|の後[。)]')
NO_CHANGE = re.compile(r'変化なし|変わりなし|動きなし')


# 担当のカードの「次」が過ぎた日時を指したまま。済んだのに次を直していないか、待つ出来事の後に手が止まっている。
# 括弧の中の日付は「(<月>/<日> の 5 本は入れた)」のように済んだ記録が多いので外す
CARD_DATE = re.compile(r'(?<![\d/])(1[0-2]|0?[1-9])/(3[01]|[12]\d|0?[1-9])(?![\d/])\s*(?:(\d{1,2}):(\d{2})(?!\d))?')
CARD_RECORD = re.compile(r'\([^()]*\)|（[^（）]*）')
PAST_CARD_GRACE_S = 30 * 60


CARD_DONE_AFTER = re.compile(r'^[^。、\n]{0,8}?に?[^。\n]{0,20}?(入った|入れた|済んだ|済み|済ませた|出た|出した|閉じた|届いた|終わった|通った|マージした|送った)')


CARD_WAITING = re.compile(r'答え待ち|答えを待|の答えの後|返事待ち')


ANSWERED_CARD_GRACE_S = 30 * 60


def card_waits_on_answered_item(state, answers, now_s=None):
    """担当のカードが「答え待ち」と書き、名前を挙げた一覧のチケットがもう閉じていて本人の答えがあるもの。
    答え済みのチケットを待つと書いたまま担当の手が空くのを、監査役が手で探さずに済むようにする"""
    answered = {str(x.get('question_id')) for x in answers or [] if isinstance(x, dict)}
    # 答えが届いて 30 分は、担当が受けてカードを直す間として外す
    fresh_from = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime((now_s or time.time()) - ANSWERED_CARD_GRACE_S))
    answered -= {str(x.get('question_id')) for x in answers or [] if isinstance(x, dict) and str(x.get('at') or '') > fresh_from}
    closed = {str(i.get('id')) for k in ('questions', 'todo') for i in state.get(k) or []
              if isinstance(i, dict) and i.get('status') in ('closed', 'done', 'answered')}
    # 担当と同じ名前のチケットは、カードの文では担当を指すことが多い。「チケット <id>」と書いたときだけチケットとして拾う
    kids = {str(c.get('key')) for c in state.get('children') or [] if isinstance(c, dict)}
    rows = []
    for c in state.get('children') or []:
        # 待ちと同じ文に名前が出るチケットだけを見る (済んだ経緯の文に出るチケットを拾わない)
        text = '。'.join(str(c.get(k) or '') for k in ('stage', 'now', 'next'))
        text = '。'.join(x for x in re.split(r'[。\n]', text) if CARD_WAITING.search(x))
        if not text:
            continue
        hit = sorted(i for i in (closed & answered) if len(i) >= 6 and re.search(
            (r'(?:項目|チケット)\s*' if i in kids else r'(?<![\w-])') + re.escape(i) + r'(?![\w-])', text))
        if hit:
            rows.append(f"{c.get('key')}: カードが答え待ちと書く {', '.join(hit[:3])} は、もう本人が答えて閉じている")
    return rows


CARD_WORKING = re.compile(r'^\s*(着手|調べ|調査|実装|作っ|作り|読ん|書い|直し)')


def card_working_while_item_open(state):
    """担当の開いたチケットが一覧にあるのに、カードの段階が「着手・調査している・作っている」のままで、チケットの id も待ちも書いていないもの。
    チケットを出した後もカードが作業中のまま残ると、監査役が手で探して直させることになる"""
    open_by = {}
    for i in state.get('todo') or []:
        if isinstance(i, dict) and i.get('status', 'open') == 'open' and (i.get('child') or i.get('task')):
            open_by.setdefault(i.get('child') or i.get('task'), []).append(str(i.get('id')))
    rows = []
    for c in state.get('children') or []:
        ids = open_by.get(c.get('key'))
        stage = str(c.get('stage') or '')
        text = ' '.join(str(c.get(k) or '') for k in ('stage', 'now'))
        # チケットを出したまま別の作業を進める担当は、次の欄にチケットの id を書く。次の欄の id も「書いている」に数える
        named = text + ' ' + str(c.get('next') or '')
        if not ids or not CARD_WORKING.search(stage) or CARD_WAITING.search(text) or '待ち' in text or any(i in named for i in ids):
            continue
        rows.append(f"{c.get('key')}: 一覧に {', '.join(ids[:3])} を出しているのに、カードの段階は「{stage[:30]}」")
    return rows


NO_OWNER_STATUS = re.compile(r'担当(は|が)?(決まっていない|いない|未定|なし)|担当なし')


def ledger_rows_without_owner(state):
    """未割り当て・保留の区分の外にあるのに「担当なし・未定」と書いたままのタスク。
    本人の依頼のタスクが「担当は決まっていない」のまま何日も残るのを見つける"""
    rows = []
    for sec, items in (state.get('ledger') or {}).items():
        if sec in ('unassigned', 'on_hold') or not isinstance(items, list):
            continue
        for r in items:
            mover = r.get('mover') if isinstance(r, dict) else None
            if isinstance(mover, dict) and (mover.get('kind') in ('child', 'owner') or mover.get('from_owner_item')):
                continue  # ledger hand で担当か本人のチケットに渡してある・窓口のスクリプトが本人の答えのチケットから戻した (状況の文が古いだけ)
            if isinstance(r, dict) and NO_OWNER_STATUS.search(str(r.get('status') or '')):
                rows.append(f"[{sec}] {r.get('id')} {str(r.get('what') or '')[:40]} — {str(r.get('status'))[:50]}")
    return rows


CHILD_WAIT = re.compile(r'待[ちつって]|届いたら|来たら|返ってきたら')
# 待たないと書いた文 (「B は本人の答え待ちなので待たない」)。B の名前と「待ち」が同じ文に出ても、B を待ってはいない
CHILD_NO_WAIT = re.compile(r'待たない|待たず')
# 担当のカードが本人の答えを待っている言い方
OWNER_ANSWER_WAIT = re.compile(r'^\s*答え待ち|本人の(印とコメント|答え)(を)?待|本人の答え待ち')


def queue_turn_wait():
    """順番待ちの言い方。重いチェックなどの番を「<前の担当> の次」と名指しで待っても、番を回すのは窓口で、前の担当は待たれていると
    知らなくてよい (互いの待ちでない)。コアは「番 … の次・の後」。レイヤーの値 queue_turn_wait_extra (正規表現) で、順番に並ぶ作業の名前を使う言い方を足す"""
    pats = [r'番[^。]{0,40}(の次|の後)']
    extra = layers.value('queue_turn_wait_extra')
    if extra:
        pats.append(str(extra))
    try:
        return re.compile('|'.join(f'(?:{p})' for p in pats))
    except re.error:
        return re.compile(pats[0])


def card_waits_on_child_without_mention(state):
    """担当 A のカードが担当 B を名指しで待っている (「B」と待つ言い方が同じ文にある) のに、B のカードに A の名前も、
    A が待つ文に出る PR の番号も無いもの。待たれている側が知らず、2 人とも止まる (互いの待ち)。
    B が本人の答え待ちなら、B を再開させても進まないので、A のカードの待ちが古いと添える (B に開いたチケットが無ければ、B のカードの方が古い)"""
    kids = [c for c in state.get('children') or [] if isinstance(c, dict) and c.get('key')]
    cards = {c['key']: '。'.join(str(c.get(k) or '') for k in ('stage', 'now', 'next')) for c in kids}
    # 待たれる側が知っているかは注記の欄 (note) も読む
    known = {c['key']: cards[c['key']] + '。' + str(c.get('note') or '') for c in kids}
    open_items = [t for k in ('todo', TODO_WAITING) for t in state.get(k) or [] if isinstance(t, dict) and t.get('status', 'open') == 'open']
    queue = queue_turn_wait()
    rows = []
    for a, text in cards.items():
        if str(text).startswith(CLOSED_STAGES):
            continue
        for seg in re.split(r'[。\n]', text):
            if not CHILD_WAIT.search(seg) or CHILD_NO_WAIT.search(seg):
                continue
            if queue.search(seg):
                continue  # 順番待ち。順番は窓口が回すので、前の担当が知らなくてよい
            for b, btext in cards.items():
                if b == a or b not in seg:
                    continue
                nums = pr_num_re().findall(seg)
                mark = codehost.pr_mark()
                if a in known[b] or any(mark + n in known[b] for n in nums):
                    continue
                head = f"{a} は「{seg.strip()[:60]}」と {b} を待つが、{b} のカードに {a} も {', '.join(mark + n for n in nums) or 'その作業'} も無い"
                if OWNER_ANSWER_WAIT.search(btext):
                    # B に開いたチケットが無ければ、本人はもう答えていて B のカードの方が古い
                    if any(item_child(t) == b for t in open_items):
                        head += f"。{b} は本人の答え待ちなので、{a} のカードの待ちが古い (本人の答え待ちに書き換える)"
                    else:
                        head += f"。{b} のカードは本人の答え待ちと書くが、{b} の開いたチケットは無い。本人は答え済みで、{b} のカードの方が古い (今の作業に書き換えさせる)"
                rows.append(head)
    return rows


# 同じ日の後の時刻に結果を見る予定 (夜の回の結果を朝に見る、のような書き方)。担当が動くのは後の時刻
CARD_RESULT_LOOK = re.compile(r'[^。\n]{0,40}?結果を\s*(\d{1,2}):(\d{2})\s*に(?:見|確かめ|確認)')


def near_year_s(month, day, hour, minute, now_s):
    """年を書いていない月日と時刻を、now_s に一番近い年の秒にする (年末に書いた 1 月は次の年、年明けに書いた 12 月は前の年)。
    今年と決めると、年末に書いた年明けの予定が「過ぎた日時」になる。無い日付・読めない時刻は 0"""
    year, found = time.localtime(now_s).tm_year, []
    for y in (year - 1, year, year + 1):
        try:
            datetime.date(y, int(month), int(day))
            found.append(time.mktime((y, int(month), int(day), int(hour), int(minute), 0, 0, 0, -1)))
        except (OverflowError, ValueError):
            continue
    return min(found, key=lambda at: abs(at - now_s)) if found else 0


def card_date_s(m, now_s, look=None):
    """CARD_DATE の当たり m を秒にする (look があれば時刻はそちら)。年は near_year_s が決める。読めなければ 0"""
    hour, minute = (int(look.group(1)), int(look.group(2))) if look else (int(m.group(3)), int(m.group(4))) if m.group(3) else (23, 59)
    return near_year_s(m.group(1), m.group(2), hour, minute, now_s)


def waiting_line_until_s(text, now_s):
    """本文の欄 waiting: に書いた、時刻まである先の日時 (月/日 時:分) を秒で返す。無ければ 0"""
    field = coord_lang.waiting_on(text)
    if not field:
        return 0
    for m in CARD_DATE.finditer(field):
        at = card_date_s(m, now_s) if m.group(3) else 0
        if at > now_s:
            return at
    return 0


def past_card_next(state, now_s, field='next'):
    """担当のカードの「次」(field='stage' なら段階) の日付が過ぎたもの。最初の日付を次の予定とみなす。
    ただし直後に済んだ記録の言葉 (入った・済んだ・出た…) が続く日付は記録として飛ばす (済んだ記録の時刻で当てない)"""
    rows = []
    for c in state.get('children') or []:
        nxt = str(c.get(field) or '')
        if field == 'stage' and not nxt.lstrip().startswith('待ち'):
            continue  # 段階は「待ち: <日時> の…」と書いたものだけ見る
        text = CARD_RECORD.sub(' ', nxt)
        m = next((x for x in CARD_DATE.finditer(text) if not CARD_DONE_AFTER.search(text[x.end():])), None)
        at = card_date_s(m, now_s, CARD_RESULT_LOOK.match(text[m.end():]) if m.group(3) else None) if m else 0
        if not at:
            continue
        if field == 'stage' and any(card_date_s(x, now_s) > now_s for x in CARD_DATE.finditer(text)):
            continue  # 段階に先の日時も書いてあれば待ち先はある
        if now_s - at > PAST_CARD_GRACE_S:
            rows.append(f"{c.get('key')}: {' '.join(nxt.split())[:70]}")
    return rows


def _ledger_open_rows(state):
    return [r for sec, rows in (state.get('ledger') or {}).items() if sec != 'on_hold' and isinstance(rows, list) for r in rows if isinstance(r, dict) and r.get('id')]


def row_waits(state):
    """ほかの件を待っているタスク {タスクの id: 待つもの}。待つ相手はこのタスクのことを知らないので、止まっても誰も気づかない。
    待つもの: 待ちの欄 (blocked_by)、ほかのタスクのチケットの答え (mover が owner のチケットで、チケットの ledger_row がこのタスクでない)、
    状態の文の待ちの言い方 (coord_lang の wait) と同じ文に出るほかのタスク・チケットの id"""
    rows = _ledger_open_rows(state)
    items = {str(t['id']): t for k in ('todo', TODO_WAITING) for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')}
    names = {str(r['id']) for r in rows} | set(items)
    out = {}
    for r in rows:
        rid = str(r['id'])
        own = {i for i, t in items.items() if t.get('ledger_row') == rid}
        mover = r.get('mover') if isinstance(r.get('mover'), dict) else {}
        on = [str(b.get('on')) for b in r.get('blocked_by') or [] if isinstance(b, dict) and b.get('on')]
        if mover.get('kind') == 'owner' and items.get(str(mover.get('name')), {}).get('ledger_row') not in (None, '', rid):
            on.append(str(mover['name']))
        for seg in re.split(r'[。\n]', str(r.get('status') or '')):
            if coord_lang.pattern('wait').search(seg):
                on += [w for w in re.findall(r'[A-Za-z][\w-]{3,}', seg) if w in names and w != rid and w not in own]
        if on:
            out[rid] = '・'.join(dict.fromkeys(on))
    return out


def row_moved(state, now_s):
    """タスクの文から分かる最後の動き {タスクの id: 'YYYY-MM-DD HH:MM'}。状態を書いた時刻・動かす人を決めた時刻・状態の文の、今より前の日付のうち一番遅いもの。
    中央に動きの跡が無いタスク (取り込んだだけのタスク) の放置を、足した日で数えないため"""
    out = {}
    for r in _ledger_open_rows(state):
        mover = r.get('mover') if isinstance(r.get('mover'), dict) else {}
        times = [str(x)[:16] for x in (r.get('status_at'), mover.get('at')) if re.match(r'\d{4}-\d\d-\d\d \d\d:\d\d', str(x or ''))]
        dates = [card_date_s(m, now_s) for m in CARD_DATE.finditer(str(r.get('status') or ''))]
        # 日付だけの書き方は、その日の終わりと読む (card_date_s)。今日の日付は今とみなす
        times += [time.strftime('%Y-%m-%d %H:%M', time.localtime(min(at, now_s))) for at in dates if 0 < at <= now_s + 86400]
        if times:
            out[str(r['id'])] = max(times)
    return out


# 見直しの時刻 (due) が無く、本文の日付で待つタスクで、その日が過ぎたもの
# (タスクに due が無いと、待つ日が来ても誰も見ないまま残る)。
# 「〜の後・以降」はその日の正午、「〜まで」はその日の終わりを過ぎたら出す
LEDGER_DATE_WAIT = re.compile(r'(?<![\d/])(1[0-2]|0?[1-9])/(3[01]|[12]\d|0?[1-9])(?![\d/])[^。\n]{0,12}?(の後|後に|以降|を過ぎ|まで)')


def past_date_ledger_rows(state, now_s):
    rows = []
    for section, items in (state.get('ledger') or {}).items():
        for r in items or []:
            if not isinstance(r, dict) or r.get('due') or r.get('revisit_at'):  # 見直しの時刻は revisit_at にも入る
                continue
            for m in LEDGER_DATE_WAIT.finditer(str(r.get('status') or '')):
                hour, minute = (23, 59) if m.group(3) == 'まで' else (12, 0)
                at = near_year_s(m.group(1), m.group(2), hour, minute, now_s)
                if at and at < now_s:
                    rows.append(f"作業の記録 {section} {r.get('id')}: {' '.join(str(r.get('status') or '').split())[:70]}")
                    break
    return rows


def unchecked_condition_rows(state):
    rows = []
    for section, items in (state.get('ledger') or {}).items():
        for r in items or []:
            if not isinstance(r, dict) or r.get('due') or r.get('revisit_at'):
                continue
            text = ' '.join(str(r.get(k) or '') for k in ('what', 'needs', 'status'))
            if CONDITION_WAIT.search(text) and NO_CHANGE.search(str(r.get('status') or '')):
                rows.append(f"作業の記録 {section} {r.get('id')}: {' '.join(str(r.get('what') or '').split())[:50]}")
    return rows


# ---- 作業中の担当への送りの送信キュー ----
# 送りの既定は待ち (担当が作業中なら手が空いてから届く) なので、長い作業中の担当に窓口の送りが 1 通ずつ積まれて詰まる。
# 作業中の担当に実行環境の待ちへ積むのは queued_max() 通まで。それを超えたら窓口の側で送信キュー、手が空いたら監視 (sync_live) が 1 通にまとめて届ける。
# 本人の答えは送信キューに入れず、今の操作が終わった所で読ませる (coord_relay_cmd.deliver_answer_now)。


def queued_max():
    """作業中の担当へ、実行環境の待ちに積む送りの数の上限。レイヤーの値 queued_max で替える (既定 1。
    作業中の相手の待ちに積めない実行環境では 0 にして、全部を窓口の側で預かる)"""
    return int(layers.value('queued_max', 1))


def note_queued(child, live, dash=None):
    """作業中の担当へ待ちで送った数を数える。手が空いている担当へ送ったときは数えない (すぐ届く)"""
    if not (live.get(child) or {}).get('working'):
        return
    path = os.path.join(dash or DASH, 'child-queued.json')
    with file_lock(path):
        q = read_json(path, {})
        q[child] = q.get(child, 0) + 1
        write_json_atomic(path, q)


JUST_SENT_S = 90  # 送った直後は、監視の記録 (1 分ごと) が作業中に替わる前でも作業中とみなす
LONG_BUSY_S = 3600  # 作業がこれより長く続く担当には、手が空くのを待たずに送信キューの連絡を渡す (間違った前提のまま長く進むのを防ぐ)
JUST_SENT = 'child-just-sent.json'  # {担当: 最後に送った時刻}
BUSY_SINCE = 'child-busy-since.json'  # {担当: 作業中と最初に見た時刻。長い作業の途中で渡したら、渡した時刻}


def _stamp(name, child, at, dash=None):
    path = os.path.join(dash or DASH, name)
    with file_lock(path):
        write_json_atomic(path, {**read_json(path, {}), child: at})


def mark_just_sent(child, now_s=None, dash=None):
    _stamp(JUST_SENT, child, time.time() if now_s is None else now_s, dash)


def just_sent(child, now_s=None, dash=None):
    now_s = time.time() if now_s is None else now_s
    return 0 <= now_s - read_json(os.path.join(dash or DASH, JUST_SENT), {}).get(child, 0) < JUST_SENT_S


def track_busy(live, now_s=None, dash=None):
    """担当ごとの、作業が続き始めた時刻を記録する (監視が 1 周ごとに呼ぶ)。手が空いたら消す"""
    now_s = time.time() if now_s is None else now_s
    path = os.path.join(dash or DASH, BUSY_SINCE)
    with file_lock(path):
        old = read_json(path, {})
        new = {c: old.get(c, now_s) for c, v in live.items() if (v or {}).get('working')}
        if new != old:
            write_json_atomic(path, new)


def long_busy(child, now_s=None, dash=None):
    now_s = time.time() if now_s is None else now_s
    return now_s - read_json(os.path.join(dash or DASH, BUSY_SINCE), {}).get(child, now_s) >= LONG_BUSY_S


def restart_busy(child, now_s=None, dash=None):
    """長い作業の途中で連絡を渡したので、次に渡すまでの時間を数え直す"""
    _stamp(BUSY_SINCE, child, time.time() if now_s is None else now_s, dash)


def record_outbox_wait(child, rows, how, now_s=None, dash=None):
    """送信キューの連絡が待った秒を 1 行残す (outbox-waits.jsonl)"""
    from coord_child_msgs import item_time_s
    now_s = time.time() if now_s is None else now_s
    waits = [round(now_s - at) for at in (item_time_s(r, 'at') for r in rows) if at]
    with open(os.path.join(dash or DASH, 'outbox-waits.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s)), 'child': child, 'how': how, 'waits_s': waits}, ensure_ascii=False) + '\n')


_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')


def sendable(text):
    """担当へ送る文から、見えない制御文字 (改行とタブを除く) を除く。NUL が 1 つでもあるとコマンドの引数に渡せず、送りが例外で止まる"""
    return _CONTROL.sub('', text)


def hold_for_busy_child(child, text, live, dash=None, force=False, until_idle=False, soon=False):
    """作業中で、もう queued_max() 通積んである担当への送りなら、送信キューに足して True (force は送れなかった文を戻すとき)。
    until_idle (runtime.hold_until_idle の担当) は、作業中か送った直後なら 1 通目から足す。
    soon は待たせない連絡 (本人の答えなど) が送れずに戻るときの印で、監視が次の回に、作業中でも渡す"""
    if until_idle and not force:
        if not (live.get(child) or {}).get('working') and not just_sent(child, dash=dash):
            return False
    elif not force and (not (live.get(child) or {}).get('working') or read_json(os.path.join(dash or DASH, 'child-queued.json'), {}).get(child, 0) < queued_max()):
        return False
    d = os.path.join(dash or DASH, 'child-outbox')
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f'{child}.jsonl'), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'text': text, **({'soon': True} if soon else {})}, ensure_ascii=False) + '\n')
    return True


def take_outbox(child, dash=None):
    """送信キューの文を読み出して空にする。[{at, text}]"""
    path = os.path.join(dash or DASH, 'child-outbox', f'{child}.jsonl')
    if not os.path.exists(path):
        return []
    with file_lock(path):
        rows = read_jsonl(path)
        os.unlink(path)
    return rows


def drop_outbox(child, sent_rows, dash=None):
    """送れた送信キューの行だけを消す (送る間に足された行は残す)。取り出してから送ると、送る途中で監視が止まった
    (restart.sh で入れ直した) ときに行が消える"""
    path = os.path.join(dash or DASH, 'child-outbox', f'{child}.jsonl')
    if not os.path.exists(path):
        return
    with file_lock(path):
        rows = read_jsonl(path)
        rest = list(rows)
        for r in sent_rows:
            if r in rest:
                rest.remove(r)
        if rest:
            tmp = path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rest)
            os.replace(tmp, path)
        else:
            os.unlink(path)


def peek_outbox(child, dash=None):
    return read_jsonl(os.path.join(dash or DASH, 'child-outbox', f'{child}.jsonl'))


def outbox_children(dash=None):
    d = os.path.join(dash or DASH, 'child-outbox')
    return sorted(f[:-6] for f in os.listdir(d) if f.endswith('.jsonl')) if os.path.isdir(d) else []


def same_text_key(text):
    """送った文を見比べる形。スクリプトが後ろに添える物 (質問への返事の行・今の記録) と空白の違いは除く"""
    import coord_wake
    body = str(text or '').split(FACTS_HEAD)[0]
    return ' '.join(coord_wake.REPLY_LINE_FOUND.sub('', body).split())


def without_repeats(rows):
    """送信キューの行のうち、後の行と同じ文の前の行を除く (窓口が送り直した答えを、担当が 2 件の依頼と読まないように)。
    除く行にだけ質問への返事の行があれば、残す行に写す"""
    import coord_wake
    last, out = {same_text_key(r.get('text')): i for i, r in enumerate(rows)}, []
    for i, r in enumerate(rows):
        if last[same_text_key(r.get('text'))] != i:
            continue
        text = str(r.get('text') or '')
        lines = [m.group(0).strip() for x in rows[:i] if same_text_key(x.get('text')) == same_text_key(text)
                 for m in coord_wake.REPLY_LINE_FOUND.finditer(str(x.get('text') or ''))]
        lines = [x for x in dict.fromkeys(lines) if x not in text]
        out.append({**r, 'text': '\n\n'.join([text, *lines])} if lines else r)
    return out


def outbox_body(rows, rules=()):
    """送信キューの文をまとめた 1 通。決まり rules は頭の行の次に入れる (受け取る側は頭の行で、質問への返事と見分ける。coord_wake.OUTBOX_HEAD)"""
    rows = without_repeats(rows)
    head = f'窓口からです。作業中に届いた連絡 {len(rows)} 件をまとめて送る (古い順。後の文が前の文を言い直していれば後を取る)'
    items = '\n\n'.join(f"--- {i}. ({r.get('at', '')[_HM]})\n{r.get('text', '')}" for i, r in enumerate(rows, 1))
    return sendable(head + '\n\n' + with_pending_rules(rules, items))


def reset_queued_for_idle(live, dash=None):
    """手が空いた担当の積んだ数を 0 に戻す (実行環境の待ちは手が空くと届く)"""
    path = os.path.join(dash or DASH, 'child-queued.json')
    with file_lock(path):
        q = read_json(path, {})
        keep = {k: v for k, v in q.items() if (live.get(k) or {}).get('working')}
        if keep != q:
            write_json_atomic(path, keep)


# ---- 担当の引き継ぎの文書 ----
# 担当の会話を空にする前に、担当が worktree の作業メモの保存先に書く引き継ぎの文書 (coord.py child reset が読ませる)
HANDOFF_DOC = os.path.join('.scratch', 'handoff.md')


# ---- 担当の手持ちの上限 ----
# 1 人の担当に仕事を多く持たせると、長い作業の間に送りの待ちがたまり、どれも進まない。
def child_load_max():
    """担当 1 人に持たせる仕事の数の上限 (レイヤーの値 child_load_max)。既定は 1: 仕事を 1 件でも持つ担当には別の仕事を持たせない
    (新しい仕事は担当を小刻みに増やして持たせる)"""
    return int(layers.value('child_load_max') or 1)


def child_load(child, state):
    """担当が今持っているもの: 作業の記録で担当が動かすタスクと、一覧・待ち・下書きのチケットの id"""
    rows = [r.get('id') for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows
            if isinstance(r, dict) and isinstance(r.get('mover'), dict) and r['mover'].get('kind') == 'child' and r['mover'].get('name') == child]
    items = [t.get('id') for k in ('todo', TODO_WAITING, 'todo_drafts') for t in state.get(k) or [] if isinstance(t, dict) and t.get('child') == child]
    return rows + items


# ---- 止めるチェックと注意だけのチェック (AI の判定で止めるチェックは置かない) ----
# 出す前のチェックを足し続けると、止めが増えて仕事が進まなくなる (多くは AI の読みの指摘)。一覧のチケットのチェックの文のどれを止めるかは、
# チェックの名前で決める (coord_findings。文の書き出しでは決めない)。送る文のチェック (秘密の値・範囲の外・レイヤーの登録した文のチェック) は送る所で別に止める
def split_gate(errors, passes=None, item=None):
    """(止めるもの, 注意だけのもの)。passes は目の前のチケットに --pass-check で書いた {試しのチェックの名前: 理由}"""
    return coord_findings.split(errors, passes, item)


def noted(errors, act=None, item=None):
    """split_gate を通らずに出す文を、当たった記録に残して、そのまま返す (coord_findings.noted)"""
    return coord_findings.noted(errors, act, item)


EVIDENCE_REF = re.compile(r'((?:細部|詳しく|詳細|内訳|全文|表)(?:は|:|：)?\s*)evidence(?![\w/.-])')


def fix_word(key, default):
    """直しのタスクの確認の仕方の言い方 (持ち主の運用。どのレイヤーに置いてもよい値)。キー: fix_check (修正が効いたかの確認の仕方。連用形で
    「…てから」「…る」を後ろに付ける。既定「直ったかを確認」)・fix_check_done (確認した後の言い方)・fix_check_short (短い言い方)・
    fix_evidence (確認の結果に書くもの。既定「何で確認したかと結果」)"""
    return str(layers.value(key) or default)


def fix_evidence_refs(item):
    """本人が読む文の「細部は evidence」を「細部は下の開くボタン」に書き換える (止めず、窓口のスクリプトが直す)。
    本人の画面に欄の名前は出ないので通じない。注意を出しても同じ書き方が続くので、スクリプトが書き換える。
    書き換えた欄の名前の一覧を返す"""
    fixed = []
    for k in ('title', 'decide', 'why', 'checked', 'how'):
        v = item.get(k)
        if isinstance(v, str) and EVIDENCE_REF.search(v):
            item[k] = EVIDENCE_REF.sub(lambda m: m.group(1).rstrip() + ('' if m.group(1).rstrip().endswith(('は', ':', '：')) else 'は') + '下の開くボタン', v)
            fixed.append(k)
    return fixed


# 止める文・注意の文に出る、本人の原文の引用と日付の経緯 (本人の生の言葉を止める理由に使わない)。
# 本人の発言の鉤括弧の引用 (括弧の中のものも) と、日付で始まる経緯の括弧を外し、文の内容 (何をどう直すか) は残す。
# 「本人は … と打っていない」のような、引用でない説明は残す
_QUOTE_IN_PAREN = re.compile(r'\s*[(（][^()（）]*?本人[^()（）]*?「[^」]*」[^()（）]*[)）]')
_QUOTE_BARE = re.compile(r'(?:\d{1,2}/\d{1,2}\s*(?:\d{1,2}:\d{2}\S*\s*)?)?本人\s*(?:\d{1,2}/\d{1,2}\s*(?:\d{1,2}:\d{2}\S*\s*)?)?「[^」]*」(?:[・、]\s*「[^」]*」)*')
_DATED_PAREN = re.compile(r'\s*[(（]\d{1,2}/\d{1,2}[^()（）]*[)）]')
_SCRUB_LEFT_OVER = re.compile(r'\(\s*\)|（\s*）|\s+([。、])')


def scrub_owner_quotes(text):
    """止める文・注意の文から、本人の原文の引用と日付の経緯を外す。エージェントのフックも同じ規則を使う"""
    if not isinstance(text, str):
        return text
    t = _QUOTE_IN_PAREN.sub('', text)
    t = _QUOTE_BARE.sub('', t)
    t = _DATED_PAREN.sub('', t)
    t = _SCRUB_LEFT_OVER.sub(lambda m: m.group(1) or '', t)
    return re.sub(r'([。、])\1+', r'\1', t)


class _ScrubStream:
    """書き込みのたびに引用を外す stderr の包み (エラー・注意は stderr に出る)"""
    def __init__(self, inner):
        self.inner = inner

    def write(self, s):
        return self.inner.write(scrub_owner_quotes(s))

    def __getattr__(self, k):
        return getattr(self.inner, k)


def scrub_stderr():
    import sys as _s
    if not isinstance(_s.stderr, _ScrubStream):
        _s.stderr = _ScrubStream(_s.stderr)


# ---- 本人の答えの最新 ----
# 窓口が answers.json を見ずに、担当へ「まだ本人は選んでいない」と返すことがある。
# 止めるチェックにしない。窓口が答えの有無を口にしそうな所 (届いた文・送る文) で、そのチケットの最新の答えを窓口のスクリプトが引いて見せる
ANSWER_TALK = re.compile(r'答え|回答|返事|選ん|選択|選ば|コメント|未処理|まだ本人')
ITEM_ID_IN_TEXT = re.compile(r'(?<![\w-])([a-z][a-z0-9]*(?:-[a-z0-9]+)+)(?![\w-])')


def item_places(state):
    """{チケットの id: (今ある一覧, チケット)}。一覧・待ち・下書き・前の形の質問を見る"""
    out = {}
    for place in ('todo_drafts', 'questions', TODO_WAITING, 'todo'):
        for t in state.get(place) or []:
            if t.get('id'):
                out[t['id']] = (place, t)
    return out


def mentioned_items(text, answers, state):
    """文の中に出てくるチケットの id (答えかチケットとして実在するものだけ、出てきた順)"""
    known = {a.get('question_id') for a in answers if a.get('question_id')} | set(item_places(state))
    seen = []
    for m in ITEM_ID_IN_TEXT.finditer(str(text or '')):
        if m.group(1) in known and m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


PLACE_LABEL = {'todo': '一覧', TODO_WAITING: '本人に見えない待ち', 'todo_drafts': '下書き', 'questions': '前の形の質問'}


def answer_line(idx, a):
    choices = [c for c in (a.get('choices') or []) if c and c != 'コメント']
    note = str(a.get('note') or '').strip()
    what = ('選択「' + ' / '.join(choices) + '」') if choices else ''
    if picked_late(a):
        what += f'選んだ物「{picked_late(a)}」'
    if note:  # 本人の原文は引かない。字数と番号だけ出し、読むのは answers show で
        what += (' + ' if what else '') + f'コメント {len(note)} 字'
    to = a.get('relayed_to')
    to = ', '.join(map(str, to)) if isinstance(to, list) else (to or '?')
    carried = f"、{a['relayed_at'][_MD_HM]} に {to} へ渡した" if a.get('relayed_at') else '、まだ担当へ渡していない'
    done = '' if a.get('processed_at') else '、未処理'
    return f"[{idx}] {str(a.get('at') or '')[_MD_HMS]} {what or '内容なし'}{carried}{done}"


def latest_answer_lines(ids, answers, state, per_item=2):
    """チケットごとの最新の答え (新しい順に per_item 件) とチケットが今ある一覧。答えが無ければ無いと書く"""
    places = item_places(state)
    lines = []
    for qid in ids:
        rows = [(i, a) for i, a in enumerate(answers) if a.get('question_id') == qid]
        place, item = places.get(qid, (None, {}))
        if place:
            status = item.get('status') or 'open'
            where = PLACE_LABEL.get(place, place) + ('' if status in ('open', '') else f' ({status})')
        else:
            where = '一覧に無い (閉じたか消した)'
        if not rows:
            lines.append(f"{qid}: 本人の答えは answers.json に無い。チケットは{where}")
            continue
        head = f"{qid}: 答え {len(rows)} 件、チケットは{where}。最新:"
        lines.append(head + ''.join('\n  ' + answer_line(i, a) for i, a in reversed(rows[-per_item:])))
    return lines


def answers_context(text, answers, state, limit=6):
    """答えの話をしている文なら、出てくるチケットの最新の答えを並べた文を返す。当たらなければ None"""
    if not ANSWER_TALK.search(str(text or '')):
        return None
    ids = mentioned_items(text, answers, state)[:limit]
    if not ids:
        return None
    return (f'【answers.json の今 ({layers.scripts_word()}が引いた)】本人が答えた・答えていないと言う前に、ここに当てる。食い違ったら訂正を送る。'
            'コメントの原文は coord.py answers show <番号>\n' + '\n'.join(latest_answer_lines(ids, answers, state)))


# ---- 落ちて再起動されたことの通知 ----
# restart.sh は常駐の仕組みに載せる直前に dashboard/launch-intent-<名前> を書く。起動したプロセスがそれを消す。
# その launch-intent のファイルが無いのに起動したら、落ちたのを常駐の仕組みが再起動した起動。すぐ起き直るので、固まりを見る監視 (SERVER-DOWN・SYNC-DOWN) は気づかない
LAUNCH_INTENT_FRESH_S = 180
CRASH_NOTICE_EVERY_S = 600
PROC_LOGS = {'server': 'server.log', 'sync': 'sync_live.log'}


def launch_intent_path(name, dash=None):
    return os.path.join(dash or DASH, f'launch-intent-{name}')


def service_last_exit(cfg, name):
    """常駐の仕組みが覚えている <name> の終わりの値 (落ちた理由の数)。読めなければ None"""
    return machine.service_last_exit(cfg, name)


def log_tail(path, n=12):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return [line.rstrip('\n')[:300] for line in f.readlines()[-n:]]
    except OSError:
        return []


AFTER_REBOOT_S = 15 * 60  # PC が起動してからこの時間内の起動は、落ちたのではなく再起動の後の常駐の仕組みによる起動


def after_reboot_relays():
    """再起動の後に溜まっていないかを見る、ダッシュボードの外から答えが届く道 (レイヤーの値 after_reboot_relays)"""
    return layers.value('after_reboot_relays') or 'ダッシュボードの外からの答えの中継'


def boot_time_s(run=None):
    """PC が起動した時刻 (秒)。読めなければ None"""
    return machine.boot_time_s(run)


def note_boot(name, now_s=None, dash=None, notify=None, last_exit=None, tail=None, launched_by_service=False, boot_s=None):
    """起動のたびに呼ぶ。restart.sh が始めた起動ならlaunch-intent のファイルを消して None。ファイルが無い (か 3 分より古い) 起動は、落ちて常駐の仕組みが
    再起動したものなので、窓口へ PROC-CRASHED を送り、(件名, 本文) を返す。10 分に 1 通まで (その間の回数は次の 1 通に書く)"""
    if not launched_by_service and not machine.launched_by_service():
        return None  # 手で・試験で始めた起動 (常駐の仕組みに載っていない) は落ちた後の再起動ではない
    dash = dash or DASH
    now_s = now_s or time.time()
    intent = launch_intent_path(name, dash)
    try:
        fresh = now_s - os.path.getmtime(intent) < LAUNCH_INTENT_FRESH_S
    except OSError:
        fresh = None
    if fresh is not None:
        try:
            os.unlink(intent)
        except OSError:
            pass
    if fresh:
        return None
    path = os.path.join(dash, 'crash-notified.json')
    told = read_json(path, {})
    mine = told.get(name) or {}
    mine['count'] = int(mine.get('count') or 0) + 1
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    with open(os.path.join(dash, 'crash.log'), 'a', encoding='utf-8') as f:
        f.write(f'{stamp} {name} 落ちて再起動された (今回の起動 pid {os.getpid()})\n')
    if now_s - float(mine.get('last_sent_s') or 0) < CRASH_NOTICE_EVERY_S:
        told[name] = mine
        write_json_atomic(path, told)
        return None
    if last_exit is None:
        try:
            last_exit = service_last_exit(load_config(), name)
        except (OSError, ValueError):
            last_exit = None
    lines = tail if tail is not None else log_tail(os.path.join(dash, PROC_LOGS.get(name, name + '.log')))
    lines = [x for x in lines if f'(pid {os.getpid()})' not in x]  # 今の起動の行は外し、落ちる前の行だけ見せる
    what = {'server': 'ダッシュボード (server.py)', 'sync': '監視 (sync_live.py)'}.get(name, name)
    boot_s = boot_time_s() if boot_s is None else boot_s
    if boot_s and 0 <= now_s - boot_s < AFTER_REBOOT_S:
        # 再起動の後の起動は落ちたのではなく、常駐の仕組みが PC の起動の後に立ち上げたもの
        told[name] = {'count': 0, 'last_sent_s': now_s}
        write_json_atomic(path, told)
        body = (f"{stamp} {machine.word('machine')} が {time.strftime('%m-%d %H:%M', time.localtime(boot_s))} に起動し、{machine.word('service_boot_when')}{machine.word('service_manager')} が {what} を立ち上げた。"
                f"止まっていた間 (前の終わり〜今) にダッシュボードで押された答えは無いが、{after_reboot_relays()}や担当からの送りが溜まっていないかを coord.py answers pending と inbox で見る")
        (notify or notify_coordinator)(f'PROC-AFTER-REBOOT {name}', body)
        return f'PROC-AFTER-REBOOT {name}', body
    times = f"直近の通知から {mine['count']} 回目" if mine['count'] > 1 else '1 回'
    body = (f"{stamp} {what} が落ち、{machine.word('service_manager')} が再起動した ({times}。終わりの値 {last_exit if last_exit is not None else '不明'})。"
            f"落ちている間のコメント・通知は届いていない可能性がある。coord.py answers pending で取りこぼしを見る。"
            f"続けて落ちるなら dashboard/{PROC_LOGS.get(name, name + '.log')} と crash.log を見て直す担当へ回す。\n落ちる前のログの最後:\n"
            + '\n'.join(lines[-8:]))
    subject = f'PROC-CRASHED {name}'
    told[name] = {'count': 0, 'last_sent_s': now_s}
    write_json_atomic(path, told)
    (notify or notify_coordinator)(subject, body)
    return subject, body


# ---- 本人がコメントを返したチケットの送信先 ----
# コメントを受けるとチケットは本人に見えない待ち (todo_waiting) へ移り、本人の側では一覧から消えて、どの担当に届いたか・作業中か・止まっているかが見えなかった。
# 止めるチェックではなく、answers の relayed_to と live の担当の状態を並べて本人に見せるだけ。窓口への通知は今ある WAITING-RESULT-BACK のまま
COMMENTED_STALL_S = 30 * 60
WAITING_LIGHT_KEYS = ('id', 'title', 'task', 'child', 'waiting_since', 'waiting_reason')


def child_look(live_child):
    if live_child is None:
        return 'unknown'
    if live_child.get('gone'):
        return 'gone'
    return 'working' if live_child.get('working') is True else 'idle'


def _epoch(stamp):
    try:
        return time.mktime(time.strptime(str(stamp)[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return None


def commented_waiting_rows(state, answers, live_children, now_s):
    """本人のコメントで待ちへ移ったチケットの 1 行ずつ: 題・本人のコメント・届けた先と時刻・担当の状態・担当の最新の報告・止まっているかもしれないか。
    コメントの無い待ち (窓口の作業中の返事で移ったもの) は出さない"""
    rows = []
    live_children = live_children or {}
    for t in state.get(TODO_WAITING) or []:
        if not isinstance(t, dict) or not t.get('id'):
            continue
        c = latest_comment(t['id'], answers)
        if not c:
            continue
        to = c.get('relayed_to') or []
        to = [str(x) for x in to] if isinstance(to, list) else [x.strip(" '\"") for x in str(to).strip('[]').split(',') if x.strip(" '\"")]
        if not to:
            to = [x for x in (t.get('child'), t.get('task')) if x][:1]
        looks = {name: child_look(live_children.get(name)) for name in to}
        # そのチケットへの報告 (文にチケットの id がある) だけ。別の件の古い報告を出さない
        reports = [r for r in ((live_children.get(name) or {}).get('last_report') for name in to) if isinstance(r, dict) and t['id'] in str(r.get('text') or '')]
        report = max(reports, key=lambda r: str(r.get('at') or '')) if reports else None
        since = _epoch(c.get('relayed_at') or c.get('at'))
        stalled = bool(looks) and since is not None and now_s - since >= COMMENTED_STALL_S and all(v in ('idle', 'gone') for v in looks.values())
        rows.append({'id': t['id'], 'title': t.get('title') or t['id'], 'comment': str(c.get('note') or ''), 'comment_at': c.get('at'),
                     'relayed_to': to, 'relayed_at': c.get('relayed_at'), 'looks': looks,
                     'report': {'at': report.get('at'), 'text': str(report.get('text') or '')[:600]} if report else None,
                     'maybe_stalled': stalled})
    return sorted(rows, key=lambda r: str(r.get('comment_at') or ''), reverse=True)


# ---- 「全部直す」を 1 件ずつのタスクにする ----
# 「全部直す」は、窓口が渡す前に削り、担当が計画で落とし、担当の「全部入れた」の 1 行で閉じられやすい。
# 止めるチェックにはせず、タスクで持たせる: (1) 全部を選んだ答えを渡すと、チケットに並んだ直しを窓口のスクリプトが 1 件ずつ担当のタスクにする。削るときは本人に聞くチケットになる
# (2) 担当を閉じるときは、タスクを次の担当へ渡す (3) 修正のタスクは直ったのを確認した結果が無いうちは閉じず「確認待ち」で残す
ALL_CHOICE = re.compile(r'全部|すべて|全て')
FIX_LINE = re.compile(r'^\s*(?:\d{1,2}[.)．、]|[(（]\d{1,2}[)）]|[-・•*]|[①-⑳])\s*(\S.{4,})$')
DROP_NOTE = re.compile(r'作らない|外す|外した|削る|削った|見送|やらない|対象外')


def fix_lines(item, chosen=()):
    """チケットに並んだ直し (fixes の欄か、説明・選んだ選択肢の説明の箇条書き)。2 件未満なら []"""
    if isinstance(item.get('fixes'), list) and item['fixes']:
        return [str(x).strip() for x in item['fixes'] if str(x).strip()]
    texts = [str(item.get('why') or '')]
    for o in item.get('options') or []:
        if isinstance(o, dict) and o.get('label') in chosen:
            texts.append(str(o.get('description') or o.get('detail') or ''))
    out = []
    for t in texts:
        for line in t.splitlines():
            m = FIX_LINE.match(line)
            if m and m.group(1).strip() not in out:
                out.append(m.group(1).strip())
    return out if len(out) >= 2 else []


def fix_rows_for_answer(item, answer, idx, now_str):
    """全部を選んだ答えなら、修正の 1 件ずつのタスク (進める人はまだ無い)。当たらなければ []"""
    chosen = [c for c in answer.get('choices') or [] if c and c != 'コメント']
    if not any(ALL_CHOICE.search(c) for c in chosen):
        return []
    lines = fix_lines(item, chosen)
    return [{'id': f"{item.get('id')}-f{n:02d}", 'kind': 'fix', 'what': line[:300], 'from': f"answers[{idx}] {item.get('id')}「{' / '.join(chosen)}」",
             'needs': f"直して PR に入れ、{fix_word('fix_check', '直ったかを確認')}る", 'status': '直す', 'added_at': now_str,
             'source_item': item.get('id'), 'source_answer': idx} for n, line in enumerate(lines, 1)]


def fix_rows_without_pr(rows):
    """直しのタスクのうち、状態にも経過にも PR の番号が無いもの"""
    return [r for r in rows if r.get('kind') == 'fix' and not re.search(pr_num(2, ''), ' '.join(str(r.get(k) or '') for k in ('status', 'pr', 'needs')))]


def trim_bottom_white(img, threshold=245, margin=16, min_ratio=0.08):
    """絵の下の白い余白を切る (PIL の Image)。余白が高さの min_ratio に満たなければそのまま"""
    gray = img.convert('L')
    w, h = gray.size
    px = gray.load()
    step = max(1, w // 400)
    last = 0
    for y in range(h - 1, -1, -1):
        if any(px[x, y] < threshold for x in range(0, w, step)):
            last = y
            break
    if h - last - 1 < h * min_ratio:
        return img
    return img.crop((0, 0, w, min(h, last + 1 + margin)))


def owner_screen_px():
    """本人が一覧を読む画面の幅 (レイヤーの値 owner_screen_px。無ければ 800)。使うときに読む"""
    return int(layers.value('owner_screen_px') or 800)


def render_thumb(path, out_dir, width=None):
    """PDF は 1 枚目、絵はそのまま、幅 width (既定は本人の画面の幅の 2 倍) に縮め、下の白い余白を切った PNG のパス。作れなければ None"""
    from PIL import Image
    width = width or owner_screen_px() * 2
    st = os.stat(path)
    key = hashlib.sha1(f'{path}|{st.st_mtime_ns}|{width}'.encode()).hexdigest()[:20]
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, key + '.png')
    if os.path.isfile(out):
        return out
    src = path
    if path.lower().endswith('.pdf'):
        src = os.path.join(out_dir, key + '.page1.png')
        if not machine.pdf_to_png(path, src, width) or not os.path.isfile(src):
            return None  # この PC では PDF を絵にできない
    with Image.open(src) as im:
        im = im.convert('RGB') if im.mode not in ('RGB', 'L') else im.copy()
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)))
        trim_bottom_white(im).save(out, 'PNG')
    if src != path:
        os.unlink(src)
    return out


# ---- 本人が「済んだ」を押した件の、ほかの開いたチケットを古いかもしれないと担当へ通知する ----
# 本人が済ませた後に、同じ件の古いチケットが本人の前に出続けないようにする
# 本人の一覧からは消さない。同じ担当で、同じ件 (同じスレッドか、id の頭の語が同じ) の開いたチケットを担当へ並べて、作り直すか閉じるかを窓口へ返させる
def stale_siblings(state, item_id, thread_of=None):
    """[(id, 題)]。thread_of は チケットの id → スレッドの id (無ければ id の頭の語だけで見る)"""
    import coord_threads
    places = item_places(state)
    done = places.get(item_id, (None, {}))[1] or next((t for t in state.get('questions') or [] if t.get('id') == item_id), {})
    child = done.get('child') or done.get('task')
    if not child:
        return []
    mine_stems = coord_threads.stems(item_id)
    mine_thread = thread_of(item_id) if thread_of else None
    out = []
    for place in ('todo', TODO_WAITING, 'todo_drafts'):
        for t in state.get(place) or []:
            if not isinstance(t, dict) or t.get('id') in (None, item_id) or (t.get('child') or t.get('task')) != child:
                continue
            if t.get('status') in ('closed', 'done'):
                continue
            same = bool(mine_stems & coord_threads.stems(t['id'])) or (mine_thread and thread_of(t['id']) == mine_thread)
            if same:
                out.append((t['id'], str(t.get('title') or '')))
    return out


def stale_notice_text(item_id, siblings):
    rows = '\n'.join(f'- {i}「{title[:60]}」' for i, title in siblings)
    return (f'本人が {item_id} を「済んだ」にした。同じ件のほかの開いたチケットは、本人の今のやりとりより古いかもしれない:\n{rows}\n'
            '本人の最新のやりとり (貼った・送った後の状態) が入っているかを確認、古ければ同じ id で作り直す下書きを、要らなければ閉じてよいかを'
            + spaced(runtime.word('ask_kind')) + 'で窓口へ返す。'
            '本人の一覧からは消していない')


# ---- 本人のコメントを渡した後の監視 (ダッシュボードの欄には出さず、スクリプトが管理する) ----
# 渡して 30 分たってもチケットが待ちのまま (作り直していない) で担当が作業していなければ担当へ催促を 1 回、催促から 30 分 (か渡してから 2 時間) で窓口へ急ぎ
COMMENT_REMIND_S = 30 * 60
COMMENT_ESCALATE_S = 30 * 60
COMMENT_ESCALATE_MAX_S = 2 * 3600


def settled_comments(rows, dash=None):
    """本人のコメントに当たる決定の記録 (チケットの id が同じで、答えた時刻がコメントの時刻と同じ) に、担当が片を付けた跡があるチケットの id。
    跡は、coord-decision mark のフラグ (形に効かない --none・入れた場所。後に回すフラグは除く) か、担当の報告の「<決定に結ぶ id> 済み」。
    本人が「いらない」と答えて担当が --none を付けたチケットへ、作り直しの催促が届いたことがある"""
    import coord_decisions
    dash = dash or DASH
    decisions = coord_decisions.read_rows(dash)
    reports, items = None, None
    out = set()
    for r in rows:
        mine = [d for d in decisions if isinstance(d, dict) and str(d.get('question_id')) == str(r['id'])
                and str(d.get('answered_at') or '')[:19] == str(r.get('comment_at') or '')[:19]]
        for d in mine:
            if (d.get('mark') or {}).get('kind') not in (None, 'later'):
                out.add(r['id'])
                break
            if reports is None:
                reports, items = coord_decisions.read_reports(dash), coord_decisions.read_items(dash)
            if coord_decisions.done_report_for_none(d, reports, items):
                out.add(r['id'])
                break
    return out


def comment_followups(state, answers, live_children, busy, now_s, seen, settled=settled_comments):
    """(担当への催促 [(担当, 文)], 窓口への通知 [(件名, 文)])。seen は {キー: {'reminded': 秒, 'escalated': 秒}} で、呼ぶ側が保存する。
    busy(child) はバックグラウンドの作業 (下位のエージェント・裏の処理・worktree のプロセス) の文か None。
    settled(rows) は、担当が片を付けた (フラグか「済み」の報告がある) チケットの id の集まり。そのチケットには催促しない"""
    remind, escalate = [], []
    rows = commented_waiting_rows(state, answers, live_children, now_s)
    try:
        done = settled(rows) if rows else set()
    except Exception:  # noqa: BLE001  記録が読めなければ今までどおり催促する
        done = set()
    rows = [r for r in rows if r['id'] not in done]
    alive = set()
    for r in rows:
        since = _epoch(r.get('relayed_at'))
        if since is None or not r['relayed_to']:
            continue
        key = f"{r['id']}|{r['comment_at']}"
        alive.add(key)
        mark = seen.setdefault(key, {})
        child = r['relayed_to'][0]
        lc = (live_children or {}).get(child) or {}
        working = lc.get('working') is True or (not lc.get('gone') and bool(busy(child)))
        age = now_s - since
        if not mark.get('reminded') and age >= COMMENT_REMIND_S and not working:
            mark['reminded'] = now_s
            remind.append((child, f"本人の {str(r['comment_at'])[_MD_HM].replace('-', '/')} のコメント (チケット {r['id']}「{r['title'][:50]}」) を届けて "
                                  f"{int(age // 60)} 分たつが、チケットはまだ待ちのまま (作り直されていない)。作り直して下書きを窓口へ送るか、"
                                  "作業中なら coord-report で「<チケットの id>: 今していること・戻る見込み」を 1 行残す。30 分後もこのままなら窓口へ通知する"))
        due = (mark.get('reminded') and now_s - mark['reminded'] >= COMMENT_ESCALATE_S) or age >= COMMENT_ESCALATE_MAX_S
        if due and not mark.get('escalated'):
            mark['escalated'] = now_s
            look = runtime.word('session_gone') if lc.get('gone') else ('作業中' if working else '待機中')
            escalate.append((f"COMMENT-STALL {r['id']}", f"本人のコメント ({r['comment_at']}) を {child} へ {r['relayed_at']} に届けたが、{int(age // 60)} 分たっても "
                                                         f"チケット {r['id']} が待ちのまま。担当の状態: {look}。" + ('担当へ催促済み。' if mark.get('reminded') else '')
                                                         + '担当に何をしているかを聞くか、引き継ぐ担当を立てる'))
    for k in [k for k in seen if k not in alive]:
        seen.pop(k)
    return remind, escalate


# ---- 言い切る文に記録を添える (窓口の誤りの多くは、言い切る前にその件の元の記録を読み直していないこと) ----
# どれも止めない。送る文・出す文に出る id の今の記録を、窓口のスクリプトが末尾に添える
def pr_num(lo, hi):
    """文の中の「<記号><番号>」の PR の番号の正規表現 (文字列。group(1) が番号)。記号はコードホストのインターフェースの codehost.pr_mark (既定「#」)。
    桁の数 ({lo,hi}。hi が '' なら上限なし) は使う所が決める: 箇条の番号「#1」と紛れないよう 2 桁から、記録を引く・待ちを読む所は 3〜5 桁"""
    return re.escape(codehost.pr_mark()) + r'(\d{%s,%s})' % (lo, hi)


def pr_mark_re():
    """文の中の PR 番号の前の記号 (codehost.pr_mark) の正規表現 (文字列)。文から PR を拾う所は全部これを通す。
    拾った PR は作業の記録の中の形「#<番号>」(別のリポジトリは「<別名>#<番号>」) にそろえる。作業の記録の中の形は記号によらない"""
    return re.escape(codehost.pr_mark())


def pr_num_re():
    """送る文・出す文に出る PR の番号 (3〜5 桁。前が語の字か / のものは除く)"""
    return re.compile(r'(?<![\w/])' + pr_num(3, 5) + r'(?!\d)')


PR_CACHE_S = 300


# タスクの PR (--pr)。主のリポジトリは「#<番号>」、別のリポジトリは「<別名>#<番号>」 (レイヤーの値 repos)。
# 別のリポジトリの PR も --pr に書けないと、番号の無いタスクに置かれる
def pr_repos():
    """{別名: <組織>/<リポジトリ>}。主のリポジトリの別名は ''"""
    return dict(layers.value('repos') or {})


def _other_repos():
    """主でないリポジトリ [(別名, 呼び名の集合 (別名・リポジトリの名前・組織つきの名前))]"""
    return [(p, {p, r, r.rpartition('/')[2]} - {''}) for p, r in pr_repos().items() if p]


def _repo_mention(names, num):
    """文の中の「<別名> #<番号>」と、PR の URL のリポジトリの名前から後ろ (「<リポジトリの名前>/<PR の道>/<番号>」。道はコードホストのアダプターの pr_url から)"""
    alt = '|'.join(re.escape(x) for x in sorted(names, key=len, reverse=True))
    out = rf'(?:{alt})\s*{pr_mark_re()}\s*{num}\b'
    tmpl = codehost.pr_url('o/r', 'NUM0') or ''
    if 'o/r' in tmpl:  # 試しのリポジトリ o/r の URL の、リポジトリより後ろ (例「/<道>/NUM0」)
        short = '|'.join(re.escape(x.rpartition('/')[2]) for x in names)
        out += rf'|(?:{short})' + re.escape(tmpl.split('o/r', 1)[1]).replace('NUM0', str(num)) + r'\b'
    return out


def pr_urls(text):
    """文の中の、知っているリポジトリの PR の URL [(別名か '', 番号)]"""
    out = []
    for prefix, repo in pr_repos().items():
        tmpl = codehost.pr_url(repo, 'NUM0')
        if tmpl:
            out += [(prefix, n) for n in re.findall(re.escape(tmpl).replace('NUM0', r'(\d{1,6})') + r'(?!\d)', str(text or ''))]
    return out


def pr_ref(value):
    """--pr の値を「#<番号>」か「<別名>#<番号>」にそろえる。読めなければ None。
    PR の URL、「<別名> #<番号>」(# の前の空白)、後ろの「(draft)」のような書き添えも読む
    (書き添えのある別のリポジトリの PR を読めず、主のリポジトリの同じ番号と取り違えて閉じないように)"""
    v = str(value or '').strip()
    for prefix, num in pr_urls(v):
        tmpl = codehost.pr_url(pr_repos()[prefix], num)
        if v == tmpl:
            return (prefix + '#' if prefix else '#') + num
    mk = pr_mark_re()
    m = re.fullmatch(rf'(?:(.+?)\s*{mk}|{mk})?(\d{{1,6}})(?:\s*\([^)]*\))?', v)
    if not m:
        return None
    if m.group(1) is None:
        return '#' + m.group(2)
    for prefix, repo in pr_repos().items():  # 「<別名>」・「<リポジトリの名前>」・「<組織>/<リポジトリの名前>」のどれでも同じリポジトリ
        if m.group(1) in {prefix, repo, repo.rpartition('/')[2]} - {''}:
            return (prefix + '#' if prefix else '#') + m.group(2)
    return None


def pr_shown(ref):
    """PR のキー (「<番号>」「#<番号>」「<別名>#<番号>」) の、人に見せる書き方"""
    prefix, _, n = str(ref).rpartition('#')
    return (prefix + ' ' if prefix else '') + codehost.pr_mark() + n


def _other_repo_list(names):
    """「<別名> #<番号>・#<番号>」のように、別のリポジトリの番号を並べた所"""
    alt = '|'.join(re.escape(x) for x in sorted(names, key=len, reverse=True))
    return re.compile(rf'(?:{alt})\s*の?\s*{pr_mark_re()}\s*\d{{1,6}}(?:\s*(?:・|、|,|と)\s*{pr_mark_re()}\d{{1,6}})*')


def text_pr_refs(text, home='', pr=None, urls=False):
    """文に出る PR を pr_state のキー (主のリポジトリは「<番号>」、別のリポジトリは「<別名>#<番号>」) で返す。home は文を書いた担当の
    リポジトリの名前。主でないリポジトリの担当の文の番号は、そのリポジトリに PR があればそちらと読む (主の同じ番号と取り違えない)。
    urls は、番号を書かずに URL だけで書いた PR も読むか"""
    text = str(text or '')
    owner = {n: p for p, names in _other_repos() for m in _other_repo_list(names).finditer(text) for n in re.findall(pr_mark_re() + r'\s*(\d+)', m.group())}
    owner.update({n: p for p, n in pr_urls(text) if p})
    mine = next((p for p, names in _other_repos() if home and home in names), '')
    refs = []
    # 主のリポジトリの番号は 3 桁から。別のリポジトリと分かるときだけ 2 桁も読む (「#1」などの番号でないものを拾わない)
    for n in dict.fromkeys(re.findall(r'(?<![\w/])' + pr_num(2, 5) + r'(?!\d)', text)):
        said_main = re.search(r'本体\s*の?\s*' + pr_mark_re() + n + r'\b', text)
        if n in owner:
            refs.append(f'{owner[n]}#{n}')
        elif mine and not said_main and (pr or pr_state)(f'{mine}#{n}'):
            refs.append(f'{mine}#{n}')
        elif len(n) >= 3:
            refs.append(n)
    if urls:
        refs += [r for r in (f'{p}#{n}' if p else n for p, n in pr_urls(text)) if r not in refs]
    return refs


def pr_field_refs(value):
    """チケットの pr の欄を「#<番号>」「<別名>#<番号>」の並びで返す。URL は区切りの / で割る前に読む
    (割ると、別のリポジトリの PR の URL の末尾の番号だけを、主のリポジトリの PR と読む)。
    配列は 1 件ずつの並びとして読む (そのまま文字にすると、両端の番号が括弧に付いて読めない)"""
    v = ', '.join(str(x) for x in value if x) if isinstance(value, (list, tuple)) else str(value or '')
    refs = [f'{p}#{n}' for p, n in pr_urls(v)]
    for part in re.split(r'[,、/・]|\s+と\s+', re.sub(r'https?://\S+', ' , ', v)):
        ref = pr_ref(part.strip())
        if ref:
            refs.append(ref)
            continue
        taken = set()
        for p, names in _other_repos():
            alt = '|'.join(re.escape(x) for x in sorted(names, key=len, reverse=True))
            for n in re.findall(rf'(?:{alt})\s*{pr_mark_re()}\s*(\d{{1,6}})\b', part):
                refs.append(f'{p}#{n}')
                taken.add(n)
        refs += ['#' + n for n in re.findall(pr_num(2, 6) + r'\b', part) if n not in taken]
    return list(dict.fromkeys(refs))


def item_pr_refs(t):
    """チケットが指す PR を、リポジトリ付き (「#<番号>」か「<別名>#<番号>」) で返す。
    順: pr の欄 → 題・決めることの「<別名> #<番号>」「#<番号>」→ チケットの中の PR の URL。pr の欄にリポジトリが無い番号が
    複数のリポジトリの URL に出るときは、取り違えないよう外す"""
    text = json.dumps({k: t.get(k) for k in ('pr', 'title', 'decide', 'open', 'evidence', 'how', 'why')}, ensure_ascii=False)
    urls = {}
    for prefix, num in pr_urls(text):
        urls.setdefault(num, set()).add(prefix + '#' if prefix else '#')
    refs = pr_field_refs(t.get('pr'))
    words = ' '.join(str(t.get(k) or '') for k in ('title', 'decide'))
    others = _other_repos()
    nums = re.findall(r'(?<!\w)(?<!' + pr_mark_re() + ')' + pr_num(2, 6) + r'\b', words)
    for _, names in others:
        nums += re.findall('(?:' + '|'.join(re.escape(x) for x in sorted(names, key=len, reverse=True)) + r')\s*' + pr_mark_re() + r'\s*(\d{1,6})\b', words)
    for num in nums:
        if any(r.endswith('#' + num) for r in refs):
            continue
        said = next((p + '#' for p, names in others if re.search(_repo_mention(names, num), words)), None)
        if len(num) < 3 and num not in urls and not said:
            continue  # 2 桁の「#97」は URL か別のリポジトリの書き添えがあるときだけ (番号でない「#1」などを拾わない)
        if said:
            refs.append(said + num)
        elif len(urls.get(num, ())) == 1:
            refs.append(next(iter(urls[num])) + num)
        elif num not in urls:
            refs.append('#' + num)
        # 複数のリポジトリの URL に出る番号は外す
    return list(dict.fromkeys(refs))


def pr_repo_num(ref):
    """「<別名>#<番号>」→ (<そのリポジトリ>, '<番号>')。数だけか「#<番号>」なら主のリポジトリ"""
    prefix, _, n = str(ref).rpartition('#')
    repos = pr_repos()
    return repos.get(prefix, repos.get('')), (n or str(ref))


# ---- 担当へ回す前に、済んでいそうな PR・コミットを出す ----
# 済んでいた作業を新しい担当へ回すことがある。タスクの内容と、プロジェクトのリポジトリ (レイヤーの値 repos) の最近の PR (閉じた物も) と、
# 作業の元のブランチ (レイヤーの値 BASE_BRANCH。無ければリポジトリの既定のブランチ) のコミットの題を、2 字の組の重なりで確認する。
# 線 (DONE_PR_STOP) は、済んでいない作業まで止めすぎない所に置く
DONE_PR_STOP = 0.5
DONE_PR_SHOW = 0.4
DONE_PR_CACHE_S = 600
_BI_HIRA = re.compile(r'[ぁ-ゖ]')
_BI_SKIP = re.compile(r'[\s、。,.!?！？()（）「」『』:：/・\-\[\]【】#`*|]')


def text_grams(text):
    """2 字の組 (ひらがなだけの組と記号を外す) と、英数字の語"""
    t = str(text or '')
    out = {a + b for a, b in zip(t, t[1:]) if not (_BI_SKIP.match(a) or _BI_SKIP.match(b) or (_BI_HIRA.match(a) and _BI_HIRA.match(b)))}
    return out | {w.lower() for w in re.findall(r'[A-Za-z][A-Za-z0-9_.-]{2,}', t)}


def recent_prs_all(dash=None, now_s=None, run=subprocess.run):
    """プロジェクトのリポジトリ (レイヤーの値 repos) の最近の PR 200 本ずつ (閉じた物も)。10 分のコピーを置く。読めなければ []。
    1 本ずつ {ref, title, text (題と本文の頭), state (インターフェース codehost の一般の形の小文字 open・merged・closed), merged (日付), base}"""
    now_s = now_s or time.time()
    path = os.path.join(dash or DASH, 'pr-recent-cache.json')
    cache = read_json(path, {})
    if cache.get('at') and now_s - cache['at'] < DONE_PR_CACHE_S:
        return cache.get('prs') or []
    out = []
    for prefix, repo in pr_repos().items():
        rows = codehost.pr_list(run=run, repo=repo, state='all', limit=200, fields='number,title,body,state,merged_at,base') or []
        out += [{'ref': (prefix + '#' if prefix else '#') + str(p['number']), 'title': p.get('title') or '',
                 'text': f"{p.get('title') or ''} {(p.get('body') or '')[:600]}", 'state': str(p.get('state') or '').lower(),
                 'merged': str(p.get('merged_at') or '')[:10], 'base': p.get('base')} for p in rows if isinstance(p, dict) and p.get('number')]
    if out:
        try:
            write_json_atomic(path, {'at': now_s, 'prs': out})
        except OSError:
            pass
    return out


def work_base_branch(repo_dir, run=subprocess.run):
    """済んでいそうなコミットを確認するブランチ: レイヤーの値 BASE_BRANCH、無ければ worktree のリポジトリの既定のブランチ。分からなければ None"""
    return layer_value('BASE_BRANCH', None) or (codehost.default_branch(repo_dir, run=run) if repo_dir else None)


def base_commits(repo_dir, branch, run=subprocess.run):
    """ブランチ branch の最近のコミット (マージを除く) の題 (コードホストのアダプターの branch_commits)。読めなければ []"""
    if not repo_dir or not branch:
        return []
    rows = codehost.branch_commits(repo_dir, branch, limit=300, run=run) or []
    return [{'ref': c['sha'], 'title': c.get('subject') or '', 'text': c.get('subject') or '', 'state': 'commit', 'merged': c.get('day') or '',
             'base': branch} for c in rows if isinstance(c, dict) and c.get('sha')]


def done_pr_candidates(text, prs, commits=()):
    """タスクの内容と重なる、マージ済みか開いた PR・作業の元のブランチのコミット。[(重なり, 物)] を重なりの大きい順。タスクに番号が書いてある PR は外す"""
    grams = text_grams(text)
    if len(grams) < 6:
        return []
    known = set(re.findall(pr_num(2, 6) + r'\b', str(text)))
    out = []
    for p in list(prs) + list(commits):
        if str(p.get('state') or '') not in ('merged', 'open', 'commit') or p['ref'].rpartition('#')[2] in known:
            continue
        score = len(grams & text_grams(p['text'])) / len(grams)
        if score >= DONE_PR_SHOW:
            out.append((round(score, 2), p))
    return sorted(out, key=lambda x: -x[0])[:5]


def done_pr_stop_lines(text, prs, commits=()):
    """止めるなら出す行。止めないなら []"""
    cands = done_pr_candidates(text, prs, commits)
    if not cands or cands[0][0] < DONE_PR_STOP:
        return []
    # 状態はインターフェース codehost の一般の形 (小文字) で持ち、文にはコードホストのインターフェースの呼び名 (codehost.word('pr_merged') など) で出す
    return [f"{p['ref']} ({(p.get('base') or '作業の元のブランチ') + ' のコミット' if p['state'] == 'commit' else codehost.word('pr_' + str(p['state']))}"
            f"{' ' + p['base'] if p.get('base') else ''} {p.get('merged') or ''}) 重なり {sc}: {p['title'][:70]}"
            for sc, p in cands]


def open_prs(run=subprocess.run):
    """プロジェクトのリポジトリ (レイヤーの値 repos) の開いた PR [{ref, head, title, author, stuck}]。stuck は、下書きでないのに入る先のブランチと衝突していること (チェックが通っても入らない)。どれかが読めなければ None"""
    out = []
    for prefix, repo in pr_repos().items():
        rows = codehost.pr_list(run=run, repo=repo, state='open', limit=200, fields='number,head,title,author,draft,conflict')
        if rows is None:
            return None
        out += [{'ref': (prefix + '#' if prefix else '#') + str(p['number']), 'head': p.get('head') or '', 'title': p.get('title') or '',
                 'author': p.get('author') or '', 'stuck': not p.get('draft') and bool(p.get('conflict'))} for p in rows]
    return out


def stuck_prs(state, prs):
    """下書きでないのに衝突して入らない PR。保留のタスクが待つ PR は衝突したままでよいので除く"""
    held = json.dumps((state.get('ledger') or {}).get('on_hold') or [], ensure_ascii=False)
    aliases = '|'.join(re.escape(a) for a in pr_repos() if a)
    refs = set(re.findall(rf'(?:{aliases})?#\d+' if aliases else r'#\d+', held))
    return [p for p in prs if p.get('stuck') and p['ref'] not in refs]


def worktree_branches(path, run=subprocess.run):
    """worktree の今のブランチと、これまでに切り替えたブランチ (HEAD の reflog)。担当は途中でブランチを替えるので、今のブランチだけだと前の PR を見落とす。
    git を使う (git branch --show-current と、git reflog の「checkout: moving from <ブランチ> to <ブランチ>」の行を読む。git はコアの前提)"""
    names = []
    try:
        r = run(['git', '-C', path, 'branch', '--show-current'], capture_output=True, text=True, timeout=15)
        names += [r.stdout.strip()] if r.returncode == 0 and r.stdout.strip() else []
        r = run(['git', '-C', path, 'reflog', 'show', '--format=%gs', 'HEAD'], capture_output=True, text=True, timeout=15)
        for line in (r.stdout.splitlines() if r.returncode == 0 else []):
            m = re.match(r'checkout: moving from (\S+) to (\S+)', line)
            if m:
                names += [b for b in m.groups() if not re.fullmatch(r'[0-9a-f]{7,40}', b)]
    except (OSError, subprocess.SubprocessError):
        pass
    shared = ('HEAD', *layer_value('SHARED_BRANCHES', ()))  # みんなで使うブランチは担当のブランチに数えない
    return list(dict.fromkeys(n for n in names if n and n not in shared))


def rows_with_pr(state, ref):
    """開いたタスクで --pr がその PR のもの [(セクション, タスク)]"""
    return [(sec, r) for sec, rows in (state.get('ledger') or {}).items() if isinstance(rows, list)
            for r in rows if isinstance(r, dict) and pr_ref(r.get('pr')) == ref]


def own_pr(p, config=None):
    """窓口が持つ PR か。config の own_pr_authors (無ければレイヤーの値 own_pr_authors) に並べた人の PR。並びが無ければ全部、
    作った人が読めないものも持つ側に数える (抜けより通知の多さを取る)"""
    author = str(p.get('author') or '')
    allowed = (config or {}).get('own_pr_authors') or layers.value('own_pr_authors') or ()
    return not allowed or not author or author in allowed


def prs_without_rows(state, prs, config=None):
    """窓口が持つ開いた PR で、--pr のタスクが作業の記録に無いもの"""
    config = load_config() if config is None else config
    return [p for p in prs or [] if own_pr(p, config) and not rows_with_pr(state, p['ref'])]


def pr_row_id(ref, child=None):
    """PR のタスクの id。主のリポジトリは P-pr<番号>、別のリポジトリは P-<別名><番号>"""
    prefix, _, n = str(ref).rpartition('#')
    return 'P-' + (prefix or 'pr') + n + (f'-{child}' if child else '')


def pr_row_add_hint(p, to='coord'):
    """--pr のタスクを足すコマンドの案"""
    section = p['ref'].rpartition('#')[0] or 'unassigned'  # 別のリポジトリの PR は、その別名の区分へ
    title = str(p.get('title') or '')[:40].replace('"', "'")
    return (f"coord.py ledger add --section {section} --id {pr_row_id(p['ref'])} --pr {p['ref']} --to {to} "
            f"--what \"{p['ref']} {title}\" --from \"開いた PR ({p.get('head')})\" --needs \"マージか閉じるかの判断\" --status \"{p['ref']} のマージ待ち\"")


def hand_child_prs(state, child, prs, mover, now_str):
    """閉じる担当のブランチの開いた PR に、担当以外が動かす --pr のタスクを付ける。タスクが無ければ足し、担当が持っていれば mover へ移す。止めない。
    返す: 1 件 1 行の通知。閉じた担当の PR が、担当なしで --pr の無いタスクに置かれて止まらないようにする"""
    notes = []
    led = state.setdefault('ledger', {})
    who = mover.get('name') or mover['kind']
    for p in prs:
        rows = rows_with_pr(state, p['ref'])
        mine = [r for _, r in rows if (r.get('mover') or {}).get('kind') == 'child' and (r.get('mover') or {}).get('name') == child]
        if len(mine) < len(rows):
            continue  # 担当以外が動かすタスクがもうある
        if mine:
            for r in mine:
                r['mover'] = dict(mover, handed_from=child)
            notes.append(f"開いた {p['ref']} ({p['head']}) のタスク {' '.join(r['id'] for r in mine)} を {who} へ移した")
            continue
        prefix = p['ref'].rpartition('#')[0]
        section = prefix if prefix and prefix in led else 'unassigned'
        ids = {str(r.get('id')) for rows_ in led.values() if isinstance(rows_, list) for r in rows_ if isinstance(r, dict)}
        rid = pr_row_id(p['ref']) if pr_row_id(p['ref']) not in ids else pr_row_id(p['ref'], child)
        led.setdefault(section, []).append({
            'id': rid, 'what': f"{p['ref']} {str(p.get('title') or '')[:80]}", 'from': f"閉じた担当 {child} の開いた PR ({p['head']})",
            'needs': 'マージか閉じるかの判断', 'status': f"{p['ref']} のマージ待ち (担当 {child} を閉じたとき窓口のスクリプトが足した)", 'pr': p['ref'],
            'added_at': now_str, 'revisit_at': now_str, 'mover': dict(mover, handed_from=child)})
        notes.append(f"開いた {p['ref']} ({p['head']}) に --pr のタスクが無かったので [{section}] {rid} を足した (動かす人: {who})")
    return notes


def pr_state(num, dash=None, now_s=None, run=subprocess.run):
    """PR の {state, merged_at, base} (インターフェース codehost の一般の形)。5 分のコピーを dashboard/pr-cache.json に置く。読めなければ None"""
    now_s = now_s or time.time()
    path = os.path.join(dash or DASH, 'pr-cache.json')
    cache = read_json(path, {})
    hit = cache.get(str(num))
    if hit and now_s - hit.get('at', 0) < PR_CACHE_S:
        return hit.get('pr')
    return _ask_pr(num, path, cache, now_s, run)


def _ask_pr(num, path, cache, now_s, run):
    """PR をコードホストで読み、コピーに残す。読めなかったときは、最後に読めた状態と時刻を seen に残す (pr_state_now が出す)"""
    hit = cache.get(str(num)) or {}
    repo, n = pr_repo_num(num)
    pr = codehost.pr_view(n, run=run, repo=repo, fields='state,merged_at,base') if repo else None
    seen = {'at': hit.get('at', 0), 'pr': hit['pr']} if hit.get('pr') else hit.get('seen')
    cache[str(num)] = {'at': now_s, 'pr': pr, **({'seen': seen} if seen and not pr else {})}
    try:
        write_json_atomic(path, dict(list(cache.items())[-200:]))
    except OSError:
        pass
    return pr


def pr_state_now(num, dash=None, now_s=None, run=subprocess.run):
    """文に添える PR の (状態, 今読めなかったときだけ、その状態を読んだ時刻)。一度も読めていなければ (None, None)。
    マージした PR はもう変わらないのでコピーを使い、ほかは毎回読み直す。5 分のコピーを使うと、マージした後の PR を「open」と添え、
    「文と食い違えば記録が正」と読んだ担当が、マージ待ちのまま止まった"""
    now_s = now_s or time.time()
    path = os.path.join(dash or DASH, 'pr-cache.json')
    cache = read_json(path, {})
    hit = cache.get(str(num)) or {}
    if (hit.get('pr') or {}).get('state') == 'merged':
        return hit['pr'], None
    pr = _ask_pr(num, path, cache, now_s, run)
    if pr:
        return pr, None
    seen = cache[str(num)].get('seen') or {}
    return seen.get('pr'), seen.get('at')


def facts_for_text(text, state, answers, live_children, children=(), pr=None, limit=8):
    """文に出る id の今の記録の行。チケット (最新の答え)・PR (state と入った先)・タスク (状態と進める人)・担当 (最後の動きと worktree)"""
    text = str(text or '')
    lines = []
    for qid in mentioned_items(text, answers, state)[:limit]:
        rows = [(i, a) for i, a in enumerate(answers) if a.get('question_id') == qid]
        lines.append(f'{qid}: ' + (answer_line(*rows[-1]) if rows else '本人の答えは無い'))
    repos = [c['repo'] for c in state.get('children') or [] if isinstance(c, dict) and c.get('repo') and c.get('key') and (c['key'] in children or c['key'] in text)]
    home = next((r for r in repos if any(r in names for _, names in _other_repos())), '')
    for ref in text_pr_refs(text, home, pr)[:4]:
        p, seen_at = (pr(ref), None) if pr else pr_state_now(ref)
        if p:
            old = f" ({time.strftime('%m-%d %H:%M', time.localtime(seen_at))} に読んだ状態。今は読めなかったので、変わっていることがある)" if seen_at else ''
            lines.append(f"{pr_shown(ref)}: {p.get('state')}" + (f" ({str(p.get('merged_at') or '')[:16].replace('T', ' ')} に {p.get('base')} へ)" if p.get('merged_at') else f" (向き先 {p.get('base')})") + old)
    open_rows = {str(r.get('id')): (sec, r) for sec, rows in (state.get('ledger') or {}).items() if isinstance(rows, list) for r in rows if isinstance(r, dict)}
    done_rows = {str(r.get('id')): r for r in state.get('ledger_done') or [] if isinstance(r, dict)}
    for rid in [w for w in dict.fromkeys(re.findall(r'[A-Za-z][\w.-]{3,}', text)) if w in open_rows or w in done_rows][:limit]:
        if rid in open_rows:
            r = open_rows[rid][1]
            m = r.get('mover') or {}
            lines.append(f"タスク {rid}: 開いている / {str(r.get('status') or '')[:60]} / 進める人 {m.get('kind', '-')}:{m.get('name', '')}")
        else:
            lines.append(f"タスク {rid}: 閉じた {str(done_rows[rid].get('closed_at') or '')} {str(done_rows[rid].get('closed_note') or '')[:60]}")
    for name in [c for c in dict.fromkeys(list(children) + [c for c in (live_children or {}) if c in text])][:4]:
        lc = (live_children or {}).get(name)
        if lc is None:
            lines.append(f'{name}: 状態が取れていない')
        elif lc.get('gone'):
            lines.append(f"{name}: {runtime.word('session_gone')} (送っても届かない)")
        elif lc.get('missing_since'):
            lines.append(f"{name}: {runtime.name()} の一覧に載っていない (起動し直しの直後のことがある。終わったとは限らない)、最後の動き {lc.get('last_at') or '-'}")
        else:
            lines.append(f"{name}: {'作業中' if lc.get('working') else '手が空いている'}、最後の動き {lc.get('last_at') or '-'}")
    return lines


FACTS_HEAD = '【今の記録'


def facts_block(lines):
    return (f'{FACTS_HEAD} ({layers.scripts_word()}が添えた。文と食い違えば記録が正)】\n' + '\n'.join('- ' + x for x in lines)) if lines else ''


def rows_for_item(state, item_id):
    """答えたチケットに結びつくタスク (進める人がそのチケット・待ちがそのチケット・本文にチケットの id)"""
    out = []
    for sec, rows in (state.get('ledger') or {}).items():
        for r in rows if isinstance(rows, list) else []:
            if not isinstance(r, dict):
                continue
            m = r.get('mover') or {}
            text = ' '.join(str(r.get(k) or '') for k in ('what', 'needs', 'status', 'from'))
            waits = ' '.join(str(b.get('on') or '') for b in r.get('blocked_by') or [] if isinstance(b, dict))
            if (m.get('kind') == 'owner' and m.get('name') == item_id) or item_id in waits or re.search(r'(?<![\w-])' + re.escape(item_id) + r'(?![\w-])', text):
                out.append((sec, r))
    return out


NOT_PICKED = re.compile(r'\s*(コメント\s*$|差し戻)')  # 選択肢を選んだことにならない choices の言葉


def mark_close_candidates(state, item_id, idx, answer, now_str):
    """答えが届いたチケットのタスクに「閉じる候補」のフラグを付ける。付けたタスクの id。付けるのは、チケットに結びつくタスクのうち、チケットの task と、そのチケットの答えを待つ本人のタスクだけ
    (文にチケットの id が出るだけのタスクは、別の仕事のことが多い。task でも id が出ていなければ、何枚も聞きながら続く仕事なので付けない)。質問・差し戻しだけの答えでは、まだ何も決まっていないので付けない"""
    if all(NOT_PICKED.match(str(c)) for c in answer.get('choices') or []):
        return []
    # 閉じたチケットを読むのは重いので、ほかに無いときだけ最後に見る
    item = next((t for k in ('todo', TODO_WAITING, 'todo_drafts', 'questions') for t in state.get(k) or [] if isinstance(t, dict) and t.get('id') == item_id), {})
    hit = []
    for _, r in rows_for_item(state, item_id):
        m = r.get('mover') or {}
        if r.get('id') != (item.get('task') or '') and (m.get('kind'), m.get('name')) != ('owner', item_id):
            continue
        r['close_candidate'] = f"answers[{idx}] {str(answer.get('at') or '')[_MD_HM]} {' / '.join(answer['choices'])}"
        r['close_candidate_at'] = now_str
        hit.append(r['id'])
    return hit


# PR を待っているタスクだけを閉じる。状態に経緯として PR の番号が出るだけのタスク (定期の定期チェック・直っていない CVE の記録・本人の作業) は閉じない。
# 待ちの言い方は一般のものと、レイヤーが足すもの (PR_WAIT_EXTRA)
def pr_wait_status():
    return re.compile(pr_num(3, 5) + r'\s*(' + '|'.join(('を出した', 'をマージ待ち', 'のマージ待ち', *layer_value('PR_WAIT_EXTRA', ()),
                                                    'の CI 待ち', 'のレビュー待ち')) + ')')


def pr_wait_nums(r):
    """タスクが待っている PR の番号 (pr の欄か、状態の「#N を出した / のマージ待ち …」)"""
    ref = pr_ref(r.get('pr'))
    nums = [ref if not ref.startswith('#') else ref.lstrip('#')] if ref else []  # 別のリポジトリの PR は「<別名>#<番号>」のまま
    nums = nums or [m.group(1) for m in pr_wait_status().finditer(str(r.get('status') or ''))]
    # 番号だけのタスクでも、タスクの文が別のリポジトリの PR と書いていれば、そのリポジトリの PR として見る (主の同じ番号のマージで閉じない)
    text = ' '.join(str(r.get(k) or '') for k in ('what', 'from', 'needs', 'status'))
    out = []
    for n in nums:
        said = None if '#' in str(n) else next((p for p, names in _other_repos() if re.search(_repo_mention(names, n), text)), None)
        out.append(f'{said}#{n}' if said else n)
    return out


# ---- タスクの親子 (中央の記録がタスクの木として持つ) ----
# タスクの parent の欄に親のタスクの id を書く。中央はタスクの木として持ち、輪と開いたタスクに無い親のタスクを止め、開いた子のタスクがあるタスクを閉じない。
# ここは coord.py が書く前に同じ決まりで止めて、案内の文を出すための読む関数 (決まりの正本は中央)


def ledger_parent(r):
    """タスクの親 (親のタスクの id)。親の無いタスクは None"""
    p = r.get('parent') if isinstance(r, dict) else None
    return str(p) if p else None


def ledger_open_ids(state):
    return {str(r.get('id')) for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows if isinstance(r, dict)}


def ledger_children(state, row_id):
    """開いたタスクのうち、row_id を親に持つタスクの id (作業の記録の並び)"""
    return [str(r.get('id')) for rows in (state.get('ledger') or {}).values() if isinstance(rows, list)
            for r in rows if isinstance(r, dict) and ledger_parent(r) == str(row_id)]


def ledger_descendants(state, row_id):
    """開いたタスクのうち、row_id の子孫の id (子・孫…の順)"""
    out, todo = [], [str(row_id)]
    while todo:
        for c in ledger_children(state, todo.pop(0)):
            if c not in out and c != str(row_id):
                out.append(c)
                todo.append(c)
    return out


def ledger_parent_error(state, row_id, parent):
    """タスク row_id の親を parent にできるか。できなければ理由の文 (正本は中央の ledger.ts の parentError。tests/test_central_texts.py が同じかを見る)"""
    row_id, parent = str(row_id), str(parent)
    if parent == row_id:
        return '自分を親にはできない'
    if parent not in ledger_open_ids(state):
        return f'親 {parent} が開いたタスクに無い'
    parents = {str(r.get('id')): ledger_parent(r) for rows in (state.get('ledger') or {}).values() if isinstance(rows, list)
               for r in rows if isinstance(r, dict)}
    at, seen = parent, set()
    while at and at not in seen:
        if at == row_id:
            return f'{parent} は {row_id} の子孫なので、輪になる'
        seen.add(at)
        at = parents.get(at)
    return None


def open_children_error(row_id, children):
    """開いた子があるタスクを閉じようとしたときの文 (正本は中央の ledger.ts の openChildrenError。tests/test_central_texts.py が同じかを見る)"""
    return (f'開いた子がある ({", ".join(children)})。子を先に閉じるか、ledger set <子> --parent <別のタスク|none> で付け替えてから閉じる。'
            f'取り下げるなら ledger drop {row_id} --with-children --source "<本人の発言の出典>" で子もまとめて取り下げる')


# 入った PR で閉じない作業の記録の区分: 保留・本人の作業・本人の指摘と、レイヤーの値 ledger_sections_without_mover
# (動かす人の無い区分。PR と別の動きで進む)
def merge_skip_sections():
    return ('on_hold', *(layers.value('ledger_sections_without_mover') or ()), 'human', 'owner_asks')


def close_rows_on_merged_pr(state, now_str, pr=None, skip_sections=None):
    """状態か pr の欄に PR の番号がある開いたタスクで、その PR が入った (MERGED) ものを閉じる。直しのタスク (kind fix) は閉じずに「PR 入り・確認待ち」に。
    返す: [(タスクの id, PR, 閉じたか)]"""
    skip_sections = merge_skip_sections() if skip_sections is None else skip_sections
    done = []
    led = state.get('ledger') or {}
    for sec, rows in led.items():
        if sec in skip_sections or not isinstance(rows, list):
            continue
        for r in list(rows):
            if not isinstance(r, dict):
                continue
            nums = pr_wait_nums(r)
            if not nums:
                continue
            states = {n: (pr or pr_state)(n) for n in dict.fromkeys(nums)}
            if not states or not all(p and p.get('state') == 'merged' for p in states.values()):
                continue
            if any(keep(r.get('status'), states) for keep in map(lambda f: layers.guarded(f, 'タスクを待たせる判定'), _layer_hooks('ROW_KEEPS_WAITING'))):
                continue  # PR が入ってもまだ待つタスク (登録の並び ROW_KEEPS_WAITING: (タスクの状態, {PR: 状態}) → 真偽) は閉じない
            # その PR を「入ったら始める」相手として待つタスク (blocked_by) は、閉じずに待ちを外す (始まる前のタスクを済みとして閉じない)
            row_nums = [str(n).rpartition('#')[2] for n in states]

            def waits_to_start(b, row_nums=row_nums):
                return isinstance(b, dict) and any(re.search(r'(P-pr|' + pr_mark_re() + '|#)' + re.escape(n) + r'(?!\d)', str(b.get('on') or '')) for n in row_nums)
            label = ' '.join(f"{n if '#' in str(n) else '#' + str(n)} ({p.get('base')} {str(p.get('merged_at') or '')[:10]})" for n, p in states.items())
            if any(waits_to_start(b) for b in r.get('blocked_by') or []) and not str(r.get('id') or '').startswith('P-pr'):
                r['blocked_by'] = [b for b in r['blocked_by'] if not waits_to_start(b)]
                if not r['blocked_by']:
                    r.pop('blocked_by')
                r.pop('pr', None)
                r['status'] = f"{label} が入った。待ちが外れたので始められる。" + pr_wait_status().sub('', str(r.get('status') or ''))[:300]
                r['revisit_at'] = now_str
                done.append((r['id'], label, 'start'))
                continue
            if ledger_children(state, r.get('id')):
                continue  # 開いた子があるタスクは閉じない (中央も受け付けない)。子が閉じた後の回で閉じる
            if r.get('kind') == 'fix':
                if not str(r.get('status') or '').startswith('PR 入り'):
                    r['status'] = f'PR 入り・確認待ち: {label}'
                    done.append((r['id'], label, False))
                continue
            rows.remove(r)
            # 閉じ方と証拠 (PR の番号・入った先・入った時刻) を残す。作業の記録の保存先は証拠の無い閉じ方を受け付けない
            evidence = ' '.join(f"{n if '#' in str(n) else '#' + str(n)} → {p.get('base')} {p.get('merged_at') or '(時刻不明)'}" for n, p in states.items())
            state.setdefault('ledger_done', []).append({**r, 'section': sec, 'closed_at': now_str, 'closed_note': f'{label} が入った (窓口の監視のスクリプトが閉じた)',
                                                        'closed_how': 'pr_merged', 'evidence': evidence})
            done.append((r['id'], label, True))
    return done


def digest_add(subject, body, dash=None):
    """窓口へのまとめ (sync_live が 30 分ごとに 1 通にする) に 1 件足す。急ぎでない通知用"""
    path = os.path.join(dash or DASH, 'coord-digest.json')
    with file_lock(path):
        d = read_json(path, {})
        d.setdefault('items', []).append({'at': time.strftime('%H:%M'), 'subject': subject, 'body': body})
        write_json_atomic(path, d)


# 担当の言い切り (原因・済んだ・入った・直った) に根拠 (evidence・PR・URL・パス・ログ) が無ければ、本人へ出す文の頭に付ける。
# 言い切りと根拠の見分けは、窓口のフォルダを読まずに動く coord_report.py にも同じ形のコピーがある
CLAIM = re.compile(r'原因|済み|済んだ|入った|入りました|直った|直りました|通った|通りました|確かめた|確認した|分かった|わかった|再現した|起きていない')


# commit の id (「commit」の語が無くても、数字と a〜f を含む 7〜40 桁)・拡張子の付いたファイルの名前と相対の道・「81 行目」の行の指し方 (scripts/coord_report.py と同じ)
BASIS_MORE = r"|(?<![0-9A-Za-z_/.-])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z_/.-])|[0-9A-Za-z_][\w.-]*\.(?:jsonl?|md|py|sh|mjs|js|html|txt|log|ya?ml|toml)(?![0-9A-Za-z_])|\d+ ?行目"


def basis_in_text():
    """文の中の根拠 (PR の番号・URL・家の下のパス・ログ・コマンドの出力・コミット)"""
    return re.compile(pr_num(2, '') + r'|https?://|' + re.escape(os.path.dirname(os.path.expanduser('~')) + '/') + r'|\.log\b|ログの|コマンドの出力|commit [0-9a-f]{7}' + BASIS_MORE)


UNVERIFIED_HEAD = '担当の推定 (確認していない): '


def unverified(text, evidence=()):
    return bool(CLAIM.search(str(text or ''))) and not evidence and not basis_in_text().search(str(text or ''))


# ---- 担当の worktree の親を窓口にそろえる (窓口が worktree の親を付けずに作った担当の worktree は、窓口の下に並ばない) ----
def ensure_parent(child_wt, coord_wt, cfg=None, run=subprocess.run):
    """担当の worktree の親が窓口でなければ実行環境で付け直し、1 行の通知を返す。親が窓口なら None。止めない"""
    if not child_wt or not coord_wt:
        return '親の確認: 担当か窓口の worktree の場所が分からず、確認なかった'
    shown = runtime.worktree_parent(cfg, run, child_wt)
    if shown is None:
        return f'親の確認: {runtime.name()}が worktree の親を持たないので、確認なかった'
    if not shown.get('found'):
        return f'親の確認: worktree {child_wt} が{runtime.name()}に見つからず、確認なかった'
    parent = str(shown.get('parent') or '')
    if parent and parent.rstrip('/') == coord_wt.rstrip('/'):
        return None
    ok, error = runtime.set_worktree_parent(cfg, run, child_wt, coord_wt)
    before = parent or 'なし'
    if ok:
        return f"worktree {os.path.basename(child_wt)} の親が窓口でなかった (前: {before}) ので、窓口の下へ付け直した"
    return f"worktree {os.path.basename(child_wt)} の親が窓口でない (前: {before})。付け直しに失敗した: {str(error)[:150]}。{runtime.cmd('set_parent', child=child_wt, parent=coord_wt)}"


# ---- 同じ担当の開いたチケットのうち、前の版 (自動で閉じる) と、似ているもの (閉じずに止めて名前を出す) ----
NEAR_SAME_RATIO = 0.8
# id の末尾の版: 数字の後の 1 文字 (-0327b)・-b・-2。日付や番号 (-0327) は版ではないので外さない
ID_VERSION = re.compile(r'(?:(?<=\d)[a-z]|-[a-z]|-\d)$')


def other_numbers(a, b):
    """題・決めることに入っている #番号 (PR などの番号) の集まりが、両方にあって違うか (別の物のチケット)"""
    nums = lambda t: set(re.findall(r'#(\d+)', ' '.join(str(t.get(k) or '') for k in ('title', 'decide'))))  # noqa: E731
    na, nb = nums(a), nums(b)
    return bool(na and nb and na != nb)


def near_same(a, b, ratio=NEAR_SAME_RATIO):
    """題が、空白を除いて ratio 以上同じか。題の無いチケットだけは決めることで比べる。
    決めることは「修正を入れるか」のような決まった言い方になりやすく、別の件でも同じになるので、題があれば見ない"""
    import difflib
    # 同じ担当の「PR #A を入れるか」と「PR #B を入れるか」は文がほとんど同じで、番号だけが違う
    if other_numbers(a, b):
        return False
    key = 'title' if _squash(a.get('title')) and _squash(b.get('title')) else 'decide'
    x, y = _squash(a.get(key)), _squash(b.get(key))
    return bool(x and y) and difflib.SequenceMatcher(None, x, y).ratio() >= ratio


def same_question(a, b):
    """2 枚のチケットが同じ質問の複製か。題・決めること・選択肢の名前が全部同じで、説明 (why) も同じか、id が末尾の -数字 だけ違う。
    説明を直した別の案 (id の末尾が b・c) は、題と決めることが同じでも複製とみなさない"""
    form = lambda t: (t.get('kind'), _squash(t.get('title')), _squash(t.get('decide')),  # noqa: E731
                      [_squash(o.get('label') if isinstance(o, dict) else o) for o in t.get('options') or []])
    if not _squash(a.get('title')) or not _squash(a.get('decide')) or form(a) != form(b):
        return False
    stem = lambda t: re.sub(r'-\d$', '', str(t.get('id') or ''))  # noqa: E731  -2 の形だけ。-0327 のような日付は外さない
    return _squash(a.get('why')) == _squash(b.get('why')) or stem(a) == stem(b)


def close_answered_twins(state, item_id, at):
    """本人が item_id に答えたとき、一覧に残っている同じ質問の複製を閉じる。閉じた id を返す。
    同じ下書きが 2 つの道 (窓口が手で足す・スクリプトが取り込む) から入ると 2 枚になり、答えた 1 枚だけが消えてもう 1 枚が残る。
    複製にだけ担当の欄があれば答えたチケットへ移す (移さないと、答えを担当へ自動で渡せない)"""
    places = ('todo', TODO_WAITING, 'questions')
    item = next((t for k in places for t in state.get(k) or [] if isinstance(t, dict) and t.get('id') == item_id), None)
    if not item:
        return []
    twins = [t for t in state.get('todo') or [] if isinstance(t, dict) and t.get('id') != item_id
             and t.get('status', 'open') == 'open' and same_question(item, t)]
    for t in twins:
        state['todo'].remove(t)
        t.update(status='closed', closed_note=f'{item_id} と同じチケットの複製。本人が {str(at)[:16]} に {item_id} で答えた')
        state.setdefault('questions', []).append(t)
        if t.get('child') and not item.get('child'):
            item['child'] = t['child']
    ids = [t['id'] for t in twins]
    if ids:
        retarget_owner_waits(state, ids, item_id)
        retarget_all_cards(state, item_child(item), ids, item_id)
    return ids


def near_same_open_items(state, item, skip=()):
    """出すチケットと同じ担当の、一覧・待ちにある開いたチケットで、ほぼ同じもの。同じ質問の複製は、担当の欄が違っても (空でも) 当てる"""
    child = item_child(item)
    return [t for k in ('todo', TODO_WAITING) for t in state.get(k) or []
            if isinstance(t, dict) and t.get('id') not in (item.get('id'), *skip)
            and t.get('status') not in ('closed', 'done') and (item_child(t) == child and near_same(item, t) or same_question(item, t))]


def other_task(a, b, children=None):
    """2 枚が結ぶタスクが両方にあって違うか"""
    ta, tb = item_task(a, children), item_task(b, children)
    return bool(ta and tb and ta != tb)


def older_version(a, b, children=None):
    """2 枚の id が末尾の案だけ違うか (guide-0327 と guide-0327b)。結ぶタスクか #番号が違えば、案とみなさない"""
    stem = lambda t: ID_VERSION.sub('', str(t.get('id') or ''))  # noqa: E731
    return bool(stem(a)) and stem(a) == stem(b) and not other_task(a, b, children) and not other_numbers(a, b)


def publish_overlaps(state, item, skip=()):
    """出すチケットと重なる、一覧・待ちの開いたチケット (前の案の id, 似ているチケット)。前の案は自動で閉じてよい。
    似ているだけのチケットは別の件のことがあるので閉じず、窓口に閉じるか残すかを書かせる。結ぶタスクが違えば似ていても数えない"""
    child, kids = item_child(item), child_names()
    near = {t['id'] for t in near_same_open_items(state, item, skip)}
    versions, similar = [], []
    for t in [t for k in ('todo', TODO_WAITING) for t in state.get(k) or [] if isinstance(t, dict)]:
        if t.get('id') in (None, item.get('id'), *skip) or t.get('status') in ('closed', 'done'):
            continue
        if older_version(item, t, kids) and (item_child(t) == child or same_question(item, t)):
            versions.append(t['id'])
        elif t['id'] in near and not other_task(item, t, kids):
            similar.append(t)
    return versions, similar


def pr_said_in(seg, n):
    """文の中で #n のすぐ後に「入った・入っている・マージ済み・の入れ直し」とあり、待っているのでなく済んだと書いているか
    (「待ち: … (#<番号>) は入った」のような済んだ PR を、待ちとして拾い続けない)"""
    return bool(re.search(re.escape(codehost.pr_mark()) + re.escape(str(n)) + r'(?!\d)( ?は ?\d+/\d+( \d+:\d+)? ?に)?[^。、]{0,20}?(入った|入っている|入れた|入り(?=[、,)）])|マージした|マージ済み|の入れ直し)', seg))


# ---- 窓口のスクリプトの共通のエントリーポイント ----
# coord_common は窓口のスクリプト (coord.py・dashboard/server.py・sync_live.py など) の共通のエントリーポイントなので、一覧のチケットのチェック (coord_item_checks) と
# 担当の連絡の読み取り (coord_child_msgs) の名前も coord_common.<名前> で引ける。名前を並べたコピーを持たず、引かれたときにそのモジュールから読む
_MOVED_TO = ('coord_item_checks', 'coord_child_msgs')


def __getattr__(name):
    if name.startswith('__'):
        raise AttributeError(name)
    import importlib
    for mod in _MOVED_TO:
        m = importlib.import_module(mod)
        if name in vars(m):
            return vars(m)[name]
    raise AttributeError(f"module 'coord_common' has no attribute {name!r}")
