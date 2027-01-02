"""本人の一覧のチケット (チケット) のコマンド (coord.py todo …)。coord.py が読み込み、名前は coord.<名前> でも引ける"""
import sys as _sys
if 'coord' not in _sys.modules:  # 先にこちらが読まれたときは、元 (coord) を読み、元が末尾で読み込む本物をこの名前に置く (読み込みが回らないように)
    _sys.modules.pop(__name__, None)
    import coord  # noqa: F401,E402
import contextlib, copy, io, json, os, sys, time
import coord_common
import coord_cut
import coord_findings
import coord_item_checks
import coord_no_drop
import coord_origin
import coord_trials
import layers
import machine
import coord_decisions
import coord_rejections
import coord_threads
from coord_common import TODO_WAITING, is_progress_reply, resolve_worktree, why_with_decide, DUE_FORM
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分

import coord as _coord  # 差し替えられる名前 (テストが patch する) は、ここから引く


def split_pair(s, keys):
    a, sep, b = s.partition('|')
    if not sep:
        _coord.die(f'"{s}" は "{keys[0]}|{keys[1]}" の形で書く')
    out = {keys[0]: a.strip(), keys[1]: b.strip()}
    if len(keys) > 2:
        # 3 つ目の欄 (選択肢の動画のパス): "<案>|<説明>|<動画>"。動画が多いときに選ぶ手間を減らす
        desc, sep2, extra = b.partition('|')
        if sep2:
            out[keys[1]] = desc.strip()
            out[keys[2]] = extra.strip()
    return out


def find_todo_or_draft(state, tid):
    """一覧・下書き・本人に見えない待ちのチケットを (入っているリスト, 位置, チケット) で返す"""
    for lst in (state.get('todo', []), state.get('todo_drafts', []), state.get(TODO_WAITING, [])):
        for i, t in enumerate(lst):
            if t['id'] == tid:
                return lst, i, t
    _coord.die(f'todo にも下書きにも {tid} がない (todo list で確認する)')


def priority_order():
    try:
        return tuple((_coord.load_config() or {}).get('priority_order') or coord_common.priority_order())
    except (OSError, ValueError):
        return coord_common.priority_order()


def sort_todo(todo, order=None):
    """レイヤーが先頭に置くチケット → 本人が付けた高・中・低 (priority.json。付けていなければ中) → 重要さ × 急ぐ の区分 → 重要さ (本人の原文 > どちらの向きでも効く > 片方だけ) → 3 列 (lanes)。
    優先の種類 (priority_order) はチケットの分類で、並びには使わない (order は種類の確認の引数として受けるだけ)。
    期限は区分 (急ぐと重要は別の軸。4 つの区分で並べる) と、同じ区分の中で期限まで 30 分を切った物を先頭に置くのに使う。
    先頭に置くチケットは、レイヤーのアダプターの ITEM_PINNED (チケット → 真偽) のどれかが真のもの (重要・急ぐの欄が無くても一覧の下に埋もれさせない)"""
    pinned = _coord.layer_hooks('ITEM_PINNED')
    # 本人の高中低はタスクに付く。前の版のフラグは閉じた版 (questions など) にあるので、一覧の分だけでなく窓口の state 全体でタスクを引く
    # (一覧の分だけで引くと、前の版に付けた高が今の版に届かず、高のチケットが下に埋もれた)
    levels = coord_common.marks_by_item(_coord.read_json(coord_common.PRIORITY, {}) or {}, {**(_coord.read_json(_coord.STATE, {}) or {}), 'todo': todo})
    level_rank = {'high': 0, 'low': 2}  # 本人が付けていない (中) は 1

    def pin(t):  # 1 つのレイヤーの判定が落ちても、ほかの判定と並べ替えは続ける
        for f in pinned:
            try:
                if f(t):
                    return True
            except Exception as e:  # noqa: BLE001
                print(f'注意: 先頭に置く判定 {getattr(f, "__name__", f)} が失敗した ({e!r})'[:300], file=sys.stderr)
        return False
    def level(t):
        row = levels.get(t.get('id'))
        return level_rank.get(row.get('level') if isinstance(row, dict) else None, 1)
    groups = {}
    for i, t in enumerate(todo):
        key = (0 if pin(t) else 1, level(t), coord_common.quadrant(t), coord_common.important_rank(t.get('important')))
        groups.setdefault(key, []).append(t)
    answered = {a.get('question_id') for a in _coord.read_json(_coord.ANSWERS, []) or [] if isinstance(a, dict)}
    soon = time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time() + DUE_SOON_S))
    return [t for key in sorted(groups) for t in lanes(groups[key], answered, soon)]


DUE_SOON_S = 30 * 60  # 期限までこれを切ったチケットは、同じ区分の先頭 (期限の順)
LANE_TURN = ('light', 'light', 'reissue', 'heavy')  # 3 列から取る順。どれかの列が空なら飛ばす


def lane(item, answered):
    """一覧の 3 列のどれか。reissue: 本人が前に答えたチケットか、そのチケットを置き換えて出したチケット (差し戻しへの答え)。
    heavy: 図があるか、承認の種類に重い種類 (レイヤーの値 heavy_approvals。無ければ design) を含む初回のチケット。light: ほかの初回のチケット。
    初回で図の無いチケットは読むのが短く差し戻しも少なく、図のあるチケットと出し直しは長く差し戻しも多い"""
    if item.get('id') in answered or any(x in answered for x in item.get('reissue_of') or []):
        return 'reissue'
    approval = item.get('approval')
    kinds = set(approval if isinstance(approval, list) else [approval])
    images = [im for im in item.get('images') or [] if not (isinstance(im, dict) and im.get('judge_round'))]
    return 'heavy' if images or kinds & set(layers.value('heavy_approvals') or ('design',)) else 'light'


def lanes(items, answered, soon):
    """同じ区分のチケットを、期限まで 30 分を切った物 (期限の順) → 軽い 2 枚・出し直し 1 枚・重い 1 枚のくり返しで並べる。
    列の中は今の並び (出た順)。本人は上から答えるので、軽いチケットを早く片付けつつ、出し直しと重いチケットを 4 枚に 1 枚の枠で上に出し続ける
    (出し直しを下や出た順に置くと埋もれ、軽い順だけにすると重いチケットと出し直しが残り続ける)"""
    due = sorted((t for t in items if t.get('due') and str(t['due'])[:16] <= soon), key=lambda t: str(t['due']))
    rest = {'light': [], 'reissue': [], 'heavy': []}
    for t in items:
        if t not in due:
            rest[lane(t, answered)].append(t)
    out = list(due)
    while any(rest.values()):
        for name in LANE_TURN:
            if rest[name]:
                out.append(rest[name].pop(0))
    return out


@coord_findings.finding
def priority_errors(item, order=None):
    order = order or priority_order()
    errors = []
    if item.get('priority') and item['priority'] not in order:
        errors.append(f"--priority (優先の種類) は {' / '.join(order)} のどれか (今 {item.get('priority')!r})")
    if item.get('due') and not DUE_FORM.match(str(item['due'])):
        errors.append(f"--due は YYYY-MM-DD か YYYY-MM-DD HH:MM (今 {item['due']!r})")
    return errors + coord_common.important_errors(item.get('important'))


def insert_at(lst, item, at):
    if at is None:
        lst.append(item)
    else:
        lst.insert(max(0, min(len(lst), at - 1)), item)


def todo_list(a):
    s = _coord.read_json(_coord.STATE, {})
    answered = {x['question_id'] for x in _coord.read_json(_coord.ANSWERS, [])}
    # 本人が優先度を下げたチケットは、本人の一覧では「下げた」の畳まれた欄にある。本人に「一覧で待っている」と数えない
    # (下げたチケットまで数えると、本人に見えていない判断を「一覧で待っている」と言ってしまう)
    lowered = lowered_now_ids()
    todo = s.get('todo', [])
    for i, t in enumerate(todo, 1):
        mark = ' (回答あり)' if t['id'] in answered else ''
        low = ' (本人が下げた: 一覧では畳まれていて見えない)' if t['id'] in lowered else ''
        print(f"{i}. [{t['kind']}] {t['id']}{mark}{low}  {t.get('task', '')} / {t['title']}")
    shown = [t for t in todo if t['id'] not in lowered]
    print(f"本人の一覧の上に見えている {len(shown)} 件 (質問 {sum(t['kind'] == 'question' for t in shown)}) / 下げて畳まれている {len(todo) - len(shown)} 件")
    for t in s.get('todo_drafts', []):
        print(f"下書き [{t['kind']}] {t['id']}  {t.get('task', '')} / {t['title']}")
    for t in s.get(TODO_WAITING, []):
        print(f"待ち (本人に見えない) [{t['kind']}] {t['id']}  {t.get('waiting_since')} から / {t['title']}")


