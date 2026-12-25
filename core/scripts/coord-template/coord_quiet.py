"""途中に本人の不満があった依頼を、直した後の様子で閉じる・開き直すための材料。

本人は、直ったことを毎回は言わない。「これでよい」を待つと依頼は閉じないので、次の全部がそろえば済みにしてよい:
  - 最後の本人の言葉より後に、直した物が入った記録がある (quiet_fix)
  - 入ってから QUIET_AFTER_S たった
  - その間の本人の言葉に、同じ事への不満が無い (same_complaints。結ばれていない言葉も見る)
閉じた記録には NOTE を残す。本人が満足したとは書かない (言っていないので)。
閉じた後に同じ事への不満が来たら、監視が言葉を依頼に結んで開き直す (reopen)。"""
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import coord_lang
import coord_requests as cr

QUIET_AFTER_S = 24 * 3600
NOTE = '直した後、本人の不満なし'
WATCH_S = 30 * 24 * 3600   # 閉じてからこの間、新しい不満を監視が見る (後は、窓口が言葉を結べば開き直る)
WORD_BACK_S = 2 * 24 * 3600  # 監視が見る言葉の古さ。見た言葉の id をこの間だけ記録に残す
SEEN = 'requests-quiet-seen.json'
WORD_CHARS = 300
CHUNK = 200
ANSWER_REF = re.compile(r'(?:answers?\s?[\[:]?\s?|(?<![\w-])d|答え\s?)(\d{1,6})(?![\d/:])')
TIME_REF = re.compile(r'(?<!\d)(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})(?!\d)')  # 「<月/日> <時:分> に … と答えた」のように、時刻で指した答え
EVENT_REF = re.compile(r'(?<![\w-])ev-\d+')
PR_REF = re.compile(r'(?<![\w#])([\w.-]*#\d+)')


def _events(dash, ids):
    out = {}
    if not ids:
        return out
    try:
        with open(os.path.join(dash, 'events.jsonl'), encoding='utf-8') as f:
            for line in f:
                if any(i in line for i in ids):
                    d = json.loads(line)
                    if d.get('op') == 'add' and d.get('id') in ids:
                        out[d['id']] = d
    except (OSError, ValueError):
        pass
    return out


def _done_rows(state, text):
    return [r for r in state.get('ledger_done') or [] if isinstance(r, dict) and r.get('id') and cr._key_hit([str(r['id'])], text)]


def _line(text, n):
    return ' '.join(str(text or '').split())[:n]


def refs(evidence, dash, state, answers, now):
    """根拠の文が番号で指す記録の内容: (本人の答え [(時刻, 文)], ほかの記録 [文])。
    番号だけの根拠は、判定するモデルには内容が見えない。答えは答えの番号 (answers[N]) か決定の番号 (dN) で引く"""
    ev, items, said, other = str(evidence or ''), cr.items_by_id(state), [], []
    for n in dict.fromkeys(int(x) for x in ANSWER_REF.findall(ev)):
        a = answers[n] if n < len(answers) else None
        if isinstance(a, dict) and str(a.get('at') or '') <= now:
            title = (items.get(a.get('question_id')) or {}).get('title') or a.get('question_id')
            said.append((str(a.get('at') or ''), f"[チケット「{title}」への答え] 選択: {' / '.join(map(str, a.get('choices') or [])) or 'なし'} / {a.get('note') or ''}"))
    for i, d in _events(dash, set(EVENT_REF.findall(ev))).items():
        other.append(f"{i} ({d.get('at')}): {_line(str(d.get('subject') or '') + ' ' + str(d.get('body') or ''), 500)}")
    other += [f"閉じたタスク {r['id']} ({r.get('closed_how')} {r.get('closed_at')}): {_line(r.get('what'), 200)} / 証拠: {_line(r.get('evidence'), 200)}"
              for r in _done_rows(state, ev)]
    return said, other


def words_at(text, words, now, limit=6):
    """文が「月/日 時:分」で指す時刻の、本人の言葉 [(時刻, 文)]。番号を書かずに時刻だけで答えを指す根拠があり、番号だけを引くと「その答えは無い」と判定した"""
    marks = {f'{int(a):02d}-{int(b):02d} {int(h):02d}:{m}' for a, b, h, m in TIME_REF.findall(str(text or ''))}
    return [(str(w.get('at')), str(w.get('text') or '')) for w in words if str(w.get('at') or '')[5:][:11] in marks and str(w.get('at')) <= now][:limit] if marks else []


def quiet_fix(row, evidence, dash, state, words, pr, now_s):
    """最後の本人の言葉の後に入った、直した物 {'s': 入った時刻, 'fix': 文, 'ready': 24 時間たったか}。無ければ None。
    数えるのは、入った PR (依頼に結んだ物と根拠に書いた物)・根拠に id を書いた verified のタスク・根拠に書いた「入れた」の記録 (ev-…)。
    いくつかあれば最後の時刻から数える"""
    ev = str(evidence or '')
    fixes = []
    for p in dict.fromkeys(cr.pr_refs(row, state) + PR_REF.findall(ev)):
        f = pr(p) or {}
        if f.get('state') == 'merged' and not f.get('ships_later'):
            fixes.append((float(f.get('merged_s') or 0), f'{p} が入った'))
    fixes += [(cr._sec(r.get('closed_at')), f"タスク {r['id']} を確認して閉じた") for r in _done_rows(state, ev) if r.get('closed_how') in ('verified', 'pr_merged')]
    applied = coord_lang.pattern('fix_applied')
    fixes += [(cr._sec(d.get('at')), f'{i} の記録で入った') for i, d in _events(dash, set(EVENT_REF.findall(ev))).items()
              if d.get('kind') in ('child_flag', 'child_ask') and applied.search(f"{d.get('subject') or ''} {d.get('body') or ''}")]
    fixes = [x for x in fixes if 0 < x[0] <= now_s]
    mine = [cr._sec(w.get('at')) for w in words if w.get('id') in (row.get('words') or []) and not w.get('choice_only') and cr._sec(w.get('at')) <= now_s]
    if not fixes or max(fixes)[0] <= max(mine or [0]):
        return None
    s, fix = max(fixes)
    return {'s': s, 'fix': fix, 'ready': now_s - s >= QUIET_AFTER_S}


