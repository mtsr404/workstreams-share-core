"""本人が決めていないのに「作らない・直さない・やめる」で終わらせない。

チケットを閉じる・タスクを済みにする・取り下げるときに、次のどれかを求める。文の言い回しでなく、書いた物が実在するかを見る。
- replaced: 置き換えた先 (開いているチケットかタスク)
- merged:   先に入った PR
- owner:    本人がやめると言った原文と、残る困りごと
- decided:  ほかのチケットへの本人の答えで決まった。選択肢の答えか、やめるという発言だけ
- unasked:  本人がまだ何も書いていない、おすすめが「今のまま」のチケット。残る困りごとを書けば、聞かずに決めてよい
- returned: 一覧に出す前に、窓口が担当へ返事をした下書き
- step:     担当が分けた作業をやめた。分け方を変えただけの物が多いので、止めずに記録し、窓口が分ける
- unclear:  済みの証拠に、作った物も渡した物も読めないタスク。確認しただけの済みも多いので、止めずに記録し、窓口が分ける
どれも無ければ閉じない。owner と unasked は LOG に残し、1 日 1 回の 1 枚に並べる。
原文の判定が外れたときは、閉じずに本人へ聞く側に倒れる"""
import json
import os
import re
import time

import coord_common

LOG = 'not-built.jsonl'
# 本人がやめると言った語。質問・作り直しの頼みが一緒にあれば、やめるとは読まない
STOP = re.compile(r'(や|止)め(ろ|て(?!る|い)|よう|とけ|とこう|ます|るわ|る[。!！]?$)|(いら|要ら)(ない|ね[えぇー]|ん)|不要|(やら|作ら|直さ|対応し|し)なくて(いい|良い|よい)|'
                  r'必要(は)?(ない|無い)|(それ|これ|今のまま|そのまま)で(いい|良い|よい)|スルー|取り下げ(て|ろ)|(追加し|足そう|作ろう)(よう)?とするな')
KEEP_GOING = re.compile(r'[?？]|直し(て|ろ)|(て|で)(出し|作り|書き|やり)直|(出し|作り|書き|やり)直(せ|し)|別の案|案が欲し|の(方|ほう)(が|で)|代わりに|じゃなくて|ではなく|(だ|る|い|ん|う)(が|けど|けれど)[、,\s]|んけど|欲し|ほし|ただし|ついで|やめてくれ')
STOP_CHARS = 40  # 長い発言には、ほかの指示が一緒に入っている。やめるとは読まず、本人に聞く
NOT_STOP = re.compile(r'(や|止)めない|(や|止)めるな')
# 「今のまま」の選択肢。おすすめがこれのときだけ、聞かずに決めてよい
AS_IS = re.compile(r'^(今のまま|このまま|そのまま|変えない|作らない|直さない|足さない|しない|やらない|見送る)')
RECOMMENDED = re.compile(r'[(（](おすすめ|推奨|推し)[)）]')
# 閉じる理由の側の「作らない」。証拠に実物があっても、これがあれば本人の答えを見る
NOT_BUILT = re.compile(r'(作ら|直さ|対応し|実装し|変え|足さ)(ない|ず)(?!と|よう)|何も(作|し)|見送|取りやめ|やめた|不要と|やらない')


def says_stop(text):
    """本人の発言の全体が、やめるという意味か。一部を抜いた引用でなく、発言の全文を渡す"""
    text = str(text or '').strip()
    return len(_squash(text)) <= STOP_CHARS and bool(STOP.search(text)) and not KEEP_GOING.search(text) and not NOT_STOP.search(text)


def _squash(text):
    return re.sub(r'\s+', '', str(text or ''))


def owner_words(answers, words):
    """本人の発言 [(時刻, チケットの id か空, 全文, 出典)]"""
    out = [(str(a.get('at') or ''), str(a.get('question_id') or ''), str(a.get('note') or ''), f'answers[{i}]')
           for i, a in enumerate(answers) if isinstance(a, dict) and str(a.get('note') or '').strip()]
    return out + [(str(w.get('at') or ''), str(w.get('item') or ''), str(w.get('text') or ''), str(w.get('id'))) for w in words if not w.get('item')]


