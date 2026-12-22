# ダッシュボードの「議事録のトピック」: 議事録の担当が書いたトピックのファイル (.scratch/topics/<日付>.md) を会議ごとに並べ、
# 本人が 1 行ずつ CHOICES のボタン (呼び名は choices()。値 topic_choice_labels で替わる) を押す。
# 押した行は窓口に届き (窓口へ送らないボタンを除く)、窓口がタスク・担当の作業・一覧のチケットにする。押していない行は、どの担当にも振らない
import glob
import os
import re
import time

import layers
import coord_common
from coord_common import DASH, file_lock, next_morning, read_json, write_json_atomic

DECISIONS = os.path.join(DASH, 'topic-decisions.json')
# 押すと何が起きるかを名前にしたボタン。呼び名はレイヤーの値 topic_choice_labels で替えられる (choices())
CHOICES = {'raise': '作業にする', 'include': '既存の作業に足す', 'research': '詳細調査', 'bundle': '後でまとめる', 'later': '後で見る',
           'done': '対応済みにする', 'pass': '見送る', 'doing': '自分で進めている', 'not_mine': '自分の作業でない'}
# 自分で進めているはあなたが自分で進めている件、自分の作業でないはあなたの作業でない件。どちらも押した扱いにして窓口へは届けない (待ちでもない)
# (コメントで書いても行は消えないので、ボタンにする)
# 後でまとめるは押すだけ。どうまとめるか・いつ作業にするかは窓口が決めて管理する (本人に名前や時を選ばせない)。窓口は topics routed <id>... --bundle <まとめの名前> --to <先> でまとめた先を残す
# 後で見る (later) は、一覧のチケットの「朝まで下げる」と同じく次の朝 (next_morning) まで押していない行の数から外し、それを過ぎたら押していない行に戻す
# 詳細調査は窓口が担当に調査させ、結果をその行に戻す。結果が戻ると行は押していない行に戻り、読んでからほかのボタンを選ぶ
RESEARCH = os.path.join(DASH, 'topic-research.json')
# 窓口に届けるボタン (TOPIC-<種類>)
NOTIFY = ('raise', 'include', 'research', 'bundle')
# 既存の作業に足すは、窓口に渡し、窓口が足す担当を選んで話を送る
# (選んだ作業の名前を残すだけだと、担当に何も届かない)
# どの行にもコメントを書ける。
# ボタンと一緒に書けばその通知に添え、コメントだけでも窓口に届く (TOPIC-COMMENT)
COMMENTS = os.path.join(DASH, 'topic-comments.json')
# 窓口・担当がトピックの行に書く返事 (topics reply)。本人がコメントした後は、返事か調査した結果が届くまで行を隠す
REPLIES = os.path.join(DASH, 'topic-replies.json')
ITEM = re.compile(r'^(\d+)\.\s+(.+?)\s+—\s+(.+?)\s+/\s+(.+)$')
# 行の id (YYYY-MM-DD#N) は topic-decisions.json などのキーなので変えない。本人・窓口に見せる文では「月/日 のトピック N」、
# コマンドに書くときは「YYYY-MM-DD/N」にする (「#N」はほかの番号の書き方と紛れる)
TOPIC_ID = re.compile(r'(\d{4})-(\d{2})-(\d{2})[#/](\d+)')
def choices():
    """ボタンの呼び名 {ボタン: 呼び名}。CHOICES に値 topic_choice_labels を重ねる (使うときに読む)"""
    return {**CHOICES, **(layers.value('topic_choice_labels') or {})}


def label(topic_id):
    """本人・窓口に見せる呼び方: YYYY-MM-DD#N → 月/日 のトピック N"""
    m = TOPIC_ID.fullmatch(str(topic_id).strip())
    return f'{int(m[2])}/{int(m[3])} のトピック {m[4]}' if m else str(topic_id)


def cli_id(topic_id):
    """コマンドに書く形: 2000-01-02#3 → 2000-01-02/3"""
    m = TOPIC_ID.fullmatch(str(topic_id).strip())
    return f'{m[1]}-{m[2]}-{m[3]}/{m[4]}' if m else str(topic_id)


def canonical_id(text):
    """コマンドで受けた番号 (2000-01-02/3 か前からの 2000-01-02#3) を保存している id に"""
    m = TOPIC_ID.fullmatch(str(text).strip())
    return f'{m[1]}-{m[2]}-{m[3]}#{m[4]}' if m else str(text).strip()


