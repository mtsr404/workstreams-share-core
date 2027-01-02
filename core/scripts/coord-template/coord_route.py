"""受付の記録の出来事を、送信先へコードで振り分ける。

受付の記録を正本にし、振り分けをコードでする。決まりは 2 つ:
  - 本人の答えは窓口の作業列を通さず、担当へその場で届ける (deliver)。答えが届くまで待たせない
  - 担当の質問は窓口に集めず、出す前のチェックを通れば一覧へ (list)。
    窓口に集めるのは、ほかの担当と同じ画面にかかるもの・チェックで直せないもの・担当が窓口に頼んだものだけ (coord)
config.json の route で動き方を選ぶ: live は振り分けどおりに動かす。shadow は振り分けを記録 (route-shadow.jsonl) だけに残し、
窓口が手で受けた流れと coord.py route compare で比べる (振り分けを入れる前に確認する形。前のバージョンの窓口もこの値で動く)。

送信先:
  deliver  本人の答え → チケットの担当へ (ほかの担当の名前が出ていれば coord も)
  list     担当の質問 (下書きつき) → チェックを通れば一覧へ、担当の言葉のまま
  back     担当の質問 → 検査で止まった。担当へ止めた理由を返し、直させる (窓口は言い直さない)
  coord    窓口の作業列 (話をまたぐ・同じ画面・下書きの無い質問・担当が窓口に頼んだ通知・窓口のスクリプト (layers.scripts_word) の通知)
  record   記録だけ (進みの通知・担当のセッションでの本人の発言は担当が受けている)
"""
import json
import coord_trials
import layers
import os
import re
import sys
import tempfile
import time

from coord_common import DASH, STATE, load_config, read_json, _epoch

SHADOW = os.path.join(DASH, 'route-shadow.jsonl')
DONE = os.path.join(DASH, 'route-shadow-done.json')
# 窓口が「この担当の質問は自動で出さず窓口が受ける」と止めた担当 (本人が止めている話・判断が要る話)。{担当: {reason, at}}
# (本人が差し戻している最中の話の下書きを、窓口が出さずにいることがある。live の振り分けはその判断を知らない)
HOLDS = os.path.join(DASH, 'route-holds.json')
DRAFT_PATH = re.compile(r'(?:項目|チケット)\s*[:：]\s*(\S+?\.json)')
FLAG_COORD = re.compile(r'止まった|止まって(い|ま)|範囲外|範囲の外|ぶつか|重な|窓口に頼(?!むこと\s*[:：])|(?:窓口に頼むこと|窓口の手)\s*[:：](?!\s*(なし|無し|不要|要らない|いらない))|して(ほ|欲)しい')
GENERIC_AREA_MIN = 3  # この数以上の担当が持つ範囲 (「画面全般」など) は、重なりの判定に使わない


def _text(*xs):
    return ' '.join(str(x or '') for x in xs)


def item_of_answer(ev, state):
    return next((t for k in ('todo', 'questions', 'todo_waiting') for t in state.get(k) or [] if t.get('id') == ev.get('item')), {})


def other_children_named(text, children, own):
    return sorted(c for c in (children or {}) if c != own and len(c) >= 4 and re.search(r'(?<![\w-])' + re.escape(c) + r'(?![\w-])', text))


def overlapping_children(text, child, areas, state):
    """下書きの文が、開いたチケットを持つほかの担当の範囲 (child_areas) にかかるか。多くの担当が持つ範囲は使わない"""
    counts = {}
    for names in (areas or {}).values():
        for a in names or []:
            counts[a] = counts.get(a, 0) + 1
    busy = {str(t.get('child') or t.get('task')) for t in state.get('todo') or []}
    out = []
    for other, names in (areas or {}).items():
        if other == child or other not in busy:
            continue
        hit = [a for a in names or [] if counts.get(a, 0) < GENERIC_AREA_MIN and a and a in text]
        if hit:
            out.append(f'{other} ({"・".join(hit)})')
    return out


REMOTE_DRAFTS = os.path.join(DASH, 'fetched-drafts')  # 別の PC の担当の下書きと図のコピー。この下に、元の絶対パスのまま置く


def remote_copy(path):
    return os.path.join(REMOTE_DRAFTS, str(path).lstrip('/'))


def _inside(path, root):
    return isinstance(path, str) and '\n' not in path and os.path.isabs(path) and os.path.normpath(path).startswith(root.rstrip('/') + '/')


