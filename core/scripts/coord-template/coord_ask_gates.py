"""担当が coord-checkpoint ask でチケットを一覧に出す前に見せるもの 2 つ (窓口が出す前に読まなくなった分を、担当の側で減らす)。

1. 答え済みのことを聞き直さない: 同じ名前の系統 (末尾の案の文字だけが違うもの) のチケットに、選択肢を選んだ本人の答えが 24 時間以内にあれば、
   原文を担当の画面に出し、「この答えで決まっていない点」を 1 行書かせてから出す。同じタスクで名前が別の物は、次の段階の質問がほとんどなので
   原文を出すだけで止めない。コメントだけの答えは作り直しの依頼なので、止めない
2. 入れる順番: 窓口が決めた順番の表 (dashboard/merge-order.json) を見せる。承認は順番の前でも聞いてよく、チケットは止めない。
   本人の答えが済んだ PR の順番が来たら、監視が担当へ通知する (turns_come)
"""
import fnmatch
import json
import os
import re
import sys
import time

import codehost
import coord_checkpoints
import layers
from coord_common import DASH, STATE, ANSWERS, file_lock, load_config, read_json, write_json_atomic

RECENT_S = 24 * 3600
SHOWN = 'ask-answers-shown.json'  # 担当に見せた答え {担当: [答えの id]}
ORDER = 'merge-order.json'  # {"rows": [{"pr": "123", "state": "wait|ask|hold|go|done", "note": …, "sha": 承認されたコミット, "compared": 窓口がそのコミットの差分を何と比べたか, "answer": 承認の答えの番号, "after": 先に入れる PR, "alone": 組に入れずに 1 本で入れる理由 {why, sha}}], "updated_at": …}。上から順
TURN_TOLD = 'turn-told.json'  # 順番が来たと通知したもの {チケットの id か pr:<番号>: 時刻}。turn:<番号> は番が来た PR。sent:<番号> は担当へ最後に送った通知の内容、behind:<番号> は通知の後に前へ入った PR
BATCH = 'merge-batch.json'  # 今まとめて入れてよい組 {prs: [{pr, sha}], at}。まとめるコマンドは、この組とコミットに合うときだけ通す
STATES = ('wait', 'ask', 'hold', 'go', 'done')  # ask は承認を取り直す PR。hold は PR でないこと (配布など) を待って止めておく PR。どちらも後ろを止めない
ASK_AGAIN = re.compile(r'(聞き直す|取り直す)')  # note がこう書く行は、wait・go だと前の承認のまま入る
FAMILY_TAIL = re.compile(r'(?<=\d)[a-z]$|-\d$')  # 効果の集計 (effect.py) と同じ数え方
COMMENT = 'コメント'  # 選択肢を選ばずに返したときに choices に入る言葉
ORDER_CHECKS = 'order-checks.jsonl'  # 一覧に出た承認のチケット 1 枚に 1 行 {item, published_at, in_turn}


def _path(name):
    return os.path.join(DASH, name)


# ---- 1. 24 時間以内の本人の答え ----

def family(name):
    """チケットの名前の系統: 末尾の案の文字・番号を外したもの"""
    return FAMILY_TAIL.sub('', str(name or ''))


