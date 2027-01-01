"""本人が決めていないのに「作らない・直さない・やめる」で終わらせない。

チケットを閉じる・タスクを済みにする・取り下げるときに、次のどれかを求める。文の言い回しでなく、書いた物が実在するかを見る。
- replaced: 置き換えた先 (開いているチケットかタスク)
- merged:   先に入った PR
- owner:    本人がやめると言った原文と、残る困りごと
- decided:  ほかのチケットへの本人の答えで決まった。選択肢の答えか、やめるという発言だけ
- unasked:  本人がまだ何も書いていない、おすすめが「今のまま」のチケット。残る困りごとを書けば、聞かずに決めてよい
- returned: 一覧に出す前に、窓口が担当へ返事をした下書き
- step:     担当が分けた作業をやめた。分け方を変えただけの物が多いので、止めずに 1 枚へ載せる
- unclear:  済みの証拠に、作った物も渡した物も読めないタスク。確認しただけの済みも多いので、止めずに 1 枚へ載せる
どれも無ければ閉じない。owner と unasked は LOG に残し、1 日 1 回の 1 枚に並べる。
原文の判定が外れたときは、閉じずに本人へ聞く側に倒れる"""
import json
import os
import re
import time

import coord_common

LOG = 'not-built.jsonl'
# 本人がやめると言った語。質問・作り直しの頼みが一緒にあれば、やめるとは読まない
STOP = re.compile(r'(や|止)め(ろ|て(?!る|い)|よう|とけ|とこう|ます|るわ|る[。!！]?$)|(いら|要ら)(ない|ねえ|ねぇ|ん)|不要|(やら|作ら|直さ|対応し|し)なくて(いい|良い|よい)|'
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


def rows_of(dash, day):
    try:
        with open(os.path.join(dash, LOG), encoding='utf-8') as f:
            rows = [json.loads(x) for x in f if x.strip()]
    except OSError:
        return []
    return [r for r in rows if str(r.get('at'))[:10] == day]


def daily_item(rows, day, now):
    """作らずに終えた物を並べる 1 枚。並べる物が無ければ None。置き換えと、PR が先に入った物は数だけを書く"""
    cell = lambda x: ' '.join(str(x or '').split()).replace('|', '/')[:80] or '-'  # noqa: E731
    shown = [r for r in rows if r.get('how') in HOW_LABEL]
    if not shown:
        return None
    table = ['| 件 | 閉じた理由 | 残る困りごと | もとにした物 |', '|---|---|---|---|']
    table += [f"| {cell(r.get('what') or r.get('id'))} | {cell(r.get('why'))} | {cell(r.get('left'))} | {HOW_LABEL[r['how']]}: {cell(r.get('by'))} |" for r in shown]
    rest = sum(r.get('how') in ('replaced', 'merged') for r in rows)
    return {'id': f'not-built-{day}', 'kind': 'question', 'child': '', 'title': f'{day[5:]} に作らずに終えた {len(shown)} 件', 'decide': 'このまま終えてよいか、戻す物があるか',
            'why': '\n'.join(table) + (f'\n\nほかに、置き換えか、PR が先に入って閉じた物が {rest} 件' if rest else ''),
            'options': [{'label': 'このままでよい', 'description': '全部、終えたままにする'}, {'label': '戻す物がある', 'description': 'コメントに書いた件を、もう一度進める'}], 'created_at': now}