def local_draft(path, child, config, fetch=None):
    """下書き path をこの PC で読めるパス。別の PC の担当 (config の child_hosts) の下書きは、下書きが指す図・ファイルと一緒にコピーし、
    コピーの中のパスもコピー先に書き換える。コピーするのはその担当の worktree の下の物だけ。読めなければ None。
    取り寄せるのはレイヤーの関数 fetch_remote_files(担当, [絶対パス], 置く所) → 取れたか"""
    if os.path.isfile(path):
        return path
    root = str(((config.get('child_hosts') or {}).get(child) or {}).get('path') or '')
    fetch = fetch or layers.impl_value('fetch_remote_files')
    if not root or not callable(fetch) or not _inside(path, root) or not fetch(child, [os.path.normpath(path)], REMOTE_DRAFTS):
        return None
    local = remote_copy(os.path.normpath(path))
    try:
        with open(local, encoding='utf-8') as f:
            data = json.load(f)
        at = os.path.getmtime(local)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get('item'), dict):
        data = {'item': data}  # coord-checkpoint の無い PC の担当は、欄を包まずに書く
    files = set()

    def walk(v, change):
        if isinstance(v, dict):
            return {k: walk(x, change) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x, change) for x in v]
        return change(v) if isinstance(v, str) else v

    def note(v):
        full = v if os.path.isabs(v) else os.path.join(root, v) if '/' in v and len(v) < 400 and '\n' not in v and '://' not in v else ''
        if full and _inside(full, root):
            files.add(os.path.normpath(full))
        return v
    walk(data, note)
    if files:
        fetch(child, sorted(files), REMOTE_DRAFTS)  # 無い物は後のチェックが「ファイルが無い」と言う
    data = walk(data, lambda v: remote_copy(os.path.normpath(v)) if _inside(v, root) and os.path.exists(remote_copy(os.path.normpath(v))) else v)
    for kind in layers.KINDS:  # coord-checkpoint が担当の側で書き足す欄 (計画の要約など) を、ここで書き足す
        for fill in getattr(layers.impl(kind), 'DRAFT_FILLS', ()) or ():
            layers.guarded(fill, '下書きの書き足し')(data['item'])
    with open(local, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.utime(local, (at, at))  # 書き直したかを元のファイルの時刻で見る (same_draft_settled)
    return local


def absolute_paths(item, draft):
    """下書きの図・動画の相対パスを、担当の worktree (下書きのある .scratch の上) から解決する。
    担当は自分の worktree でチェックするので、窓口の場所から見ると相対パスは無いことになる。
    別の PC の担当の下書きのコピーは窓口の .scratch の中にあるので、最後の .scratch で区切る"""
    root = draft.rsplit('/.scratch/', 1)[0] if '/.scratch/' in draft else os.path.dirname(draft)

    def fix(p):
        p = str(p or '')
        return os.path.join(root, p) if p and not os.path.isabs(p) else p
    item = dict(item)
    item['images'] = [{**im, 'path': fix(im.get('path'))} if isinstance(im, dict) else im for im in item.get('images') or []]
    item['options'] = [{**o, **{k: fix(o[k]) for k in ('video', 'image') if o.get(k)}} if isinstance(o, dict) else o for o in item.get('options') or []]
    return item


def route(ev, state=None, config=None, check=None):
    """出来事 1 件の送信先と理由 (route, reason, extra)"""
    state = read_json(STATE, {}) if state is None else state
    config = load_config() if config is None else config
    kind = 'child_ask' if auditor_item_ask(ev) else ev.get('kind')
    children = config.get('children') or {}
    if kind == 'answer':
        item = item_of_answer(ev, state)
        own = ev.get('child') or item.get('child') or item.get('task')
        if not own or own not in children:
            return 'coord', '答えたチケットの担当が分からない', {}
        named = other_children_named(_text(item.get('title'), item.get('decide'), ev.get('note')), children, own)
        if named:
            return 'deliver', f'担当 {own} へ届け、ほかの担当 ({", ".join(named)}) の名前があるので窓口にも積む', {'to': own, 'also_coord': named}
        return 'deliver', f'担当 {own} へその場で届ける', {'to': own}
    if kind == 'child_ask':
        m = DRAFT_PATH.search(_text(ev.get('subject'), ev.get('body')))
        if not m:
            return 'coord', '下書き (チケット: <ファイル>) の無い質問', {}
        path = local_draft(m.group(1), ev.get('child'), config)
        if not path:
            return 'coord', f'下書き {m.group(1)} がこの PC から読めない', {}
        try:
            with open(path, encoding='utf-8') as f:
                item = {'child': ev.get('child'), **((json.load(f) or {}).get('item') or {})}
        except (OSError, ValueError):
            return 'coord', '下書きが読めない', {}
        item = absolute_paths(item, path)
        errors = (check or _publish_check)(item)
        if errors:
            return 'back', 'チェックで止まる: ' + ' / '.join(str(e)[:60] for e in errors[:2]), {'draft': path, 'errors': len(errors)}
        same = [t['id'] for t in state.get('todo') or [] if (t.get('child') or t.get('task')) == ev.get('child') and t.get('status', 'open') == 'open'
                and t.get('kind') == 'question']
        text = _text(item.get('title'), item.get('decide'), item.get('why'))
        # 自分のチケットの差し替えには掛けない (もう一覧に出した話なので、理由の文にほかの担当の範囲の語があっても窓口に回さない)
        # 同じ話の答えの無いチケットの差し替えにも掛けない (出した担当が別でも、足さずに 1 枚のまま直す)
        revises = revises_own_item(m.group(1), ev.get('child'), state) or open_twin(path, item, ev.get('child'), state)
        over = [] if revises else overlapping_children(text, ev.get('child'), config.get('child_areas'), state)
        if over:
            return 'coord', 'ほかの担当の範囲にかかる: ' + ', '.join(over), {'draft': path}
        return 'list', 'チェックを通る。担当の言葉のまま一覧へ' + (f' (同じ担当の開いた質問 {len(same)} 件は担当が閉じるか置き換える)' if same else ''), {'draft': path, 'same_child_open': same}
    if kind == 'child_flag':
        if FLAG_COORD.search(_text(ev.get('subject'), ev.get('body'))):
            return 'coord', '担当が止まった・範囲・窓口への依頼を書いた', {}
        return 'record', '進みの通知', {}
    if kind == 'owner_child_chat':
        return 'record', '担当のセッションで本人と話している (担当が受けている)', {}
    if kind == 'notice':
        return 'coord', f'窓口の{layers.scripts_word()}の通知', {}
    return 'record', '窓口から出たもの・記録だけの出来事', {}


def _publish_check(item):
    """担当の下書きを止める理由 (coord-checkpoint check と同じ一覧・同じ強さ。注意だけのものでは返さない)"""
    import importlib.util
    import coord_common
    spec = importlib.util.spec_from_file_location('coord_checkpoint', os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'coord_checkpoint.py'))
    if not os.path.isfile(spec.origin):
        spec = importlib.util.spec_from_file_location('coord_checkpoint', layers.skill_path('scripts', 'coord_checkpoint.py'))
    scripts = os.path.dirname(spec.origin)
    if scripts not in sys.path:  # coord_checkpoint は隣の coord_report を読む
        sys.path.append(scripts)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with coord_trials.quiet():  # 担当の下書きを先に見るだけ。窓口が出すときに数える
        return coord_common.split_gate(mod.item_errors(coord_common, item))[0]


def draft_item_id(path, existing):
    """下書きのファイル名から一覧のチケットの id を作る (使われていれば -2, -3 …)"""
    stem = re.sub(r'[^0-9A-Za-z]+', '-', os.path.splitext(os.path.basename(path))[0]).strip('-').lower()[:40] or 'child-item'
    iid, n = stem, 2
    while iid in existing:
        iid, n = f'{stem}-{n}', n + 1
    return iid


def run_coord(args):
    """窓口のフォルダの coord.py を呼ぶ (チェック・一覧へ出す・担当へ送るは coord.py のコマンドをそのまま使う)。(終わりの番号, 出力)"""
    import subprocess
    r = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'coord.py')] + list(args),
                       capture_output=True, text=True, timeout=600, env={**os.environ, 'COORD_ROUTE_SEND': '1'})
    return r.returncode, (r.stdout + r.stderr).strip()