def _at_s(row):
    try:
        return time.mktime(time.strptime(str(row.get('at'))[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return 0


def recent_answers(name, item, child, state=None, answers=None, now_s=None):
    """同じタスクか同じ名前の系統のチケットへの、24 時間以内の本人の答え [{id, item, title, at, choices, note, stops}] (古い順)。stops は出す前に止める答えか"""
    now_s = now_s or time.time()
    state = read_json(STATE, {}) if state is None else state
    answers = read_json(ANSWERS, []) if answers is None else answers
    items = {t.get('id'): t for k in ('questions', 'todo_waiting', 'todo_drafts', 'todo') for t in state.get(k) or [] if isinstance(t, dict)}
    task = str(item.get('task') or '').strip()
    task = '' if task == child else task  # タスクの欄に担当の名前だけがあるチケットは、担当の全部のチケットに当たってしまう
    out = []
    for i, a in enumerate(answers):
        if not isinstance(a, dict) or not 0 <= now_s - _at_s(a) <= RECENT_S:
            continue
        qid = str(a.get('question_id') or '')
        t = items.get(qid) or {}
        same = family(qid) == family(name)
        picked = [c for c in a.get('choices') or [] if c != COMMENT]
        if (same and picked) or (not same and task and t.get('task') == task):
            out.append({'id': i, 'item': qid, 'title': t.get('title') or '', 'at': str(a.get('at') or ''),
                        'choices': [str(c) for c in a.get('choices') or []], 'note': str(a.get('note') or ''), 'stops': same})
    return out


def answers_text(rows):
    lines = []
    for r in rows:
        lines.append(f"- {r['at'][:16]} {r['item']}「{r['title']}」")
        if r['choices']:
            lines.append('  選択: ' + ' / '.join(r['choices']))
        lines += [f'  > {line}' for line in r['note'].splitlines() if line.strip()]
    return '\n'.join(lines)


def answered_gate(child, name, rows, undecided):
    """(止めるか, 担当へ見せる文)。止めるのは stops の答えがあるときだけ。見せていない答えが 1 つでもあれば、1 行が付いていても先に見せる"""
    path = _path(SHOWN)
    with file_lock(path):
        shown = read_json(path, {})
        seen = set(shown.get(child) or [])
        fresh = [r for r in rows if r['id'] not in seen]
        if fresh:
            shown[child] = sorted(seen | {r['id'] for r in rows})[-200:]
            write_json_atomic(path, shown)
    stops = [r for r in rows if r.get('stops')]
    others = [r for r in fresh if not r.get('stops')]
    text = f'同じタスクのほかのチケットへの、24 時間以内の本人の答え (止めない。食い違わないかを見る。リポジトリに写さない):\n{answers_text(others)}' if others else ''
    if not stops or (not [r for r in fresh if r.get('stops')] and str(undecided or '').strip()):
        return False, text
    return True, (f'同じ名前の系統のチケットに、24 時間以内の本人の答えが {len(stops)} 件ある (原文。リポジトリに写さない):\n{answers_text(stops)}\n'
                  'この答えで決まっているなら、チケットを出さずに進める。決まっていない点があるときだけ、1 行で書いて流し直す:\n'
                  f'  coord-checkpoint ask {name} --undecided "<この答えで決まっていない点>"' + (f'\n\n{text}' if text else ''))


# ---- 2. 順番の表 ----

def pr_number(value):
    m = re.search(r'(\d+)\s*$', str(value or '').rstrip('/'))
    return m.group(1) if m else ''


def pr_word(value):
    """人に見せる PR の番号"""
    return codehost.pr_mark() + pr_number(value)


def order_rows(dash=None):
    d = read_json(os.path.join(dash or DASH, ORDER), {})
    return [r for r in (d.get('rows') if isinstance(d, dict) else None) or [] if isinstance(r, dict) and pr_number(r.get('pr'))]


def merged(pr):
    """PR がもう入ったか。読めなければ入っていないと数える"""
    try:
        import coord_requests
        return (coord_requests.pr_fact(f'#{pr}') or {}).get('state') == 'merged'
    except Exception:  # noqa: BLE001
        return False


def ordered_item(item):
    """順番の表に従って入れる PR の承認のチケットか: 承認の時点がレイヤーの値 ordered_approvals の種類か、題・決めること・選択肢が ordered_item_words に当たる"""
    kinds = set(layers.value('ordered_approvals') or ())
    if kinds & set(coord_checkpoints.approvals_of(item)):
        return True
    words = layers.value('ordered_item_words') or ()
    text = ' '.join([str(item.get('title') or ''), str(item.get('decide') or '')] + [str(o.get('label') or '') for o in item.get('options') or [] if isinstance(o, dict)])
    return any(re.search(w, text) for w in words)


def coordinator_moments(item):
    """答えを窓口が渡すチケットの時点。空なら、スクリプトが担当へ渡してよい。
    承認の種類の書き方が時点に当たらなくても、順番の表に従って入れる PR の承認なら窓口が渡す"""
    return coord_checkpoints.moments_of(item) or (['順番の表に従って入れる PR の承認'] if ordered_item(item) else [])


def ahead(pr, rows, is_merged=merged, asking=()):
    """PR pr より先に入れる、まだ済んでいない行。pr が表に無い・done なら空。go なら after に書いた PR だけ (前にある行は待たない)。
    順番の表で前にある行と、行の after に書いた PR。after の PR は、本人の答えを待っていても (asking。asking_prs)、表で後ろにあっても待つ
    (飛ばすと、after の PR のコミットを含む PR が、その答えの前に入る)。前にある行のうち、答えを待つ PR と、それを after で待つ PR は飛ばす"""
    left = {pr_number(r.get('pr')): (i, r) for i, r in enumerate(rows) if r.get('state') != 'done'}
    if pr not in left:
        return []
    at, first = left[pr][0], pr_number(left[pr][1].get('after'))
    if left[pr][1].get('state') == 'go':
        return [left[first][1]] if first in left and first != pr and not is_merged(first) else []

    def stuck(n, seen=()):
        """答えを待つ PR か、after をたどると、答えを待つ PR・表で後ろの PR に当たる PR"""
        if n in asking or n in seen:
            return True
        then = pr_number(left[n][1].get('after'))
        return then in left and not is_merged(then) and (left[then][0] > left[n][0] or stuck(then, (*seen, n)))
    return [r for n, (i, r) in left.items() if n != pr and (n == first or i < at and not stuck(n)) and not is_merged(n)]


def asking_prs(rows, state=None, answers=None):
    """順番の表のうち、入れてよいかの本人の答えを待っている PR の番号。答えを待つチケットがある・いちばん新しい答えが承認でない (コメントの差し戻しか、レイヤーの値 ordered_refusal_words に当たる選択)・
    表の状態が ask で、その後に承認の答えが無い。止めておく PR (hold) も、通知せず・入れず・後ろを止めないので、ここに入れる"""
    state = read_json(STATE, {}) if state is None else state
    answers = read_json(ANSWERS, []) if answers is None else answers
    out = set()
    for r in rows:
        pr = pr_number(r.get('pr'))
        items = approval_items(pr, state)
        said = [answer_for(items[a['question_id']], a, pr, r.get('compared')) for a in answers if isinstance(a, dict) and a.get('question_id') in items]
        picked = [a for a in said if _picked(a)]
        done = {a['question_id'] for a in answers if isinstance(a, dict) and a.get('question_id') in items and _picked(a)}
        last = max(said, key=lambda a: str(a.get('at') or ''), default=None)
        if [i for i, t in items.items() if i not in done and t.get('status', 'open') == 'open' and i in _on_list(state)] or (
                last and not approves(last)) or r.get('state') == 'hold' or (
                r.get('state') == 'ask' and not [a for a in picked if approves(a) and str(a.get('at') or '') > str(r.get('asked_at') or '')]):
            out.add(pr)
    return out


def approves(answer):
    """承認のチケットへの答えが、入れてよいと言っているか。選択が無い (コメントだけ) か、ordered_refusal_words に当たる選択なら入れない"""
    picked = _picked(answer)
    return bool(picked) and not any(re.search(w, c) for w in layers.value('ordered_refusal_words') or () for c in picked)


def answer_for(item, answer, pr, said=''):
    """1 件ずつ 2 つのボタンで決めるチケット (欄 pick) の答えのうち、PR pr の分だけを残した答え。ほかのチケットの答えはそのまま。
    1 つ目のボタン (入れる側) を押した選択肢のうち、PR のコミットが選択肢の commit と同じ物だけを残す。said (窓口が比べて書いた文) に名前のある選択肢も同じ物とみなす。
    どの選択肢の PR か分からなければ何も残さない (「直す」を押した変更の PR を、ほかの変更の「入れる」で通さない)"""
    pick = (item or {}).get('pick')
    if not pick or not answer:
        return answer
    heads = {**((item.get('pr_head') or {}).get('heads') or {}), **(item.get('pr_commits') or {})}
    mine = {f"{o.get('label')}: {pick[0]}" for o in item.get('options') or [] if isinstance(o, dict)
            and (o.get('commit') and o['commit'] == heads.get(pr) or o.get('label') and str(o['label']) in str(said or ''))}
    return {**answer, 'choices': [c for c in answer.get('choices') or [] if c in mine]}


def _on_list(state):
    return {t.get('id') for k in ('todo_waiting', 'todo_drafts', 'todo') for t in state.get(k) or [] if isinstance(t, dict)}


def order_text(rows, pr='', only=None):
    """順番の表の文。only があれば、その PR の行だけを表の中の番号のまま出す"""
    words = {'ask': '承認を取り直す', 'hold': '止めておく', 'wait': '待ち', 'go': '出してよい', 'done': '済み'}
    return '\n'.join(f"{i}. {pr_word(r.get('pr'))} {words.get(r.get('state') or 'wait', '待ち')}{' [1 本で入れる: ' + alone_why(r) + ']' if alone_why(r) else ''}{' [入れる担当: ' + str(r['by']) + ']' if r.get('by') else ''}{' ' + str(r['note']) if r.get('note') else ''}"
                     f"{' ← このチケット' if pr and pr_number(r.get('pr')) == pr else ''}" for i, r in enumerate(rows, 1) if only is None or pr_number(r.get('pr')) in only) or ('順番の表は空' if only is None else '')


def order_note(item):
    """順番の表に載っている PR の承認のチケットなら、担当に見せる表。載っていなければ空 (見せるだけで、チケットは止めない)"""
    pr = pr_number(item.get('pr'))
    rows = order_rows() if pr and ordered_item(item) else []
    if not any(pr_number(r.get('pr')) == pr for r in rows):
        return ''
    return f'窓口が決めた、入れる順番 (承認のチケットは順番を待たずに出る。入れるのは順番が来てから):\n{order_text(rows, pr)}'


def note_order(item, published_at, is_merged=merged):
    """一覧に出た承認のチケットが順番どおりだったかを 1 行残す (効果の集計が読む)。順番の表に無い PR は、順番どおりかが分からないので in_turn を null にする"""
    if not ordered_item(item):
        return None
    pr, rows = pr_number(item.get('pr')), order_rows()
    listed = bool(pr) and any(pr_number(r.get('pr')) == pr for r in rows)
    row = {'item': item.get('id'), 'published_at': published_at, 'in_turn': not ahead(pr, rows, is_merged, asking_prs(rows)) if listed else None}
    with open(_path(ORDER_CHECKS), 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row


def approval_items(pr, state):
    """PR pr の番号を持つ承認のチケット {id: チケット}。
    1 枚で複数の PR を聞くときは、文字で並べた欄の最後の 1 本でだけ見つかり、配列の欄では見つからない (わざとこのまま)。ほかの PR は、窓口が見せたコミットと今の頭を比べて順番の表に書いて通す"""
    return {t.get('id'): t for k in ('questions', 'todo_waiting', 'todo_drafts', 'todo') for t in state.get(k) or []
            if isinstance(t, dict) and pr_number(t.get('pr')) == pr and ordered_item(t)}


def ledger_child(pr, state, children):
    """PR pr を待つ開いたタスクを進める担当。1 人に決まらなければ None"""
    names = {(r.get('mover') or {}).get('name') for rows in (state.get('ledger') or {}).values() for r in (rows if isinstance(rows, list) else [])
             if isinstance(r, dict) and pr_number(r.get('pr')) == pr and (r.get('mover') or {}).get('kind') == 'child'} & children
    return names.pop() if len(names) == 1 else None


def turn_notice(pr, state, answers, children):
    """順番の来た PR について (1 回だけ通知するための名前, 担当か None, 本文)。本人の答えを待っている間は None。
    PR を立てる前に承認されたチケットは PR の番号を持たないので、承認があるとは書かず、担当に自分の承認を確認させる"""
    items, word = approval_items(pr, state), pr_word(pr)
    child = ledger_child(pr, state, children)
    if not items:
        return f'pr:{pr}', child, f'{word} の承認のチケットは、PR の番号では見つからない。本人の承認が済んでいるかを自分の決定の記録で確認し、済んでいれば {word} を入れてよい'
    answer = next((a for a in reversed(answers) if isinstance(a, dict) and a.get('question_id') in items and [c for c in a.get('choices') or [] if c != COMMENT]), None)
    if not answer:
        return None
    item = items[answer['question_id']]
    child = child or next((c for c in [item.get('child'), *(answer.get('relayed_to') or []), item.get('task')] if c in children), None)
    picked = ' / '.join(str(c) for c in answer['choices'] if c != COMMENT)
    return item['id'], child, f"チケット {item['id']} への本人の選択は「{picked}」。承認の答えなら、{word} を入れてよい。承認でなければ何もしない"


def merger(pr, rows, state, answers, children, told):
    """PR pr を入れる担当。窓口が行に書いた by、組で通知したなら組を流す担当 (値 merge_batch の runner)、無ければ順番の通知を受ける担当。決まらなければ None。
    ここで 1 人に決めないと、窓口に任された担当と、順番の通知を受けた担当の両方が同じ PR を入れ始める"""
    by = next((r.get('by') for r in rows if pr_number(r['pr']) == pr), None)
    runner = (layers.value('merge_batch') or {}).get('runner')
    if by or runner and str(told.get(f'sent:{pr}') or '').startswith(f'batch {runner} '):
        return by or runner
    return (turn_notice(pr, state, answers, children) or (None, None))[1]


HELD_NEWS_S = 2 * 3600  # 入れるのを止めてからこの間は、その PR の連絡を待たせない


def about_held_pr(text, child, now_s=None, dash=None):
    """文 text が、入れるのを止めたばかりの PR の話で、宛先 child がその PR の持ち主か入れる担当か。待たせると、止めた PR を入れてしまう"""
    now_s, dash = time.time() if now_s is None else now_s, dash or DASH
    rows = order_rows(dash)
    held = [r for r in rows if r.get('state') == 'hold' and r.get('held_at')
            and now_s - time.mktime(time.strptime(r['held_at'], '%Y-%m-%d %H:%M:%S')) < HELD_NEWS_S
            and re.search(re.escape(pr_word(r['pr'])) + r'(?!\d)', str(text))]
    if not held:
        return False
    read = lambda name, default: read_json(os.path.join(dash, name), default)  # noqa: E731
    state, answers, told, children = read('state.json', {}), read('answers.json', []), read(TURN_TOLD, {}), {child}
    return any(child in (ledger_child(pr_number(r['pr']), state, children), merger(pr_number(r['pr']), rows, state, answers, children, told)) for r in held)


def session_names(config, child):
    """担当 child と同じセッションが持つ担当の名前。1 つのセッションが 2 つの担当を兼ねることがある"""
    import runtime
    children = config.get('children') or {}
    return {child, *(n for n, s in children.items() if s and children.get(child) and runtime.session_key(s) == runtime.session_key(children[child]))}


def _batch_prs(pr, state):
    """PR pr のリポジトリの、状態が state のまとめの PR (値 merge_batch の branch で始まるブランチ) の [(まとめの PR の番号, 入っている PR の番号, コミット)]。
    state="closed" で引くと入った物も一緒に返るので、状態の欄で分ける。branch が無い・読めなければ空"""
    import coord_common
    branch, repo = (layers.value('merge_batch') or {}).get('branch'), coord_common.pr_repo_num(pr)[0]
    found = codehost.pr_list(repo=repo, state=state, limit=100, fields='number,head,body,state') if branch and repo else None
    return [(p.get('number'), n, sha) for p in found or [] if str(p.get('head') or '').startswith(branch) and p.get('state') in (None, state)
            for n, sha in re.findall(r'#(\d+) \(([0-9a-f]{40})\)', p.get('body') or '')]


def batch_running(pr):
    """開いているまとめの PR に入っている PR の番号"""
    return {n for _, n, _ in _batch_prs(pr, 'open')}


def alone_why(row):
    """順番の表の行を、組に入れずに 1 本で入れる理由。組に入れてよければ空。sha のある理由は、承認されたコミットが変われば効かない"""
    alone = row.get('alone') or {}
    return str(alone.get('why') or '') if alone.get('sha') in (None, row.get('sha')) else ''


def mark_fallen(pr, rows):
    """入らずに閉じた組にいた PR の行に、alone を付ける (まとめるコマンドは、やめるときに 1 本ずつ入れるよう出す)。同じコミットをもう一度まとめると、
    落ちた原因の PR がまた全部を落とす。新しいコミットには効かない。窓口が付けた alone と、同じコミットで外した alone は変えない"""
    fallen = {(n, sha): batch for batch, n, sha in _batch_prs(pr, 'closed')}
    for r in rows:
        n, sha, alone = pr_number(r.get('pr')), r.get('sha'), r.get('alone') or {}
        if r.get('state') != 'done' and (n, sha) in fallen and not alone_why(r) and alone.get('sha') != sha:
            r['alone'] = {'why': f'まとめた {pr_word(fallen[n, sha])} が入らなかった', 'sha': sha}
            _update_row(n, alone=r['alone'])


ENTER_MINUTES = 60  # 通知から入るまでの長さの上限
START_MINUTES = 30  # 担当が下書きを外すまでの長さ (push の前のチェックを通してから外す。短いと、始める前に次の PR が先頭になる)
LOOK_MINUTES = 5  # チェックの結果を見始めるまでの長さ


def _minutes_since(at):
    """通知の時刻からの分。読めなければとても長い"""
    try:
        return (time.time() - time.mktime(time.strptime(str(at), '%Y-%m-%d %H:%M:%S'))) / 60
    except ValueError:
        return float('inf')


def again_notice(r, state, is_merged):
    """承認を取り直す行 (ask) の、先に入れる PR (after) が入ったとき、担当へ送る文。まだ入っていない・もう承認のチケットが一覧にあるなら None"""
    pr, first = pr_number(r.get('pr')), pr_number(r.get('after'))
    if r.get('state') != 'ask' or not first or not is_merged(first) or set(approval_items(pr, state)) & _on_list(state):
        return None
    return (f"{pr_word(first)} が入った。{pr_word(pr)} を 1 回だけ合わせ、新しいコミットで承認のチケットを出す。前の承認では入れない"
            + (f"。窓口の書いた note:「{r['note']}」。ほかに待つ物が書いてあれば、それも待つ" if r.get('note') else ''))


def entering(rows, told, is_merged, asking):
    """入れる途中の PR の番号の list: 通知から LOOK_MINUTES 分以内か、START_MINUTES 分以内の下書きか、ENTER_MINUTES 分以内でチェックが落ちて終わっていない PR。
    並べ直すと前の通知 (turn:) は忘れるので、忘れない start: の時刻で見る。PR を読めなければ途中と数える"""
    import coord_common
    out = []
    for r in rows:
        pr = pr_number(r['pr'])
        at, (repo, n) = told.get(f'start:{pr}') or told.get(f'turn:{pr}'), coord_common.pr_repo_num(pr)
        if not at or not repo or r.get('state') == 'done' or pr in asking:
            continue
        minutes = _minutes_since(at)
        if minutes > ENTER_MINUTES or is_merged(pr):
            continue
        if minutes > LOOK_MINUTES:
            if (codehost.pr_view(n, repo=repo, fields='draft') or {}).get('draft'):
                if minutes <= START_MINUTES:
                    out.append(pr)
                continue
            results = {c.get('result') for c in codehost.pr_checks(n, repo=repo, fields='name,result') or []}
            if 'fail' in results and 'pending' not in results:  # 流れている間は、下書きのときの落ちた回が残っていることがある
                continue
        out.append(pr)
    return out


def _handed_batch(told, rows, is_merged, asking):
    """組を流す担当へ渡して、まだ始まっていない組の PR の番号。コミットが変わった・1 本で入れることになった・承認を取り直す・一部が入った組は、組み直すので空"""
    pairs = [p.split(':', 1) for p in str(told.get('sent:batch') or '').split()]
    by = {pr_number(r['pr']): r for r in rows if r.get('state') != 'done'}
    whole = all(n in by and by[n].get('sha') == sha and n not in asking and not alone_why(by[n]) and not is_merged(n) for n, sha in pairs)
    return [n for n, _ in pairs] if whole else []


def batch_limit(pr):
    """PR が変えたファイルを、値 merge_batch の alone_file (1 行 1 つの glob。# から後は読まない) と照らした、1 組に入れてよい本数。
    頭に ! の付いた行に当たれば 0 (1 本で入れる)、! の無い行だけに当たれば 1、当たらないか読めなければ None (制限なし。まとめるコマンドも外す)"""
    import coord_common
    path, repo = (layers.value('merge_batch') or {}).get('alone_file'), coord_common.pr_repo_num(pr)[0]
    try:
        with open(os.path.expanduser(path or ''), encoding='utf-8') as f:
            lines = [line for line in (line.split('#', 1)[0].strip() for line in f) if line]
    except (OSError, UnicodeDecodeError):
        return None
    files = (codehost.pr_view(pr, repo=repo, fields='files') or {}).get('files') or [] if repo else []
    return min((0 if line[0] == '!' else 1 for line in lines if fnmatch.filter(map(str, files), line.lstrip('!').strip())), default=None)


def batch_group(pr, rows, is_merged, asking, state, children):
    """順番の来た PR pr から始めて、一緒に入れてよい行 [(行, 担当)]。値 merge_batch (command と max) が無い・pr をまとめられない・相手がいなければ空。
    まとめられるのは、窓口が承認されたコミット (sha) を書いた行で、1 本で入れる PR (alone_why・batch_limit が 0) でも、組を流す担当でない人に任せた PR (by) でもないものだけ。batch_limit が 1 の PR は、先に選んだ 1 本だけ。上限までそろうのは待たない。衝突で外すのは、まとめるコマンドがする"""
    batch = layers.value('merge_batch') or {}
    live = [r for r in rows if r.get('state') != 'done' and pr_number(r['pr']) not in asking and not is_merged(pr_number(r['pr']))]
    left = {pr_number(r['pr']) for r in rows if r.get('state') != 'done' and not is_merged(pr_number(r['pr']))}
    items, out = {t.get('id'): t for k in ('questions', 'todo_waiting', 'todo_drafts', 'todo') for t in state.get(k) or [] if isinstance(t, dict)}, []
    limited = 0  # 組に選んだ、1 組に 1 本までの PR の数
    for r in live[next((i for i, r in enumerate(live) if pr_number(r['pr']) == pr), len(live)):] if batch.get('command') else []:
        n = pr_number(r['pr'])
        child = ledger_child(n, state, children) or next((t.get('child') for t in items.values() if pr_number(t.get('pr')) == n and t.get('child') in children), None)
        fits = r.get('sha') and child and pr_number(r.get('after')) not in left and not alone_why(r) and r.get('by') in (None, batch.get('runner'))
        limit = batch_limit(n) if fits else 0
        if limit is None or limit > limited:
            out.append((r, child))
            limited += limit is not None
        elif n == pr:
            return []
        if len(out) >= int(batch.get('max') or 2):
            break
    return out if len(out) > 1 else []


def _open_batch(group):
    prs = [{'pr': pr_number(r['pr']), 'sha': r['sha']} for r, _ in group]
    write_json_atomic(_path(BATCH), {'prs': prs, 'at': time.strftime('%Y-%m-%d %H:%M:%S')})
    return f"{layers.value('merge_batch')['command']} {' '.join(p['pr'] + ':' + p['sha'] for p in prs)}"


def batch_refusal(pairs, dash, is_merged=None, me=None):
    """まとめて入れるコマンドの並び "<PR>:<sha> …" を今流してはいけない理由の文。監視の決めた組に合い、先頭の PR の番なら None"""
    want = [tuple(p.split(':', 1)) for p in pairs.split()]
    allowed = [(p.get('pr'), p.get('sha')) for p in read_json(os.path.join(dash, BATCH), {}).get('prs') or []]
    if not allowed or want[0] != allowed[0] or not set(want) <= set(allowed):
        return 'まとめて入れる組が、監視の通知した組と合わない。通知にあるコマンドをそのまま流す'
    twice = [pr_word(n) for n, _ in want if n in batch_running(want[0][0])]
    if twice:
        return f"{'・'.join(twice)} は、開いているまとめの PR でもう流れている。2 本目は流さず、その結果を待つ"
    runner = (layers.value('merge_batch') or {}).get('runner')
    if me and runner and runner not in me:
        return f'まとめて入れる組を流すのは {runner} だけ。2 人が同じ PR を入れ始めないように、ここでは流さない'
    asking = asking_prs(order_rows(dash), read_json(os.path.join(dash, 'state.json'), {}), read_json(os.path.join(dash, 'answers.json'), []))
    alone = {pr_number(r['pr']) for r in order_rows(dash) if alone_why(r)}
    back = [pr_word(n) for n, _ in want if n in asking or n in alone]
    if back:
        return f"{'・'.join(back)} は、組を決めた後に、承認を取り直すか 1 本で入れることになった。まとめずに、先頭の PR だけを 1 本で入れる"
    refused = turn_refusal(' '.join(want[0]), dash, is_merged)
    if refused:
        _forget_sent(['sent:batch'], dash)
    return refused or next((why for n, sha in want for why in [approved_refusal(n, sha, dash)] if why), None)


def approved_refusal(pr, sha, dash):
    """入れるコミットが、本人の承認が指すコミットでないときの理由の文 (coord_approved.refusal)"""
    import coord_approved
    row = next((r for r in order_rows(dash) if pr_number(r['pr']) == pr), None)
    return coord_approved.refusal(pr, sha, row, read_json(os.path.join(dash, 'state.json'), {}), read_json(os.path.join(dash, 'answers.json'), []), dash)


def batch_notice(group, runner=None):
    """まとめて入れる組を流す担当への本文。runner (値 merge_batch の runner) が無ければ、先頭の PR の担当が読む続きの文"""
    names, command, head = '・'.join(pr_word(r['pr']) for r, _ in group), _open_batch(group), pr_word(group[0][0]['pr'])
    if not runner:
        return f'。{names} をまとめて 1 回で入れる。流すコマンド: {command}\n外れた PR (OUT) は 1 本ずつ入れる。自分の PR が外れたら、続けて 1 本で入れる'
    return (f'{names} をまとめて 1 回で入れる。どれも、承認されたコミットを窓口が順番の表に書いた PR。流すコマンド: {command}\n'
            f'{head} が外れたか、まとめるのをやめたら、続けて {head} を 1 本で入れる。それも入らなければ、{head} の担当へ理由を直接伝える。'
            'ほかの外れた PR は、順番が来たときに通知が出るので、ここでは入れない')


def merge_hold(pr):
    """PR pr の入れる先が今締められている理由。締めていなければ空 (レイヤーの関数 MERGE_HOLD。読めなければ締めていないと数える)"""
    fn = layers.impl_value('MERGE_HOLD')
    try:
        return str(fn(pr) or '') if fn else ''
    except Exception as e:  # noqa: BLE001  締めを読めなくても、順番の通知は止めない
        print('merge hold error', e, flush=True)
        return ''


def _forget_sent(names, dash=None):
    """送った通知の記録を消し、次に番が来たらもう一度送る。番の前に入れようとして断った担当は、次の通知を待つ"""
    path = os.path.join(dash or DASH, TURN_TOLD)
    if not set(names) & set(read_json(path, {})):
        return
    with file_lock(path):
        write_json_atomic(path, {k: v for k, v in read_json(path, {}).items() if k not in names})


def turns_come(send, tell, is_merged=merged, state=None, answers=None, children=None, is_merged_now=None, note=None):
    """順番の来た PR の担当へ 1 回だけ通知する。通知した名前 (turn_notice) の並び。送れなければ次の回にもう一度送る。
    順番の表・タスク・答えから毎回引くので、表を書く前に答えたチケットも、窓口が手で出したチケットも漏れない。
    担当を決められない PR は、推測で送らず tell (件名, 本文) で窓口に渡す。
    まとめて入れる組は、値 merge_batch の runner の担当にだけ流させ、組の PR の担当には待つように送る (runner が無ければ先頭の PR の担当が流す)。
    並べ直して前の通知 (turn:) を忘れても、同じコミットの同じ通知は送り直さない (sent:)。送り直すのは、前に入った PR が済んで番が戻ったとき (behind:)・
    番の前だと断ったとき・締めが外れたとき。入れる先が締められている間 (merge_hold) は送らない (下書きのまま始められず、5 分ごとに先頭が次へ移って組の全員へ送り続ける)。
    自分では入れずに待つ担当には note (担当, 記録の名前, 文) で、起こさずに次の連絡へ添える (無ければ send)。順番が来たら、まだ届いていないその記録は消す。
    入ったと分かった PR の行は済みにする。is_merged は前に読んだコピーを使うので、通知の直前に is_merged_now で読み直す"""
    rows = order_rows()
    if not rows:
        return []
    state = read_json(STATE, {}) if state is None else state
    answers = read_json(ANSWERS, []) if answers is None else answers
    children = set((load_config() or {}).get('children') or {}) if children is None else children
    path, sent, turns, asking = _path(TURN_TOLD), [], {}, asking_prs(rows, state, answers)
    told, runner, read, facts = read_json(path, {}), (layers.value('merge_batch') or {}).get('runner'), is_merged, {}
    is_merged_now = is_merged_now or (lambda n: merged_now(n, DASH))

    def is_merged(n):
        if n not in facts:
            facts[n] = bool(read(n))
        return facts[n]
    leave = (lambda child, pr, subject, text: note(child, f'pr:{pr}', text)) if note else (lambda child, pr, subject, text: send(child, subject, text))
    marks, again = {}, []  # 送らずに書く記録と、消す記録

    def once(key, what, go):
        """what を key の記録と比べ、前と同じ通知なら送らずに True"""
        if told.get(key) == what:
            return True
        if not go():
            return False
        told[key] = marks[key] = what
        return True
    for r in rows:
        text, pr = again_notice(r, state, is_merged), pr_number(r.get('pr'))
        if text:
            child, subject = ledger_child(pr, state, children), f'合わせて聞き直す番が来た: {pr_word(pr)}'
            once(f'again:{pr}', pr_number(r['after']), lambda: send(child, subject, text) if child else tell(subject, text + '。どの担当の PR か記録から決められないので、窓口が担当へ渡す'))
    for r in rows:
        pr = pr_number(r.get('pr'))
        if r.get('state') != 'done' and not is_merged(pr) and merge_hold(pr):
            again += [k for k in (f'turn:{pr}', f'start:{pr}', f'pr:{pr}', *approval_items(pr, state), f'sent:{pr}', f'behind:{pr}', 'sent:batch') if k in told]
            continue
        found = turn_notice(pr, state, answers, children) if r.get('state') != 'done' and pr not in asking else None
        if not found or found[0] in told or is_merged(pr):
            continue
        before = [pr_number(x['pr']) for x in ahead(pr, rows, is_merged, asking)]
        if before:
            if f'sent:{pr}' in told:
                told[f'behind:{pr}'] = marks[f'behind:{pr}'] = sorted({*told.get(f'behind:{pr}', []), *before})
            continue
        if any(is_merged(n) for n in told.get(f'behind:{pr}', [])):
            for k in (f'sent:{pr}', f'behind:{pr}'):
                told.pop(k, None)
                again.append(k)
        if entering(rows, told, is_merged, asking) or batch_running(pr):  # 並べ直して順番が先になっても、入れる途中の PR と組が終わるまで次を通知しない
            break
        handed = _handed_batch(told, rows, is_merged, asking) if runner else []
        if pr in handed:
            mark_fallen(pr, rows)
            handed = _handed_batch(told, rows, is_merged, asking)
        order = [pr_number(x.get('pr')) for x in rows]
        if handed and order.index(pr) >= min(map(order.index, handed)):  # 渡した組が残っている間は、組の中の PR を先頭にして組み直さず、後ろの PR にも進まない (前に差し込まれた PR は先に通知する)。始まらないまま長くたてば、組の外の PR へ進む
            if _minutes_since(told.get(f'start:{handed[0]}')) <= ENTER_MINUTES:
                break
            if pr in handed:
                continue
        name, owner, text = found
        by = r.get('by')
        child = (by if by in children else None) if by else owner
        subject = f'順番が来た: {pr_word(pr)}'
        if by and by != owner:
            text += f'。窓口は、この PR を入れるのを {by} に任せた'
        text += (f"。承認されたコミットは {r['sha'][:9]}" if r.get('sha') else '') + (f"。窓口の書いた note:「{r['note']}」。待つ物や聞き直すことが書いてあれば、入れずに窓口へ返す" if r.get('note') else '')
        if child:
            mark_fallen(pr, rows)
        group = batch_group(pr, rows, is_merged, asking, state, children) if child else []
        late = [n for n in [pr_number(x['pr']) for x, _ in group] or [pr] if is_merged_now(n)]
        if late:  # コピーが古く、もう入っていた。次の回に、入った PR を外して組み直す
            facts.update(dict.fromkeys(late, True))
            break
        waits = group[1:]
        if group and runner:
            subject, text, waits = f'まとめて入れる組の順番が来た: {pr_word(pr)}', batch_notice(group, runner), [x for x in group if x[1] != runner]
            child = runner if runner in children else None
        elif group:
            text += batch_notice(group)
        key, what = ('sent:batch', ' '.join(f"{pr_number(x['pr'])}:{x['sha']}" for x, _ in group)) if group and runner else (f'sent:{pr}', f"turn {name} {r.get('sha') or ''}{' by ' + by if by else ''}")
        repeated = told.get(key) == what
        if note and child and not repeated:
            for n in [pr_number(x['pr']) for x, _ in group] or [pr]:
                note(child, f'pr:{n}', '')
        if once(key, what, lambda: send(child, subject, text + '。入れる先が締められている間は、外れるまで待つ') if child else tell(subject, text + (f'。組を入れる担当 {runner} (値 merge_batch の runner) が担当の一覧に無いので、窓口が値を直して渡す' if group else f'。入れる担当 {by} が担当の一覧に無いので、窓口が --by を書き直す' if by else '。どの担当の PR か記録から決められないので、窓口が担当へ渡す'))):
            told[name] = time.strftime('%Y-%m-%d %H:%M:%S')
            sent.append(name)
            turns[f'turn:{pr}'] = told[name]
            if not repeated:
                turns[f'start:{pr}'] = told[f'start:{pr}'] = told[name]
            if by and not group and owner and owner != by:
                once(f'keep:{pr}', f"{by} {r.get('sha') or ''}", lambda: leave(owner, pr, f'{by} が入れる: {pr_word(pr)}', f'{pr_word(pr)} の順番が来た。窓口が {by} に任せたので、自分では入れずに待つ。入ったら、変えた画面を確認する'))
            by = f'{runner} ' if group and runner else f'{pr_word(pr)} の担当'
            for r, other in waits:
                once(f"sent:{pr_number(r['pr'])}", f"batch {by}{r['sha']}", lambda r=r, other=other: leave(other, pr_number(r['pr']), f"まとめて入れる組に入った: {pr_word(r['pr'])}", f"{pr_word(r['pr'])} は {by}がまとめて入れるので、自分では入れずに待つ。"
                     '入ったら、変えた画面を確認する。' + (f'組から外れても、続けて {by}が 1 本で入れる' if r is group[0][0] else '外れたら、順番が来たときに改めて通知する')))
    for r in rows:
        if r.get('state') != 'done' and facts.get(pr_number(r['pr'])):
            _update_row(pr_number(r['pr']), state='done')
    if sent or marks or again:
        with file_lock(path):
            kept = {k: v for k, v in read_json(path, {}).items() if k not in again}
            write_json_atomic(path, {**kept, **{n: told[n] for n in sent}, **turns, **marks})  # 今回送った分だけ書く (間に --state ask が消した物を戻さない)
    return sent


def in_table(pr, rows):
    return any(pr_number(r.get('pr')) == pr for r in rows)


def _picked(answer):
    return [str(c) for c in answer.get('choices') or [] if c != COMMENT]


def _forget_turn(pr, started=False):
    """承認を取り直す PR と順番を下げた PR は、番が来たという前の通知を無かったことにする (また番が来たらもう一度通知する)。
    通知の名前は turn_notice が決めるので、PR の番号とチケットの id の両方を消す。started なら、入れ始めた時刻 (entering が見る) と送った内容 (turns_come が見る) も消す"""
    path = _path(TURN_TOLD)
    names = {f'turn:{pr}', f'pr:{pr}', *approval_items(pr, read_json(STATE, {})), *([f'start:{pr}', f'sent:{pr}', f'behind:{pr}', f'again:{pr}', f'keep:{pr}'] if started else [])}
    with file_lock(path):
        told = read_json(path, {})
        if names & set(told):
            write_json_atomic(path, {k: v for k, v in told.items() if k not in names})


def _lowered(old, new):
    """並べ直して、前に別の済んでいない PR が入った PR の番号"""
    def before(rows):
        left = [pr_number(r['pr']) for r in rows if r.get('state') != 'done']
        return {p: set(left[:i]) for i, p in enumerate(left)}
    was = before(old)
    return [p for p, ahead_now in before(new).items() if p in was and ahead_now - was[p]]


ORDER_BACKUPS = 'merge-order-backups.json'  # [{"at", "what": "order" (並べ替え) | "row" (1 行の書き換え), "pr", "rows": 書き換える前の表}] 古い順
ORDER_BACKUPS_KEPT = 20  # 並べ替えと 1 行の書き換えのそれぞれで残す数 (1 行の書き換えが続いても、並べ替える前の表が押し出されない)


def order_backups():
    rows = read_json(_path(ORDER_BACKUPS), [])
    return [b for b in rows if isinstance(b, dict) and isinstance(b.get('rows'), list)] if isinstance(rows, list) else []


def _back_up(rows, what, pr=None):
    """窓口が表を書き換える前に、今の表を残す。順番の表のロックを握った中で呼ぶ"""
    kept = order_backups()
    stamp, taken = time.strftime('%Y-%m-%d %H:%M:%S'), {b.get('at') for b in kept}
    at, n = stamp, 2
    while at in taken:  # 戻すときに名前で選ぶので、同じ秒に 2 回書いても重ねない
        at, n = f'{stamp}-{n}', n + 1
    kept.append({'at': at, 'what': what, **({'pr': pr} if pr else {}), 'rows': json.loads(json.dumps(rows))})
    old = {id(b) for w in ('order', 'row') for b in [b for b in kept if b.get('what') == w][:-ORDER_BACKUPS_KEPT]}
    write_json_atomic(_path(ORDER_BACKUPS), [b for b in kept if id(b) not in old])


APPROVAL_FIELDS = ('state', 'sha', 'asked_at')


def _keep_newer_approval(old, now):
    """戻す行 old のうち、残した後に承認を取り直した PR は、承認の欄 (状態・承認されたコミット・聞いた時刻) だけ今の行 now のままにする。
    前の承認まで戻すと、本人の答えを待っている PR や、前のコミットの承認で、入れてよいという通知が出る"""
    if not now or str(now.get('asked_at') or '') <= str(old.get('asked_at') or ''):
        return dict(old)
    return {**{k: v for k, v in old.items() if k not in APPROVAL_FIELDS}, **{k: now[k] for k in APPROVAL_FIELDS if k in now}}


def restore_notes(before, after):
    """戻して状態か承認されたコミットが変わった PR の 1 行ずつ"""
    was = {pr_number(r['pr']): r for r in before}
    show = lambda r: f"{r.get('state') or 'wait'}{' ' + str(r['sha'])[:8] if r.get('sha') else ''}"  # noqa: E731
    return [f"{pr_word(r['pr'])}: {show(was[p])} → {show(r)}" for r in after for p in [pr_number(r['pr'])] if p in was and show(was[p]) != show(r)]


def restore_order(at=None):
    """順番の表を、残してある前の表に戻す (at が無ければ直前の書き換えの前)。その後に承認を取り直した PR の承認の欄は戻さない。
    戻す前の表も残すので、もう一度戻せば取り消せる。(戻した記録, 戻す前の行, 書いた後の行)"""
    path = _path(ORDER)
    with file_lock(path):
        kept = order_backups()
        hit = next((b for b in reversed(kept) if at is None or b.get('at') == at), None)
        if not hit:
            raise ValueError('残してある前の表が無い' if at is None else f'{at} の表は残っていない。merge-order --restore list で時刻を見る')
        now = order_rows()
        by_pr = {pr_number(r['pr']): r for r in now}
        rows = [_keep_newer_approval(r, by_pr.get(pr_number(r['pr']))) for r in hit['rows']]
        _back_up(now, 'order')
        for p in _lowered(now, rows):
            _forget_turn(p)
        write_json_atomic(path, {'rows': rows, 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')})
    return hit, now, rows


NOTE_AFTER = re.compile(r'((?:#\d+(?:[・、,と\s]|\([^)]*\))*)+)(?:が|は)?\s*(?:[^\s#。、]{0,12}に)?\s*(?:入った後|の直?後|の次)')


def note_after(row, rows, is_merged=merged):
    """note に「#番号 の後」と書いてあるのに、after では待っていない、まだ入っていない PR の番号。順番を決める処理は note を読まないので、
    書いただけでは待たない。after をたどって待つ PR と、表に無い PR は数えない"""
    left = {pr_number(r['pr']): r for r in rows if r.get('state') != 'done'}
    seen, at = set(), pr_number(row.get('after'))
    while at in left and at not in seen:
        seen.add(at)
        at = pr_number(left[at].get('after'))
    named = [n for m in NOTE_AFTER.finditer(str(row.get('note') or '')) for n in re.findall(r'#(\d+)', m.group(1))]
    return [n for n in dict.fromkeys(named) if n in left and n not in seen and n != pr_number(row.get('pr')) and not is_merged(n)]


def note_after_lines(rows, only=None):
    """note と after の食い違いの注意。1 行に 1 本"""
    out = []
    for r in rows:
        n = note_after(r, rows, merged) if r.get('state') != 'done' and (only is None or pr_number(r['pr']) == pr_number(only)) else []
        if n:
            out.append(f"注意: {pr_word(r['pr'])} の note は {'・'.join(map(pr_word, n))} の後とあるが、after は {pr_word(r['after']) if r.get('after') else '無い'}。"
                       f"順番は note を読まないので、待たせるなら merge-order --pr {pr_number(r['pr'])} --after <最後に入る PR>")
    return out


def _update_row(pr, **fields):
    """監視が順番の表の 1 行だけを直す。読んだ後に窓口が外した行には何もしない。
    残してある前の表の同じ行にも書く (戻したときに、入った PR が待ちに戻らないように)"""
    path = _path(ORDER)
    with file_lock(path):
        rows = order_rows()
        row = next((r for r in rows if pr_number(r['pr']) == pr), None)
        if row:
            row.update(fields)
            write_json_atomic(path, {'rows': rows, 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')})
            kept = order_backups()
            same = [r for b in kept for r in b['rows'] if pr_number(r.get('pr')) == pr]
            for r in same:
                r.update(fields)
            if same:
                write_json_atomic(_path(ORDER_BACKUPS), kept)


def set_order(prs=(), pr=None, state=None, note=None, sha=None, after=None, alone=None, drop=(), insert=None, compared=None, answer=None, by=None, rule=None, title=None, carried=None):
    """順番の表を書く (窓口の coord.py merge-order)。prs があれば並びを置き換え (前からある PR の状態は残す)、pr があればその行の状態と一言を直す。
    並びから抜ける PR のうち済んでいないものは、drop に書いたときだけ外す。書く前の表は残す (restore_order で戻す)。
    carried は、sha が承認を引き継いだ元の、本人の見たコミット (coord_approved.table_commit)。
    rule は、聞かずに入れてよいルールの名前 (coord_no_ask)。title は、そのルールで入った変更の一覧に出す PR の題。
    alone は組に入れずに 1 本で入れる理由で、no なら組に戻す。by は入れる担当で、no ならタスクの担当に戻す。insert (PR, 目印の PR) は、1 本を目印の次に置く (表にあれば動かす)。書いた後の行"""
    path = _path(ORDER)
    hold = merge_hold(pr_number(pr)) if pr and state == 'go' else ''
    if hold:
        raise ValueError(f'書き換えなかった。{pr_word(pr)} を go にできない。{hold}')
    with file_lock(path):
        rows = order_rows()
        before = json.loads(json.dumps(rows))
        if insert:
            one, mark = map(pr_number, insert)
            prs = [n for n in (pr_number(r['pr']) for r in rows) if n != one]
            if not one or one == mark or mark not in prs:
                raise ValueError(f'書き換えなかった。目印の PR {pr_word(mark)} が順番の表に無い' if one and one != mark else '足す PR と目印の PR は、別の番号で書く')
            prs.insert(prs.index(mark) + 1, one)
        if prs:
            old = {pr_number(r['pr']): r for r in rows}
            want = [pr_number(p) for p in prs]
            if not all(want) or len(set(want)) != len(want):
                raise ValueError('PR は番号で、重ならないように並べる')
            leaving = {pr_number(p) for p in drop or ()}
            lost = [p for p, r in old.items() if p not in want and r.get('state') != 'done' and p not in leaving]
            if lost:
                raise ValueError(f"書き換えなかった。今の表にある、まだ済んでいない PR {len(lost)} 本が並びに無い: {' '.join(lost)}。"
                                 f"並びに足すか、表から外してよいものは --drop {' '.join(lost)} と書く")
            new = [old.get(p) or {'pr': p, 'state': 'wait'} for p in want]
            for p in _lowered(rows, new):
                _forget_turn(p)
            rows = new
        if pr:
            row = next((r for r in rows if pr_number(r['pr']) == pr_number(pr)), None)
            if not row:
                raise ValueError(f'{pr_word(pr)} は順番の表に無い')
            row.update({k: v for k, v in (('state', state), ('note', note), ('sha', sha), ('after', after), ('asked_at', time.strftime('%Y-%m-%d %H:%M:%S') if state == 'ask' else None)) if v is not None})
            if sha is not None:  # 前のコミットについて書いた「何と比べたか」を、新しいコミットに残さない
                for k in ('compared', 'answer', 'rule', 'title', 'carried'):
                    row.pop(k, None)
                row.update({k: v for k, v in (('compared', compared), ('answer', answer), ('rule', rule), ('title', title), ('carried', carried)) if v is not None})
            if alone is not None:  # 戻すときはコミットを残し、同じコミットに監視が alone を付け直さないようにする
                row['alone'] = {'why': alone} if alone != 'no' else {'why': '', 'sha': row.get('sha')}
            if by is not None and by != (row.get('by') or 'no'):
                names = (load_config() or {}).get('children') or {}
                if by != 'no' and by not in names:
                    raise ValueError(f'書き換えなかった。--by の {by} は担当の一覧に無い')
                row.pop('by', None)
                row.update({} if by == 'no' else {'by': by})
                _forget_turn(pr_number(pr), started=True)  # 前の担当へ送った後なら、新しい担当へもう一度通知する
            if row.get('state') in ('wait', 'go') and ASK_AGAIN.search(str(row.get('note') or '')):
                raise ValueError(f"書き換えなかった。{pr_word(pr)} の note は「{row['note']}」だが、状態が {row['state']} だと、順番が来たときに前の承認のまま入る。"
                                 f'承認を取り直すなら --state ask (先に入れる PR は --after <PR>)、取り直さないなら --note を書き直す')
            if state is not None and state != 'hold':
                row.pop('held_at', None)
            if state == 'hold':
                row['held_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
                _forget_turn(pr_number(pr), started=True)
            if state == 'ask':
                for k in ('compared', 'answer', 'rule', 'title', 'carried'):
                    row.pop(k, None)
                row.pop('sha', None)  # 承認を取り直す PR に、前に承認されたコミットを残さない
                _forget_turn(pr_number(pr), started=True)
            elif after and [r for r in rows if pr_number(r['pr']) == pr_number(after) and r.get('state') != 'done']:
                _forget_turn(pr_number(pr), started=True)  # 通知した後に待つ PR を付けた。その PR が入ったら、もう一度通知する
        if before and before != rows:
            _back_up(before, 'order' if prs else 'row', pr_number(pr) if pr and not prs else None)
        write_json_atomic(path, {'rows': rows, 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')})
    return rows


def merged_now(pr, dash):
    """PR が今もう入ったか。5 分のコピーは、前の PR が入った直後に番の来た担当を止めてしまうので、コードホストに直に聞く。読めなければコピー"""
    import coord_common
    repo, n = coord_common.pr_repo_num(pr)
    fact = codehost.pr_view(n, repo=repo, fields='state') if repo else None
    return (fact or coord_common.pr_state(pr, dash=dash) or {}).get('state') == 'merged'


def _ordered_base(fact):
    """PR の入れる先が、順番の表で守る先か (レイヤーの値 ordered_base。無ければ全部)"""
    base = layers.value('ordered_base')
    return not base or fact.get('base') == base


def turn_refusal(pr, dash=None, is_merged=None, me=None, children=()):
    """PR pr を今入れてはいけない理由の文。自分の番なら None。窓口と同じ PC の担当はフック (coord_send_guard.merge_order_refusal) が、
    別の PC の担当は coord-checkpoint order --check が呼ぶ。me は流そうとしている担当の名前の集まり (session_names)、children は今いる担当の名前。
    me があれば、入れる担当 (merger) でないときも断る"""
    dash = dash or DASH
    if ':' in str(pr) and '/' not in str(pr):
        return batch_refusal(str(pr), dash, is_merged, me)
    read = lambda name, default: read_json(os.path.join(dash, name), default)  # noqa: E731
    pr, _, sha = str(pr).strip().partition(' ')  # コマンドにコミットもあれば "<PR> <コミット>" で来る
    pr, sha, rows = pr_number(pr.strip('"\'')), sha.strip(' "\''), order_rows(dash)
    if not in_table(pr, rows):
        if layers.value('ordered_base'):
            import coord_common
            fact = coord_common.pr_state(pr, dash=dash)
            if fact and not _ordered_base(fact):
                return None  # ほかのブランチへ入れる PR は、この表で順番を決めていない
        return f'{pr_word(pr)} は窓口の決めた順番の表に無いので、まだ入れない。窓口が表に足し、順番が来たら監視が通知する'
    asking = asking_prs(rows, read('state.json', {}), read('answers.json', []))
    hold = merge_hold(pr)
    if hold:
        return f'{pr_word(pr)} は、まだ入れない。{hold}。外れたら監視が順番を通知する'
    held = next((r for r in rows if pr_number(r['pr']) == pr and r.get('state') == 'hold'), None)
    if held:
        return f"{pr_word(pr)} は、窓口が止めている{': ' + str(held['note']) if held.get('note') else ''}。窓口が外し、順番が来たら監視が通知する"
    if pr in asking:
        return f'{pr_word(pr)} は、入れてよいという本人の選択がまだ無い (答え待ち・差し戻し・条件つきの答え)。コメントだけの答えでは入れられない。選択肢を付けた短いチケットを窓口が出し直す。選択が届き、順番が来てから入れる'
    unapproved = approved_refusal(pr, sha, dash)
    if unapproved:
        return unapproved
    told = read(TURN_TOLD, {})
    one = merger(pr, rows, read('state.json', {}), read('answers.json', []), set(children), told) if me else None
    if one and one not in me:
        return (f'{pr_word(pr)} を入れるのは {one}。2 人が同じ PR を入れ始めないように、ここでは流さない。'
                f'入れる担当を変えるなら、窓口が merge-order --pr {pr} --by <担当> を書く')
    if f'turn:{pr}' in told:
        return None  # 番が来たと通知した後に、答えを待っていた前の PR が順番に戻っても止めない
    before = ahead(pr, rows, is_merged or (lambda n: merged_now(n, dash)), asking)
    if not before:
        return None
    _forget_sent([f'sent:{pr}'], dash)
    return (f"{pr_word(pr)} の順番はまだ来ていない (前に {', '.join(pr_word(r['pr']) for r in before)})。"
            f'順番が来たら監視が通知するので、そこで流し直す。窓口の決めた順番 (前に並ぶ PR とこの PR の行だけ。全部は coord-checkpoint order):\n'
            f"{order_text(rows, pr, only={pr, *(pr_number(r['pr']) for r in before)})}")


def childless(rows, state=None, children=None):
    """順番の表のうち、PR を待つタスクから担当が 1 人に決まらない PR の番号"""
    state = read_json(STATE, {}) if state is None else state
    children = set((load_config() or {}).get('children') or {}) if children is None else children
    return [pr_word(r['pr']) for r in rows if r.get('state') != 'done' and not ledger_child(pr_number(r['pr']), state, children)]


def _ticket(item_id):
    """答えのチケット (閉じた物も)。無ければ None"""
    import coord_closed
    state = read_json(STATE, {})
    found = lambda rows: next((t for t in rows or [] if isinstance(t, dict) and item_id and t.get('id') == item_id), None)  # noqa: E731
    return next((t for t in (found(state.get(k)) for k in ('todo', 'todo_waiting', 'questions')) if t), None) or found(coord_closed.load(STATE).get('questions'))


def order_command(a):
    """coord.py merge-order [<PR>...] は表 (番号があればその行) を出すだけ。書き換えるのは --set-order・--insert・--pr・--restore を書いたときだけ"""
    one_row = [n for n in ('state', 'note', 'sha', 'after', 'alone', 'by') if getattr(a, n) is not None]
    if sum(map(bool, (a.prs, a.pr, a.set_order, a.insert, a.restore))) > 1:
        raise SystemExit('番号だけの指定 (見る)・--pr (1 行を直す)・--set-order (並べ替える)・--insert (1 本を足す)・--restore (戻す) は、1 回に 1 つだけ書く')
    if a.insert and not a.after:
        raise SystemExit('--insert <PR> は、その前に来る PR を --after <PR> で書く')
    if one_row and not a.pr and not a.insert:
        raise SystemExit(f"--{one_row[0]} は 1 行を直す引数なので、--pr <PR> (足すときは --insert <PR>) と一緒に書く")
    carried = None
    if a.sha:
        import coord_approved
        wrong = coord_approved.compared_error(a.compared)
        import coord_no_ask
        asked = (read_json(ANSWERS, [])[a.answer:a.answer + 1] or [{}])[0] if a.answer is not None and a.answer >= 0 else {}
        wrong = wrong or coord_no_ask.refusal(a.rule, a.answer, _ticket(asked.get('question_id')))
        judge = layers.impl_value('no_ask_refusal', None) if a.rule and not wrong else None
        wrong = judge(a.rule, pr_number(a.pr or a.insert), a.sha) if judge else wrong
        if not wrong and not a.rule:
            carried, wrong = coord_approved.table_commit(pr_number(a.pr or a.insert), a.sha, a.answer, a.compared, read_json(STATE, {}), read_json(ANSWERS, []))
        if wrong:
            raise SystemExit(wrong)
        if a.rule:
            a.answer = coord_no_ask.active(coord_no_ask.load()[0])[a.rule]['answer']
    elif a.compared or a.rule or a.answer is not None:
        raise SystemExit('--compared と --answer と --rule は、--sha と一緒に書く')
    if a.drop and not a.set_order:
        raise SystemExit('--drop は --set-order と一緒に書く')
    if a.prs:
        want = [pr_number(p) for p in a.prs]
        rows = [r for r in order_rows() if pr_number(r['pr']) in want]
        print(json.dumps(rows, ensure_ascii=False) if a.json else order_text(order_rows(), only=set(want)))
        missing = [p for p, n in zip(a.prs, want) if n not in {pr_number(r['pr']) for r in rows}]
        if missing:
            print(f"順番の表に無い: {' '.join(missing)}", file=sys.stderr)
        print('見ただけで、表は変えていない。並べ替えるなら merge-order --set-order <PR> <PR> …', file=sys.stderr)
        return
    if a.restore == 'list':
        for b in reversed(order_backups()):
            print(f"{b['at']}  {'並べ替え' if b.get('what') == 'order' else pr_word(b.get('pr')) + ' の書き換え'}の前 ({len(b['rows'])} 行)")
        return
    title = (codehost.pr_view(pr_number(a.pr or a.insert), fields='title') or {}).get('title') if a.rule else None
    try:
        if a.restore:
            hit, before, rows = restore_order(None if a.restore == 'last' else a.restore)
            print(f"{hit['at']} の書き換えの前の表に戻した ({len(rows)} 行)。取り消すなら、もう一度 merge-order --restore", file=sys.stderr)
            changed = restore_notes(before, rows)
            if changed:
                print('状態か承認されたコミットが変わった PR (違っていれば --pr で直す):\n  ' + '\n  '.join(changed), file=sys.stderr)
        elif a.insert:
            rows = set_order(pr=a.insert, state=a.state, note=a.note, sha=a.sha, alone=a.alone, insert=(a.insert, a.after), compared=a.compared, answer=a.answer, by=a.by, rule=a.rule, title=title, carried=carried)
        elif a.pr or a.set_order:
            rows = set_order(a.set_order or (), a.pr, a.state, a.note, a.sha, a.after, a.alone, drop=a.drop or (), compared=a.compared, answer=a.answer, by=a.by, rule=a.rule, title=title, carried=carried)
        else:
            rows = order_rows()
    except ValueError as e:
        raise SystemExit(str(e))
    print(json.dumps(rows, ensure_ascii=False) if a.json else order_text(rows))
    if (a.pr or a.insert or a.set_order) and not a.json:
        print('\n'.join(note_after_lines(rows, a.pr or a.insert)), file=sys.stderr)
    lost = childless(rows)
    if lost and not a.json:
        print(f"担当が 1 人に決まらない PR: {', '.join(lost)}。順番が来ても担当へ通知できず、窓口に来る。coord.py ledger add --pr <番号> --to child:<担当> で、PR を待つタスクを足す")