def waiting(row):
    """本人の手を離れて返事・結果を待っている行の理由 (画面では隠す)。返事か更新が届けば None に戻る
    (本人は更新があった行だけを見る)"""
    last_answer = max((str(x.get('at') or '') for x in row.get('replies', []) + row.get('research', [])), default='')
    last_comment = max((str(c.get('at') or '') for c in row.get('comments', [])), default='')
    if last_comment and last_comment > last_answer:
        return '返事待ち'
    d = row.get('decision') or {}
    if d.get('choice') in NOTIFY:
        settled = d.get('choice') != 'research' and d.get('routed')  # 詳細調査は振っただけでは済まず、結果が戻ると押していない行に戻る
        if not settled and not (last_answer and last_answer > str(d.get('at') or '')):
            return '結果待ち'
    return None
ALIASES = re.compile(r'^出どころの会議:\s*(.+)$')
# 行の下に字下げで書く文脈の確認。文脈を考えずに書いた行は、本人に質問返される
# 書く前に 4 つを確認、確認した内容を行に残す。欠けた行は topics check が出し、スレッドの画面にも出る
CONTEXT_LINE = re.compile(r'^\s+文脈:\s*(.+)$')
CONTEXT_PARTS = ('中心', '相手', 'あなた', '前の決定')
CONTEXT_HELP = ('中心 = その会議・やり取りで何を決めに来たか / 相手 = 話した人の今の状態 (誰が何を待っているか) / '
                'あなた = あなたが主担当か・その場にいたか / 前の決定 = 同じ話で前に決まったこと・対応済みか (無ければ「無し」)')
# 本人のコメントのうち、行の書き方を差し戻したもの (質問返し・文脈のずれ・済んだ件)。文脈の確認の効き目を数える。
# 本人の言い回しは値 pushback_pattern で替える (使う時に読む)
DEFAULT_PUSHBACK = r'なぜ|なんで|意味|つまり|対応済み|文脈|分からない|わからない|何の話|[?？]\s*$'


def pushback():
    return re.compile(layers.value('pushback_pattern') or DEFAULT_PUSHBACK)


def parse_context(text):
    """「中心 … / 相手 … / あなた … / 前の決定 …」を {欄: 内容} に。欄の名前の後は「=」「:」か空白"""
    out = {}
    for part in re.split(r'\s+/\s+', text.strip()):
        for name in CONTEXT_PARTS:
            if part.startswith(name):
                body = part[len(name):].lstrip(' =:：')
                if body:
                    out[name] = body
                break
    return out


def topics_dir(config):
    """トピックのファイルのフォルダ。config の topics_dir、無ければ窓口の隣の議事録の担当 (config の intake_steward か、値 intake_steward) の .scratch/topics"""
    if config.get('topics_dir'):
        return os.path.expanduser(config['topics_dir'])
    root = os.path.dirname(str(config.get('coordinator_worktree') or '').rstrip('/'))
    return os.path.join(root, config.get('intake_steward') or layers.value('intake_steward', ''), '.scratch', 'topics')


def parse(text, date):
    """トピックのファイル 1 日分を {date, title, groups: [{name, when, rows}], missing} に。
    行は「<番号>. <話> — <誰> / <出どころ>」。出所が「出どころの会議:」の略名で始まれば、その会議にまとめる。ほかは見出し (## <チャットの呼び名> など) にまとめる"""
    title, aliases, section, groups, missing, skipped = '', {}, '', {}, [], []
    order, last_row = [], None
    chat_label = coord_common.chat_name()  # 出所がこの名前で始まる行は、チャットの見出しにまとめる
    for line in text.splitlines():
        line = line.rstrip()
        if line.startswith('# '):
            title = line[2:].strip()
            continue
        m = ALIASES.match(line)
        if m:
            for part in m.group(1).split(' / '):
                short, _, full = part.partition('=')
                if full:
                    when = re.search(r'\d{1,2}:\d{2}\s*$', full.strip())
                    aliases[short.strip()] = (re.sub(r'\s*\d{1,2}:\d{2}\s*$', '', full.strip()), when.group(0).strip() if when else '')
            continue
        if line.startswith('## '):
            section = line[3:].strip()
            continue
        m = CONTEXT_LINE.match(line)
        if m and last_row is not None:
            last_row['context'] = parse_context(m.group(1).replace('本人', 'あなた'))
            last_row['context_missing'] = [k for k in CONTEXT_PARTS if k not in last_row['context']]
            continue
        m = ITEM.match(line)
        if m and not section.startswith(('出ていない', 'トピックにしなかった')):
            n, say, who, source = m.groups()
            alias = next((a for a in sorted(aliases, key=len, reverse=True) if source.startswith(a)), None)
            chat = not alias and source.startswith(chat_label)
            name, when = aliases[alias] if alias else (chat_label if chat else section or 'そのほか', '')
            where = source[len(alias or (chat_label if chat else '')):].strip()
            # 画面を見るのは本人なので、「本人」は「あなた」と出す
            say, who = (x.replace('本人', 'あなた') for x in (say, who))
            if name not in groups:
                groups[name] = {'name': name, 'when': when, 'rows': []}
                order.append(name)
            last_row = {'id': f'{date}#{n}', 'n': int(n), 'text': say, 'who': who, 'source': where, 'context': {}, 'context_missing': list(CONTEXT_PARTS)}
            groups[name]['rows'].append(last_row)
            continue
        if section.startswith('出ていない') and line.startswith('- '):
            missing.append(line[2:].strip())
        elif section.startswith('トピックにしなかった') and line.startswith('- '):
            skipped.append(line[2:].strip().replace('本人', 'あなた'))  # 議事録の担当が外した話。畳んで読めるようにする (ボタンなし)
    # 会議は始まった時刻の順、チャットなど時刻の無いものは後ろ
    order.sort(key=lambda k: (not groups[k]['when'], groups[k]['when'].zfill(5)))
    return {'date': date, 'title': title, 'groups': [groups[k] for k in order], 'missing': missing, 'skipped': skipped}