def find_quote(quote, answers, words, ids, since=''):
    """引用した原文のある発言を探す。(出典, 使えない理由) のどちらかが None。ids (チケットかタスク) への答えか、その id を書いた発言だけを見る。
    別の件への「いらない」を引いて閉じないため"""
    want = _squash(quote)
    if len(want) < 2:
        return None, '本人の原文を書く'
    hits = [w for w in owner_words(answers, words) if want in _squash(w[2]) and w[0] >= since and (w[1] in ids or any(i in w[2] for i in ids))]
    if not hits:
        return None, f'「{quote}」は、この件への本人の答えにも、この件の id を書いたチャットにも無い'
    good = [w for w in hits if says_stop(w[2])]
    if not good:
        return None, f'「{quote}」は、発言の全体を読むと、やめるという答えではない'
    return max(good)[3], None


def latest_choice(item_id, answers):
    """チケットへの最後の答えが選択肢か。同じ秒に 2 つ届いたら、後に記録した方を最後とする"""
    mine = [(str(a.get('at') or ''), i, a) for i, a in enumerate(answers) if isinstance(a, dict) and a.get('question_id') == item_id]
    return bool(mine) and coord_common.is_decided_answer(max(mine, key=lambda x: x[:2])[2])


def commented(item_id, answers):
    return any(a.get('question_id') == item_id for a in answers if isinstance(a, dict))


def recommends_as_is(item):
    """おすすめの選択肢が「今のまま」か。おすすめの無いチケットは当たらない"""
    labels = [str(o.get('label') or '') for o in item.get('options') or [] if isinstance(o, dict)]
    picked = [x for x in labels if RECOMMENDED.search(x)] or [x for x in labels if x and x == str(item.get('recommend') or '')]
    return len(picked) == 1 and bool(AS_IS.search(picked[0]))


def open_ids(state):
    """開いているチケットとタスク {id: 担当}"""
    out = {str(t.get('id')): str(t.get('child') or '') for k in ('todo', coord_common.TODO_WAITING, 'todo_drafts') for t in state.get(k) or [] if isinstance(t, dict)}
    for rows in (state.get('ledger') or {}).values():
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict):
                out[str(r.get('id'))] = str((r.get('mover') or {}).get('name') or '')
    return out


def ways(opts, self_id, state, answers, words, pr, item=None, ids=()):
    """書いた閉じ方を確かめる。(閉じ方の記録, 通らない理由の list)。何も書いていなければ (None, [])"""
    given = {k: str(v).strip() for k, v in opts.items() if v and str(v).strip()}
    named = [k for k in ('replaced', 'merged', 'owner', 'decided', 'unasked', 'returned') if k in given]
    if not named:
        return None, []
    if len(named) > 1:
        return None, ['閉じ方は 1 つだけ書く: ' + '・'.join(named)]
    how, value, left = named[0], given[named[0]], given.get('left', '')
    errors, record = [], {'how': how, 'by': value}
    if how == 'replaced':
        if value == self_id or value not in open_ids(state):
            errors.append(f'{value} は、開いているチケットにもタスクにも無い')
    elif how == 'merged':
        if (pr(value) or {}).get('state') != 'merged':
            errors.append(f'{value} は入っていない')
    elif how == 'decided':
        m = ANSWER_AT.match(value)
        a = answers[int(m.group(1))] if m and int(m.group(1)) < len(answers) else None
        if not a or not (coord_common.is_decided_answer(a) or says_stop(a.get('note'))):
            errors.append(f'{value} は、本人が選択肢で決めた答えでも、やめると言った答えでもない (answers[<番号>] で書く)')
    elif how == 'returned':
        if item is None or item.get('published_at'):
            errors.append('一覧に出したチケットは、担当へ返事をしただけでは閉じない')
    else:
        if len(left) < 6:
            errors.append('やめると残る困りごとを --left に書く (無ければ、無いと言える理由)')
        if how == 'owner':
            shown = str((item or {}).get('published_at') or '')
            record['source'], why = find_quote(value, answers, words, {self_id, *ids}, shown)
            errors += [why] if why else []
        elif item is None or commented(self_id, answers) or not recommends_as_is(item):
            errors.append('聞かずに決めてよいのは、本人がまだ何も書いていない、おすすめが「今のまま」のチケットだけ')
        record['left'] = left
    return (None, errors) if errors else (record, [])