TODO_WAITING_KEY = 'todo_waiting'


def replace_target(draft, item, child, state):
    """担当の下書きが差し替える先の開いたチケット (一覧か待ち)。同じ担当で、下書きのファイル名か題が当たるもの。
    ファイル名が新しく、closes に前のチケットの id があれば、差し替えずに新しいチケットとして出し、前のチケットを閉じる (None を返す)。
    前の id の内容を入れ替えると、名前を変えて出し直した担当の意図と違い、前のコメントと新しい内容が 1 枚に混ざる。
    担当の下書きの多くは、すでにあるチケットの差し替え。新しいチケットとして足そうとすると
    「同じ題」「確認したことが一字一句同じ」「置き換えるチケットが一覧に無い (待ちにある)」で返される"""
    import coord_common
    stem = draft_item_id(draft, set())
    title = str(item.get('title') or '').strip()
    tasks = coord_common.child_open_task_ids(state, child)
    opened = [(k, t) for k in ('todo', TODO_WAITING_KEY) for t in state.get(k) or [] if t.get('status', 'open') == 'open']
    # 窓口が手で足したチケット (task にタスクの id だけ、担当の欄が空) も同じ担当のものとして見る。見ないと同じ下書きを -2 の付いた別のチケットで足していた
    mine = [(k, t) for k, t in opened if coord_common.belongs_to_child(t, child, tasks)]
    hit = next(((k, t) for k, t in mine if t.get('id') == stem), None) \
        or next(((k, t) for k, t in opened if t.get('id') == stem and not t.get('child') and t.get('task')), None)  # 同じ id で、担当の欄が空・task のある窓口が手で足したチケット
    if hit:
        return hit
    if any(t.get('id') in (item.get('closes') or []) for _, t in mine):
        return None
    return next(((k, t) for k, t in mine if title and str(t.get('title') or '').strip() == title), None)


def revises_own_item(draft, child, state):
    """下書きが、同じ id の自分の開いたチケット (一覧か待ち) の差し替えか。replace_target と違い、題か closes だけが当たる物は数えない
    (別の id の下書きは、新しい話のことがある)"""
    import coord_common
    iid, tasks = draft_item_id(draft, set()), coord_common.child_open_task_ids(state, child)
    return any(t.get('id') == iid and t.get('status', 'open') == 'open' and coord_common.belongs_to_child(t, child, tasks)
               for k in ('todo', TODO_WAITING_KEY) for t in state.get(k) or [])


# 下書きの item に書く欄。値は理由。書いてあれば、同じ id か同じ PR の開いたチケットがあっても差し替えず、別の 1 枚として足す
SEPARATE = '別の話'


def separate_reason(item, other=None):
    """別の話だという理由。別の話の欄か、チケット other を keeps に挙げた keep_reason の「別の話: <理由>」。無ければ空"""
    said = str((item or {}).get(SEPARATE) or '').strip()
    if said or not other or other not in ((item or {}).get('keeps') or []):
        return said
    kept = re.match(SEPARATE + r'\s*[:：]\s*(\S.*)', str(item.get('keep_reason') or ''), re.S)
    return kept.group(1).strip() if kept else ''


def approval_kinds(item):
    """チケットの承認の種類の集合。1 つの承認の 2 通りの書き方 (レイヤーの値 approval_aliases) はそろえ、承認の要らない none は除く"""
    import coord_checkpoints
    alias = layers.value('approval_aliases') or {}
    return {alias.get(x, x) for x in coord_checkpoints.approvals_of(item)} - {'none'}


def awaits_answer(t, answers):
    """出した後か、返事を書いて出し直した後に、本人の答えもコメントも無いチケットか"""
    since = max(str(t.get('published_at') or ''), str(t.get('reply_at') or ''))
    return not any(a.get('question_id') == t.get('id') and str(a.get('at') or '') > since for a in answers or [])


def open_twin(draft, item, child, state, answers=None):
    """下書きと同じ話の、一覧に出ていて答えの無いチケット。どの担当の物でもよい。無ければ None。
    同じ話: id (下書きのファイル名) が同じか、PR と承認の種類がどちらも同じ。id が同じでも、両方に PR が書いてあって違えば別の話と見る。
    同じ PR でも承認の種類が違えば別の質問。答えのあるチケットの後の承認の取り直しは当てない (新しい 1 枚として足す)。
    担当で絞ると、同じ PR の話を 2 人の担当が出したときに 2 枚が並ぶ"""
    import coord_common
    if separate_reason(item):
        return None
    answers = read_json(coord_common.ANSWERS, []) if answers is None else answers
    stem, prs, kinds = draft_item_id(draft, set()), set(coord_common.pr_field_refs(item.get('pr'))), approval_kinds(item)
    named, same_pr = [], []
    for t in state.get('todo') or []:
        if t.get('status', 'open') != 'open' or not awaits_answer(t, answers) or separate_reason(item, t.get('id')):
            continue
        theirs = set(coord_common.pr_field_refs(t.get('pr')))
        if t.get('id') == stem and not (prs and theirs and prs != theirs):
            named.append(t)
        elif prs and prs == theirs and kinds and kinds == approval_kinds(t):
            same_pr.append(t)
    # 同じ PR の物が 2 枚以上あれば、自分の物、次に新しく出した物
    same_pr.sort(key=lambda t: (t.get('child') == child, str(t.get('published_at') or '')), reverse=True)
    return next(iter(named + same_pr), None)


def item_to_replace(draft, item, child, state, answers=None):
    """下書きが差し替える先 (欄の名前, チケット)。順: この下書きから出した自分のチケット → 同じ担当の同じ id か題 → 同じ話の答えの無いチケット (どの担当の物でもよい)"""
    import coord_common
    tasks, path = coord_common.child_open_task_ids(state, child), os.path.abspath(draft)
    own = next(((k, t) for k in ('todo', TODO_WAITING_KEY) for t in state.get(k) or []
                if t.get('status', 'open') == 'open' and t.get('from_child') == path and coord_common.belongs_to_child(t, child, tasks)), None)
    if own or separate_reason(item):
        return own
    hit = replace_target(draft, item, child, state)
    if hit:
        return hit
    twin = open_twin(draft, item, child, state, answers)
    if twin and twin.get('id') in (item.get('closes') or []) and coord_common.belongs_to_child(twin, child, tasks):
        return None  # 自分の前のチケットを閉じて、新しい名前で出す (窓口か本人がそう言ったとき)
    return ('todo', twin) if twin else None


