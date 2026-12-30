# 担当ごとの本人の決定の記録。窓口が relay で担当へ渡した本人の答えを積み、担当は 1 件ずつ、成果物のどこに入れたかを記録する。
# coord.py (窓口) と coord-decision (担当) と sync_live.py が使う。書き込みは file_lock で重ならないようにする
import difflib
import contextlib, fcntl, json, os, re, subprocess, time
import codehost
import coord_closed
import coord_cut
import coord_lang
import layers
import runtime


def ask_kind():
    """担当が窓口へ答えを待つ質問として送るメッセージの種類の呼び名 (実行環境の言葉。使う時に読む)"""
    return runtime.word('ask_kind')


DECISIONS_FILE = 'decisions.json'
MARK_KINDS = ('in', 'plan', 'later', 'none', 'answered')
CHAT_SOURCE = '窓口のチャット'


def path_in(dash):
    return os.path.join(dash, DECISIONS_FILE)


def read_rows(dash):
    try:
        with open(path_in(dash), encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return []


@contextlib.contextmanager
def editing(dash):
    """作業の記録を読んで書き戻す間、ほかの書き手 (窓口の relay と担当の coord-decision) と重ならないようにする"""
    path = path_in(dash)
    with open(path + '.lock', 'w') as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        rows = read_rows(dash)
        yield rows
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(rows, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


# 選択肢を選ばず、コメントが質問だけの答え。本人の質問の多くは直しの指示 (「この数字は合っているか？」) なので、決定と同じく扱いの記録が要る。
# 質問の答えは、答えた一覧のチケットを出すと自動で「答えた」と記録する (todo add --answers)。記録の付け方を案内するために見分ける
QUESTION_END = re.compile(r'(？|\?|ですか|ますか|のか|っけ|かな)\s*$')
NO_CHOICE = ('', 'コメント')


def is_question_only(answer):
    if any(c not in NO_CHOICE for c in answer.get('choices') or []):
        return False
    # 1 文ずつ見る。「ここを直して。理由は？」のように指示が混ざれば決定として扱う。「<人>にも聞いておいて」は質問でなく指示
    lines = [s.strip() for x in (answer.get('note') or '').splitlines() if x.strip() and not x.lstrip().startswith('>')
             for s in re.split(r'(?<=[。！!])', x) if s.strip()]
    return bool(lines) and all(QUESTION_END.search(x) for x in lines)


def row_id(answer_idx, child):
    return f'd{answer_idx}-{child}'


def operation_mark(answer, now):
    """答えが操作の選択だけ (「入れる」「始めてよい」「マージした」など。言い回しの表の operation_choice。コメント無し) なら
    「形に効かない」の記録、ほかは None。操作の答えは成果物の形に効かないので、渡した時点で付ける"""
    choices = [c for c in (answer.get('choices') or []) if c and c != 'コメント']
    if not choices or str(answer.get('note') or '').strip() or not all(coord_lang.pattern('operation_choice').match(str(c)) for c in choices):
        return None
    return {'kind': 'none', 'reason': f"操作の答え ({' / '.join(choices)}) で、成果物の形に効かない (渡した時点で付けた)", 'by': 'auto', 'at': now}


def askers(dash, refs):
    """質問のメッセージ refs を送った担当 {メッセージの id: 担当の名前}。受付の記録 (events.jsonl の child_ask と child_flag) を 1 回だけ読む"""
    keys, out = {'msg:' + r: r for r in refs if r}, {}
    if not keys:
        return out
    try:
        with open(os.path.join(dash, 'events.jsonl'), encoding='utf-8') as f:
            for line in f:
                if '"child_ask"' not in line and '"child_flag"' not in line:  # 下書きを status で送った担当もいる
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get('key') in keys and r.get('child'):
                    out[keys[r['key']]] = r['child']
    except OSError:
        pass
    return out


def asker_of(item, dash):
    """チケットの元の質問 (reply_to のメッセージ) を送った担当の名前。引けなければ None。
    窓口が下書きをコピーして出したチケットには担当の欄が無く、task のタスクの id しか残らない"""
    ref = str((item or {}).get('reply_to') or '').strip()
    return askers(dash, [ref]).get(ref)


def asked_ids(rows, names, known, items, dash):
    """担当 names の名前で記録されていないが、元の質問をその担当が送った決定の id (タスクの id で記録された物)。
    行ごとに送り主で決める。名前で決めると、同じ名前で記録された、ほかの担当の質問への決定まで扱えてしまう。
    known (窓口の設定にいる担当の名前) で記録された行は、その担当の物なので数えない"""
    refs = {}
    for r in rows:
        if r.get('child') and r['child'] not in known and r['child'] not in names:
            ref = str(((items or {}).get(str(r.get('question_id'))) or {}).get('reply_to') or '').strip()
            if ref:
                refs.setdefault(ref, []).append(r['id'])
    sent = askers(dash, refs)
    return {rid for ref, ids in refs.items() if sent.get(ref) in names for rid in ids}


def add_relayed(dash, answer_idx, answer, title, children, now):
    """relay で担当へ渡した本人の答えを、渡した担当ごとに 1 行積む。同じ答えを同じ担当へ渡し直しても行は増やさない"""
    added = []
    with editing(dash) as rows:
        have = {r['id'] for r in rows}
        for child in children:
            rid = row_id(answer_idx, child)
            if rid in have:
                continue
            rows.append({'id': rid, 'child': child, 'answer_idx': answer_idx, 'question_id': answer.get('question_id'), 'title': title,
                         'choices': answer.get('choices') or [], 'note': answer.get('note') or '', 'answered_at': answer.get('at'),
                         'relayed_at': now, 'mark': operation_mark(answer, now), **({'question_only': True} if is_question_only(answer) else {})})
            added.append(rid)
    return added


CHAT_AT = re.compile(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?')


def chat_row_id(at, child):
    return 'c' + re.sub(r'\D', '', at)[:12] + f'-{child}'


def add_chat_rows(dash, at, quote, children, now):
    """窓口のチャットの本人の発言を、担当ごとの決定の記録に書き写す。同じ分・同じ担当は重ねない"""
    added = []
    with editing(dash) as rows:
        have = {r['id'] for r in rows}
        for child in children:
            rid = chat_row_id(at, child)
            if rid in have:
                continue
            rows.append({'id': rid, 'child': child, 'answer_idx': None, 'question_id': None, 'title': CHAT_SOURCE, 'source': 'chat', 'chat_at': at,
                         'choices': [], 'note': quote, 'answered_at': at, 'relayed_at': now, 'mark': None,
                         **({'question_only': True} if is_question_only({'note': quote}) else {})})
            added.append(rid)
    return added


COORD_RECORD = re.compile(r'(^|/)dashboard/[^/:]+\.jsonl?(:|$)')


# マージで済んだ決定の --in の形: 「#<PR の番号>@<マージの commit>」。ファイルの行に残す文が無く、PR のマージで済む決定
# (共有のブランチに入れる・出す) に使う。別のリポジトリの PR は、そのリポジトリの worktree で付ける
MERGED_PR = re.compile(r'^([\w.-]*)#(\d+)@([0-9a-f]{7,40})$')


def mark_errors(kind, where=None, quote=None, when=None, wait=None, owner_said=None, reason=None, revisit=None):
    """記録の内容が足りているか。足りなければ理由の一覧"""
    if kind == 'plan' and (not revisit or not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', revisit)):
        return [f'{where} は git に入らない場所 (.scratch など) なので「計画に入れた」として受ける。'
                '--revisit "YYYY-MM-DD HH:MM" に、PR か git に入るファイルへ移したかを次に確認する時刻を書く']
    if kind == 'in' and where and MERGED_PR.match(where):
        if not quote or len(quote.strip()) < 6:
            return ['--quote に、そのマージの commit の文 (題か本文) にある決定の一文をそのまま引く']
        return []
    if kind in ('in', 'plan'):
        if not where or not re.search(r':\d+$', where):
            return ['--in には入れた場所を「ファイル:行」か、マージで済んだなら「#<PR の番号>@<マージの commit>」で書く (例 docs/design.md:42・#123@1a2b3c4)']
        if not quote or len(quote.strip()) < 6:
            return [f"--quote に、その場所にある決定の一文をそのまま引く (後で消えていないかを{layers.scripts_word()}が開いて確認する)"]
        if COORD_RECORD.search(where):
            return [f'{where} は窓口の記録で、成果物ではない。決定を入れたコード・設定・文書・PR の「ファイル:行」を書く。'
                    'まだ入れていないなら --later (本人が後にしてよいと言った原文が要る) か、作業を済ませてから付ける'
                    + layers.note('mark_errors_record', ' (窓口の記録を指していると、決定が実行されないまま見えなくなる)')]
        return []
    if kind == 'later':
        errors = []
        if not when or not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}', when):
            errors.append('--later には見直す時刻を "YYYY-MM-DD HH:MM" で書く')
        if not wait:
            errors.append('--wait に何を待つかを書く')
        if not owner_said:
            errors.append(f'--owner-said に、後にしてよいと本人が言った原文を引く。本人の答えに時期が無ければ、{layers.child_word()}の判断で後に回さず {ask_kind()} で本人に聞く')
        return errors
    if kind == 'none':
        if not reason or len(reason.strip()) < 6:
            return ['--none には、成果物の形に効かない理由を書く (例: 日程の了承だけ・「見た」だけ)']
        return []
    return [f'記録の種類は {" / ".join(MARK_KINDS)} のどれか']


MARK_FIELDS = {'in': ('where', 'quote'), 'plan': ('where', 'quote', 'revisit'), 'later': ('when', 'wait', 'owner_said'), 'none': ('reason',)}


def in_git(where, cwd=None):
    """入れた場所が git に残るファイルか (git check-ignore を使う。git はコアの前提)。.scratch と git が無視するファイルは計画のメモとみなす。
    計画のメモを指す記録だけで「入れた」と数えると、決定が成果物に入らないまま止まる"""
    if MERGED_PR.match(where or ''):
        return True  # マージの commit は git に残る
    path = where.rsplit(':', 1)[0]
    if '.scratch' in path.replace('\\', '/').split('/'):
        return False
    # layers.tool_roots() (スキル・フックなど) の下は元から git に入れず、その場所のファイルがそのまま動く成果物。
    # git の外では check-ignore が 128 を返して計画のメモに数えられ、そこへ入れた決定に「入れた」が付けられなくなる
    full = os.path.expanduser(path) if os.path.isabs(os.path.expanduser(path)) or cwd is None else os.path.join(cwd, path)
    if any(os.path.abspath(full).startswith(root + os.sep) for root in layers.tool_roots()):
        return True
    if cwd is None:
        return True
    # 絶対パスは、そのファイルのある場所の git で見る (cwd の git に別のリポジトリのパスを聞くと 128 が返り、git に入るファイルも計画に数えられた)
    if os.path.isabs(os.path.expanduser(path)):
        base = os.path.dirname(os.path.abspath(full))
        while base != os.path.dirname(base) and not os.path.isdir(base):
            base = os.path.dirname(base)
        # git のリポジトリの中でなければ git を呼ばずに返す。別の PC のパスを渡されると、この PC に無いフォルダから上へさかのぼり、
        # 自動でマウントする場所に着いて、裏で動く git がそこを開けずに上限まで止まった
        top = base
        while not os.path.exists(os.path.join(top, '.git')):
            if top == os.path.dirname(top):
                return False
            top = os.path.dirname(top)
        r = subprocess.run(['git', '-C', base, 'check-ignore', '-q', full], capture_output=True)
    else:
        r = subprocess.run(['git', '-C', cwd, 'check-ignore', '-q', path], capture_output=True)
    return r.returncode == 1


def mark_from_args(a, cwd=None, **extra):
    """coord-decision mark (担当) と coord.py decisions mark (窓口) の引数から (記録, 足りないこと) を作る。
    cwd を渡すと、入れた場所が git に残るかも確認する (渡さなければ .scratch の名前だけで見る)"""
    kind = 'in' if a.where else 'later' if a.when else 'none'
    if kind == 'in' and not in_git(a.where, cwd):
        kind = 'plan'
    values = {k: getattr(a, k, None) for k in ('where', 'quote', 'when', 'wait', 'owner_said', 'reason', 'revisit')}
    errors = mark_errors(kind, **values)
    if kind == 'in' and not errors:
        errors = quote_errors(a.where, a.quote, cwd)
    if kind == 'in' and not errors:
        errors = owner_quote_errors(a.where, a.quote, cwd)
    return {'kind': kind, **extra, **{k: values[k] for k in MARK_FIELDS[kind]}}, errors


def remote_refs():
    """入れた場所を引く git のリモートのブランチ [origin/<ブランチ>, ...] (レイヤーの SHARED_BRANCHES。みんなで使うブランチを確認する順に)。
    レイヤーがブランチを決めていなければ origin/HEAD (リモートの既定のブランチ)"""
    names = [b for b in layers.impl_value('SHARED_BRANCHES', ()) if b]
    return [f'origin/{b}' for b in dict.fromkeys(names)] or ['origin/HEAD']


def where_texts(path, cwd):
    """入れた場所のファイルの内容 [ローカル, remote_refs() のブランチ…] のうち読めたもの (ブランチの分は git show で読む。git はコアの前提)。
    このマシンの内容だけを見ると、検証のブランチにだけ入った行 (担当のブランチはマージ済みで、窓口の worktree は古い) を引けない"""
    out = []
    full = os.path.expanduser(path)
    if not os.path.isabs(full) and cwd:
        full = os.path.join(cwd, full)
    try:
        with open(full, encoding='utf-8') as f:
            out.append(f.read())
    except (OSError, UnicodeDecodeError):
        pass
    if not cwd or os.path.isabs(os.path.expanduser(path)):
        return out
    for ref in remote_refs():
        r = subprocess.run(['git', '-C', cwd, 'show', f'{ref}:{path}'], capture_output=True, text=True)
        if r.returncode == 0:
            out.append(r.stdout)
    return out


CANDIDATES, CANDIDATE_CHARS = 3, 160
NOT_CANDIDATE = re.compile(r'(?i)merge\b|[\w-]+-by:|https?://\S+$')  # マージの既定の題・署名の行・URL だけの行


def quote_candidates(quote, texts):
    """引いた文が無かったときに見せる、そのまま引ける行 (引いた文と 2 字の並びが多く重なる順)。本人の言葉の引用のある行は、引いても止まるので出さない"""
    import coord_owner_quotes
    pairs = lambda t: {t[i:i + 2] for i in range(len(t) - 1)}  # noqa: E731
    want = pairs(re.sub(r'\s+', '', quote or ''))
    lines = dict.fromkeys(line.strip() for t in texts for line in t.splitlines())
    ok = [x for x in lines if 8 <= len(x) <= CANDIDATE_CHARS and re.search(r'\w', x) and not NOT_CANDIDATE.match(x)]
    score = {x: len(want & pairs(re.sub(r'\s+', '', x))) / (len(pairs(re.sub(r'\s+', '', x))) or 1) for x in ok}
    near = [x for x in sorted((x for x in ok if score[x]), key=lambda x: -score[x])[:CANDIDATES * 4] if not coord_owner_quotes.hits(x)][:CANDIDATES]
    return '\nそのまま引ける、近い文:\n' + '\n'.join(f'  {x}' for x in near) if near else ''


def merged_errors(where, quote, cwd):
    """「#<PR>@<commit>」を確認する: この worktree の git に commit があり、共有のブランチ (remote_refs) のどれかに入っていて、commit の文に
    その PR の番号があり、--quote の文が commit の文か、題に番号のあるマージで入った PR の commit の文にある (マージの既定の題だけを引くのは不可)。確認できない形は通さない"""
    alias, number, sha = MERGED_PR.match(where).groups()
    if alias:
        return [f'{where} は別のリポジトリ ({alias}) の PR で、この worktree の git では確認できない。そのリポジトリの worktree で、別名を外した形で付ける']
    if not cwd:
        return ['マージの commit を確認する worktree が分からない。 worktree の中で付ける']
    msg = subprocess.run(['git', '-C', cwd, 'log', '-1', '--format=%B', f'{sha}^{{commit}}', '--'], capture_output=True, text=True)
    if msg.returncode != 0:
        return [f'commit {sha} がこの worktree の git に無い (か短すぎて 1 つに決まらない)。git fetch してから付けるか、commit の番号を長く書く']
    pr = codehost.pr_mark() + number
    if not re.search(re.escape(pr) + r'(?!\d)', msg.stdout):
        return [f'commit {sha} の文に PR {pr} が無い。その PR のマージの commit を書く']
    refs = [r for r in remote_refs() if subprocess.run(['git', '-C', cwd, 'rev-parse', '--verify', '-q', r], capture_output=True).returncode == 0]
    if not refs:
        return [f'共有のブランチ ({"・".join(remote_refs())}) がローカルの git に無い。git fetch してから付ける']
    if not any(subprocess.run(['git', '-C', cwd, 'merge-base', '--is-ancestor', sha, ref], capture_output=True).returncode == 0 for ref in refs):
        return [f'commit {sha} は {"・".join(refs)} に入っていない (まだマージされていない)。マージを確認してから付ける']
    squash = lambda t: re.sub(r'\s+', '', t)  # noqa: E731
    texts = [msg.stdout]
    if re.search(re.escape(pr) + r'(?!\d)', msg.stdout.split('\n', 1)[0]):  # まとめて入れた PR のマージの commit には PR の題が無いので、その PR の commit の文も読む
        own = subprocess.run(['git', '-C', cwd, 'log', '--no-merges', '-z', '--format=%B', f'{sha}^1..{sha}^2', '--'], capture_output=True, text=True)
        texts += own.stdout.split('\0') if own.returncode == 0 else []
    if not any(squash(quote) in squash(t) for t in texts):
        return [f'--quote の文が、commit {sha} の文にも、そのマージで入った PR の commit の文にも無い。どれかの題か本文にある一文をそのまま引く' + quote_candidates(quote, texts)]
    if re.match(r'(?i)merge\b', quote.strip()) or re.fullmatch(r'\(?' + re.escape(pr) + r'\)?', quote.strip()):
        return ['--quote にマージの既定の題や PR の番号だけを引かない。何を決めたかが分かる一文を引く']
    return []


def owner_quote_errors(where, quote, cwd):
    """入れた場所 (ファイルの指した行と --quote の文、マージで済んだなら commit の文) に本人の言葉の原文の引用があれば止める。
    本人の原文は作業の材料にとどめ、リポジトリに写さない。ファイルのほかの行 (前からある文) は見ない"""
    import coord_owner_quotes
    texts = [str(quote or '')]
    m = MERGED_PR.match(where or '')
    if m and cwd:
        msg = subprocess.run(['git', '-C', cwd, 'log', '-1', '--format=%B', f'{m.group(3)}^{{commit}}', '--'], capture_output=True, text=True)
        texts.append(msg.stdout if msg.returncode == 0 else '')
    line = re.search(r':(\d+)$', where or '')
    if line and not m:
        got = where_texts(where[:line.start()], cwd)
        rows = got[0].splitlines() if got else []
        n = int(line.group(1))
        texts.append(rows[n - 1] if 0 < n <= len(rows) else '')
    found = [h for t in texts for h in coord_owner_quotes.hits(t)]
    if not found:
        return []
    return [f'{where} に本人の言葉の原文の引用がある: {found[0][:120]}。本人の原文は PR・commit・コード・リポジトリの文書に写さない。'
            '決定の番号 と、言い換えた内容の要約 (例: 本番の後に配ると決まった) に書き直してから付ける']


def quote_errors(where, quote, cwd):
    """--quote がその場所のファイルに本当にあるか。ファイルに無い文を引いて記録させない"""
    if MERGED_PR.match(where or ''):
        return merged_errors(where, quote, cwd)
    path = re.sub(r':\d+$', '', where or '')
    texts = where_texts(path, cwd)
    if not texts:
        return [f'{path} を読めなかった (ローカルにも {"・".join(remote_refs())} にも無い)。ファイルの場所を直すか、絶対パスで書く']
    squash = lambda t: re.sub(r'\s+', '', t)
    if not any(squash(quote) in squash(text) for text in texts):
        return [f'--quote の文が {path} に無い。そのファイルにある決定の一文をそのまま引く。'
                'コードに残す文が無い決定 (入れる時期だけの決定など) は --none "<理由>" で付ける' + quote_candidates(quote, texts)]
    return []


# 決定ごとに、その決定に結んだ作業の報告の最後の 1 行を並べる (担当が決定の記録だけを見て、済んだ作業を「まだ」と報告したことがあった)
# 結ぶ語は、決定の id・答えの番号 (d<番号>)・チケットの id・チケットに結んだタスクの id (task・ledger_row)
REPORT_SHOWN = 160


def read_reports(dash):
    """作業の報告 [(担当, 時刻, 文)] (dashboard/reports/<担当>.jsonl)。古い順"""
    out = []
    folder = os.path.join(dash, 'reports')
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return out
    for name in names:
        if not name.endswith('.jsonl'):
            continue
        with open(os.path.join(folder, name), encoding='utf-8') as f:
            for line in f:
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                out.append((name[:-6], str(x.get('at') or ''), str(x.get('text') or '')))
    out.sort(key=lambda r: r[1])
    return out


def read_items(dash):
    """一覧の記録のチケット {id: チケット} (開いた・閉じた・待ち・下書き・保留)"""
    try:
        state = coord_closed.load(os.path.join(dash, 'state.json'))
    except (OSError, ValueError):
        return {}
    items = {str(t.get('id')): dict(t) for k in ITEM_LISTS for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')}
    # 作業の記録で、進める人が本人のチケットになっているタスク (mover が owner:<チケット>) を、そのチケットに結ぶ
    for section in list((state.get('ledger') or {}).values()) + [state.get('ledger_done') or []]:
        for r in section if isinstance(section, list) else []:
            m = r.get('mover') if isinstance(r, dict) else None
            if isinstance(m, dict) and m.get('kind') == 'owner' and str(m.get('name')) in items:
                items[str(m['name'])].setdefault('_ledger_ids', []).append(r.get('id'))
    return items


def row_keys(row, items):
    """決定に結ぶ語。チケットの task の欄は担当の名前なので使わない (担当の報告のどれにでも当たる)"""
    item = items.get(str(row.get('question_id') or '')) or {}
    keys = {row.get('id'), row.get('question_id'), item.get('ledger_row'), *(item.get('_ledger_ids') or [])}
    if row.get('answer_idx') is not None:
        keys.add(f"d{row['answer_idx']}")
    return {str(k) for k in keys if k and len(str(k)) >= 4}


def last_report(row, reports, items):
    """その決定に結んだ作業の報告の最後の 1 つ (担当, 時刻, 文)。無ければ None。決定を渡した担当の報告だけを見る (渡していない答えは全部の担当)"""
    keys = row_keys(row, items)
    for child, at, text in reversed(reports):
        if row.get('child') and child != row['child']:
            continue
        if any(re.search(r'(?<![\w-])' + re.escape(k) + r'(?![\w-])', text) for k in keys):
            return child, at, text
    return None


def report_line(row, reports, items):
    hit = last_report(row, reports, items) if reports is not None else None
    if not hit:
        return None
    child, at, text = hit
    one_line = ' '.join(text.split())
    return f"    作業の報告 ({child} {at[_MD_HM]}): {one_line[:REPORT_SHOWN]}"


LINE_CHARS = 200  # 一覧の 1 行に出す本人の答えの字数
FIND_CHARS = 300  # 検索の 1 件に出す字数


def show_id(r):
    """全文を読むコマンドに書く短い id。チャットの発言の決定は答えの番号を持たないので、id の全部"""
    n = r.get('answer_idx')
    return str(r.get('id')) if n is None else f'd{n}'


def child_how(r):
    """担当が全文を読むコマンド"""
    return f'coord-decision find {show_id(r)}'


def coord_how(r):
    """窓口が全文を読むコマンド"""
    return coord_cut.item_how(show_id(r))


def said_text(r):
    """本人の答えの全文 (選択と文)"""
    return ' / '.join(x for x in (' / '.join(r.get('choices') or []), str(r.get('note') or '').strip()) if x)


def row_line(r, how=child_how):
    """一覧の 1 行。長い答えは切り、残りの字数と全文を読むコマンド how(r) を付ける"""
    return f"{r['id']} [{r.get('answered_at') or ''}] {r.get('title') or r.get('question_id')}: {coord_cut.cut(said_text(r), LINE_CHARS, how(r))}"


def full_text(r):
    """1 件を開く表示。長さに関係なく、本人の答えの全文を改行のまま出す"""
    head = f"{str(r.get('answered_at') or '')[:16]} {r.get('id')} 「{r.get('title') or r.get('question_id') or ''}」 本人:"
    picked = [c for c in r.get('choices') or [] if c != 'コメント']
    return '\n'.join([head] + ([f"  選択: {' / '.join(picked)}"] if picked else []) + [f'  > {x}' for x in str(r.get('note') or '').strip().splitlines()])


def text_before_mark(row, mark):
    """「入れた」と記録する前に出す全文。一覧では切れる長さの答えのときだけ返す (止めない)。
    切れた所までを読んで、続きの指摘を落としたまま記録した担当がいた"""
    if not row or (mark or {}).get('kind') not in ('in', 'plan') or coord_cut.cut(said_text(row), LINE_CHARS, child_how(row)) == ' '.join(said_text(row).split()):
        return None
    return f'この決定の全文 ({len(said_text(row))} 字。一覧では途中で切れる)。どの指摘も入れたかを、ここで突き合わせる:\n{full_text(row)}'


def find_rows(rows, key):
    """id・答えの番号 (d<番号>)・チケットの id のどれかが key と同じ答え (新しい順。同じ答えは 1 件)"""
    out = {}
    for r in rows:
        if str(key) in (str(r.get('id')), show_id(r), str(r.get('question_id'))):
            out.setdefault(r['id'] if r.get('answer_idx') is None else r['answer_idx'], r)
    return sorted(out.values(), key=lambda r: str(r.get('answered_at') or ''), reverse=True)


def list_lines(rows, names, show_all, reports=None, items=None, how=child_how):
    """担当ごとの突き合わせの 1 行と、まだ記録の無い (show_all なら全部の) 決定の行"""
    out = []
    for name in names:
        out.append(summary(rows, name).replace('本人の決定', f'{name}: 本人の決定'))
        for r in rows:
            if r['child'] == name and (show_all or not r.get('mark')):
                out.append(f"  {(r.get('mark') or {}).get('kind') or '記録なし':6} {row_line(r, how)}")
                rep = report_line(r, reports, items or {}) if show_all else None
                if rep:
                    out.append(rep)
    return out


def near_ids(rows, rid, mine, asked=()):
    """決定の記録に無い id (番号だけ・担当の名前の違い) に近い、担当 mine の決定と、その担当が質問を送った決定 asked の id"""
    number = re.match(r'd\d+(?!\d)', str(rid).strip())
    ids = [r['id'] for r in rows if r.get('child') in mine or r['id'] in asked]
    return ([i for i in ids if re.match(re.escape(number.group(0)) + r'(?!\d)', i)] if number
            else difflib.get_close_matches(str(rid), ids, n=CANDIDATES, cutoff=0.8))[:CANDIDATES]


def set_mark(dash, rid, child, mark, now, asked=()):
    """決定に記録を付ける。付けられるのは担当 child の名前で記録された物と、その担当が質問を送った物 (asked = asked_ids の id)"""
    with editing(dash) as rows:
        row = next((r for r in rows if r['id'] == rid), None)
        # 同じセッションを 2 つの担当の名前で持つことがある。その担当の名前ならどれでもよい
        mine = {child} if isinstance(child, str) else set(child or ())
        other = row is not None and mine and row['child'] not in mine and rid not in asked
        if row is None or other:
            near = near_ids(rows, rid, mine or {r['child'] for r in rows}, asked)
            raise KeyError((f'{rid} は {row["child"]} の決定 (記録できるのは自分の決定だけ)' if other else f'{rid} は決定の記録に無い')
                           + (f'。近い id: {"・".join(near)}。この id で流し直す' if near else '。自分の決定の id は coord-decision list --all で見る'))
        row['mark'] = dict(mark, at=now)
    return row


def mark_answered(dash, ids, item_id, now):
    """答えるチケットを一覧に出したとき、その質問を「答えた」と記録する"""
    with editing(dash) as rows:
        for r in rows:
            if r['id'] in ids and not r.get('mark'):
                r['mark'] = {'kind': 'answered', 'item': item_id, 'at': now}


def summary(rows, child):
    mine = [r for r in rows if r['child'] == child]
    kinds = {k: sum(1 for r in mine if (r.get('mark') or {}).get('kind') == k) for k in MARK_KINDS}
    checked = layers.value('decisions_checked_word', '確認した')  # 決定の記録 (decisions.json) と突き合わせたことの言い方
    return (f"本人の決定 {len(mine)} 件を決定の記録で{checked}: 入れた場所あり {kinds['in']}・計画に入れただけ {kinds['plan']}・後にする {kinds['later']}・"
            f"形に効かない {kinds['none']}・質問に答えた {kinds['answered']}・記録なし {len(mine) - sum(kinds.values())}")


def due_plans(rows, now_str):
    """計画のメモに入れただけで、確認する時刻を過ぎた決定"""
    return [r for r in rows if (r.get('mark') or {}).get('kind') == 'plan' and (r['mark'].get('revisit') or '') <= now_str]


def plans_left(rows, children, state):
    """children に渡した決定のうち、計画に入れただけ (plan) で、決定の id を書いた開いたタスクも無いもの。
    plan は担当の worktree の計画にしか無いので、担当を閉じると作られないまま消える"""
    texts = [f"{r.get('id')} {r.get('what') or ''} {r.get('from') or ''} {r.get('needs') or ''}"
             for rows_ in (state.get('ledger') or {}).values() if isinstance(rows_, list) for r in rows_ if isinstance(r, dict)]
    return [r for r in rows if r.get('child') in children and (r.get('mark') or {}).get('kind') == 'plan'
            and not any(re.search(held_by(r['id']), t) for t in texts)]


def held_by(decision_id):
    """タスクの文に決定が書いてあるかを見る正規表現。長い id (d7-<担当>) と、短い id (d7。後ろに数字・英字・「-」が続かない。d7-<別の担当> は別の決定) の両方を数える。
    タスクは短い id で書くことが多く、長い id だけで探すと持たれている決定を「持たれていない」と取り違える"""
    long_ = rf'(?<![\w-]){re.escape(decision_id)}(?![\w-])'
    m = re.match(r'(d\d+)-', str(decision_id))
    return long_ if not m else rf'{long_}|(?<![\w-]){m.group(1)}(?![\w-])'


def due_later(rows, now_str):
    return [r for r in rows if (r.get('mark') or {}).get('kind') == 'later' and (r['mark'].get('when') or '') <= now_str]


def relay_footer(answer_idx, child):
    """relay で担当へ渡す文の末尾。記録の付け方は取り決めに書かず、決定が届いたその場で伝える"""
    rid = row_id(answer_idx, child)
    return (f'\n\n【本人の決定の記録: {rid}】成果物 (設計書・コード・手順書) に入れたら '
            f'{layers.skill_path("scripts", "coord-decision")} mark {rid} --in <ファイル:行> --quote "<入れた一文>"。'
            '.scratch の計画のメモに書いただけなら「計画に入れた」になり、--revisit "<PR か git のファイルへ移したかを確認する時刻>" も要る。'
            f'形に効かない答えなら --none "<理由>"。本人が時期を言っていないのに後に回すなら、記録でなく {ask_kind()} で本人に聞く。'
            '記録の無い決定が残ると、窓口は設計・PR の承認を一覧に出せない')


def _hits(rows, words):
    """語を全部含む答えを新しい順に [[同じ答えの行]]。1 つの答えを何人もの担当へ渡すと担当ごとに行ができるので、答えの番号で 1 つにまとめる"""
    words = [w.lower() for w in (words or []) if w.strip()]
    hits = {}
    for r in rows:
        text = ' '.join(str(r.get(k) or '') for k in ('title', 'note', 'question_id')) + ' ' + ' '.join(r.get('choices') or [])
        n = r.get('answer_idx')
        ids = {str(r.get('id')).lower(), str(n), f'd{n}'}  # 番号は全部が同じ時だけ。id には担当の名前があり、部分で比べるとその担当の決定が全部当たる
        if words and all(w in ids or w in text.lower() for w in words):
            hits.setdefault(r['id'] if r.get('answer_idx') is None else r['answer_idx'], []).append(r)
    return sorted(hits.values(), key=lambda g: str(g[0].get('answered_at') or ''), reverse=True)


def search(rows, words, limit=10, reports=None, items=None, rest=False, chars=FIND_CHARS, how=child_how):
    """本人の過去の答え (全部の担当) から、語を全部含むものを新しい順に。担当が窓口に聞く前に、本人が前に決めたことを自分で引くため
    (窓口が返す担当の質問の多くは、前の本人の答え・決定を引けば済む)。rest なら、出さなかった件数の行も付ける。
    番号で引いた答えと、当たりが 1 件だけの答えは全文を出す。並べるときは chars 字で切り、残りの字数と全文を読むコマンドを付ける"""
    out = []
    found = _hits(rows, words)
    keys = {str(w).lower() for w in words or []}
    for same in found[:limit]:
        r = same[0]
        said = said_text({**r, 'choices': [c for c in r.get('choices') or [] if c != 'コメント']})
        whole = rest and (len(found) == 1 or keys & {str(x.get('id')).lower() for x in same} | keys & {show_id(r).lower(), str(r.get('answer_idx'))})
        said = '\n' + '\n'.join(f'  > {x}' for x in said.splitlines()) if whole and '\n' in said else said if whole else coord_cut.cut(said, chars, how(r))
        more = f' (ほか {len(same) - 1} 人の担当にも渡した)' if len(same) > 1 else ''
        out.append(f"{str(r.get('answered_at') or '')[:16]} {r.get('id')}{more} 「{str(r.get('title') or '')[:60]}」 本人: {said}")
        out += list(dict.fromkeys(x for x in (report_line(r, reports, items or {}) for r in same) if x))
    if rest and len(found) > limit:
        out.append(f'(ほか {len(found) - limit} 件。語を足して絞るか、--limit で増やす)')
    return out


def search_each(rows, words, limit=10):
    """語を全部含む答えが無いときの、1 語ずつの検索。語ごとの件数と、当たった語の多い順 (同じなら新しい順) の題だけ。
    1 語ずつの答えを全文で並べると、同じ答えが語の数だけ出て、当てはまらない答えの長い文を読むことになる"""
    counts, hits = [], {}
    for w in dict.fromkeys(w for w in words if w.strip()):
        found = _hits(rows, [w])
        counts.append(f'「{w}」{len(found)} 件')
        for same in found:
            hits.setdefault(same[0]['id'], (same[0], []))[1].append(w)
    if not hits:
        return []
    ranked = sorted(sorted(hits.values(), key=lambda h: str(h[0].get('answered_at') or ''), reverse=True), key=lambda h: -len(h[1]))
    out = ['1 語ずつの件数: ' + '・'.join(counts)]
    out += [f"{str(r.get('answered_at') or '')[:16]} {r['id']} 「{str(r.get('title') or '')[:60]}」 ({'・'.join(ws)})" for r, ws in ranked[:limit]]
    if len(ranked) > limit:
        out.append(f'(ほか {len(ranked) - limit} 件)')
    return out


def done_report_for_none(row, reports, items):
    """「形に効かない」を付けようとした決定に、「<その決定に結ぶ id> 済み」と書いた作業の報告があればその報告 (付けさせずに --in で記録させる)。無ければ None。
    結ぶ id (row_keys: 決定の id・d<番号>・チケットとタスクの id) の直後の「済み」だけを数える
    (報告のどこかの「確認済み」「取り込み済み」には当てない)"""
    hit = last_report(row, reports, items)
    if not hit:
        return None
    done = coord_lang.pattern('done_word').pattern
    keys = '|'.join(re.escape(k) for k in sorted(row_keys(row, items), key=len, reverse=True))
    return hit if keys and re.search(rf'(?<![A-Za-z0-9_-])(?:{keys})(?![A-Za-z0-9_-])\s*(?:[:：]\s*|は\s*)?(?:{done})', hit[2]) else None


ITEM_LISTS = ('todo', 'questions', 'todo_waiting', 'todo_drafts', 'held')


def answer_rows(dash, rows):
    """担当へ渡していない本人の答え (窓口が持つチケットへの答えなど) を、探すための行の形にする。題は一覧の記録 (state.json) から引く。
    決定の記録は担当へ渡した答えだけを積むので、窓口のチケットへの答え (例: 作業の許可を聞くチケットへの答え) が find に出なかった"""
    def load(name, default):
        try:
            return coord_closed.load(os.path.join(dash, name))
        except (OSError, ValueError):
            return default
    answers = load('answers.json', [])
    answers = answers.get('answers', []) if isinstance(answers, dict) else answers
    state = load('state.json', {}) or {}
    titles = {str(t.get('id')): t.get('title') for k in ITEM_LISTS for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')}
    have = {r.get('answer_idx') for r in rows if r.get('answer_idx') is not None}
    out = []
    for idx, x in enumerate(answers):
        if idx in have or not isinstance(x, dict):
            continue
        q = str(x.get('question_id') or '')
        out.append({'id': f'a{idx}', 'child': None, 'answer_idx': idx, 'question_id': q, 'title': titles.get(q) or q,
                    'choices': x.get('choices') or [], 'note': x.get('note') or '', 'answered_at': x.get('at')})
    return out


UNMARKED_REMIND_AFTER_S = 24 * 3600
UNMARKED_REMIND_EVERY_S = 12 * 3600
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分


def unmarked_reminders(rows, active, now_s, reminded):
    """今いる担当ごとに、渡してから 24 時間を過ぎても記録の無い決定 (同じ決定は 12 時間に 1 度まで)。{担当: [行]}
    定期チェックが監査役に件数を見せるだけでは担当に届かず、記録の無い決定が残り続ける"""
    out = {}
    for r in rows or []:
        if r.get('mark') or r.get('child') not in active or not r.get('relayed_at'):
            continue
        try:
            at = time.mktime(time.strptime(str(r['relayed_at'])[:19], '%Y-%m-%d %H:%M:%S'))
        except ValueError:
            continue
        if now_s - at < UNMARKED_REMIND_AFTER_S or now_s - float(reminded.get(r['id']) or 0) < UNMARKED_REMIND_EVERY_S:
            continue
        out.setdefault(r['child'], []).append(r)
    return out


def unmarked_reminder_text(rows):
    lines = [f"- {r['id']} ({str(r.get('answered_at'))[_MD_HM]}) {str(r.get('title') or '')[:60]}: {coord_cut.cut(said_text(r), 120, child_how(r))}" for r in rows]
    return ('本人の決定のうち、渡してから 24 時間を過ぎても記録の無いものがある。記録が無いと、窓口はあなたの設計・PR の承認を一覧に出せない:\n'
            + '\n'.join(lines)
            + f'\n成果物に入れたら {layers.skill_path("scripts", "coord-decision")} mark <id> --in <ファイル:行> --quote "<入れた一文>"、'
              '形に効かない答えなら --none "<理由>"、計画のメモに書いただけなら --revisit "<確認する時刻>" も付ける')
