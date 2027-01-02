"""持ち主に聞かずに入れてよい変更のルール。表示の元は dashboard/no-ask-rules.json の 1 つだけで、画面 (/api/no-ask) と、順番の表のチェックが同じ物を読む。
形: {"rules": [{"name": 呼び名, "what": 対象, "not": 対象にならない物, "answer": 許可した答えの番号, "stop_when": やめる目安,
  "prs": [順番の表に名前を書く前に、このルールで入った PR], "reverted": [{"pr", "at", "why"}], "revoked": {"at", "why", "answer"} (取り消したときだけ)}], "note": 画面の頭に出す文 (無くてもよい)}
入った変更の一覧は、順番の表 (coord_ask_gates) の行の rule から作る。別に記録しない。
ファイルが壊れているか、答えが許可でないルールは、無い物として扱う (聞かずに入る側に倒さない)"""
import json
import os
import time

import codehost
import coord_common
from coord_common import DASH, read_json

RULES = 'no-ask-rules.json'
NEEDED = {'name': '呼び名', 'what': '対象', 'not': '対象にならない物', 'stop_when': 'やめる目安'}


def load(dash=None, answers=None):
    """(ルールの並び, 書き方の誤り)。誤りのあるルールには error が付く"""
    dash = dash or DASH
    path = os.path.join(dash, RULES)
    if not os.path.exists(path):
        return [], []
    try:
        with open(path, encoding='utf-8') as f:
            rules = json.load(f)['rules']
        if not all(isinstance(r, dict) for r in rules):
            raise ValueError('rules の中に {…} でない物がある')
    except (OSError, ValueError, KeyError, TypeError) as e:
        return [], [f'{RULES} を読めないので、どのルールも使えない: {e!r}']
    answers = read_json(os.path.join(dash, 'answers.json'), []) if answers is None else answers
    import coord_ask_gates
    out, wrong = [], []
    for i, r in enumerate(rules, 1):
        lack = [f'{w} ({k})' for k, w in NEEDED.items() if not str(r.get(k) or '').strip()]
        n = r.get('answer')
        given = answers[n] if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(answers) else None
        why = (f"{'・'.join(lack)} が無い" if lack else '同じ名前のルールがある' if r['name'] in [x.get('name') for x in out]
               else f'答え {n} が、選択肢を選んだ許可でない' if not given or not coord_ask_gates.approves(given) else '')
        out.append({**r, **({'error': why} if why else {})})
        if why:
            wrong.append(f"{r.get('name') or f'{i} 番目のルール'}: {why}")
    return out, wrong


def active(rules):
    return {r['name']: r for r in rules if not r.get('error') and not r.get('revoked')}


def refusal(rule, answer, item, dash=None, answers=None):
    """順番の表の行に書いた rule (ルールの名前) と answer (答えの番号) で、聞かずに入れてはいけない理由。よければ None。item は答えのチケット"""
    rules, wrong = load(dash, answers)
    names = active(rules)
    if rule:
        if rule not in names:
            return f"「{rule}」は、聞かずに入れてよいルールに無い。今許可されている物: {'・'.join(names) or '無し'}" + (f" ({' / '.join(wrong)})" if wrong else '')
        return None if answer in (None, names[rule]['answer']) else f"「{rule}」を許可した答えは {names[rule]['answer']}。--answer を外すか、その番号にする"
    import coord_checkpoints
    import coord_lines
    based = next((r['name'] for r in rules if answer is not None and r.get('answer') == answer), None)
    unnamed = item and 'none' in coord_checkpoints.approvals_of(item) and not coord_common.pr_field_refs(item.get('pr')) and not coord_lines.told(item)
    if based or unnamed:
        return f"答え {answer} は、この変更を名指ししていない。聞かずに入れるなら --rule \"<ルールの名前>\" を書く (今許可されている物: {'・'.join(names) or '無し'})。ルールに無い変更は、本人に聞く"
    return None


def view(dash=None):
    """画面 (/api/no-ask) に返す物"""
    import coord_ask_gates
    import coord_checkpoints
    import coord_closed
    import coord_requests
    dash = dash or DASH
    answers = read_json(os.path.join(dash, 'answers.json'), [])
    rules, wrong = load(dash, answers)
    state = os.path.join(dash, 'state.json')
    items = {t.get('id'): t for t in [*(coord_closed.load(state).get('questions') or []), *(read_json(state, {}).get(coord_common.TODO_WAITING) or [])] if isinstance(t, dict)} if rules else {}
    facts, rows = read_json(coord_requests.PR_FILE, {}), coord_ask_gates.order_rows(dash)
    titles = {coord_ask_gates.pr_number(p.get('ref')): p for p in read_json(os.path.join(dash, 'pr-recent-cache.json'), {}).get('prs') or []}
    # 最近の PR の一覧から外れた物は、その PR を書いたチケットの題で出す (入れるかを聞いたチケットがあれば、その題)
    lack = {p for r in rules for p in map(coord_ask_gates.pr_number, r.get('prs') or []) if not (titles.get(p) or {}).get('title')}
    near = [t for t in items.values() if t.get('pr') and any(p in str(t['pr']) for p in lack)]  # 閉じたチケットは数千件あるので、先に絞る
    asked = {coord_ask_gates.pr_number(p): t.get('title') for t in sorted(near, key=lambda t: bool(coord_checkpoints.moments_of(t))) for p in coord_common.pr_field_refs(t['pr'])}
    out = []
    for r in rules:
        n = r.get('answer')
        a = answers[n] if isinstance(n, int) and 0 <= n < len(answers) else {}
        t = items.get(a.get('question_id')) or {}
        used = {coord_ask_gates.pr_number(x['pr']): x for x in rows if x.get('rule') == r.get('name') and x.get('state') == 'done'}
        went = []
        for pr in [*used, *[p for p in map(coord_ask_gates.pr_number, r.get('prs') or []) if p not in used]]:
            known, fact = titles.get(pr) or {}, facts.get(codehost.pr_mark() + pr) or {}
            went.append({'pr': codehost.pr_mark() + pr, 'url': codehost.pr_url(coord_common.pr_repos().get(''), pr), 'title': known.get('title') or (used.get(pr) or {}).get('title') or asked.get(pr) or '',
                         'at': known.get('merged') or (time.strftime('%Y-%m-%d', time.localtime(fact['merged_s'])) if fact.get('merged_s') else '')})
        out.append({**{k: r.get(k) for k in (*NEEDED, 'revoked', 'error')}, 'reverted': r.get('reverted') or [], 'went': sorted(went, key=lambda x: x['at'], reverse=True),
                    'allowed': {'at': a.get('at'), 'n': n, 'choices': a.get('choices') or [], 'note': a.get('note') or '', **{k: t.get(k) or '' for k in ('id', 'title', 'why')}}})
    return {'rules': out, 'errors': wrong, 'note': str(read_json(os.path.join(dash, RULES), {}).get('note') or '') if rules else ''}