def owner_of(t, config):
    """チケットの答えが届く担当。担当の欄が無ければ、task が担当の名前のときだけ"""
    kids = (config or {}).get('children') or {}
    return t.get('child') or (t.get('task') if t.get('task') in kids else None)


def _same_field(name, new, old):
    """欄の内容が同じか。open の worktree は取り込むときに窓口が絶対パスを補うので、比べない"""
    if name == 'open' and isinstance(new, list) and isinstance(old, list):
        bare = lambda rows: [{k: v for k, v in o.items() if k != 'worktree'} if isinstance(o, dict) else o for o in rows]  # noqa: E731
        return bare(new) == bare(old)
    return new == old


def replace_item(target, item, row, run, reply, answered=lambda: None):
    """差し替え: 内容が同じなら何もしない (a)。違えば下書きの欄を全部、1 回の todo edit で置き換え、待ちにあれば一覧へ戻す (b)。
    残すのは coord_common.KEPT_ITEM_FIELDS と、窓口が足した欄だけ。チェックは todo edit が今どおり掛け、止まれば 1 つも変わらない。
    前に出したのが別の担当なら、答えが新しい担当へ届くように担当の欄も替え、前の担当へ 1 行で伝える"""
    import coord_common
    where, old = target
    iid, child = old['id'], row.get('child')
    config = load_config() or {}
    before = owner_of(old, config)
    path, named = os.path.abspath(row['draft']), draft_item_id(row['draft'], set())
    moved = bool(child and before and before != child)  # 担当が替わるか
    # 別の担当の物か、id も題も違う下書き (PR と承認の種類で当たった物) なら、どの下書きの物かも書き換える
    # (残すと、本人のコメントの後の作り直しで同じチケットに当たらず 2 枚目になる)
    renamed = named != iid and str(item.get('title') or '').strip() != str(old.get('title') or '').strip()
    taken = {'from_child': path} if (moved or renamed) and old.get('from_child') != path else {}
    if moved:
        # reply_to (前の担当の質問) を残すと、答えが前の担当へ返る
        taken.update({'child': child, **({'reply_to': None} if old.get('reply_to') else {})})
        task = str(item.get('task') or '').strip()
        if task and task != child and task != old.get('task'):
            taken['task'] = task
    # 差し替えの本文 (why) にも、一覧に出すときと同じ「■ 決めること: …」の行を頭に付ける (付けないと差し替えたチケットだけ頭の行が消える)
    want = coord_common.draft_content(item)
    decide = item.get('decide', old.get('decide'))
    if 'why' in want and decide:
        want['why'] = coord_common.why_with_decide({'kind': item.get('kind', old.get('kind', 'question')), 'decide': decide, 'why': item.get('why')})
    for f in coord_common.WINDOW_DECIDES:
        if old.get(f) and f not in (old.get('draft_fields') or []):
            want.pop(f, None)  # 窓口が決めた値。下書きの値で戻すと、答えの扱いと並び順が変わる
    changed = [f for f in want if not _same_field(f, want[f], old.get(f))]
    changed += [f for f in old.get('draft_fields') or [] if f in old and f not in want and f not in coord_common.KEPT_ITEM_FIELDS]  # 下書きから消えた欄
    waiting = where == TODO_WAITING_KEY
    if not changed and not waiting and not taken:
        told = reply(f'{iid} は同じ内容で一覧に出ている (窓口が差し替え済み)。出し直さなくてよい')
        return {'acted': 'same', 'id': iid, 'replied': told}
    back = str(item.get('reply') or '').strip()
    flags = list((old.get('flag_wait') or {}).get('ids') or []) if waiting else []  # 本人が返事を差し戻して下げたチケット。返事を書き直した時だけ戻す
    if flags and (not back or back == str(old['flag_wait'].get('reply') or '').strip()):
        told = reply(f'{iid} は差し替えず、一覧にも戻していない: {old.get("waiting_reason")}。\n下書き {row["draft"]} の item の "reply" に、差し戻された物と違う答えを書いて、coord-checkpoint ask で出し直す')
        return {'acted': 'back', 'id': iid, 'act_note': '差し戻された返事が書き直されていない', 'replied': told}
    if waiting:  # 欄を書き換える前に見る (途中で止めると、本文だけ新しく返事の無いチケットが待ちに残る)
        errors = coord_common.unanswered_question_errors({**old, 'title': item.get('title') or old.get('title')}, back, read_json(coord_common.ANSWERS, []), old)
        if errors:
            told = reply(f'{iid} は差し替えず、一覧にも戻していない:\n{errors[0]}\n下書き {row["draft"]} の item に "reply": "<答え>" を書いて、coord-checkpoint ask で出し直す')
            return {'acted': 'back', 'id': iid, 'act_note': errors[0][:300], 'replied': told}
    if changed or taken:
        with tempfile.NamedTemporaryFile('w', suffix='.json', encoding='utf-8') as f:
            json.dump({**{x: want.get(x) for x in changed}, 'draft_fields': sorted(want), 'replaced_at': time.strftime('%Y-%m-%d %H:%M:%S'), **taken}, f, ensure_ascii=False)
            f.flush()
            code, out = run(['todo', 'edit', iid, '--set-file', f.name])
        if code != 0:
            told = reply(f'{iid} を下書き {row["draft"]} で差し替えようとして、チェックで止まった (チケットは前のまま):\n{out[-1500:]}\n直して coord-checkpoint check → ask で出し直す')
            return {'acted': 'back', 'id': iid, 'act_note': out[-300:], 'replied': told}
        try:  # 差し替えた直後に頭を残す。監視の 1 分を待つと、その間に担当が push した物を、見せた物として残す
            import coord_approved
            coord_approved.record_heads(STATE)
            import coord_lines
            coord_lines.record(STATE)
        except Exception as e:  # noqa: BLE001  残せなくても差し替えは済んでいる (監視が 1 分以内に残す)
            print(f'注意: PR の頭を残せなかった ({e!r})'[:200], file=sys.stderr)
    if waiting:
        stop = answered()  # 差し替えの間に窓口が返事をしたら一覧へ戻さない
        if stop:
            return {**stop, 'id': iid, 'fields': changed}
        back = back or f"{coord_common.REMADE}{str(item.get('title') or old.get('title') or '')[:80]}"
        args = ['todo', 'edit', iid, '--field', 'reply', '--value', back] + (['--keep-reason', str(item['keep_reason'])] if item.get('keep_reason') else [])
        code, out = run(args)
        for x in flags if code == 0 else ():
            code, more = run(['chat-flag', 'done', x])
            out += more
            if code != 0:
                break
        if code != 0 or '一覧へ戻した' not in out:
            told = reply(f'{iid} の内容は差し替えたが、待ちから一覧へ戻せなかった:\n{out[-1500:]}\n直して出し直す (別の話なら下書きに keeps と keep_reason を書く)')
            return {'acted': 'back', 'id': iid, 'act_note': out[-300:], 'replied': told}
    extra = {}
    if moved:
        extra['took_from'] = before
        if before in (config.get('children') or {}):
            line = (f'チケット {iid} を、同じ話の下書きを出した担当 {child} の内容に差し替えた。答えは {child} へ届くので、こちらから出し直さない '
                    f'(違う話なら、下書きの item に "{SEPARATE}": "<理由>" を書いて出す)')
            extra['told_before'] = run(['send', before, '--text', line])[0] == 0
    told = reply(f'{iid} を下書きのとおり差し替えた ({"・".join(changed) or "内容は同じ"})' + ('。待ちから一覧へ戻した' if waiting else '。一覧に出ている') + '。窓口は言い直していない'
                 + ('。返事の欄は変えていない (一覧に出ている間は窓口が書く)。変えたいなら窓口へ伝える' if back and not waiting and back != str(old.get('reply') or '').strip() else '')
                 + (f'。答えの無い同じ話のチケットがあったので、{named} は足していない。一覧の id は {iid}。違う話なら、下書きの item に "{SEPARATE}": "<理由>" を書いて出し直す'
                    if named != iid and 'from_child' in taken else '')
                 + (f'。前の担当 {before} から引き継いだ。本人の答えはあなたへ届く' if moved else ''))
    return {'acted': 'replaced', 'id': iid, 'fields': changed, 'replied': told, **extra}