def item_child_of(item, state, config_children=None):
    """チケットを待たせる担当の名前。下書きを書いた担当 (--from-child のファイルの場所 <担当の worktree >/.scratch/…) を先に見て、
    次に元の質問 (reply_to) を送った担当、無ければ task (担当の名前・child:<名前>・担当が進めるタスクの id) から引く。引けなければ None。
    タスクの進める人は後で別の担当へ移ることがあるので、下書きの場所より後に見る。
    child の欄が無いと、担当の止まる前の検査がその担当のチケットと見ず「質問を出していない」と差し戻し続ける"""
    known = ({c.get('key') for k in ('children', 'children_archived') for c in state.get(k) or [] if isinstance(c, dict)}
             | set(config_children or {}))
    parts = os.path.normpath(str(item.get('from_child') or '')).split(os.sep)
    if '.scratch' in parts and parts.index('.scratch') > 0 and parts[parts.index('.scratch') - 1] in known:
        return parts[parts.index('.scratch') - 1]
    asker = coord_decisions.asker_of(item, _coord.DASH)
    if asker in known:
        return asker
    task = str(item.get('task') or '')
    name = task[len('child:'):] if task.startswith('child:') else task
    if name in known:
        return name
    for rows in list((state.get('ledger') or {}).values()):
        for r in rows if isinstance(rows, list) else []:
            mover = (r.get('mover') or {}) if isinstance(r, dict) else {}
            if r.get('id') == task and mover.get('kind') == 'child' and mover.get('name') in known:
                return mover['name']
    return None


def child_item_fields(path):
    """担当が coord-checkpoint list --kind で書いたチケットのファイルの欄"""
    data = _coord.read_json(path, None) or _coord.die(f'{path} が読めない ({layers.child_word()}の coord-checkpoint list --kind … で作るファイル)')
    child = data.get('item') or {}
    if not child.get('kind'):
        _coord.die(f'{path} にチケットの欄が無い')
    out = {k: v for k, v in layers.renamed_fields('item', child).items() if v not in (None, '', [])}
    # どの欄が下書きから来たかを残す。出し直した下書きから消えた欄だけをチケットから外し、窓口が足した欄 (優先など) は残すため
    out.update(source='child_item', from_child=os.path.abspath(path), draft_fields=sorted(coord_common.draft_content(child)))
    # 言い切りに根拠 (evidence・PR・URL・ログ) が無い下書きでも、本人に見える欄の頭に推定のラベルを付けない
    # (ラベルが何を指すか本人に分からず、確認したことの欄と食い違うこともあった)。
    # 代わりに止めない注意 unverified_claim_warnings が、根拠の無い言い切りを出して数える (evidence を足すか、言い切りを外す)
    for field in ('why', 'checked'):
        if out.get(field) and coord_common.unverified(out.get(field), out.get('evidence')):
            print(f'{path}: {field} の言い切りに根拠が無い (欄の頭にラベルは足さない)。evidence を足すか、言い切りを外す')
            break
    return out


child_open_tasks = coord_common.child_open_task_ids


def _pr_of(value):
    return coord_common.pr_repo_num(str(value).rstrip('/').rsplit('/', 1)[-1]) if value else None


def task_candidates(item, state, child):
    """(そのまま結べるタスク, 候補として見せるタスク)。結べるのは、チケットに書いた本人の作業のタスク (ledger_row) か、同じ PR を待つタスクか、
    担当 child の開いたタスク。担当のタスクのうち、ほかの PR を入れるだけのものは、別の話でも担当だけで結ばれてしまうので見せるだけにする"""
    pr, tasks = _pr_of(item.get('pr')), coord_common.open_tasks(state)
    own = [tasks[i] for i in child_open_tasks(state, child) if i in tasks]
    same = [r for r in tasks.values() if r['id'] == item.get('ledger_row')] or [r for r in tasks.values() if pr and _pr_of(r.get('pr')) == pr]
    return same or [r for r in own if not r.get('pr')], same or own


def resolve_item_task(item, state, names=None, create=False):
    """チケットの task を、作業の記録の開いたタスクの id にする。担当の名前か空なら、同じ PR のタスクか担当の開いたタスクが 1 つのときにそれへ替える。
    決まらない・記録に無い id・済んだ id なら、候補を並べて止める文を返す (本人のフラグはタスクに付き、カードの左上にタスクの id を出すので、結ばれていないと
    左上が空になる)。担当の下書きをスクリプトが取り込むときも止め、理由を担当へ返す。
    合うタスクが無ければ new_task (やること 1 行) を書く。create なら (一覧に出すとき) そのタスクを、本人の答えを待つ形で作って結ぶ"""
    names = set((_coord.load_config() or {}).get('children') or {}) if names is None else set(names)
    names |= {c.get('key') for k in ('children', 'children_archived') for c in state.get(k) or [] if isinstance(c, dict)}  # 設定から外した担当の名前も、タスクではない
    t, tasks = str(item.get('task') or '').strip(), coord_common.open_tasks(state)
    if t in tasks:
        item.pop('new_task', None)
        return None
    if not tasks and not state.get('ledger_done'):
        return None  # 作業の記録を使わない窓口
    named = not t or t in names
    child = (t if t in names else '') or str(item.get('child') or '')
    want = str(item.get('new_task') or '').strip()
    if want:
        if create:
            new = f"F-{item['id']}"
            taken = {*tasks, *(str(r.get('id')) for r in state.get('ledger_done') or [] if isinstance(r, dict))}
            new = next(x for x in [new, *(f'{new}-{n}' for n in range(2, 99))] if x not in taken)
            now = time.strftime('%Y-%m-%d %H:%M')
            state.setdefault('ledger', {}).setdefault('found', []).append({
                'id': new, 'what': want, 'from': f"{coord_origin.FROM_ITEM}{item['id']}", 'needs': f"本人の答え (チケット {item['id']})", 'status': f'{now} チケットを出すときに作った',
                'added_at': now, 'revisit_at': _coord.first_look(), 'mover': {'kind': 'owner', 'name': item['id'], 'at': now}})
            item['task'] = new
            item.pop('new_task')
            if child:
                item.setdefault('child', child)
            print(f'タスク {new} を作って結んだ')
        return None
    sure, rows = task_candidates(item, state, child)
    if named and len(sure) == 1:
        item['task'] = sure[0]['id']
        if child:
            item.setdefault('child', child)
        print(f"チケットを、開いたタスク {sure[0]['id']} ({str(sure[0].get('what') or '')[:40]}) に結んだ")
        return None
    done = any(str(r.get('id')) == t for r in state.get('ledger_done') or [] if isinstance(r, dict))
    why = 'タスクが書かれていない' if not t else f'task の {t} は担当の名前' if t in names else f'task の {t} は{"済んだタスク" if done else "作業の記録に無い"}'
    listed = ''.join(f"\n    {r['id']}: {str(r.get('what') or '')[:60]}" for r in rows[:12]) + (f'\n    ほか {len(rows) - 12} 件' if len(rows) > 12 else '')
    return (f'{why}。チケットが結ぶ、開いたタスクの id を task に書く (窓口なら --task)。' + (f'候補:{listed}\n  ' if rows else f'{child or "担当"} の開いたタスクは無い。')
            + '近いだけの別の話には結ばない。合う物が無ければ、代わりに new_task (窓口なら --new-task) にやることを 1 行で書くと、一覧に出すときにタスクも作る')


def todo_fill_tasks(a):
    """一覧・待ち・下書きのチケットの task に担当の名前が入っているものを、その担当の開いたタスクの id に替える (開いたタスクが 1 つの担当だけ)。
    --apply が無ければ数えるだけ。埋まらないチケットは並べる"""
    def run(s):
        names = set((_coord.load_config() or {}).get('children') or {})
        filled, left, none = [], [], []
        for k in ('todo', TODO_WAITING, 'todo_drafts'):
            for t in s.get(k) or []:
                if not isinstance(t, dict):
                    continue
                before = t.get('task')
                if coord_common.item_task(t, names) in coord_common.open_tasks(s):
                    continue
                if not str(before or '').strip():
                    none.append(t['id'])
                    continue
                with contextlib.redirect_stdout(io.StringIO()):
                    err = resolve_item_task(t, s, names)
                (left if err else filled).append(f"{t['id']} ({before} → {t.get('task')})" if not err else f"{t['id']} ({before}: {err})")
        return filled, left, none
    if a.apply:
        with _coord.StateEdit() as s:
            filled, left, none = run(s)
    else:
        filled, left, none = run(copy.deepcopy(_coord.read_json(_coord.STATE, {})))
    print(f"{'埋めた' if a.apply else '埋められる'}: {len(filled)} 枚 / 担当の名前のままで埋まらない: {len(left)} 枚 / task が空: {len(none)} 枚")
    for line in filled + left:
        print('  ' + line)
    if none:
        print('  task が空: ' + ' '.join(none))