def words_after(words, since_s, now_s, skip=()):
    """since_s より後の本人の言葉。選択だけの答えと skip の id は除く"""
    return [w for w in words if w.get('id') not in skip and not w.get('choice_only') and since_s < cr._sec(w.get('at')) <= now_s and str(w.get('text') or '').strip()]


def _prompt(rows, words):
    asked = '\n'.join(f"- {r['id']}: {_line(r.get('what'), 300)}" + ''.join(f"\n    途中の本人の言葉: {_line(t, 300)}" for t in r.get('said') or []) for r in rows)
    said = '\n'.join(f"- {w['id']} {str(w.get('at'))[slice(5, 16)]}: {_line(w.get('text'), WORD_CHARS)}" for w in words)
    return f"""本人の依頼を直した後に、本人が同じ事への不満をまた言っているかを見る。

直した依頼:
{asked}

直した後の本人の言葉 (AI が書いた依頼文や通知が混じることがある。それは本人の言葉に数えない):
{said}

当てるのは、その言葉が、依頼で直した物と同じ物 (同じ画面の同じ部分・同じ仕組みの同じ動き) について、まだ直っていない・またおかしい・これも違うと言っているときだけ。
同じ画面でも別の部分への指摘、別の仕事の依頼、質問だけ、ほかのチケットへの答えは当てない。

返す形 (JSON だけ): {{"hits": [{{"word": "w-…", "request": "r-…", "why": "同じ物だと分かる所を 1 文で"}}]}}。無ければ {{"hits": []}}"""


def same_complaints(rows, words, ask):
    """直した依頼 rows [{id, what, said}] と同じ事への不満 [{word, request, why}]。1 段階目が当てた言葉だけを 2 段階目が読み直す。
    ask は (文, モデル) → (答えの文, 費用)。呼べない・読めないときは例外のまま返す (不満が無いとは言えないので、呼ぶ側が閉じない・見たことにしない)"""
    import coord_op_guard as guard

    def once(some_rows, some_words, model):
        got, _ = guard._ask_json(ask, _prompt(some_rows, some_words), model)
        ids, reqs = {w['id'] for w in some_words}, {r['id'] for r in some_rows}
        return [h for h in got['hits'] if isinstance(h, dict) and h.get('word') in ids and h.get('request') in reqs]
    parts = [words[i:i + CHUNK] for i in range(0, len(words), CHUNK)]
    with ThreadPoolExecutor(4) as pool:  # 1 回 10 秒を超えるので、分けた言葉は並べて読む
        hits = [h for got in pool.map(lambda part: once(rows, part, guard.model()), parts) for h in got]
    if not hits or not guard.model_2():
        return hits
    named, asked = {h['word'] for h in hits}, {h['request'] for h in hits}
    return once([r for r in rows if r['id'] in asked], [w for w in words if w['id'] in named], guard.model_2())


def request_view(row, words):
    """same_complaints に渡す依頼の形"""
    return {'id': row['id'], 'what': row.get('what') or '', 'said': [w.get('text') for w in words if w.get('id') in (row.get('words') or [])][-4:]}


def new_complaints(data, words, now_s, dash, ask=None):
    """NOTE で閉じた依頼への新しい不満 [{word, request, why}] を探し、見た言葉を記録する。監視が refresh のたびに呼ぶ (新しい言葉が無ければモデルを呼ばない)"""
    import agent
    import coord_op_guard as guard
    closed = {r['id']: cr._sec((r.get('closed') or {}).get('at')) for r in data['rows']
              if r.get('state') == 'done' and NOTE in str((r.get('closed') or {}).get('by') or '')}
    closed = {i: s for i, s in closed.items() if now_s - s <= WATCH_S}
    if not closed or not guard.model():
        return []
    path = os.path.join(dash, SEEN)
    seen = set((cr.read_json(path, {}) or {}).get('ids') or [])
    recent = words_after(words, max(min(closed.values()), now_s - WORD_BACK_S), now_s)
    fresh = [w for w in recent if w['id'] not in seen]
    if not fresh:
        return []
    rows = [request_view(r, words) for r in data['rows'] if r['id'] in closed]
    hits = same_complaints(rows, fresh, ask or (lambda text, name: agent.ask_usage(text, name, guard.TIMEOUT_S)))
    cr.write_json_atomic(path, {'ids': [w['id'] for w in recent]})
    at = {w['id']: cr._sec(w['at']) for w in fresh}
    return [h for h in hits if at[h['word']] > closed[h['request']]]


def reopen(data, hits, now_s):
    """新しい不満を依頼に結び、開き直す。開き直した依頼の id"""
    out = []
    for h in hits:
        row = cr.find(data, h['request'])
        if not row:
            continue
        cr.link(data, row, [h['word']], (), now_s)
        if row['state'] == 'open' and h['word'] in row['words']:
            cr.set_turn(row, 'none', f"直した後に、本人が同じ事への不満を言った ({h['word']})。直す担当を決める: {_line(h.get('why'), 100)}", now_s=now_s)
            out.append(row['id'])
    return list(dict.fromkeys(out))