# 窓口のスクリプトが預かった連絡をまとめて返した文 (sync_watches.reply_outbox_while_busy)。窓口の差し戻しとは数えない
OUTBOX_REPLY = re.compile(r'^窓口からです。作業中に届いた連絡')


def drafts_in(m):
    return set(DRAFT_PATH.findall(_text(m.get('subject'), m.get('body'))))


def settled_note(mark):
    """窓口が質問を片付けた記録 (child-asks の done・send --re・relay)。スクリプトが送った返事 (route) は数えない"""
    if not mark or mark.get('via') == 'route':
        return ''
    return f"{mark.get('at')} に {mark.get('via')} で片付けた" + (f": {mark['note']}" if mark.get('note') else '')


def same_draft_settled(asked, messages, marks):
    """同じ担当が同じ下書きで送った別の質問を、窓口が片付けたか。後から送った質問が片付いていれば、この質問も出さない。
    前の質問が片付いているときは、その後に下書きを書き直していなければ出さない (差し戻しと行き違いの送り直し)"""
    from coord_common import item_time_s, message_time_s
    first = DRAFT_PATH.search(_text(asked.get('subject'), asked.get('body')))
    if not first:
        return ''
    draft, asked_s = first.group(1), message_time_s(asked)
    for m in messages:
        if m.get('id') == asked.get('id') or m.get('from_handle') != asked.get('from_handle') or draft not in drafts_in(m):
            continue
        mark = marks.get(m.get('id'))
        note = settled_note(mark)
        if not note:
            continue
        if (message_time_s(m) or 0) < (asked_s or 0):
            try:
                if os.path.getmtime(draft if os.path.exists(draft) else remote_copy(draft)) > (item_time_s(mark, 'at') or 0):
                    continue
            except OSError:
                pass
        return f"同じ下書きの質問 {m['id']} を {note}"
    return ''


def coordinator_replied(msg_id, messages=None, marks=None):
    """担当の質問に窓口がもう返事をしたか。返事の頭 (無ければ '')、inbox を読めなければ None。
    窓口が「まだ出さない」と差し戻した質問を、自動で一覧へ出さないために見る。inbox の返信だけでなく、片付けの記録 (child-asks.json) も
    読む (send --re の返事は inbox の返信に出ない)"""
    if marks is None:
        import coord_common
        marks = coord_common.read_child_asks()
    note = settled_note(marks.get(msg_id))
    if note:
        return note[:120]
    if messages is None:
        import coord_common
        messages, reason = coord_common.inbox_messages(load_config(), 500, None, 30)
        if reason:
            return None
    asked = next((m for m in messages or [] if m.get('id') == msg_id), None)
    if not asked:
        return None
    from coord_common import not_an_answer
    hit = next((m for m in messages if m.get('thread_id') == msg_id and not not_an_answer(m) and m.get('to_handle') == asked.get('from_handle')
                and m.get('from_handle') != asked.get('from_handle') and not OUTBOX_REPLY.match(str(m.get('body') or ''))), None)
    if hit:
        return str(hit.get('body') or '').strip()[:80] or '(本文なし)'
    return same_draft_settled(asked, messages, marks)[:160]