def todo_add(a):
    if getattr(a, 'from_child', None):
        import coord_route
        early = coord_route.early_touch(draft=a.from_child)
        if early:
            _coord.die('取り込まなかった: ' + early)
    with _coord.StateEdit() as s:
        if getattr(a, 'from_child', None):  # 出す前のチェックで閉じた同じ下書きは、同じ id で取り込み直す (id に -2 を付けない)
            s['questions'] = [t for t in s.get('questions', []) if not (t.get('id') == a.id and coord_common.never_shown(t)
                                                                       and t.get('from_child') == os.path.abspath(a.from_child))]
        ids = {t['id'] for k in ('todo', 'todo_drafts', 'questions', TODO_WAITING) for t in s.get(k, [])}
        if a.id in ids:
            _coord.die(f'{a.id} は todo か questions に既にある (別の id にする)')
        item = child_item_fields(a.from_child) if getattr(a, 'from_child', None) else {}
        if item:
            # 受け方 (config の route) が live のときは窓口のスクリプトも担当の下書きを一覧に出す。窓口とスクリプトが同じ下書きを二重に取り込まない
            taken = next((t['id'] for k in ('todo', 'todo_drafts', TODO_WAITING) for t in s.get(k, []) if t.get('from_child') == item['from_child']), None)
            if taken:
                _coord.die(f'{a.from_child} は {taken} として取り込み済み (閉じたいなら todo close {taken})')
        g = lambda k: getattr(a, k, None)  # noqa: E731  引数で書いた欄だけを、担当のファイルの欄より優先する
        given = {k: g(k) for k in ('kind', 'task', 'title', 'decide', 'why_owner', 'checked', 'why', 'how', 'work_stage', 'owner_basis', 'answers',
                                   'ledger_row', 'reply_to', 'priority', 'due', 'important', 'pr', 'purpose', 'multi', 'thread', 'new_task')}
        approval = list(dict.fromkeys(g('approval') or []))
        given.update(options=[split_pair(o, ('label', 'description', 'video')) for o in g('option') or []],
                     criteria=[split_pair(x, ('label', 'detail')) for x in g('criterion') or []], exclude=bool(g('exclude')), steps=[split_pair(x, ('title', 'detail')) for x in g('step') or []],
                     reply_choice=list(a.reply_choice.partition(':')[::2]) if g('reply_choice') else None, evidence=list(g('evidence') or []),
                     approval=approval[0] if len(approval) == 1 else approval)
        item.update({k: v for k, v in given.items() if v}, id=a.id)
        if item.get('draft_fields'):  # 引数で書いた欄は窓口の物
            item['draft_fields'] = [x for x in item['draft_fields'] if not given.get(x)]
        coord_common.split_reader_reply(item)  # 「当たらない」の返しは本人の画面に出ない欄へ (担当の下書きと同じ関数)
        # 担当を待たせるチケットと分かるようにする (付け忘れると、手の空いた担当の監視が再開させるかの判定を誤る)
        if not item.get('child'):
            found = item_child_of(item, s, _coord.load_config().get('children') or {})
            if found:
                item['child'] = found
            elif item.get('kind') == 'question':
                print(f'注意: {a.id} の担当が分からない。本人の答えを窓口が渡すことになる。--task に担当の動かすタスクの id か担当の名前を書くか、--reply-to に元の質問の id を書く')
        task_error = resolve_item_task(item, s)
        if task_error:
            _coord.die(task_error)
        item['drafted_at'] = time.strftime('%Y-%m-%d %H:%M:%S')  # DRAFT-DUE が下書きに置いた時刻から数える
        coord_common.wrap_item_text(item)
        errors = _coord.item_errors(item) + priority_errors(item)
        if errors:
            log_length_block(item, errors, 'add')
            errors, warn = coord_common.split_gate(errors, coord_trials.PASSES, item=item)  # --pass-check はこのチケットにだけ効く
            coord_common.print_gate_warnings(warn)
            if errors:
                _coord.die('下書きに置かなかった:\n  ' + '\n  '.join(errors))
        item['status'] = 'open'
        if a.at:
            item['draft_at'] = a.at
        s.setdefault('todo_drafts', []).append(item)
    print(f'{a.id} を下書きに置いた。本人にはまだ見えない。todo publish {a.id} で出す')
    _coord.tie_request(a, f'item:{a.id}')


READING_FIELDS = coord_item_checks.READING_FIELDS  # 読みのチェックが関わる欄


def reading_check_on():
    """窓口の config.json の reading_check。設定が読めない (テストの場など) ときは読ませない。
    書いた側の下書きをスクリプトが一覧に運ぶとき (COORD_ROUTE_SEND) は、下書きのチェックで読ませて伝えてあるので (値 draft_readings)、もう一度は読ませない"""
    if os.environ.get('COORD_ROUTE_SEND') and layers.value('draft_readings'):
        return False
    try:
        return bool((_coord.load_config() or {}).get('reading_check'))
    except (OSError, ValueError):
        return False


def note_check_on():
    """窓口の config.json の note_check (本人の言葉を渡す補足を強いモデルで原文と比べる)。設定が読めないときは確認しない"""
    try:
        return bool((_coord.load_config() or {}).get('note_check'))
    except (OSError, ValueError):
        return False


NOTE_CHECKS = 'note-checks.jsonl'  # 補足の確認で止めた・理由を書いて通した記録 (監査役が当たり外れを数える)


def check_note_or_die(owner_text, note, added, child, via, checked):
    """補足が本人の原文から外れていたら送らずに止める。--note-checked の理由があれば通し、どちらも記録に残す"""
    checked = (checked or '').strip()
    if checked:
        row = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'via': via, 'child': child, 'result': 'override', 'reason': checked[:300]}
    else:
        errors = coord_common.note_fidelity_errors(owner_text, note, added, enabled=note_check_on())
        if not errors:
            return
        row = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'via': via, 'child': child, 'result': 'blocked', 'errors': errors,
               'owner': str(owner_text)[:600], 'note': str(note or '')[:1200]}
    with open(os.path.join(_coord.DASH, NOTE_CHECKS), 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    if row['result'] == 'blocked':
        _coord.die('送らなかった:\n  ' + '\n  '.join(row['errors']))


def second_eye_for(state, item, extra=()):
    """見た目のチケットに別の目の確認が要るかの (止める理由, 数えた差し戻し)。差し戻しは監査の記録とコメントを分けた結果の両方から数える
    (監査の記録にだけ数えると回数を少なく見て、形の崩れた判定のまま出る)"""
    child = coord_common.item_child(item)
    if not child:
        return [], []
    known = state.get('todo', []) + state.get('questions', []) + state.get(TODO_WAITING, []) + list(extra)
    rows = coord_rejections.owner_rejection_rows(coord_common.read_audit_log(path=os.path.join(_coord.DASH, 'audit-log.jsonl')))
    rejected = coord_common.recent_owner_rejections(rows, known, child, time.time())
    return coord_common.rejected_item_errors(item, rejected, owner_notes_recent(), owner_comment_times_recent()), rejected


def owner_comment_times_recent(days=7):
    """本人のコメントの時刻 (answers.json の at) の直近 days 日分。別の目の「依頼の範囲の外」で時刻で指したコメントが実在するかを確認する"""
    since = time.strftime('%Y-%m-%d', time.localtime(time.time() - days * 86400))
    return [str(a.get('at')) for a in _coord.read_json(_coord.ANSWERS, []) if str(a.get('at') or '') >= since and str(a.get('note') or '').strip()]


def owner_notes_recent(days=7):
    """本人の原文 (答えのコメントと会話の発言) の直近 days 日分。別の目の「依頼の範囲の外」に引いた原文が実在するかを確認する"""
    since = time.strftime('%Y-%m-%d', time.localtime(time.time() - days * 86400))
    notes = [str(a.get('note') or '') for a in _coord.read_json(_coord.ANSWERS, []) if str(a.get('at') or '') >= since and a.get('note')]
    try:
        import coord_owner_words
        notes += [str(r.get('text') or '') for r in coord_owner_words.read_rows() if str(r.get('at') or '') >= since]
    except Exception:  # noqa: BLE001  発言の記録が読めなくても答えのコメントだけで確認する
        pass
    return notes


def log_length_block(item, errors, stage):
    """チェックが止めたことを publish-blocks に残す (todo publish-blocks で数え、監査役が当たり外れを数える)。
    止めた文の頭の文字列と理由は coord_item_checks.check_marks() (コアとレイヤーの CHECK_MARKS)"""
    for mark, reason in coord_item_checks.check_marks():
        hit = [e for e in errors if e.startswith(mark)]
        if not hit:
            continue
        with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': item.get('id'), 'child': coord_common.item_child(item),
                                'reason': reason, 'stage': stage, 'errors': hit}, ensure_ascii=False) + '\n')


def open_off_area_rows():
    return [r for r in _coord.off_area_rows() if r.get('status') == 'open']


def item_stop_text(item):
    """止める宣言を探すチケットの文 (題・決めること・説明・手順・返事・選択肢)"""
    return ' '.join([str(item.get(k) or '') for k in ('title', 'decide', 'why', 'how', 'reply')]
                    + [f"{o.get('label') or ''} {o.get('description') or ''}" for o in item.get('options') or [] if isinstance(o, dict)])


def check_context(state):
    """出す・書き換えるときのチェック (coord_item_checks.publish_errors・edit_errors) に渡す文脈。キーは coord_item_checks.CTX_KEYS"""
    return {'answers': _coord.read_json(_coord.ANSWERS, []), 'state': state,
            'items_by_id': {t.get('id'): t for k in ('todo', 'todo_drafts', TODO_WAITING, 'questions') for t in state.get(k, []) if isinstance(t, dict)},
            'owner_notes': owner_notes_recent(), 'owner_times': owner_comment_times_recent(), 'enabled': _coord.reading_check_on(), 'now_s': time.time()}