def log(dash, **row):
    with open(os.path.join(dash, LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), **row}, ensure_ascii=False) + '\n')


def stop_draft(item, why, now):
    """「やめるか」を本人に聞く下書き。元のチケットは、これを出すまで一覧に残る"""
    return {'id': f"stop-{item['id']}", 'kind': 'question', 'child': item.get('child') or '', 'task': item.get('task'), 'closes': [item['id']],
            'title': f"やめるか: {str(item.get('title') or item.get('what') or '')[:60]}", 'decide': 'この件を、作らずに終えてよいか',
            'why': f'やめたい理由 (担当か窓口の読み): {str(why)[:300]}\nやめると残る困りごと: <ここに書く>',
            'options': [{'label': 'やめる', 'description': '作らずに終える。残る困りごとは、そのまま残る'}, {'label': '続ける', 'description': '元のチケットを書き直して、もう一度聞く'}],
            'created_at': now}


FLAGS = {'replaced_by': 'replaced', 'merged_pr': 'merged', 'owner_said': 'owner', 'decided_by': 'decided', 'unasked': 'unasked', 'returned': 'returned', 'left': 'left'}


def options(a):
    return {v: getattr(a, k, None) for k, v in FLAGS.items()}


def add_flags(parser):
    parser.add_argument('--replaced-by', metavar='<id>', help='置き換えた先の、開いているチケットかタスク')
    parser.add_argument('--merged-pr', metavar='<PR>', help='先に入って、この件を要らなくした PR')
    parser.add_argument('--owner-said', metavar='<原文>', help='本人がやめると言った原文。この件への答えか、この件の id を書いた発言だけ')
    parser.add_argument('--decided-by', metavar='answers[<番号>]', help='ほかのチケットへの本人の答えで決まったとき、その答え')
    parser.add_argument('--left', metavar='<困りごと>', help='やめると残る困りごと (--owner-said・--unasked のとき必ず)')


HOW = ('  置き換えた・重複・出し直す → --replaced-by <開いているチケットかタスクの id>\n'
       '  PR が先に入って要らなくなった → --merged-pr <PR>\n'
       '  ほかのチケットへの本人の答えで決まった → --decided-by "answers[<番号>]"\n'
       '  本人がやめると言った → --owner-said "<原文>" --left "<やめると残る困りごと>"')
REF = re.compile(r'(?<![\w/])(?:[\w-]+)?#\d{1,6}\b')
PATH = re.compile(r'(?:~|/)[\w.@~+-]*(?:/[\w.@~+-]+)+')
ANSWER_AT = re.compile(r'(?:answers\[|答え\s?|(?<![\w-])d)(\d{1,6})(?!\d)\]?')


def decided_refs(text, answers):
    """文の中の、本人が選択肢で決めた答え (answers[<番号>] かチケットの id)"""
    text = str(text or '')
    out = [m.group(0) for m in ANSWER_AT.finditer(text) if int(m.group(1)) < len(answers) and coord_common.is_decided_answer(answers[int(m.group(1))])]
    ids = {str(a.get('question_id')) for a in answers if isinstance(a, dict) and a.get('question_id')} & set(re.findall(r'[A-Za-z][\w-]{4,}', text))
    return out + sorted(i for i in ids if latest_choice(i, answers))


def made(text, answers, pr, commit=lambda sha: False):
    """根拠の文が指す、実在する物 (入った PR・ファイル・コミット・本人の選択)。無ければ []"""
    text = str(text or '')
    out = decided_refs(text, answers) + [p for p in PATH.findall(text) if os.path.exists(os.path.expanduser(p.rstrip('.')))]
    out += re.findall(r'https?://[^\s)）」]+', text)
    out += [x for x in re.findall(r'(?<![\w-])[0-9a-f]{7,40}(?![\w-])', text) if commit(x)]
    return out or [x for x in REF.findall(text) if (pr(x) or {}).get('state') == 'merged']