def read_days(folder):
    out = []
    for path in sorted(glob.glob(os.path.join(folder, '*.md')), reverse=True):
        date = os.path.splitext(os.path.basename(path))[0]
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            continue
        with open(path, encoding='utf-8') as f:
            day = parse(f.read(), date)
        day['path'] = path
        out.append(day)
    return out


def current(d, now_str):
    """残っている結果を今の読み方にする。過ぎた「後で見る」(later) は押していない (None)"""
    if not d or (d.get('choice') == 'later' and str(d.get('until') or '') <= now_str):
        return None
    return {**d, 'choice': d.get('choice')}


def view(config, decisions_path=None, comments_path=None, research_path=None, replies_path=None):
    """画面に出す形。行ごとに押した結果を付け、押していない行の数を数える。押していない行の無い古い日は出さない。
    返事・結果を待っている行 (waiting) は押していない行に数えず、画面では畳む"""
    decisions_path = decisions_path or DECISIONS
    comments_path = comments_path or COMMENTS
    research_path = research_path or RESEARCH
    replies_path = replies_path or REPLIES
    decided = read_json(decisions_path, {}) or {}
    comments = read_json(comments_path, {}) or {}
    research = read_json(research_path, {}) or {}
    replies = read_json(replies_path, {}) or {}
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    days, undecided = [], 0
    for i, day in enumerate(read_days(topics_dir(config))):
        left = held = 0
        for g in day['groups']:
            for r in g['rows']:
                r['decision'] = current(decided.get(r['id']), now)
                r['comments'] = comments.get(r['id']) or []
                r['research'] = research.get(r['id']) or []
                r['replies'] = replies.get(r['id']) or []
                r['label'] = label(r['id'])
                r['waiting'] = waiting(r)
                left += r['decision'] is None and not r['waiting']
                held += bool(r['waiting'])
        day['undecided'] = left
        day['waiting'] = held
        undecided += left
        if left or i == 0:  # 押していない行の無い古い日は出さない (いちばん新しい日はいつも出す)
            days.append(day)
    return {'days': days, 'undecided': undecided}


def find_row(config, topic_id):
    for day in read_days(topics_dir(config)):
        for g in day['groups']:
            for r in g['rows']:
                if r['id'] == topic_id:
                    return day, g, r
    return None


def decide(config, topic_id, choice, decisions_path=None, extra=None):
    """押した結果を残す。choice が None なら取り消す。返す: (前の結果, 行の (日, 会議, 行))
    extra: 対応済みにする → {'note': 何で済んだか (無くてよい)}。後で見る (later) は次の朝 (next_morning) を until に残す"""
    decisions_path = decisions_path or DECISIONS
    if choice is not None and choice not in CHOICES:
        raise ValueError(f'choice は {", ".join(CHOICES)} のどれか')
    extra = extra or {}
    fields = {}
    if choice == 'later':
        fields['until'] = next_morning(time.localtime())
    elif choice == 'done' and str(extra.get('note') or '').strip():
        fields['note'] = str(extra['note']).strip()[:200]
    found = find_row(config, topic_id)
    if not found:
        raise KeyError(f'トピック {topic_id} が無い')
    with file_lock(decisions_path):
        data = read_json(decisions_path, {}) or {}
        before = data.get(topic_id)
        if choice is None:
            data.pop(topic_id, None)
        else:
            _, g, r = found
            data[topic_id] = {'choice': choice, 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'text': r['text'], 'who': r['who'],
                              'source': f"{g['name']} {r['source']}".strip(), **fields,
                              **({'routed': before['routed']} if before and before.get('routed') and choice == before.get('choice') else {})}
        write_json_atomic(decisions_path, data)
    return before, found