def todo_publish(a):
    with _coord.StateEdit() as s:
        drafts = s.get('todo_drafts', [])
        i = next((k for k, t in enumerate(drafts) if t['id'] == a.id), None)
        if i is None:
            _coord.die(f'下書きに {a.id} がない')
        task_error = resolve_item_task(drafts[i], s)  # 下書きに置いた後にタスクが閉じることがある
        if task_error:
            _coord.die('一覧に出さなかった:\n  ' + task_error)
        # 下書きは todo edit で直せるので、出すときにもう一度確認する
        errors = (_coord.item_errors(drafts[i]) + coord_common.same_checked_errors(s.get('todo', []) + drafts, drafts[i])
                  + coord_common.off_area_stage_errors(drafts[i], _coord.open_off_area_rows())
                  + coord_item_checks.publish_errors(drafts[i], **check_context(s))  # コアとレイヤーの PUBLISH_ERRORS
                  + coord_common.written_text_errors(item_stop_text(drafts[i])))
        if errors:
            log_length_block(drafts[i], errors, 'publish')
            errors, warn = coord_common.split_gate(errors, coord_trials.PASSES, item=drafts[i])  # --pass-check はこのチケットにだけ効く
            coord_common.print_gate_warnings(warn)
            if errors:
                _coord.die('一覧に出さなかった:\n  ' + '\n  '.join(errors))
        child = coord_common.item_child(drafts[i])
        if child:
            eye, rejected = second_eye_for(s, drafts[i], drafts)
            if eye:
                with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': a.id, 'child': child, 'reason': 'second-eye',
                                        'rejections': [r.get('item') for r in rejected], 'errors': eye}, ensure_ascii=False) + '\n')
                coord_common.print_gate_warnings(coord_common.noted(eye, 'warn', drafts[i]))  # 別の目は AI の判定なので止めない
        if coord_common.fix_evidence_refs(drafts[i]):  # 「細部は evidence」を本人に見える言葉へ自動で直す
            print('注意: 「evidence」を「下の開くボタン」に書き換えた', file=sys.stderr)
        coord_common.print_gate_warnings(coord_common.noted(coord_common.item_warnings(drafts[i]), item=drafts[i]))  # 止めない注意の一覧 (coord_common.ITEM_WARNINGS)
        # 担当のチケットの「マージした・CI が通った・登録した」を窓口が確認せずに本人へ出さないよう、
        # 出すときにも、チケットに出る PR・タスク・担当の今の記録を窓口へ出す。チケットには足さない (本人に見えるので)
        pub_facts = _coord.current_facts(' '.join(str(drafts[i].get(k) or '') for k in ('title', 'decide', 'why', 'checked', 'pr')), [child] if child else ())
        if pub_facts:
            print(pub_facts, file=sys.stderr)
        others = coord_common.same_child_open_items(s.get('todo', []), drafts[i])
        scope = coord_common.publish_scope_errors(others, getattr(a, 'closes', None), getattr(a, 'keeps', None), getattr(a, 'keep_reason', None))
        coord_common.print_gate_warnings(coord_common.unrelated_closes_warnings(drafts[i], others, getattr(a, 'closes', None)))  # 止めない
        one = coord_common.open_question_errors(drafts[i], others, getattr(a, 'keeps', None), getattr(a, 'keep_reason', None))
        if one and not scope:
            with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': a.id, 'child': drafts[i].get('child') or drafts[i].get('task'),
                                    'reason': 'one-question', 'others': [o['id'] for o in others], 'errors': one}, ensure_ascii=False) + '\n')
            coord_common.print_gate_warnings(coord_common.noted(one, 'warn', drafts[i]))  # 止めない
        if not scope and not one:
            same_thread = thread_open_items(s, drafts[i], getattr(a, 'closes', None))
            one = coord_common.open_question_errors(drafts[i], same_thread, [o['id'] for o in same_thread], getattr(a, 'keep_reason', None))
            if one:
                tid = same_thread[0].get('_thread')
                with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': a.id, 'child': coord_common.item_child(drafts[i]), 'reason': 'one-question',
                                        'thread': tid, 'others': [o['id'] for o in same_thread], 'errors': one}, ensure_ascii=False) + '\n')
                coord_common.print_gate_warnings([f'スレッド {tid} に今の質問がもう開いている'] + coord_common.noted(one, 'warn', drafts[i]))  # 止めない
        if scope:
            with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': a.id, 'child': drafts[i].get('child') or drafts[i].get('task'),
                                    'others': [o['id'] for o in others], 'errors': scope}, ensure_ascii=False) + '\n')
            coord_common.print_gate_warnings(scope)  # 止めない。前の版でも似てもいないチケットは残す
        # 自動で閉じるのは、--closes で名指したものと、id が末尾の版だけ違う前の版だけ。題が似ているだけのチケットは別の件のことがあり、
        # 閉じると本人の答えていないチケットが一覧から消えるので、閉じずに名前を出して止める
        named = list(getattr(a, 'closes', None) or [])
        versions, similar = coord_common.publish_overlaps(s, drafts[i], skip=list(getattr(a, 'keeps', None) or []) + named)
        if similar:
            ids = ' '.join(o['id'] for o in similar)
            stop = ['似た題のチケットがもう開いている (閉じていない):'] + [f"  {o['id']}: {str(o.get('title') or '')[:60]}" for o in similar]
            with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'id': a.id, 'child': child, 'reason': 'similar',
                                    'others': [o['id'] for o in similar], 'errors': stop}, ensure_ascii=False) + '\n')
            _coord.die('一覧に出さなかった:\n  ' + '\n  '.join(stop)
                       + f'\n  このチケットで置き換えるなら --closes {ids}、別の件なら --keeps {ids} --keep-reason "<両方に答えが要る理由>" を付けて出し直す')
        if versions:
            a.closes = named + versions
            print(f"前の案を閉じる: {' '.join(versions)}")
        closing = [t for k in ('todo', TODO_WAITING) for t in s.get(k) or [] if t.get('id') in (getattr(a, 'closes', None) or [])]
        unanswered = coord_common.closed_question_errors(drafts[i], closing, _coord.read_json(_coord.ANSWERS, []))
        if unanswered:
            _coord.die('一覧に出さなかった:\n  ' + '\n  '.join(unanswered) + f'\n  このチケットの reply に答えを書いて出し直す (窓口なら todo edit {a.id} --field reply)')
        t = drafts.pop(i)
        resolve_item_task(t, s, create=True)
        coord_common.mark_outgoing_shown(t)  # 人に送る文: 本人に見せた版の指紋を残す (次の版で前の版の誤りを書かせる)
        t['why'] = why_with_decide(t)
        coord_common.wrap_item_text(t)
        t['published_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        if t.get('reply'):
            t['reply_at'] = t['published_at']
        try:
            import coord_ask_gates
            coord_ask_gates.note_order(t, t['published_at'])
        except Exception as e:  # noqa: BLE001  記録できなくても出す
            print(f'順番どおりかを残せなかった: {e!r}'[:200])
        try:  # 内容を作るのに使ったモデルを、出すときに拾う (監視も 1 分ごとに拾う)
            import coord_models
            # キーを握っているので、実行環境に聞かずに済むチケット (担当の下書きのファイルから worktree が分かる) だけ拾う。ほかは監視が 1 分以内に拾う
            cfg = _coord.load_config() or {}
            if coord_models.needs_models(t) and coord_models.draft_place(t, cfg):
                t['models'] = coord_models.item_models(s, t, None, locate=lambda x: coord_models.draft_place(x, cfg))
        except Exception as e:  # noqa: BLE001  拾えなくても出す (監視が次の回に拾い、それまで画面は「不明」)
            print(f'注意: 使ったモデルを拾えなかった ({e})', file=sys.stderr)
        if getattr(a, 'closes', None):  # 置き換えたチケット (本人が答えていれば、このチケットは出し直しの列に並ぶ)
            t['reissue_of'] = list(a.closes)
        draft_at = t.pop('draft_at', None)
        insert_at(s.setdefault('todo', []), t, a.at or draft_at)
        closed = []
        for cid in getattr(a, 'closes', None) or []:
            place = next((p for p in ('todo', TODO_WAITING) if any(x.get('id') == cid for x in s.get(p) or [])), None)
            if place is None:
                continue
            k = next(n for n, x in enumerate(s[place]) if x.get('id') == cid)
            old_item = s[place].pop(k)
            old_item.update(status='closed', closed_note=coord_common.REPLACED_NOTE.format(t['id']))
            s.setdefault('questions', []).append(old_item)
            closed.append(cid)
        retargeted = coord_common.retarget_owner_waits(s, closed, t['id'])  # 置き換えたチケットの答えを待つタスクは、新しいチケットの答えを待つ形に
        # 担当のカードに出る古い id も書き換える。担当へは送らない (置き換えの通知は担当を起こすだけで、書き換えの抜けも残った)
        # 新しいチケットの担当の欄が空のことがあるので、全部の担当のカードを見る
        cards = coord_common.retarget_all_cards(s, coord_common.item_child(t), closed, t['id']) if closed else []
        if getattr(a, 'keeps', None):
            t['keeps'] = {'ids': list(a.keeps), 'reason': a.keep_reason.strip()}
        s['todo'] = sort_todo(s['todo'])
        pos = s['todo'].index(t) + 1
    if t.get('answers'):
        coord_decisions.mark_answered(_coord.DASH, t['answers'], t['id'], time.strftime('%Y-%m-%d %H:%M:%S'))
        print(f"作業の記録の質問 {', '.join(t['answers'])} に「答えた: {t['id']}」と記録した")
    print(f'todo に {a.id} を {pos} 番目に足した')
    try:  # 入れる承認を聞くチケットに、今の PR の頭を残す (どのコミットへの承認かを、後で引けるように)
        import coord_approved
        coord_approved.record_heads(_coord.STATE)
        import coord_lines
        coord_lines.record(_coord.STATE)
    except Exception as e:  # noqa: BLE001  残せなくても出す (監視が 1 分以内に残す)
        print(f'注意: PR の頭を残せなかった ({e!r})'[:200], file=sys.stderr)
    if closed:
        print(f"置き換えたので閉じた: {' '.join(closed)}")
        if retargeted:
            print(f"置き換えたチケットを待つタスクを {t['id']} の答え待ちに付け替えた: {' '.join(retargeted)}")
        for key, card_fields in cards:
            print(f"{key} のカードの {'・'.join(card_fields)} の {' '.join(closed)} を {t['id']} に書き換えた (担当へは送らない)")
    if getattr(a, 'keeps', None):
        print(f"残した: {' '.join(a.keeps)} (理由: {a.keep_reason.strip()})")


def thread_open_items(s, draft, closes):
    """出そうとしている質問と同じスレッドの、一覧に開いているほかの質問 (閉じる予定のものは除く)。スレッドはチケットの thread 欄 → 対応 → つながりで決める"""
    try:
        cfg = _coord.load_config() or {}
    except (OSError, ValueError):
        cfg = {}  # config の無いフォルダ (テスト) では、議事録のトピックを見ずにチケットだけでスレッドを決める
    u = coord_threads.gather(cfg, state=s, pairs=[])
    mapping = coord_threads.assign(u, coord_threads.load_doc())
    tid = mapping.get('item:' + draft['id'])
    if not tid:
        return []
    return [{**t, '_thread': tid} for t in s.get('todo', []) if t.get('id') != draft['id'] and t.get('id') not in (closes or [])
            and t.get('status') != 'closed' and mapping.get('item:' + t.get('id', '')) == tid]


# 止めた理由の名前の呼び名 (todo publish-blocks に出す)。レイヤーのチェックの理由は、そのアダプターの REASON_LABELS が足す
REASON_LABEL = {'scope': '同じ担当のチケットの振り分け', 'similar': '似た題のチケットがもう開いている', 'second-eye': '別の目の確認', 'one-question': '同じ話の 2 つ目の質問', 'speculation': '推測のまま',
                'no-video': '挙動の動画が無い', 'no-scope': '変えないものが無い', 'outgoing': '人に送る文の裏付けが無い',
                'stalled-decider': '止まった件で前の結論を探していない・回す道が無い', 'scenario-list': '試した場面の内容が無い', 'endorse': '本人の評価を切り取った',
                'video': '本人が見られない動画', 'wide-image': '広い図の確認が無い', 'reading': '読みの指摘',
                'local-url': 'ローカルの URL の確認が無い', 'no-remake': '本人のコメントへの作り直しが無い',
                'open-target': '開く PR・ページへのボタンが無い', 'option-field': '選択肢の欄の間違い', 'how-overload': '灰色の欄 (how) に詰め込んだ', 'option-desc-overload': '選択肢の説明に詰め込んだ'}


def reason_labels():
    """REASON_LABEL に、レイヤーのアダプターの REASON_LABELS を足したもの"""
    out = dict(REASON_LABEL)
    for kind in layers.KINDS:
        m = layers.impl(kind)
        out.update(getattr(m, 'REASON_LABELS', None) or {} if m else {})
    return out


def lowered_now_ids():
    """本人が下げていて、今も下げたままのチケットの id (朝まで下げたものは戻る時刻を過ぎたら外す)"""
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    rows = coord_common.marks_by_item(_coord.read_json(_coord.LOWERED, {}) or {}, _coord.read_json(_coord.STATE, {}))  # 下げた状態はタスクに付く
    return {k for k, v in rows.items() if not (isinstance(v, dict) and v.get('until') and str(v['until']) <= now)}


def todo_publish_blocks(a):
    """出す前のチェックが止めた回数 (日ごと・理由ごと。publish-blocks.jsonl)"""
    rows = []
    if os.path.exists(os.path.join(_coord.DASH, 'publish-blocks.jsonl')):
        with open(os.path.join(_coord.DASH, 'publish-blocks.jsonl'), encoding='utf-8') as f:
            rows = [json.loads(line) for line in f if line.strip()]
    days = {}
    for r in rows:
        days.setdefault(str(r.get('at', ''))[:10], []).append(r)
    for day, rs in sorted(days.items()):
        reasons = {}
        for r in rs:
            reasons[r.get('reason') or 'scope'] = reasons.get(r.get('reason') or 'scope', 0) + 1
        labels = reason_labels()
        why = ' '.join(f'{labels.get(k, k)} {n}' for k, n in sorted(reasons.items()))
        print(f"{day}: {len(rs)} 回 [{why}] ({', '.join(sorted({str(r.get('child')) for r in rs}))})")
    print(f'合わせて {len(rows)} 回')


def resolved_opens(opens):
    """open の worktree を絶対パスにそろえる。名前や空なら窓口の worktree の隣の担当から引き、引けなければ止める"""
    if not isinstance(opens, list):
        _coord.die('open は [{"kind":"file","label":"…","path":"…","worktree":"…"}] の配列で書く (--json)')
    cfg = _coord.load_config() or {}
    out = []
    for o in opens:
        if isinstance(o, dict) and machine.kind_of(o) == 'browser' and not str(o.get('path') or o.get('url') or '').strip().startswith(('http://', 'https://')):
            _coord.die(f"open の kind browser は http・https の URL だけ (本人のログインした {machine.word('browser')} で開く。ファイルは kind file)")
        if isinstance(o, dict) and machine.kind_of(o) == 'browser' and coord_common.needs_handoff(o.get('path') or o.get('url')):
            _coord.die(f"open の {str(o.get('path') or o.get('url'))[:100]} はログインの引き渡しが要る開く先 (値 handoff_urls。PR 環境など)。"
                       f"kind browser は {machine.word('browser')} で URL をそのまま開くだけでログインを通らないので、kind url と worktree で書く")
        if isinstance(o, dict) and machine.kind_of(o) == 'browser' and coord_common.opens_in_view(o.get('path') or o.get('url')):
            _coord.die(f"open の {str(o.get('path') or o.get('url'))[:100]} は本人が実行環境の画面で読むと決めた外のサイト (値 view_urls。PR のページなど)。"
                       f"{machine.word('browser')} でなく窓口の worktree の画面で開くので、kind url で書く")
        wt = resolve_worktree(o.get('worktree'), cfg)
        if not wt or not os.path.isdir(wt):
            _coord.die(f"open の worktree {o.get('worktree')!r} が見つからない。絶対パスか、窓口の隣の{layers.child_word()}の worktree の名前を書く")
        out.append({**o, 'worktree': wt})
    return out


def edit_updates(a):
    """todo edit で書き換える {欄: 値}。--set-file は複数の欄をまとめて差し替える JSON。値が null の欄はチケットから外す
    (1 欄ずつ替えると、まだ古い別の欄でチェックに止められる)"""
    if getattr(a, 'set_file', None):
        with open(a.set_file, encoding='utf-8') as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not data:
            _coord.die('--set-file は {"欄": 値, ...} の JSON にする')
        return data
    if not a.field or a.value is None:
        _coord.die('--field と --value を書く (複数の欄をまとめて替えるなら --set-file <JSON>)')
    return {a.field: json.loads(a.value) if a.json else a.value}


def todo_edit_with_facts(a):
    """todo edit。返事を書いたときは、返事に出る id の今の記録を最後の行に出す (返事そのものには足さない。本人に見えるので)"""
    todo_edit(a)
    if getattr(a, 'field', None) == 'reply':
        facts = _coord.current_facts(f"{a.id} {a.value or ''}")
        if facts:
            print(facts.replace('\n', ' / '))


def reshown_fold_note(item_id, why):
    """書き直して見せ直したチケットが下げられていたとき。下げた後に本人が答え・コメントしていれば畳みを外し、していなければ下げたまま残す。出す 1 行
    (担当の文の差し替えで外すと、本人が下げたチケットが、本人が何もしていないのに一覧の上へ戻る)"""
    if item_id not in lowered_now_ids():
        return ''
    marks = coord_common.marks_by_item(_coord.read_json(_coord.LOWERED, {}) or {}, _coord.read_json(_coord.STATE, {}))
    if item_id in coord_common.answered_after_lowered(marks, _coord.read_json(_coord.ANSWERS, [])):
        return unfold_note(item_id, why)
    return (f"{item_id} は本人が {str(marks[item_id].get('at') or '')[_MD_HM]} に下げ、その後に答えもコメントもしていないので、下げたままにした "
            '(一覧の下に畳まれている。本人が見たいと言ったときは todo edit に --unfold を付けて外す)')


def unfold_note(item_id, why):
    """本人が下げて畳んだチケットの畳みを外す。出す 1 行"""
    row = coord_common.unfold_lowered(item_id, why, path=_coord.LOWERED, state=_coord.read_json(_coord.STATE, {}))
    if row:
        return f"{item_id} は本人が {str(row.get('at') or '')[_MD_HM]} に下げて畳まれていたので、畳みを外した (本人の一覧の上に見える)"
    return ''


# 本人の一覧のチケットのカードに描かない欄 (確認したこと・チェックへの返し・担当とタスクの結び付け)。この欄だけを書き換えても、本人に見せ直さない
QUIET_FIELDS = ('checked', 'reader_reply', 'child', 'task', 'draft_fields')


def todo_edit(a):
    moved = None
    reshow = False
    updates = edit_updates(a)
    fields = list(updates)
    hit = lambda *names: any(x in names for x in fields)  # noqa: E731  書き換えた欄のどれかが当たるか
    with _coord.StateEdit() as s:
        lst, i, t = find_todo_or_draft(s, a.id)
        if 'id' in fields:
            _coord.die('id は変えない (close して add し直す)')
        before = {x: t.get(x) for x in fields}
        before_item = json.loads(json.dumps(t, ensure_ascii=False))  # 書き換える前のチケット (チェックの前からの欠けと比べる)
        known = set(_coord.item_errors(t))  # 前からの欠け (古いチケット) では止めず、この書き換えで増えた欠けだけで止める
        for x, v in updates.items():
            by_script = os.environ.get('COORD_ROUTE_SEND')  # 担当の下書きをスクリプトが当てる (窓口の言い直しに数えない)
            if t.get('source') == 'child_item' and x != 'reply' and not by_script and x not in t.get('edited_by_coord', []):
                t.setdefault('edited_by_coord', []).append(x)
            if t.get('draft_fields') and not by_script:
                t['draft_fields'] = [f for f in t['draft_fields'] if f != x]
            if v is None:
                t.pop(x, None)
                continue
            t[x] = coord_common.break_sentences(v) if x in coord_common.WRAPPED_FIELDS else v
        if 'task' in fields and 'child' not in fields:
            # 担当を付け替えたら child も揃える。止まる前の検査と答えの届け先は child を先に見るので、
            # 残すと前の担当のチケットとして扱われる
            kids = {c.get('key') for c in s.get('children', [])}
            if t.get('task') in kids:
                if t.get('child') != t['task']:
                    print(f"child も {t.get('child') or '(無し)'} → {t['task']} に替えた (task と揃える)")
                t['child'] = t['task']
                # 答えは reply_to (担当の質問のメッセージ) があるとその送り主へ返る。前の担当の質問なら外し、新しい担当へ送る
                if coord_common.is_message_id(t.get('reply_to')):
                    sender = next((e.get('child') for e in _coord.coord_events.load(os.path.join(_coord.DASH, 'events.jsonl')).values()
                                   if e.get('msg_id') == t['reply_to']), None)
                    if sender and sender != t['task']:
                        print(f"reply_to の {t['reply_to']} は {sender} の質問なので外した (答えは {t['task']} へ送る)")
                        t.pop('reply_to')
            elif t.get('child') and t.get('child') == before.get('task') and t.get('task') not in coord_common.open_tasks(s):  # 同じ担当の開いたタスクに結び直しただけなら、担当は変えない
                print(f"child の {t['child']} を外した (task の {t.get('task')} は担当でない)")
                t.pop('child')
        if 'task' in fields:
            task_error = resolve_item_task(t, s, create=True)
            if task_error:
                _coord.die('書き換えなかった:\n  ' + task_error)
        if 'checked' in fields:
            coord_common.split_reader_reply(t)  # 書き換えた確認したことの「当たらない」の返しも、本人の画面に出ない欄へ
        if t.get('open') and 'open' in fields:
            t['open'] = resolved_opens(t['open'])
        if hit('priority', 'due', 'important'):
            errors = priority_errors(t) if t.get('priority') or hit('priority', 'important') else []
            if errors:
                _coord.die(' / '.join(errors))
            if lst is s.get('todo'):
                s['todo'] = sort_todo(s['todo'])
        errors = [e for e in _coord.item_errors(t) if e not in known]
        # 窓口が一覧のチケットの文や図を書き換えるときも、出すときと同じチェックを、書き換えた欄に関わるものだけ掛ける
        # (todo edit が出すときのチェックを通らないと、窓口の書き直しでチケットが崩れる)。どのチェックがどの欄に関わり、前からの欠けでも止めるかは
        # coord_item_checks.EDIT_RULES (コアとレイヤー) が決める
        errors += coord_item_checks.edit_errors(before_item, t, fields, **check_context(s))
        if hit('title', 'decide', 'why', 'how', 'reply', 'options'):
            for x in [x for x in fields if x in ('title', 'decide', 'why', 'how', 'reply', 'options')]:
                errors += coord_common.written_text_errors(json.dumps(t.get(x), ensure_ascii=False) if x == 'options' else t.get(x))
        # 待ちから返事 (reply) を書いて一覧へ戻すのも見せ直しなので同じく掛ける
        # (返事の書き換えだけで、確認の済んでいないチケットが一覧に戻らないようにする)
        if hit('images', 'flows', 'why', 'checked', 'title', 'options') or (hit('reply') and lst is s.get(TODO_WAITING)):
            # 作り直し (todo edit で書き換えて戻す) にも、出すときと同じ別の目の確認を掛ける
            # (書き換えだけで、確認の済んでいない図のチケットが一覧に戻らないようにする)
            errors += second_eye_for(s, t)[0]
        if errors:
            log_length_block(t, errors, 'edit')
            errors, warn = coord_common.split_gate(errors, coord_trials.PASSES, item=t)  # --pass-check はこのチケットにだけ効く
            coord_common.print_gate_warnings(warn)
            if errors:
                _coord.die('書き換えなかった:\n  ' + '\n  '.join(errors))
        if hit('title', 'decide', 'why', 'steps', 'options', 'images', 'open', 'flows', 'checked'):
            # 出すときと同じ注意の一覧を回す (どの欄の書き換えでも、直した版に注意が出るように)
            if coord_common.fix_evidence_refs(t):  # 「細部は evidence」を本人に見える言葉へ自動で直す
                print('注意: 「evidence」を「下の開くボタン」に書き換えた', file=sys.stderr)
            coord_common.print_gate_warnings(coord_common.noted(coord_common.item_warnings(t), item=t))
        if hit('why'):
            coord_common.print_gate_warnings(coord_common.appended_rewrite_warnings(before.get('why'), t.get('why')))  # 止めない
        coord_common.print_gate_warnings(coord_common.title_only_edit_warnings(fields, before.get('title'), t))  # 止めない
        if hit('reply'):
            t['reply_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        if lst is s.get('todo'):
            coord_common.mark_outgoing_shown(t)
        after = {x: t.get(x) for x in fields}
        listed = lst is s.get('todo')
        waiting = lst is s.get(TODO_WAITING)
        progress = hit('reply') and is_progress_reply(updates.get('reply')) and not getattr(a, 'show', False)
        if progress and (listed or waiting):
            # 作業中の通知では一覧に出し直さない。本人に見えない待ちへ移し、答えを返事に書いたときに戻す
            if listed:
                lst.pop(i)
                s.setdefault(TODO_WAITING, []).append(t)
                moved = 'waiting'
            t['waiting_since'] = t.get('waiting_since') or time.strftime('%Y-%m-%d %H:%M:%S')
            if not t.get('flag_wait'):  # 差し戻しで下げたチケットは、どの差し戻しを待っているかを残す
                t['waiting_reason'] = updates.get('reply')
        else:
            if waiting and hit('reply'):
                remake, noted = coord_common.split_gate(coord_common.remake_after_comment_errors(t, _coord.read_json(_coord.ANSWERS, [])), item=t)
                coord_common.print_gate_warnings(noted)
                remake += coord_common.unanswered_question_errors(t, t.get('reply'), _coord.read_json(_coord.ANSWERS, []), before_item)
                if remake:
                    log_length_block(t, remake, 'reshow')
                    _coord.die('待ちから一覧へ戻さなかった:\n  ' + '\n  '.join(remake))
            if waiting and hit('reply') and t.get('flag_wait'):
                t['flag_wait']['show'] = bool(getattr(a, 'show', False))
            elif waiting and hit('reply'):  # 差し戻しで下げたチケットは、chat-flag done で元の場所へ戻す (下の 1 つずつのチェックも掛けない。前から並んでいた物を戻すだけなので)
                # 待ちの間に同じ担当の質問が一覧に出ていれば、戻すと同じ話が 2 つ並ぶ。出すときと同じ「1 つずつ」のチェックを掛ける
                # 本人が下げたチケットは数えない。本人が「今は見ない」と畳んだもので、並べても混乱しない
                # (本人の質問への答えが、本人の下げたチケットに止められて本人に見えなくならないようにする)
                down = lowered_now_ids()
                listed_q = [o for o in coord_common.same_child_open_items(s.get('todo', []), t) if o.get('kind', 'question') == 'question' and o.get('id') not in down]
                # 出すときのチェックは「残す」と振り分けた質問だけを見るので、戻すときは振り分けたことにして掛ける (重要でかつ急ぐ質問は並べてよいまま)。
                # 並べてよい理由があれば、出すときと同じく --keep-reason で理由を付けて戻せる
                # (本人の質問への答えが、同じ担当のほかの質問に止められて戻せなくならないようにする)
                one = coord_common.open_question_errors(t, listed_q, [o['id'] for o in listed_q], getattr(a, 'keep_reason', None))
                if one:
                    log_length_block(t, one, 'reshow')
                    coord_common.noted(one, 'block', t)
                    _coord.die('待ちから一覧へ戻さなかった (同じ担当の質問がもう一覧にある。置き換わったならこちらを todo close する。'
                        f'{layers.value("keep_reason_when") or "並べてよい理由があれば"} --keep-reason "{layers.value("keep_reason_example") or "<理由>"}" を付けて戻す):\n  ' + '\n  '.join(one))
                c = coord_common.latest_comment(t.get('id'), _coord.read_json(_coord.ANSWERS, []))
                if c:
                    t['quoted_comment_at'] = c.get('at')
                    quick = coord_common.quick_redo_warning(c, time.time())
                    if quick:
                        print(quick, file=sys.stderr)
                lst.pop(i)
                t.pop('waiting_since', None)
                t.pop('waiting_reason', None)
                s.setdefault('todo', []).append(t)
                s['todo'] = sort_todo(s['todo'])
                moved = 'listed'
                listed = True
            # 本人が選択肢で答えたチケットは、書き直しても出し直さない (返事を書いたときと待ちから戻すときは出し直す)
            answers_now = _coord.read_json(_coord.ANSWERS, [])
            if moved == 'listed' or hit('reply'):
                reshow = not coord_common.latest_answer_is_done(t.get('id'), answers_now)
            elif all(x in QUIET_FIELDS for x in fields):
                reshow = False  # 本人の一覧に描かない欄だけの書き換えは、見せ直さない (直したフラグを付けず、本人が下げた畳みも外さない)
            else:
                reshow = not waiting and not coord_common.latest_answer_is_decision(t.get('id'), answers_now)
            if reshow:
                t['revised_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
                # コメントへの返事で戻したチケットに、何を直したかを画面が出せるよう欄の名前を残す
                # (コメントの後の作り直しで戻ったチケットが、答え済みのチケットがまた出たのと見分けられなかった)
                t['revised_fields'] = [x for x in fields if before.get(x) != after.get(x)]
    if 'task' in fields and before.get('task') != t.get('task') and coord_common.move_marks(_coord.read_json(_coord.STATE, {}), t, before.get('task')):
        print(f"本人が付けたフラグ (下げた・高低) を {before.get('task')} から {t.get('task')} へ移した")
    for x in fields:
        print(f'{a.id}.{x}\n  前: {json.dumps(before.get(x), ensure_ascii=False)[:300]}\n  後: {json.dumps(after.get(x), ensure_ascii=False)[:300]}')
    hit_text = coord_common.progress_hit(t.get('reply')) if hit('reply') else None
    why_waiting = f'返事の「{hit_text}」を作業中の通知と読んだので、' if hit_text else '返事が作業中の通知なので、'
    if moved == 'waiting':
        print(f'{why_waiting}{a.id} を本人に見えない待ちへ移した。答えを todo edit {a.id} --field reply で書き直すと一覧に戻る。'
              '答えになっているのにここに来たときは --show を付けて書き直す')
    elif moved == 'listed':
        print(f'{a.id} を待ちから一覧へ戻した')
    elif waiting and t.get('flag_wait') and hit('reply') and not progress:
        print(f"{a.id} の返事を書き直した。本人が差し戻して一覧から下げてあるので、まだ戻していない。次を流すと元の場所へ戻る: "
              + ' / '.join(f'coord.py chat-flag done {x}' for x in t['flag_wait']['ids']))
    elif waiting:
        # 一覧に戻したつもりで待ちに残ると、担当の止まる前の検査は待ちと読み、担当に同じ下書きを送り直させる。標準エラーにも出す
        stay = (f"{a.id} は待ちのまま (一覧に戻していない)。{why_waiting if hit_text else ''}"
                f'答えを todo edit {a.id} --field reply で書くと一覧に戻る。答えなのに戻らないときは --show を付けて書き直す')
        print(stay)
        if hit('reply'):
            print(stay, file=sys.stderr)
    # 畳みを外すのは、下げた後に本人が触ったときだけ (直した結果を見せるため)。触っていなければ下げたまま残す
    if listed and getattr(a, 'unfold', False):
        note = unfold_note(a.id, '窓口が todo edit --unfold で見せ直した')
        if note:
            print(note)
    elif moved == 'listed' or (listed and reshow):
        note = reshown_fold_note(a.id, f"下げた後に本人が答え・コメントしたチケットを、窓口が todo edit で{'一覧へ戻した' if moved == 'listed' else '作り直して見せ直した'}")
        if note:
            print(note)
    elif listed and a.id in lowered_now_ids():
        print(f'{a.id} は本人が下げて畳まれたまま: 本人には見えない (見せ直していない書き換えなので畳みは外していない)')


def todo_priority(a):
    """優先の種類と期限をまとめて書き、一覧を並べ直す。--missing で、種類の無い一覧のチケットを出す"""
    with _coord.StateEdit() as s:
        lists = [s.get(k, []) for k in ('todo', 'todo_drafts', TODO_WAITING)]
        if a.missing:
            left = [t for lst in lists for t in lst if not t.get('priority')]
            print(f'優先の種類の無いチケット {len(left)} 件 (一覧の一番下に並ぶ):')
            for t in left:
                print(f"  {t['id']}  {str(t.get('title'))[:50]}")
            return
        if not a.value or not a.ids:
            _coord.die('todo priority <種類> <チケットの id>... [--due YYYY-MM-DD]。種類の無いチケットは --missing で見る')
        found = {t['id']: t for lst in lists for t in lst}
        unknown = [i for i in a.ids if i not in found]
        if unknown:
            _coord.die(f"一覧・下書き・待ちに無い: {' '.join(unknown)}")
        for i in a.ids:
            found[i]['priority'] = a.value
            if a.due:
                found[i]['due'] = a.due
            if found[i].get('draft_fields'):  # 窓口が決めた欄。担当が出し直しても残す
                found[i]['draft_fields'] = [x for x in found[i]['draft_fields'] if x != 'priority' and not (a.due and x == 'due')]
            errors = priority_errors(found[i])
            if errors:
                _coord.die(' / '.join(errors))
        s['todo'] = sort_todo(s.get('todo', []))
    print(f"{len(a.ids)} 件を「{a.value}」にして並べ直した")


def todo_move(a):
    with _coord.StateEdit() as s:
        lst, i, t = find_todo_or_draft(s, a.id)
        if lst is not s.get('todo'):
            _coord.die(f'{a.id} は一覧に出ていない (下書きか待ち)')
        lst.pop(i)
        insert_at(s['todo'], t, a.at)
        s['todo'] = sort_todo(s['todo'])
        pos = s['todo'].index(t) + 1
    note = '' if pos == a.at else f' (優先の種類と期限で並べるので {pos} 番目になった。種類を変えるなら todo edit {a.id} --field priority)'
    print(f'{a.id} を {pos} 番目へ動かした{note}')
    unfolded = unfold_note(a.id, '窓口が todo move で並べ直した')
    if unfolded:
        print(unfolded)


def close_answered_items(s, answers, ids=None):
    """本人が選択肢で答え、窓口が処理したチケットを、一覧から questions へ移して、移した id を返す。
    画面は答えたチケットを隠すだけなので、残すと窓口の書き直しで一覧に戻る"""
    closed, todo = [], s.get('todo', [])
    for t in list(todo):
        if ids is not None and t.get('id') not in ids:
            continue
        mine = [a for a in answers if a.get('question_id') == t.get('id')]
        if not mine or any(not a.get('processed_at') for a in mine) or not coord_common.latest_answer_is_decision(t['id'], answers):
            continue
        last = max(mine, key=lambda a: str(a.get('at') or ''))
        todo.remove(t)
        picked = '」「'.join(str(c) for c in last['choices'])
        if coord_common.choice_with_request(last):
            # 選択に文が添えてあれば、その文への返しが済むまで閉じない。本人に見えない待ちへ移し、出し直すか todo close で閉じる
            # (閉じると一覧に戻らず、添えた文への返しが本人に届かないまま埋もれる)
            t['waiting_since'] = t.get('waiting_since') or time.strftime('%Y-%m-%d %H:%M:%S')
            t['waiting_reason'] = (f"本人が「{picked}」を選び、文を添えた (窓口の{layers.scripts_word()}が閉じずに待ちへ移した): "
                                   + coord_cut.cut(last.get('note'), 160, coord_common.both_how(t['id'])))
            s.setdefault(coord_common.TODO_WAITING, []).append(t)
            continue
        t['status'] = 'closed'
        t['closed_note'] = f"本人が {str(last.get('at'))[:16]} に「{picked}」と答えた"
        s.setdefault('questions', []).append(t)
        closed.append(t['id'])
    return closed


def todo_close_answered(a):
    with _coord.StateEdit() as s:
        closed = close_answered_items(s, _coord.read_json(_coord.ANSWERS, []))
        if a.dry_run:
            raise SystemExit(f"閉じる {len(closed)} 件: {' '.join(closed)}")
    print(f"答え済みの {len(closed)} 件を questions へ移した: {' '.join(closed)}")


def unanswered_owner_question(item, answers):
    """本人の最後の答えがコメントの質問で、その後に返事を書いていなければ、その質問の文 (無ければ None)"""
    c = coord_common.latest_comment(item.get('id'), answers)
    if not c or not coord_common.OWNER_ASKING.search(str(c.get('note') or '')):
        return None
    mine = [x for x in answers if x.get('question_id') == item.get('id')]
    last = max(mine, key=lambda x: str(x.get('at') or ''))
    if str(last.get('at') or '') > str(c.get('at') or '') and coord_common.is_decided_answer(last):
        return None  # 質問の後に本人が選択肢で決めた
    if max(str(item.get('reply_at') or ''), str(item.get('revised_at') or '')) >= str(c.get('at') or ''):
        return None
    return coord_cut.cut(c.get('note'), 80, coord_cut.item_how(item.get('id')))


def todo_hold(a):
    """本人が口頭などで保留にしたチケットを、保留の画面へチケットのまま置く (チケットに「保留」と書いた分は server.py が移す)"""
    import coord_hold
    with _coord.StateEdit() as s:
        t = coord_hold.hold(s, a.id, a.at or time.strftime('%Y-%m-%d %H:%M:%S'), a.quote, a.answer, a.row or [])
        if not t:
            _coord.die(f'{a.id} が一覧・待ち・閉じたチケットに無い')
        t['open'] = [o for o in t.get('open') or [] if not any(d in str(o.get('url') or o.get('path')) for d in a.drop_open or [])]
        for spec in a.open or []:
            label, _, path = spec.partition('=')
            if not os.path.exists(path):
                _coord.die(f'{path} が無い (--open は 表示名=ファイル)')
            t['open'].append({'kind': 'file', 'label': label, 'path': path})
    print(f'{a.id} を保留の画面に置いた')


def todo_unhold(a):
    import coord_hold
    with _coord.StateEdit() as s:
        if not coord_hold.back(s, a.id, time.strftime('%Y-%m-%d %H:%M:%S')):
            _coord.die(f'{a.id} が保留に無い')
    print(f'{a.id} を保留から一覧の先頭へ戻した')


def not_built(a):
    """作らずに終えた物を見る。書き換えるのは、分けた結果を残す --mark と、下書きを作る --draft だけ"""
    import ledger_central
    import sync_notices
    state, hour = _coord.read_json(_coord.STATE, {}), sync_notices.request_daily_hour()
    if a.mark:
        return not_built_mark(a, state)
    day = a.day or time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
    got = coord_no_drop.sort_rows(_coord.DASH, day, state, time.time(), hour, lambda ids: ledger_central.steps_list(_coord.DASH, ids=ids))
    if a.draft:
        return not_built_draft(day, got)
    print(f"{day} までの分 (見るだけ): 本人の 1 枚に載せる {len(got['shown'])} 件・窓口が外した {len(got['out'])} 件・まだ分けていない {len(got['wait'])} 件・"
          f"置き換えなど {got['same']} 件・外した後に作らずに終えていたと分かった {got['back']} 件")
    for name, rows in (('載せる', got['shown']), ('外した', got['out'])):
        for r in rows:
            print(f"{name}: {r['id']} {r.get('what') or ''} / {r.get('evidence') or r.get('left') or r.get('why')}")
    if got['wait']:
        print('\n'.join(coord_no_drop.triage_lines(got['wait'])))


def not_built_mark(a, state):
    import coord_requests
    import ledger_central
    rows = [r for r in coord_no_drop._jsonl(_coord.DASH, coord_no_drop.LOG) if str(r.get('id')) == a.mark and r.get('how') in coord_no_drop.TRIAGE]
    if not rows or not a.verdict:
        _coord.die(f'{a.mark} は、分ける行に無い' if not rows else '--as done|continues|dropped のどれかが要る')
    evidence = (a.evidence or '').strip()
    steps = ledger_central.steps_list(_coord.DASH, ids=[a.mark, *coord_no_drop.written_ids(evidence)]) if a.verdict == 'continues' else ()
    tasks, parent = coord_no_drop.open_tasks(state, steps), coord_no_drop.parent_of(a.mark, state, steps)
    errors = coord_no_drop.mark_errors(a.verdict, evidence, rows[-1], tasks, coord_requests.pr_fact, parent)
    if errors:
        _coord.die(f'{a.mark} を分けなかった: ' + ' / '.join(errors))
    more = {'next': coord_no_drop.next_tasks(rows[-1], tasks, evidence, parent)} if a.verdict == 'continues' else {}
    coord_no_drop.add_mark(_coord.DASH, row=coord_no_drop._key(rows[-1]), verdict=a.verdict, evidence=evidence, **more)
    print(f'{a.mark} を「{coord_no_drop.VERDICTS[a.verdict]}」と記録した' + (f" (続き: {' '.join(more['next'])})" if more else ''))


def not_built_draft(day, got):
    if day >= time.strftime('%Y-%m-%d'):
        _coord.die(f'{day} はまだ終わっていない。途中の数で 1 枚を作らない')
    if got['wait']:
        _coord.die('まだ分けていない行がある:\n' + '\n'.join(coord_no_drop.triage_lines(got['wait'])))
    page = os.path.join(os.path.dirname(_coord.DASH), 'kept', f'not-built-{day}.html')
    item = coord_no_drop.daily_item(got, day, _coord.NOW(), page)
    if not item:
        print(f"{day} までに作らずに終えた物は 0 件。1 枚は作らない" + (f"。外した {len(got['out'])} 件は、次に作る 1 枚から見られる" if got['out'] else ''))
        return
    with _coord.StateEdit() as s:
        if item['id'] in coord_no_drop.open_ids(s):
            _coord.die(f"{item['id']} はもうある")
        closed = {str(t.get('id')) for t in s.get('questions') or [] if isinstance(t, dict)}
        if item['id'] in closed:  # 閉じた 1 枚の記録を上書きしないよう、別の id にする
            item['id'] = next(x for x in (f"{item['id']}-again{n}" for n in range(1, 99)) if x not in closed | set(coord_no_drop.open_ids(s)))
        os.makedirs(os.path.dirname(page), exist_ok=True)
        with open(page, 'w', encoding='utf-8') as f:
            f.write(coord_no_drop.sheet_html(got, day))
        resolve_item_task(item, s, create=True)  # タスクの無いチケットは一覧に出せない
        s.setdefault('todo_drafts', []).append(item)
    coord_no_drop.add_mark(_coord.DASH, sheet=day, item=item['id'], shown=len(got['shown']), out=len(got['out']))
    print(f"下書き {item['id']} を作った。todo publish {item['id']} で出す")


def no_drop_way(a, s, self_id, item=None, ids=()):
    import coord_owner_words
    import coord_requests
    return coord_no_drop.ways(coord_no_drop.options(a), self_id, s, _coord.read_json(_coord.ANSWERS, []), coord_owner_words.read_rows(), coord_requests.pr_fact, item, ids)


def todo_close(a):
    stopped = False
    with _coord.StateEdit() as s:
        lst, i, t = find_todo_or_draft(s, a.id)
        # 本人の質問に答えないまま、答えを閉じた記録にだけ書いて閉じない。閉じた記録は「済んだ」の表にしか出ず、本人は気づけない
        asked = unanswered_owner_question(t, _coord.read_json(_coord.ANSWERS, []))
        if asked and not getattr(a, 'answered_in', None):
            _coord.die(f'閉じなかった: 本人の質問「{asked}」に返事を書いていない。todo edit {a.id} --field reply で答えて一覧へ戻すか、'
                f'答えを別の所で返したなら --answered-in "<窓口のチャットの時刻 / 別のチケットの id>" を付けて閉じる')
        if asked:
            t['answered_in'] = a.answered_in
        if not coord_no_drop.latest_choice(a.id, _coord.read_json(_coord.ANSWERS, [])):
            closing, errors = no_drop_way(a, s, a.id, item=t)
            if not closing:
                draft = coord_no_drop.stop_draft(t, a.note, _coord.NOW())
                if not errors and draft['id'] not in coord_no_drop.open_ids(s):
                    s.setdefault('todo_drafts', []).append(draft)
                    print(f"{a.id} を閉じなかった: 本人がやめると決めていない。「やめるか」を聞く下書き {draft['id']} を作った。残る困りごとを書いて todo publish {draft['id']} で出す。\n"
                          f'作らずに終えるのでないなら、次のどれかを付けて閉じ直す:\n{coord_no_drop.HOW}\n'
                          '  本人がまだ何も書いていない、おすすめが「今のまま」のチケット → --unasked "<理由>" --left "<残る困りごと>" (1 日 1 回の 1 枚に載る)')
                    stopped = True  # 下書きを残すため、state を書いてから止める
                else:
                    _coord.die(f'{a.id} を閉じなかった: ' + ' / '.join(errors or [f"「やめるか」を聞く下書き {draft['id']} がもうある"]) + '\n' + coord_no_drop.HOW)
            else:
                t['closed_way'] = closing
        if not stopped:
            lst.pop(i)
            t['status'] = 'closed'
            t['closed_note'] = a.note
            t['closed_at'] = _coord.NOW()
            s.setdefault('questions', []).append(t)
    if stopped:
        raise SystemExit(1)
    if t.get('closed_way'):
        coord_no_drop.log(_coord.DASH, id=a.id, what=t.get('title'), child=t.get('child'), why=a.note, **t['closed_way'])
    print(f'{a.id} を閉じて questions へ移した: {a.note}')