def source_errors(source, answers, words):
    """取り下げの出典が本人の発言を指すとき、その発言の全体がやめるという意味か"""
    m = ANSWER_AT.fullmatch(source)
    if m and int(m.group(1)) < len(answers):
        a = answers[int(m.group(1))]
        text = None if coord_common.is_decided_answer(a) else a.get('note')
    elif source.startswith('w-'):
        text = next((w.get('text') for w in words if w.get('id') == source), None)
    elif latest_choice(source, answers) or not commented(source, answers):
        return []
    else:
        text = coord_common.latest_comment(source, answers) and coord_common.latest_comment(source, answers).get('note')
    if text is None or says_stop(text):
        return []
    return [f'出典の {source} は、発言の全体を読むと、やめるという答えではない。本人にチケットで聞く']


HOW_LABEL = {'owner': 'あなたの言葉', 'decided': 'ほかのチケットへの答え', 'unasked': '聞かずに決めた', 'unclear': '渡した物が読めない済み', 'step': '分けた作業をやめた担当'}
# 済んだ物も多く入る 2 種類。窓口が 1 件ずつ根拠を付けて分け、根拠の無い物と、時間までに分けなかった物は本人の 1 枚に載せる
TRIAGE = ('unclear', 'step')
TRIAGE_S = 12 * 3600
VERDICTS = {'done': '済んでいる', 'continues': '続きを持つタスクがある', 'dropped': '作らずに終えた'}
MARKS = 'not-built-marks.jsonl'  # 窓口の仕分けと、1 枚を作った記録
READABLE = '渡した物が読めるのは、--verified に、入った PR (#番号)・ファイルの絶対パス・コミット・URL・本人の答え (answers[番号]) のどれかがあるとき'


def _jsonl(dash, name):
    try:
        with open(os.path.join(dash, name), encoding='utf-8') as f:
            return [json.loads(x) for x in f if x.strip()]
    except OSError:
        return []


def add_mark(dash, **row):
    with open(os.path.join(dash, MARKS), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), **row}, ensure_ascii=False) + '\n')


def _key(r):
    return [str(r.get('at')), str(r.get('id'))]


def marks_of(row, marks):
    return [m for m in marks if m.get('row') == _key(row)]


def taken_back(row, marks):
    """窓口が外した後に、作らずに終えていたと分かった行か"""
    seen = [m.get('verdict') for m in marks_of(row, marks)]
    return bool(seen) and seen[-1] == 'dropped' and any(v != 'dropped' for v in seen)


def deadline(row, hour):
    """窓口が分ける期限。閉じた次の日の朝の通知 (hour 時) から TRIAGE_S"""
    y, m, d = (int(x) for x in str(row.get('at'))[:10].split('-'))
    return time.mktime((y, m, d + 1, hour, 0, 0, 0, 0, -1)) + TRIAGE_S


def open_tasks(state, steps=()):
    """開いているタスクと分けた作業 {id: 行}"""
    rows = [r for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows if isinstance(r, dict)]
    return {str(r.get('id')): r for r in rows + [x for x in steps if x.get('state') == 'open']}


def parent_of(rid, state, steps=()):
    """閉じた行の上のタスク。無ければ空"""
    rows = [r for r in [*(state.get('ledger_done') or []), *steps] if isinstance(r, dict) and str(r.get('id')) == rid]
    return str(rows[-1].get('parent') or '') if rows else ''


def _named(rid, text):
    return bool(re.search(rf'(?<![A-Za-z0-9_-]){re.escape(rid)}(?![A-Za-z0-9_-]|\.\d)', str(text or '')))


def next_tasks(row, tasks, evidence, parent=''):
    """根拠に id を書いた、続きを持つ開いたタスク。閉じた物と同じ作業だと読める物だけ:
    閉じた理由に id がある・上のタスクが同じ・タスクの文に閉じた物の id がある、のどれか"""
    rid, why = str(row.get('id')), f"{row.get('why') or ''} {row.get('by') or ''}"
    return sorted(t for t, r in tasks.items() if t != rid and _named(t, evidence) and (
        _named(t, why) or bool(parent) and str(r.get('parent') or '') == parent or _named(rid, f"{r.get('what') or ''} {r.get('needs') or ''}")))


def written_ids(text):
    """文の中の、タスクの id になりうる語"""
    return sorted({x.rstrip('.-') for x in re.findall(r'[A-Za-z][A-Za-z0-9_.-]{3,}', str(text or ''))})