def routed(topic_ids, to, decisions_path=None, bundle=None):
    """窓口が押された行を作業にした先を残す (画面に「作業にした → <先>」などと出る)。
    後でまとめるの行は、窓口がまとめて 1 つの作業にしたときに、一緒に --bundle <まとめの名前> を付けて残す。詳細調査の行は調査している担当を残す"""
    decisions_path = decisions_path or DECISIONS
    ids = [topic_ids] if isinstance(topic_ids, str) else list(topic_ids)
    with file_lock(decisions_path):
        data = read_json(decisions_path, {}) or {}
        wrong = [tid for tid in ids if (data.get(tid) or {}).get('choice') not in NOTIFY]
        if wrong:
            raise KeyError(f"{' '.join(wrong)} は窓口に届くボタン ({' / '.join(choices()[c] for c in NOTIFY)}) が押されていない")
        for tid in ids:
            data[tid]['routed'] = to
            data[tid]['routed_at'] = time.strftime('%Y-%m-%d %H:%M')
            if bundle:
                data[tid]['bundle'] = bundle
        write_json_atomic(decisions_path, data)


def research_result(topic_id, text, by='', decisions_path=None, research_path=None):
    """詳細調査の結果をその行に残し、行を押していない行に戻す (本人が結果を読んでからほかのボタンを選ぶ)"""
    decisions_path = decisions_path or DECISIONS
    research_path = research_path or RESEARCH
    text = str(text or '').strip()
    if not text:
        raise ValueError('結果が空')
    with file_lock(decisions_path):
        data = read_json(decisions_path, {}) or {}
        if (data.get(topic_id) or {}).get('choice') != 'research':
            raise KeyError(f'{topic_id} は「詳細調査」が押されていない')
        data.pop(topic_id)
        write_json_atomic(decisions_path, data)
    with file_lock(research_path):
        rows = read_json(research_path, {}) or {}
        rows.setdefault(topic_id, []).append({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'text': text[:4000], 'by': by})
        write_json_atomic(research_path, rows)


def add_comment(config, topic_id, text, comments_path=None):
    """行にあなたのコメントを足す。返す: 行の (日, 会議, 行)"""
    comments_path = comments_path or COMMENTS
    text = str(text or '').strip()[:2000]
    if not text:
        raise ValueError('コメントが空')
    found = find_row(config, topic_id)
    if not found:
        raise KeyError(f'トピック {topic_id} が無い')
    with file_lock(comments_path):
        data = read_json(comments_path, {}) or {}
        data.setdefault(topic_id, []).append({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'text': text})
        write_json_atomic(comments_path, data)
    return found


def reply(config, topic_id, text, by='', replies_path=None):
    """窓口・担当の返事を行に残す (画面の行に出て、返事待ちで隠れていた行が戻る)。返す: 行の (日, 会議, 行)"""
    replies_path = replies_path or REPLIES
    text = str(text or '').strip()[:4000]
    if not text:
        raise ValueError('返事が空')
    found = find_row(config, topic_id)
    if not found:
        raise KeyError(f'{label(topic_id)} ({cli_id(topic_id)}) が無い')
    with file_lock(replies_path):
        data = read_json(replies_path, {}) or {}
        data.setdefault(topic_id, []).append({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'text': text, 'by': str(by or '').strip()[:60]})
        write_json_atomic(replies_path, data)
    return found