def act(row, state, run=None, replied=None):
    """config の route が live のとき、振り分けた送信先へ実際に動かす。返り値は記録に足す欄。
      list  todo add --from-child → todo publish (一覧に出すチェックは publish が全部掛ける)。出せたら担当の質問へ「一覧に出した」と返す。
            publish で止まれば下書きを下ろし、止めた理由を担当へ返す (窓口は言い直さない)
      back  止めた理由を担当の質問へ返す
      deliver・coord・record  今の流れのまま (本人の答えは relay_auto が渡す・窓口の件は窓口が受ける・記録だけ)"""
    run = run or run_coord
    child, msg = row.get('child'), row.get('msg_id')
    hold = (read_json(HOLDS, {}) or {}).get(child) if row.get('route') in ('list', 'back') else None
    if hold:
        return {'acted': 'held', 'act_note': f"窓口が止めている: {hold.get('reason')}"[:200]}  # 返事をしないので、質問は窓口の待ちに残る

    def answered():
        """窓口が返事をした質問 (か返事の有無が分からない質問) は動かさず、窓口に任せる。読めないときに出すと差し戻しを越える"""
        if not (replied and (msg or row.get('direct')) and row.get('route') in ('list', 'back')):
            return None
        r = replied(msg)
        if r == '':
            return None
        return {'acted': 'held', 'act_note': f'窓口がもう返事をした: {r}' if r else '窓口の返事の有無を inbox で確認できない'}

    stop = answered()
    if stop:
        return stop
    re_args = ['--re', msg] if msg else []

    def reply(text):
        from coord_common import scrub_owner_quotes
        return run(['send', child, '--text', scrub_owner_quotes(text)] + re_args)[0] == 0

    if row.get('route') == 'list':
        try:
            with open(row['draft'], encoding='utf-8') as f:
                item = (json.load(f) or {}).get('item') or {}
        except (OSError, ValueError, KeyError) as e:
            return {'acted': 'error', 'act_note': f'下書きが読めない: {e}'[:200]}
        import coord_common
        existing = {t.get('id') for k in ('todo', 'todo_drafts', 'questions', 'todo_waiting') for t in state.get(k) or []
                    if not (coord_common.never_shown(t) and t.get('from_child') == os.path.abspath(row['draft']))}
        target = item_to_replace(row['draft'], item, child, state)
        if target:
            return replace_item(target, item, row, run, reply, answered)
        # 閉じてよいのは、担当が自分で持つ開いたチケットだけ (一覧か待ち)。ほかの担当のチケットの id を書かれても閉じない
        tasks = coord_common.child_open_task_ids(state, child)
        opened = {t['id']: t for k in ('todo', TODO_WAITING_KEY) for t in state.get(k) or [] if t.get('id') and t.get('status', 'open') == 'open'}
        named = [c for c in dict.fromkeys(item.get('closes') or []) if c in opened]
        closes = [c for c in named if coord_common.belongs_to_child(opened[c], child, tasks)]
        others = [c for c in named if c not in closes]
        errors = coord_common.closed_question_errors(item, [opened[c] for c in closes], read_json(coord_common.ANSWERS, []))
        if errors:
            told = reply(f'一覧に出していない:\n{errors[0]}\n下書き {row["draft"]} の item に "reply": "<答え>" を書いて、coord-checkpoint ask で出し直す')
            return {'acted': 'back', 'act_note': errors[0][:300], 'replied': told}
        # 同じ担当の開いたチケットに同じ題があれば出さない (窓口がコピーから出した後に、担当が同じ題で出し直すことがある。
        # コピーの道は下書きと違うので todo add の二重の確認では止まらない)。置き換えるなら下書きの closes に書く
        same = [t['id'] for k in ('todo', 'todo_drafts', 'todo_waiting') for t in state.get(k) or []
                if coord_common.belongs_to_child(t, child, tasks) and str(t.get('title') or '').strip() == str(item.get('title') or '').strip()
                and t.get('id') not in (item.get('closes') or [])]
        if same:
            told = reply(f'一覧に出さなかった: 同じ題のチケット {", ".join(same)} がもう開いている。置き換えるなら下書きの JSON に "closes": {json.dumps(same)} を書いて出し直す。'
                         '別の質問なら題を変える')
            return {'acted': 'back', 'act_note': f'同じ題の開いたチケット {same}', 'replied': told}
        iid = draft_item_id(row['draft'], existing)
        if iid != draft_item_id(row['draft'], set()):
            # 同じ名前のチケットがもうある (閉じた物も含む) のに差し替えの先に当たらなかった。本人の一覧に同じ話が 2 枚出うるので窓口へ通知する
            coord_common.notify_coordinator(f'ITEM-SUFFIX {iid}', f"担当 {child} の下書き {row['draft']} を、同じ名前のチケットがあるので {iid} として足す。"
                                            f"同じ話のチケットが 2 枚になっていないか一覧を見る (片方を閉じるか、下書きに closes を書かせる)")
        task = str(item.get('task') or '').strip()
        # 下書きにタスクの id があればそれを渡す (担当の名前で上書きすると、タスクに付く本人のフラグとカードのタスクの番号が外れる)
        code, out = run(['todo', 'add', '--id', iid, '--task', task if task and task != child else child, '--from-child', row['draft']])
        if code != 0:
            told = reply(f'チケットの下書き {row["draft"]} を一覧に出せなかった (取り込みで止まった):\n{out[-1500:]}\n直して coord-checkpoint check → ask で出し直す')
            return {'acted': 'back', 'id': iid, 'act_note': out[-300:], 'replied': told}
        pub = ['todo', 'publish', iid]
        # 閉じた (本人が答えた) チケットは置き換えられないので、closes から外してある
        if closes:
            pub += ['--closes'] + closes
        if item.get('keeps'):
            pub += ['--keeps'] + list(item['keeps']) + ['--keep-reason', str(item.get('keep_reason') or '')]
        stop = answered()  # 取り込みの間に窓口が返事をしたら出さない
        if stop:
            run(['todo', 'close', iid, '--note', '一覧に出す前に窓口が担当へ返事をしたので出さなかった', '--returned', str(stop.get('act_note') or '窓口の返事')])
            return {**stop, 'id': iid}
        code, out = run(pub)
        if code != 0:
            run(['todo', 'close', iid, '--note', f'窓口の{layers.scripts_word()}が担当の質問を一覧に出そうとして、出す前のチェックで止まった。担当へ理由を返した', '--returned', 'チェックで止まった理由を担当へ返した'])
            told = reply(f'チケットの下書き {row["draft"]} を一覧に出せなかった (publish のチェックで止まった):\n{out[-1500:]}\n'
                  '同じ担当の開いたチケットと重なるときは、下書きの JSON に closes (置き換えて閉じる id) か keeps と keep_reason を書く。直して coord-checkpoint check → ask で出し直す')
            return {'acted': 'back', 'id': iid, 'act_note': out[-300:], 'replied': told}
        # 返事が届かなければ担当は知らず、窓口の待ちにも質問が残る。記録に残して比べで数える
        told = reply(f'一覧に出した ({iid})。あなたの言葉のまま出し、窓口は言い直していない。本人の答えは窓口の{layers.scripts_word()}がそのまま届ける'
                     + (f"。closes の {' '.join(others)} はほかの担当のチケットなので閉じていない" if others else ''))
        return {'acted': 'published', 'id': iid, 'replied': told}
    if row.get('route') == 'back':
        told = reply(f'チケットの下書き {row.get("draft")} は一覧に出すチェックで止まる: {row.get("why")}\n'
                     f'coord-checkpoint check で全部の理由を見て直し、ask で出し直す')
        return {'acted': 'back', 'replied': told}
    return {}