def mark_errors(verdict, evidence, row, tasks, pr, parent=''):
    """仕分けの根拠が足りない理由。空なら記録してよい"""
    if len(_squash(evidence)) < 6:
        return ['--evidence に、根拠を書く (作らずに終えた物は、残る困りごとを書く)']
    if verdict == 'continues' and not next_tasks(row, tasks, evidence, parent):
        return ['--evidence に、続きを持つ開いたタスクの id を書く。閉じた理由に id がある・上のタスクが同じ・タスクの文に閉じた物の id がある、のどれかが要る。'
                '無ければ、本人の 1 枚に載る']
    refs = REF.findall(evidence)
    if verdict == 'done' and refs and not any((pr(x) or {}).get('state') == 'merged' for x in refs):
        return [f"根拠の {'・'.join(refs)} は入っていない"]
    return []


def sort_rows(dash, day, state, now_s, hour, steps=None):
    """day までに閉じて、まだ 1 枚に載せていない行を分ける。{shown: 本人の 1 枚に載せる, out: 窓口が外した, wait: 窓口がまだ分けていない, same: 置き換えなどの件数, back: 外した後に戻した}。
    steps は、id の list から分けた作業を読む関数 (続きが分けた作業のときだけ呼ぶ)。1 枚を作らなかった日の分は、次の 1 枚に持ち越す。外した物が、本人に見えないまま消えないため"""
    marks, tasks = _jsonl(dash, MARKS), open_tasks(state)
    unknown = sorted({t for m in marks for t in m.get('next') or []} - set(tasks))
    if unknown and steps:
        tasks = open_tasks(state, steps(unknown))
    sheets = [m for m in sheets_shown(marks, state) if str(m['sheet']) < day]
    until, made_at = max((str(m['sheet']) for m in sheets), default=''), max((str(m['at']) for m in sheets), default='')
    out = {'shown': [], 'out': [], 'wait': [], 'same': 0, 'back': 0}
    for r in _jsonl(dash, LOG):
        mine = marks_of(r, marks)
        last, back = (mine[-1] if mine else {}), taken_back(r, marks)
        if str(r.get('at'))[:10] > day or str(r.get('at'))[:10] <= until and not (back and str(last['at']) > made_at):
            continue
        out['back'] += back
        if r.get('how') in ('replaced', 'merged'):
            out['same'] += 1
        elif r.get('how') not in HOW_LABEL:
            continue
        elif r['how'] not in TRIAGE:
            out['shown'].append(r)
        elif last.get('verdict') == 'done' or (last.get('verdict') == 'continues' and last.get('next') and set(last['next']) <= set(tasks)):
            out['out'].append({**r, 'verdict': last['verdict'], 'evidence': last.get('evidence')})
        elif last:
            left = last.get('evidence') if last['verdict'] == 'dropped' else '続きを持つタスクが、もう閉じている: ' + '・'.join(t for t in last.get('next') or [] if t not in tasks)
            out['shown'].append({**r, 'left': left})
        elif now_s >= deadline(r, hour):
            out['shown'].append({**r, 'left': '窓口が時間までに確認しなかった'})
        else:
            out['wait'].append(r)
    return out


def sheets_shown(marks, state):
    """本人の一覧に出した 1 枚の記録。下書きのまま閉じた物は数えない (その日までの行を、次の 1 枚に載せる)"""
    made = [m for m in marks if m.get('sheet')]
    if not made:
        return []
    shown = {str(t.get('id')) for k in ('todo', coord_common.TODO_WAITING, 'questions', 'held') for t in state.get(k) or [] if isinstance(t, dict) and t.get('published_at')}
    return [m for m in made if m.get('item') in shown]


def sheet_made(dash, day, state):
    """day までの 1 枚を本人に出したか、下書きがまだあるか"""
    marks = _jsonl(dash, MARKS)
    drafts = {str(t.get('id')) for t in state.get('todo_drafts') or [] if isinstance(t, dict)}
    return any(str(m['sheet']) >= day for m in sheets_shown(marks, state) + [m for m in marks if m.get('sheet') and m.get('item') in drafts])