def notice(kind, topic_id, found, coord_py, comment=''):
    """押した行・書いたコメントを窓口へ (件名, 本文)。kind は NOTIFY のどれかか comment"""
    day, g, r = found
    cid = cli_id(topic_id)
    who = layers.value('topic_assignee', '担当')  # 足す先・調査する先の呼び名 (持ち主の呼び方はレイヤーの値)
    head = {'raise': ('TOPIC-RAISE', '「作業にする」を押した'),
            'include': ('TOPIC-INCLUDE', '「既存の作業に足す」を押した。足す担当は窓口が選ぶ' + layers.note('coord_topics_notice_include')),
            'research': ('TOPIC-RESEARCH', '「詳細調査」を押した'),
            'bundle': ('TOPIC-BUNDLE', '「後でまとめる」を押した。どうまとめるか・いつ作業にするかは窓口が決める' + layers.note('coord_topics_notice_bundle')),
            'comment': ('TOPIC-COMMENT', 'コメントを書いた')}[kind]
    todo = {'raise': ('原文を読み、タスク・担当の作業・一覧のチケットのどれかにする。一覧に出すときは 1 行目に出所 (いつ・誰の・どの言葉か) を書く。\n'
                      f'済んだら {coord_py} topics routed {cid} --to "<振った先 (例: チャットの担当)>"'),
            'include': (f'今ある{who}の作業から足す先を選び、その担当に話と出どころ (とコメント) を send で送る。担当は今の作業に足すか別にするかを返す。合う担当がいなければ、本人に聞かずに作業にするとして扱う。\n'
                        f'送ったら {coord_py} topics routed {cid} --to "<足した担当>"'),
            'research': (f'この話に合う{who}に、原文を読んで詳しく調査するよう頼む (何が分かっていて何が決まっていないか、関わる PR・作業・人)。'
                         f'頼んだら {coord_py} topics routed {cid} --to "<調査する担当>"。\n'
                         f'結果が届いたら {coord_py} topics result {cid} --text "<結果の要点>" --by "<担当>" で行に戻す (行は押していない行に戻り、本人が読んで選ぶ)。'
                         + (layers.value('topic_research_format') or '形: 1 行目に「結論: …」を 1 文。続けて見出しごとの短い箇条 (1 行は 1 回で読める長さ、40 字前後が目安)。チケットが多いときは大分類にまとめてから細かく分ける。担当の報告を写さず、本人が読む量に縮めて書く')
                         + layers.note('coord_topics_notice_research')),
            'bundle': ('すぐには作業にしない。ほかの「後でまとめる」のトピックのうち同じ話・同じ担当のものとまとめ、作業にする時を窓口が決める (本人に名前や時を聞かない)。\n'
                       f'まとめて作業にしたら {coord_py} topics routed <id> <id>... --bundle "<まとめの名前>" --to "<振った先>"。まだのトピックは {coord_py} topics list で見る'),
            'comment': ('コメントを読み、指示ならそのとおりにし、質問には答える。答え・したことは '
                        f'{coord_py} topics reply {cid} --text "<返事>" --by "<書いた人>" で行に返す '
                        '(返すまで行は本人の画面から隠れている。長い答えは一覧のチケットにし、行には何を出したかを返す)')}[kind]
    return (f'{head[0]} {label(topic_id)}',
            f"本人が議事録の{label(topic_id)}で{head[1]}。\nコマンドでの番号: {cid}\n出どころ: {day['date']} {g['name']} {r['source']} ({r['who']})\n話: {r['text']}\n"
            + (f"本人のコメント (原文): {comment}\n" if comment else '')
            + f"トピックのファイル: {day['path']}\n{todo}")



def check_rows(day):
    """1 日分のトピックのうち、文脈の確認が欠けた行 [(行の名前, 欠けた欄)]"""
    return [(label(r['id']), r['context_missing']) for g in day['groups'] for r in g['rows'] if r.get('context_missing')]


# 文脈の行を書かせる決まりを入れた時刻 (YYYY-MM-DD HH:MM、値 context_rule_since)。これより前のコメントは、
# 今は文脈のある行に付いていても「文脈ありの行への差し戻し」に数えない (後から文脈を足した行への前の差し戻しを数えると、確認が効いていないように見える)
def context_rule_since():
    return str(layers.value('context_rule_since', '') or '')



def pushback_stats(config, comments_path=None, days=7):
    """日ごとの、トピックの行の数・文脈を確認した行の数・本人の差し戻しのコメントの数 (確認した行 / 確認していない行)。
    文脈の確認が効いたかを、確認した行の差し戻しが減るかで見る"""
    comments = read_json(comments_path or COMMENTS, {}) or {}
    pat, since = pushback(), context_rule_since()
    out = []
    for day in read_days(topics_dir(config))[:days]:
        rows = [r for g in day['groups'] for r in g['rows']]
        with_ctx = {r['id'] for r in rows if not r.get('context_missing')}
        # 取り下げた行 (ファイルから消えた行) への差し戻しも数える (消すと数が減って効いたように見えるため)
        push = [(tid, c) for tid, cs in comments.items() if str(tid).startswith(day['date'] + '#')
                for c in cs or [] if pat.search(str(c.get('text') or ''))]
        out.append({'date': day['date'], 'rows': len(rows), 'with_context': len(with_ctx), 'pushbacks': len(push),
                    'pushbacks_with_context': sum(1 for i, c in push if i in with_ctx and str(c.get('at') or '') >= since),
                    'pushed_rows': len({i for i, _ in push})})
    return out