def submit(child, draft, run=None, messages=None, marks=None, now_s=None, note=None):
    """担当の下書きを、担当の coord-checkpoint ask がその場で一覧へ出す (route・act は監視がinbox の質問に使うものと同じ)。(記録の行, 担当へ伝える文)。
    質問を窓口の inboxへ送ってから監視が出すと、窓口が先に読んで手で出してしまい、二重の手間になる。
    出せたかは settled(row) で見る。出せなければ呼ぶ側が理由を付けて窓口へ送る"""
    import coord_common
    run, now_s = run or run_coord, now_s or time.time()
    config, state = load_config() or {}, read_json(STATE, {})
    marks = coord_common.read_child_asks() if marks is None else marks
    if messages is None:
        messages, reason = coord_common.inbox_messages(config, 500, None, 30)
        messages = None if reason else messages
    handle = next((h for h, k in coord_common.child_handles(config).items() if k == child), None)
    asked = {'id': None, 'from_handle': handle, 'body': f'チケット: {draft}', 'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now_s))}
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s))
    told = []

    def local(args):  # 担当への返事は送らず、コマンドの出力で伝える。ほかの担当 (差し替えたチケットの前の担当) へは送る
        if args[0] == 'send' and args[1] == child:
            told.append(args[args.index('--text') + 1])
            return 0, ''
        return run(args)
    row = {'ev': f'direct-{int(now_s)}-{child}', 'at': stamp, 'kind': 'child_ask', 'child': child, 'item': None, 'msg_id': None, 'direct': True,
           **({'undecided': str(note)[:300]} if note else {})}
    try:
        r, why, extra = route({'kind': 'child_ask', 'child': child, 'body': asked['body']}, state, config)
        row.update(route=r, why=why, routed_at=stamp, **extra)
        row.update(act(row, state, run=local, replied=lambda _: None if messages is None else same_draft_settled(asked, messages, marks)) or {})
    except Exception as e:  # noqa: BLE001  出せなくても、呼ぶ側が窓口へ送る
        row.update(route=row.get('route') or 'error', acted='error', act_note=str(e)[:200])
    with open(SHADOW, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    if on_list(row):  # 同じ下書きで前に送った質問が窓口の待ちに残らないようにする
        old = [m['id'] for m in messages or [] if handle and m.get('from_handle') == handle and draft in drafts_in(m) and m.get('id') not in marks]
        if old:
            coord_common.mark_child_asks(old, 'superseded', note=f"同じ下書きを {row.get('id')} として一覧に出した")
    return row, told


def on_list(row):
    """下書きが一覧に出ているか (新しく出した・差し替えた・同じ内容でもう出ている)"""
    return row.get('acted') in ('published', 'replaced', 'same')


def left_to_coordinator(row):
    """一覧に出さず、担当が直すのでもない (窓口が見る) 理由。無ければ空"""
    if on_list(row) or row.get('acted') == 'back':
        return ''
    return str(row.get('act_note') or row.get('why') or '理由が分からない')


DRAFT_WAIT_S = 600  # スクリプトがこの時間たっても動かしていない下書きは、窓口が受けてよい (スクリプトが止まっても質問を埋もれさせない)


def draft_waiting(asked, child, config, rows=None, now_s=None):
    """手で送られた下書き付きの質問 (inbox の 1 通) で、スクリプトがまだ振り分けていない物か。窓口が先に返事をすると act が引き、
    窓口が手で出すことになるので、窓口のコマンドがこれを見て止める。待たせる理由の文、窓口が受けてよければ空"""
    from coord_common import message_time_s, read_jsonl
    m = DRAFT_PATH.search(_text(asked.get('subject'), asked.get('body')))
    if not m or not (os.path.isfile(m.group(1)) or child in (config.get('child_hosts') or {})):
        return ''
    now_s = time.time() if now_s is None else now_s
    asked_s = message_time_s(asked)
    if not asked_s or now_s - asked_s >= DRAFT_WAIT_S:
        return ''
    rows = read_jsonl(SHADOW)[-2000:] if rows is None else rows
    if any(r.get('msg_id') == asked.get('id') for r in rows):
        return ''  # もう振り分けた (一覧に出した・返した・窓口に回した)
    left = int((DRAFT_WAIT_S - (now_s - asked_s)) // 60) + 1
    return (f"質問 {asked.get('id')} の下書きは、{layers.scripts_word()}が 1 分以内に一覧に出す。窓口は返事も取り込みもしない。"
            f"窓口が受ける話なら coord.py route hold <担当> --reason \"<理由>\" で止めてから受ける。{left} 分たっても動かなければ窓口が受けてよい")


def waiting_drafts(messages, config, now_s=None):
    """inbox の質問のうち、スクリプトがまだ振り分けていない下書きの id (窓口のキューに出さない。10 分たっても動かなければ出る)"""
    import coord_common
    if (config or {}).get('route') != 'live':
        return set()
    names, holds, rows = coord_common.child_handles(config), read_json(HOLDS, {}) or {}, coord_common.read_jsonl(SHADOW)[-2000:]
    return {m['id'] for m in messages or [] for child in [names.get(m.get('from_handle'))]
            if m.get('id') and m.get('type') == 'question' and child and child not in holds and draft_waiting(m, child, config, rows, now_s)}


def early_touch(ids=(), draft=None, config=None, messages=None, rows=None, now_s=None):
    """窓口が片付けよう・取り込もうとしている質問のうち、スクリプトの番の物の理由の文 (無ければ空)。
    確認できないとき (inbox が読めない・route が live でない・スクリプト自身の呼び出し) は止めない"""
    if os.environ.get('COORD_ROUTE_SEND') or os.environ.get('COORD_AUTO_SEND') or not (ids or draft):
        return ''
    try:
        import coord_common
        config = load_config() if config is None else config
        if (config or {}).get('route') != 'live':
            return ''
        if messages is None:
            messages, _ = coord_common.inbox_messages(config, 200, None, 15)
        names, holds = coord_common.child_handles(config), read_json(HOLDS, {}) or {}
        for m in messages or []:
            child = names.get(m.get('from_handle'))
            hit = m.get('id') in ids or (draft and os.path.abspath(draft) in drafts_in(m))
            why = draft_waiting(m, child, config, rows, now_s) if hit and m.get('type') == 'question' and child and child not in holds else ''
            if why:
                return why
    except Exception as e:  # noqa: BLE001  確認できなくても窓口の手は止めない
        print(f'下書きの順番を確認できなかった ({type(e).__name__}: {str(e)[:80]})')
    return ''


def auditor_item_ask(ev):
    """監査役の通知のうち、下書き (チケット: <ファイル>) の付いた質問 (inbox の種類が質問。runtime.normalize_message の一般の形の msg_type が question)。本人に聞くチケットなので担当の質問と同じに振り分ける。
    ほかの監査役の通知 (窓口への指摘・報告) は今までどおり窓口が受ける。
    これが無いと、監査役の下書き付きの質問が振り分けから外れ、窓口が手で一覧に出すことになる"""
    return ev.get('kind') == 'auditor' and ev.get('msg_type') == 'question' and bool(DRAFT_PATH.search(_text(ev.get('subject'), ev.get('body'))))


def shadow_new(events, state=None, config=None, check=None, now_s=None, act_fn=None):
    """まだ振り分けていない出来事を振り分け、記録だけ残す (送信先へは送らない)。足した件数を返す。
    初めて動いたときは、それまでの出来事を振り分けずに済みとする (昔の分を一度に流さない)"""
    from coord_common import write_json_atomic
    if not os.path.exists(DONE):
        write_json_atomic(DONE, sorted(str(e.get('id')) for e in events))
        return 0
    done = set(read_json(DONE, []))
    rows = []
    for ev in sorted(events, key=lambda e: str(e.get('id'))):
        if ev.get('id') in done or ev.get('kind') in ('coord_send', 'child_wake', 'deliver_check') or (ev.get('kind') == 'auditor' and not auditor_item_ask(ev)):
            continue
        try:
            r, why, extra = route(ev, state, config, check)
        except Exception as e:  # noqa: BLE001  振り分けられなくても記録は止めない
            r, why, extra = 'error', str(e)[:120], {}
        row = {'ev': ev.get('id'), 'at': ev.get('at'), 'kind': ev.get('kind'), 'child': ev.get('child'), 'item': ev.get('item'),
               'msg_id': ev.get('msg_id'), 'route': r, 'why': why, **extra,
               'routed_at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s or time.time()))}
        if act_fn:
            try:
                row.update(act_fn(row) or {})
            except Exception as e:  # noqa: BLE001  動かせなくても記録は残す (窓口の今の流れが受ける)
                row.update(acted='error', act_note=str(e)[:200])
        rows.append(row)
        done.add(ev.get('id'))
    if rows:
        with open(SHADOW, 'a', encoding='utf-8') as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
    write_json_atomic(DONE, sorted(done))
    return len(rows)


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    return xs[len(xs) // 2] if xs else None


def compare(rows, answers, state):
    """記録だけの振り分けと、今の流れが実際にしたことを並べる。送信先ごとの件数と、今の流れの遅れ (分)"""
    out = {'total': len(rows), 'by_route': {}}
    for r in rows:
        out['by_route'][r['route']] = out['by_route'].get(r['route'], 0) + 1
    # 本人の答え: 今の流れで担当へ渡されるまでの分 (振り分けではその場)
    late = []
    for r in rows:
        if r['route'] != 'deliver':
            continue
        hits = [a for a in answers if a.get('question_id') == r.get('item') and str(a.get('at'))[:19] == str(r.get('at'))[:19]] or \
               [a for a in answers if a.get('question_id') == r.get('item') and abs((_epoch(a.get('at')) or 0) - (_epoch(r.get('at')) or 0)) < 120]
        a = hits[0] if hits else {}
        t0, t1 = _epoch(a.get('at')), _epoch(a.get('relayed_at') or a.get('processed_at'))
        late.append(round((t1 - t0) / 60, 1) if t0 and t1 else None)
    got = [x for x in late if x is not None]
    out['deliver'] = {'n': len(late), 'carried': len(got), 'not_carried': len(late) - len(got), 'median_min': _median(got),
                      'over_5min': sum(1 for x in got if x > 5), 'max_min': max(got) if got else None}
    # 担当の質問: 今の流れで一覧に出るまでの分と、窓口が言い直したか
    items = [t for k in ('todo', 'questions', 'todo_waiting') for t in state.get(k) or []]
    waits, edited = [], 0
    for r in rows:
        if r['route'] != 'list':
            continue
        t0 = _epoch(r.get('at'))
        # 同じ下書きのファイルから取り込んだチケットで当てる (担当と時刻だけで当てると、届く前に出していた分を取りこぼした)
        try:
            with open(r.get('draft') or '', encoding='utf-8') as f:
                title = str(((json.load(f) or {}).get('item') or {}).get('title') or '').strip()
        except (OSError, ValueError):
            title = ''
        # 窓口は下書きを自分の場所へコピーして取り込むことがあるので、同じ担当の同じ題でも当てる
        pubs = sorted((t for t in items if t.get('published_at') and ((r.get('draft') and t.get('from_child') == r.get('draft'))
                       or (title and (t.get('child') or t.get('task')) == r.get('child') and str(t.get('title') or '').strip() == title))),
                      key=lambda t: t['published_at'])  # 担当と時刻だけで当てると別の話 (別の画面) のチケットに当たる
        if pubs:
            waits.append(round(((_epoch(pubs[0]['published_at']) or t0) - t0) / 60, 1))
            # 下書きを窓口の場所へコピーして取り込んだもの (コピーの中で言い直せる) も言い直しに数える
            edited += bool(pubs[0].get('edited_by_coord') or (pubs[0].get('from_child') and pubs[0].get('from_child') != r.get('draft')))
        else:
            waits.append(None)
    got = [x for x in waits if x is not None]
    out['list'] = {'n': len(waits), 'published': len(got), 'median_min': _median(got), 'over_30min': sum(1 for x in got if x > 30),
                   'edited_by_coord': edited}
    out['coord_share'] = round(out['by_route'].get('coord', 0) / len(rows), 2) if rows else None
    # live のとき自動で動かした結果 (shadow では 0)
    acted = [r for r in rows if r.get('acted')]
    out['acted'] = {k: sum(1 for r in acted if r['acted'] == k) for k in ('published', 'replaced', 'same', 'back', 'error')}
    out['acted']['not_replied'] = sum(1 for r in acted if r.get('replied') is False)
    return out