def triage_lines(rows):
    """窓口が分ける行と、分け方"""
    cut = lambda x: ' '.join(str(x or '').split())[:160] or '-'  # noqa: E731
    return [f"{r['id']} ({HOW_LABEL[r['how']]}) {cut(r.get('what'))} / 理由: {cut(r.get('why'))} / もとにした物: {cut(r.get('by'))}" for r in rows] + [
        '1 件ずつ確認して、coord.py not-built --mark <id> --as <done|continues|dropped> --evidence "<根拠>" で分ける。'
        'done は済んでいる (PR・確認した出力)、continues は続きを持つ開いたタスクがある (その id)、dropped は作らずに終えた (残る困りごと)']


def sheet_html(got, day):
    """1 枚から開くページ。外した物と根拠を、切らずに全部並べる"""
    import html
    def table(rows, head, cells):
        body = ''.join('<tr>' + ''.join(f'<td>{html.escape(str(c or "-"))}</td>' for c in cells(r)) + '</tr>' for r in rows)
        return '<table><tr>' + ''.join(f'<th>{h}</th>' for h in head) + f'</tr>{body}</table>' if rows else '<p>0 件</p>'
    return ('<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>作らずに終えた物と、外した物</title>'
            '<style>body{font:15px/1.7 sans-serif;margin:24px;color:#222;background:#fff}table{border-collapse:collapse;width:100%}'
            'th,td{border:1px solid #ccc;padding:6px 8px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{background:#f3f3f3;white-space:nowrap}</style>'
            f"<h1>{day[5:]} までの分</h1><h2>外した物 {len(got['out'])} 件</h2><p>閉じた記録だけでは済んだと読めず、窓口が確認して外した物です。</p>"
            + table(got['out'], ('閉じた時刻', '件', '閉じた理由', '外した理由', '根拠'),
                    lambda r: (str(r.get('at'))[:16], r.get('what') or r.get('id'), r.get('why'), VERDICTS[r['verdict']], r.get('evidence')))
            + f"<h2>作らずに終えた物 {len(got['shown'])} 件</h2>"
            + table(got['shown'], ('閉じた時刻', '件', '閉じた理由', '残る困りごと', 'もとにした物'),
                    lambda r: (str(r.get('at'))[:16], r.get('what') or r.get('id'), r.get('why'), r.get('left'), f"{HOW_LABEL[r['how']]}: {r.get('by') or '-'}"))
            + '</html>')


def daily_item(got, day, now, page=''):
    """作らずに終えた物を並べる 1 枚。並べる物が無ければ None。窓口が外した物は件数を書き、一覧と根拠は開くページに置く"""
    cell = lambda x: ' '.join(str(x or '').split()).replace('|', '/')[:80] or '-'  # noqa: E731
    shown = got['shown']
    if not shown:
        return None
    table = ['| 件 | 閉じた理由 | 残る困りごと | もとにした物 |', '|---|---|---|---|']
    table += [f"| {cell(r.get('what') or r.get('id'))} | {cell(r.get('why'))} | {cell(r.get('left'))} | {HOW_LABEL[r['how']]}: {cell(r.get('by'))} |" for r in shown]
    notes = [f"窓口が確認して外した物が {len(got['out'])} 件。一覧と根拠は「外した物と根拠」で開く"] if got['out'] else []
    notes += [f"ほかに、置き換えか、PR が先に入って閉じた物が {got['same']} 件"] if got['same'] else []
    word = 'に' if all(str(r.get('at'))[:10] == day for r in shown) else 'までに'
    return {'id': f'not-built-{day}', 'kind': 'question', 'child': '', 'new_task': f'{day[5:]} {word}作らずに終えた物のうち、本人が戻すと答えた物をもう一度進める', 'title': f'{day[5:]} {word}作らずに終えた {len(shown)} 件', 'decide': 'このまま終えてよいか、戻す物があるか',
            'why': '\n\n'.join(['\n'.join(table), *notes]), **({'open': [{'kind': 'file', 'path': page, 'label': '外した物と根拠'}]} if page else {}),
            'options': [{'label': 'このままでよい', 'description': '全部、終えたままにする'}, {'label': '戻す物がある', 'description': 'コメントに書いた件を、もう一度進める'}], 'created_at': now}
