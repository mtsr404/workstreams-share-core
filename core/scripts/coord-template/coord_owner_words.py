"""本人の発言を 1 本の記録に残し、手が空いたときにさかのぼって「どこで片付いたか」を確認する。

抜けはどれも本人の発言が元にある。継ぎ目ごとに監視を足すより、発言を全部残し、
片付いた証拠の無い発言を古い順に確認するほうが、どの継ぎ目で落ちても拾える。

集める: 窓口・担当・監査役の worktree の会話記録 (本人が会話に書いた言葉) と、ダッシュボードの答えに添えた文。
        ファイルごとに読んだ所を覚え、新しい分だけ読む (owner-words-offsets.json)。記録の行はエージェントのアダプターが一般の形にする
        (agent.transcript_row)。エージェント・実行環境が利用者の行に入れる文 (ラベル・届けた連絡・再開の合図) は外す。
確認する: 片付いた証拠の無い発言を古い順に、窓口の状態 (一覧・作業の記録・閉じたタスク・担当への送り・決定) と発言の後の返事を材料に、
        LLM に handled (証拠の原文つき) / open (残っていること) / no_action (相づち・感想) に分けさせる。
        証拠の原文が材料に無い handled は open に戻す (作り話の証拠で閉じない)。
"""
import runtime
import agent
import codehost
import layers
import coord_trials
import hashlib
import json
import os
import re
import time

from coord_common import ANSWERS, DASH, STATE, file_lock, load_config, picked_late, read_json, write_json_atomic
from coord_stalled import _cut

WORDS = os.path.join(DASH, 'owner-words.jsonl')
TRACE = os.path.join(DASH, 'owner-words-trace.json')
OFFSETS = os.path.join(DASH, 'owner-words-offsets.json')
TRACE_MODEL = 'standard'
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分
TRACE_TIMEOUT_S = 600
BATCH = 25
RECHECK_S = 6 * 3600  # 残っている発言を確認し直す間隔
FRESH_S = 1800  # 30 分より新しい発言は、窓口がまだ片付けている途中なので確認しない


# 本人の発言に数えない文の頭: 窓口の仕組みが会話に入れる文の頭 (coord_turn_rules.core_injected_heads。応答の終わりの判定と同じ 1 か所の定義) に、
# 記録にだけ足す頭 (担当への指示の冒頭「あなたは … の窓口 (親) の担当です」と前の版の言い方・渡した本人の答え・監査の材料・通知の件名の形) と、
# エージェントが入れる文 (agent.not_owner_prefixes)、実行環境が入れる文 (runtime.not_owner_prefixes・受信箱の通知の行)。
# 記録にだけ足す頭は、本人の言葉を別の文の中にコピーしたもの (担当の会話の頭・答えの中継)。応答の終わりの判定は本人がその会話で打った文を見るので足さない
def not_owner():
    """本人の発言に数えない文の頭の正規表現 (レイヤーの値は使う時に読む)"""
    import coord_turn_rules
    core = (coord_turn_rules.core_injected_heads() + rf'|あなたは .{{1,40}}の{re.escape(layers.child_word())}です|あなたは .{{1,40}}の窓口 \({re.escape(layers.parent_word())}\) の\S{{1,6}}です'
            r'|本人の答え[:：]|監査の材料[:：]|[A-Z]{3,}(-[A-Z]+)+ ')
    return re.compile(r'^\s*(' + '|'.join([core, runtime.pattern('notice_line')]
                                         + [re.escape(x) for x in agent.not_owner_prefixes() + runtime.not_owner_prefixes()]) + ')')


def owner_mark():
    """本人の言葉を別の道 (スマホなど) から窓口へ中継したときに頭に付く文字列 (値 owner_relay_marks)。外して本人の言葉として数える"""
    return re.compile(r'^(?:' + '|'.join([re.escape(m) for m in layers.value('owner_relay_marks') or ()] or [r'(?!x)x']) + r')\s*')


def owner_text(row):
    """会話の記録の 1 行 (agent.transcript_row の形) が本人の発言なら、その文。ほかは None"""
    if not row or row.get('role') != 'user' or row.get('meta') or row.get('summary'):
        return None
    parts = [b.get('text', '') for b in row.get('blocks') or [] if b.get('type') == 'text']
    skip, mark = not_owner(), owner_mark()
    texts = [mark.sub('', p).strip() for p in parts if p and p.strip() and not skip.match(p)]
    return '\n'.join(texts) or None


def word_sources(config, registry=None):
    """発言を集める worktree の名前: 窓口・今の担当・監査役 (記録の欄 place に入る名前)"""
    names = set((config or {}).get('children') or {})
    if config.get('auditor'):
        names.add(config['auditor'])
    reg = registry or read_json(layers.registry_path(config.get('run_id')), {})
    if reg.get('coordinator_worktree'):
        names.add(os.path.basename(reg['coordinator_worktree'].rstrip('/')))
    return sorted(names)



def word_id(uuid_or_key):
    return 'w-' + hashlib.sha1(str(uuid_or_key).encode('utf-8')).hexdigest()[:10]


WORD_MAX = 3000  # 記録に持つ発言の長さ。続きは full_text が元から引く


def answer_text(a):
    """ダッシュボードの答えを発言の記録に入れる形"""
    choices = [str(c) for c in a.get('choices') or [] if str(c).strip()]
    return f"[チケット {a.get('question_id')} への答え] 選択: {' / '.join([*choices, *filter(None, [picked_late(a)])])} / " + str(a.get('note') or '').strip()


def same_key(row):
    """同じ発言か (担当・秒までの時刻・文)"""
    return (row.get('place'), str(row.get('at') or '')[:19], hashlib.sha1(str(row.get('text') or '').encode('utf-8')).hexdigest())


def mark_duplicates():
    """もう集めた発言のうち、同じ発言の 2 件目以降を「重複」と記録する。記録した数を返す"""
    first, dups = {}, []
    for r in read_rows():
        k = same_key(r)
        if k in first:
            dups.append((r['id'], first[k]))
        else:
            first[k] = r['id']
    if not dups:
        return 0
    with file_lock(TRACE):
        t = read_json(TRACE, {})
        n = 0
        for wid, orig in dups:
            if (t.get(wid) or {}).get('by') != 'dup':
                t[wid] = {'state': 'no_action', 'evidence': f'{orig} と同じ発言 (同じ発言が別の記録にも入っていた)', 'by': 'dup', 'checked_s': time.time(),
                          'checked_at': time.strftime('%Y-%m-%d %H:%M')}
                n += 1
        write_json_atomic(TRACE, t)
    return n


def collect(config=None, roots=None, now_s=None, registry=None):
    """新しい発言を WORDS に足し、足した数を返す"""
    config = config if config is not None else load_config()
    now_s = now_s or time.time()
    offsets = read_json(OFFSETS, {})
    rows_now = read_rows()
    seen = {r['id'] for r in rows_now}
    # 同じ発言が 2 つの記録に別の id で入ることがある (エージェントによっては、会話を引き継ぐと前の記録を新しい記録に写す)。担当・時刻・文が同じなら 1 件にする
    seen_same = {same_key(r) for r in rows_now}
    new = []
    for place in word_sources(config, registry):
        for root in roots or agent.transcript_roots():
            for path in agent.transcript_files(place, [root]):
                real = os.path.realpath(path)
                size = os.path.getsize(real)
                start = offsets.get(real, 0)
                if start == 0 and os.path.getmtime(real) < now_s - 7 * 86400:
                    offsets[real] = size  # 7 日より前の記録は初めから読まない
                    continue
                if size <= start:
                    offsets[real] = size if size < start else start
                    continue
                with open(real, 'rb') as f:
                    f.seek(start)
                    chunk = f.read()
                end = chunk.rfind(b'\n') + 1
                offsets[real] = start + end
                for line in chunk[:end].decode('utf-8', 'replace').splitlines():
                    rec = agent.transcript_row(line)
                    text = owner_text(rec)
                    wid = word_id(rec['id']) if rec and rec.get('id') else None
                    if not text or not wid or wid in seen:
                        continue
                    row = {'id': wid, 'at': _local(rec['at']), 'place': place, 'text': text[:WORD_MAX], 'uuid': rec['id'], 'path': real}
                    seen.add(wid)
                    if same_key(row) in seen_same:
                        continue
                    seen_same.add(same_key(row))
                    new.append(row)
    week_ago = time.strftime('%Y-%m-%d', time.localtime(now_s - 7 * 86400))
    for i, a in enumerate(read_json(ANSWERS, [])):
        note = str(a.get('note') or '').strip()
        wid = word_id(f'answer:{i}')
        choices = [str(c) for c in a.get('choices') or [] if str(c).strip()]
        # 選択だけの答えも本人の言葉 (要求の元)。片付いたかの確認 (trace) には回さず、coord_requests が要求に付ける
        # 古い答えも取り込む (古い答えを飛ばすと、答えを集め始める前の答えが記録に入らず、出どころを探すときに見落とす)。
        # 取り込んだ時に 7 日より古い答えは late にし、片付いたかの確認 (LLM) には回さない (古い答えをまとめて確認し直さない)
        if (note or choices) and wid not in seen:
            seen.add(wid)
            late = str(a.get('at') or '') < week_ago
            new.append({'id': wid, 'at': str(a.get('at'))[:19], 'place': 'ダッシュボード', 'item': a.get('question_id'),
                        'text': answer_text(a)[:WORD_MAX], **({} if note else {'choice_only': True}),
                        **({'late': True} if late else {})})
    if new:
        with open(WORDS, 'a', encoding='utf-8') as f:
            for r in sorted(new, key=lambda r: r['at']):
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
    write_json_atomic(OFFSETS, offsets)
    return len(new)


def _local(at_s):
    """記録の時刻 (epoch 秒) をローカルの時刻の文にする。読めなかった時刻 (0) は今"""
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(at_s) if at_s else time.localtime())


def read_rows():
    """本人の言葉の記録の行 (ファイルの順。後から取り込んだ古い答えが末尾にあるので、新しい順が要る所は at で並べる)"""
    try:
        with open(WORDS, encoding='utf-8') as f:
            return [layers.renamed_fields('owner_words', json.loads(x)) for x in f if x.strip()]
    except OSError:
        return []


def full_text(row, answers=None):
    """発言の全文。記録 (WORDS) は 3000 字までなので、長い物は元の答えか会話の記録から引き直す。引けなければ、切れていると分かる文を付ける"""
    text = str(row.get('text') or '')
    if len(text) < WORD_MAX:
        return text
    if row.get('item'):
        for a in read_json(ANSWERS, []) if answers is None else answers:
            if a.get('question_id') == row['item'] and str(a.get('at'))[:19] == row.get('at'):
                return answer_text(a)
    elif row.get('path'):
        try:
            with open(row['path'], encoding='utf-8', errors='replace') as f:
                for line in f:
                    if str(row.get('uuid')) in line:
                        rec = agent.transcript_row(line)
                        if rec and rec.get('id') == row['uuid']:
                            return owner_text(rec) or text
        except OSError:
            pass
    return text + '\n(記録は 3000 字まで。続きは元の会話にある)'


def open_words(rows, trace, now_s, recheck=True):
    """片付いた証拠の無い発言 (古い順)。30 分より新しいもの・6 時間以内に確認して残ったもの・取り込みが遅れた古い答え (late) は除く"""
    out = []
    fresh = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s - FRESH_S))
    for r in rows:
        t = trace.get(r['id']) or {}
        if t.get('state') in ('handled', 'no_action', 'routed', 'stuck') or r['at'] > fresh or r.get('choice_only') or r.get('meeting') or r.get('late'):
            continue
        if recheck and t.get('state') == 'open' and now_s - float(t.get('checked_s') or 0) < RECHECK_S:
            continue
        out.append(r)
    return out


_AFTER = {}


def _after_index(path, limit=2000):
    """会話記録 1 つを 1 回だけ読み、本人の発言の uuid ごとに、その後に AI が書いた本文 (次の本人の発言まで、limit 字まで) を作る"""
    if path in _AFTER:
        return _AFTER[path]
    index, current, buf = {}, None, []
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                rec = agent.transcript_row(line)
                if not rec:
                    continue
                if owner_text(rec) and rec.get('id'):
                    if current:
                        index[current] = '\n'.join(buf)[:limit]
                    current, buf = rec['id'], []
                elif current and rec.get('role') == 'assistant' and sum(map(len, buf)) < limit:
                    buf += [b.get('text', '') for b in rec['blocks'] if b.get('type') == 'text']
    except OSError:
        pass
    if current:
        index[current] = '\n'.join(buf)[:limit]
    _AFTER[path] = index
    return index


def after_text(word, limit=2000):
    """発言の後に、同じ worktree の会話で AI が書いた本文 (返事)。ダッシュボードの答えの文は、渡した送り文と同じチケットの後の案"""
    if word.get('item'):
        return dashboard_after(word, limit)
    if not word.get('path') or not word.get('uuid'):
        return ''
    return _after_index(word['path'], limit).get(word['uuid'], '')


def dashboard_after(word, limit=2000):
    """ダッシュボードの答えの文の後: 窓口が担当へ渡した送り文 (本人の文の頭を含むもの) と、同じチケットの後の案の本文・返事・閉じた理由。
    これを渡さず確認すると、渡して作り直していた答えの文まで「残っている」に落ちる"""
    note = ''
    for i, a in enumerate(read_json(ANSWERS, [])):
        if word_id(f'answer:{i}') == word['id']:
            note = ' '.join(str(a.get('note') or '').split())
            break
    head = note[:15]
    out = []
    try:
        with open(os.path.join(DASH, 'events.jsonl'), encoding='utf-8') as f:
            for line in f:
                if head and head not in ' '.join(line.split()):
                    continue
                e = json.loads(line)
                if e.get('kind') == 'coord_send' and str(e.get('at') or '') >= word['at'][:16]:
                    out.append(f"[{e['at'][_MD_HM]} 窓口→{e.get('child')}] {_cut(e.get('body'), 400)}")
    except (OSError, ValueError):
        pass
    state = read_json(STATE, {})
    for k in ('todo', 'todo_waiting', 'questions'):
        for t in state.get(k) or []:
            if t.get('id') == word['item'] and max(str(t.get('revised_at') or ''), str(t.get('closed_at') or ''), str(t.get('reply_at') or '')) >= word['at'][:16]:
                out.append(f"[チケット {t['id']} の後の案] {_cut(t.get('why'), 500)} / 返事: {_cut(t.get('reply'), 200)} / 閉じた理由: {_cut(t.get('closed_note'), 200)}")
    return '\n'.join(out)[:limit]


def material(state, since):
    """確認する材料。発言の後に動いたものだけに絞る"""
    # from (本人の原文が入る) と動かす担当も渡す。無いと、本人の言葉から作ったタスクを確認で見つけられない
    led = [{'id': r.get('id'), 'what': _cut(r.get('what'), 160), 'status': _cut(r.get('status'), 160), 'from': _cut(r.get('from'), 160),
            'mover': (r.get('mover') or {}).get('name') if isinstance(r.get('mover'), dict) else None}
           for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows]
    done = [{'id': r.get('id'), 'what': _cut(r.get('what'), 120), 'closed': _cut(r.get('closed_note'), 160)}
            for r in (state.get('ledger_done') or []) if str(r.get('closed_at') or '') >= since]
    items = [{'id': t.get('id'), 'title': _cut(t.get('title'), 100), 'why': _cut(t.get('why'), 200), 'closed': _cut(t.get('closed_note'), 120)}
             for k in ('todo', 'todo_waiting', 'questions') for t in state.get(k) or []
             if max(str(t.get('published_at') or ''), str(t.get('revised_at') or ''), str(t.get('closed_at') or '')) >= since or k != 'questions']
    sends = []
    try:
        with open(os.path.join(DASH, 'events.jsonl'), encoding='utf-8') as f:
            for line in f:
                e = json.loads(line)
                if e.get('kind') == 'coord_send' and str(e.get('at') or '') >= since:
                    sends.append({'at': e['at'][_MD_HM], 'child': e.get('child'), 'body': _cut(e.get('body'), 220)})
    except (OSError, ValueError):
        pass
    return {'ledger_open': led, 'ledger_closed': done, 'items': items, 'sends_to_children': sends[-300:]}


# LLM に渡す判定の文。推し量りの返事を片付いたと取り違えた例は値 owner_words_judge_examples から差し込む (使う時に読む)
PROMPT_HEAD = """AI の窓口が本人 (責任者) の言葉を受けて動いている。下の words の各発言について、その発言が片付いたかを materials と after (その発言の後にその{place}で AI が書いた返事) から判定する。
- handled: 依頼が済んだ (作った・直した・出した・閉じた結果がある) か、質問に答えが返った。「やります」「確認します」「担当へ送った」「一覧のチケットにした」「タスクにした」だけでは handled にしない。evidence に materials か after からそのままコピーした 10〜80 字を書く
  不具合の報告 (表示されない・動かない・バグった・おかしい) は、原因を確認して直した記録か、本物の画面で再現しないと確認した記録があるときだけ handled。「開き直せば出るはず」「〜のはずです」のような推し量りの返事だけなら open
"""
PROMPT_TAIL = """- routed: 済んではいないが、一覧のチケット・タスク・PR・担当への送りに渡した。ref に渡した先を 1 つ書く (一覧のチケットの id かタスクの id を materials からそのまま、または PR なら "#番号")。evidence に渡した証拠を写す
- open: 応えた証拠も渡した先も無い、または途中で止まっている。left に残っていることを 20〜60 字で、to に次に動かす先 (担当の名前・窓口・本人) を書く
- no_action: 相づち・感想・了承だけで、応える物が無い
迷ったら open。JSON だけを返す: {"words": [{"id": "", "state": "handled|routed|open|no_action", "evidence": "", "ref": "", "left": "", "to": ""}]}
"""


def prompt():
    """判定の文 (値 owner_words_judge_examples の例を挟む)。発言を書いた場の呼び名は値 owner_words_place (既定「会話」)"""
    return PROMPT_HEAD.replace('{place}', str(layers.value('owner_words_place') or '会話')) + ''.join(f'  {x}\n' for x in layers.value('owner_words_judge_examples') or ()) + PROMPT_TAIL


def run_llm(text, model=TRACE_MODEL):
    return agent.ask(text, model, TRACE_TIMEOUT_S)


_NORM = re.compile(r'[\s*`_#>「」『』、。,.・:：()（）\[\]"\'\\-]+')


def evidence_in(ev, body, min_run=15):
    """証拠の文が材料にあるか。LLM は写すときに読点を足し、太字の記号を落とすので、記号と空白をならして 15 字以上続けて一致すれば有るとする
    (完全一致で確認すると、片付いた発言の多くが「証拠が見当たらない」に落ちる)"""
    import difflib
    e, b = _NORM.sub('', str(ev or '')), _NORM.sub('', str(body or ''))
    if len(e) < 8:
        return False
    if e in b:
        return True
    m = difflib.SequenceMatcher(None, e, b, autojunk=False).find_longest_match(0, len(e), 0, len(b))
    return m.size >= min(min_run, len(e))


@coord_trials.judged  # LLM を呼ぶ判定。試しの間は時間とトークンを残す
def trace(limit=BATCH * 4, run=None, now_s=None, state=None):
    """片付いた証拠の無い発言を古い順に確認、TRACE に書く。確認した結果 [(発言, 判定)] を返す"""
    now_s = now_s or time.time()
    state = read_json(STATE, {}) if state is None else state
    result = read_json(TRACE, {})
    words = open_words(read_rows(), result, now_s)[:limit]
    out = []
    # タスクの本文に発言の id を書いて渡したものは、確認する前に自動で「そのタスクへ渡した」とする (タスクを作って担当に持たせても、
    # 判定役は「担当へ送っただけ」と読み、残りに出し続けるため)。タスクが閉じれば follow_routed が handled にする
    linked = {}
    all_rows = read_rows()
    waiting = [w for w in all_rows if (result.get(w['id']) or {}).get('state') in ('open', 'stuck')]  # 確認し直しの間 (6 時間) に関係なく結び付ける
    for w in list({x['id']: x for x in words + waiting}.values()):
        done = closed_row_for_word(state, w['id'])
        if done:
            # タスクがもう閉じている (閉じたタスクに渡した発言が「渡していない」と出続けないように)
            linked[w['id']] = {'state': 'handled', 'evidence': f"タスク {done['id']} が閉じた: {str(done.get('closed_note') or '')[:120]}", 'left': '', 'to': '',
                               'checked_s': now_s, 'checked_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), 'ref': done['id'], 'by': 'ledger'}
            continue
        item = waiting_item_for_word(state, w)
        if item:
            # チケットへのコメントが担当へ届き、チケットが担当の作り直しの待ちにある (残りに出し続けないように)
            linked[w['id']] = {'state': 'routed', 'evidence': f"チケット {item['id']} へのコメントが {item.get('child')} へ届き、チケットは担当の作り直しの待ち", 'left': '', 'to': item.get('child') or '',
                               'checked_s': now_s, 'checked_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), 'ref': item['id'], 'routed_s': now_s}
            continue
        row_id = ledger_row_for_word(state, w['id'])
        if row_id:
            linked[w['id']] = {'state': 'routed', 'evidence': f'タスク {row_id} の本文に発言の id がある', 'left': '', 'to': '',
                               'checked_s': now_s, 'checked_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)), 'ref': row_id, 'routed_s': now_s}
    if linked:
        result.update(linked)
        out += [(w, linked[w['id']]) for w in list({x['id']: x for x in words + waiting}.values()) if w['id'] in linked]
        _merge_trace(linked)
        words = [w for w in words if w['id'] not in linked]
    for i in range(0, len(words), BATCH):
        batch = words[i:i + BATCH]
        mat = material(state, batch[0]['at'])
        payload = [{'id': w['id'], 'at': w['at'], 'place': w['place'], 'text': w['text'][:800], 'after': after_text(w)} for w in batch]
        body = json.dumps({'words': payload, 'materials': mat}, ensure_ascii=False)
        try:
            raw = (run or run_llm)(prompt() + body)
            judged = json.loads(re.sub(r'^```(?:json)?|```$', '', str(raw).strip()).strip()).get('words') or []
        except Exception:  # noqa: BLE001  確認できなかったまとまりは次に回す
            continue
        by_id = {j.get('id'): j for j in judged if isinstance(j, dict)}
        for w in batch:
            if w['id'] not in by_id:
                continue  # 判定が返らなかった発言は記録せず、次の回で確認し直す (残りに数えると外れが混ざる)
            j = by_id[w['id']]
            state_ = j.get('state') if j.get('state') in ('handled', 'routed', 'open', 'no_action') else 'open'
            ev = str(j.get('evidence') or '').strip()
            ref = str(j.get('ref') or '').strip()
            if state_ in ('handled', 'routed') and not evidence_in(ev, body):
                state_, j['left'] = 'open', '片付いた証拠が材料に見当たらない'
            if state_ == 'routed' and not (PR_REF.fullmatch(ref) or (ref and ref in body)):
                state_, j['left'] = 'open', f'渡した先 ({ref or "無し"}) が材料に見当たらない'
            row = {'state': state_, 'evidence': ev[:120], 'left': _cut(j.get('left'), 100), 'to': _cut(j.get('to'), 40),
                   'checked_s': now_s, 'checked_at': time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s)),
                   **({'ref': ref, 'routed_s': now_s} if state_ == 'routed' else {})}
            result[w['id']] = row
            out.append((w, row))
        _merge_trace({w['id']: result[w['id']] for w in batch if w['id'] in result})  # まとまりごとに書く (途中で落ちても確認した分は残る・進みが見える)
    return out


ITEM_ANSWER = re.compile(r'^\[(?:項目|チケット) (\S+) への答え\]')


def waiting_item_for_word(state, w):
    """一覧のチケットへのコメントで、そのチケットが担当の作り直しの待ち (todo_waiting) にあれば、そのチケット"""
    m = ITEM_ANSWER.match(str(w.get('text') or ''))
    if not m:
        return None
    return next((t for t in (state or {}).get('todo_waiting') or [] if isinstance(t, dict) and t.get('id') == m.group(1) and t.get('child')), None)


def closed_row_for_word(state, wid):
    """閉じたタスク (ledger_done) で、本文に発言の id を書いたもの。無ければ None"""
    for r in (state or {}).get('ledger_done') or []:
        if isinstance(r, dict) and r.get('id') and any(wid in str(r.get(k) or '') for k in ('what', 'from', 'needs', 'status')):
            return r
    return None


def ledger_row_for_word(state, wid):
    """開いたタスクで、本文 (what・from・needs・status) に発言の id を書いたものの id。無ければ None"""
    for rows in ((state or {}).get('ledger') or {}).values():
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict) and r.get('id') and any(wid in str(r.get(k) or '') for k in ('what', 'from', 'needs', 'status')):
                return r['id']
    return None


def _merge_trace(rows):
    """確認した発言の分だけを、今の記録に重ねて書く。確認の間に付いた記録 (手で付けた記録・渡し先が閉じた・担当が済みと返した) を消さない
    (始めに読んだ記録をまとめて丸ごと書き戻すと、その間に付けた記録が消える)。
    確認し直しの間に手で記録を付けた発言は、確認した結果で上書きしない"""
    if not rows:
        return
    with file_lock(TRACE):
        now = read_json(TRACE, {})
        for wid, row in rows.items():
            cur = now.get(wid) or {}
            if cur.get('by') in ('hand', 'ledger', 'follow') and float(cur.get('checked_s') or 0) >= float(row.get('checked_s') or 0):
                continue  # 確認始めより後に付いた記録を残す
            now[wid] = row
        write_json_atomic(TRACE, now)


def close_errors(word_text, note):
    """発言を「片付いた (handled)」にするのを止める理由の一覧。判定はレイヤーの登録 WORD_CLOSE_CHECKS
    ((発言の文, 片付けたときのメモ) → 止める理由の文か空)。登録が無ければ止めない"""
    out = []
    for kind in layers.KINDS:
        mod = layers.impl(kind)
        for fn in (getattr(mod, 'WORD_CLOSE_CHECKS', None) or ()) if mod else ():
            why = layers.guarded(fn, '発言を片付ける前の検査')(word_text, note)
            if why:
                out.append(str(why))
    return out


def left_words():
    """確認して残った発言 (古い順)。渡した先が 48 時間たっても閉じない発言 (stuck) も残りに数える"""
    t = read_json(TRACE, {})
    return [(r, t[r['id']]) for r in read_rows() if (t.get(r['id']) or {}).get('state') in ('open', 'stuck')]


# 渡した先 (一覧のチケット・タスク・PR) が閉じたかを自動で見続ける。タスクやチケットに載ったまま
# 済んでいないのに「片付いた」とされることがある。渡しただけで片付いたことにしない
PR_REF = re.compile(r'#\d+')  # 判定役が ref に返す PR の内部の形「#<番号>」(判定の文でこの形を指定する。コードホストの書き方とは別)
ROUTED_STUCK_S = 48 * 3600


DECISION_REF = re.compile(r'd\d+-[\w.-]+')  # 本人の決定のタスクの id (coord_decisions.row_id の形)


def decision_closed(ref, decisions=None):
    """決定が片付いたか: 記録 (mark) が無い・後で (later) は False、ほかの記録は True、決定が見つからなければ None。
    渡した先が決定のとき、その記録を読まないと、片付いたと記録した発言が「渡した先が見当たらない」で残る"""
    rows = read_json(os.path.join(DASH, 'decisions.json'), []) if decisions is None else decisions
    row = next((r for r in rows if isinstance(r, dict) and r.get('id') == ref), None)
    if row is None:
        return None
    mark = row.get('mark') or {}
    return bool(mark) and mark.get('kind') != 'later'


def ref_closed(ref, state, pr_state=None, decisions=None):
    """渡した先が閉じたか: True (閉じた) / False (開いている) / None (見つからない)"""
    if DECISION_REF.fullmatch(ref):
        c = decision_closed(ref, decisions)
        if c is not None:
            return c
    if PR_REF.fullmatch(ref):
        st = (pr_state or _pr_state_of)(ref[1:])
        return None if st is None else st in ('merged', 'closed')  # コードホストのインターフェースが一般の形 (open・merged・closed) にそろえた状態
    for k in ('todo', 'todo_waiting', 'todo_drafts'):
        if any(x.get('id') == ref for x in state.get(k) or []):
            return False
    if any(x.get('id') == ref for x in state.get('questions') or []):
        return True
    led = state.get('ledger') or {}
    if any(r.get('id') == ref for rows in led.values() if isinstance(rows, list) for r in rows):
        return False
    if any(r.get('id') == ref for r in state.get('ledger_done') or []):
        return True
    return None


def _pr_state_of(number):
    """プロジェクトの主のリポジトリの PR の状態 (open・merged・closed)。コードホストのアダプターかリポジトリが無い・読めなければ None"""
    repo = (layers.value('repos') or {}).get('')
    p = codehost.pr_view(number, repo=repo, fields='state') if repo else None
    return (p or {}).get('state') or None


def follow_routed(state=None, now_s=None, pr_state=None):
    """渡した発言の先を見て、閉じたら handled、48 時間たっても開いていれば stuck にする。変えた数 (閉じた, 止まった) を返す"""
    now_s = now_s or time.time()
    state = read_json(STATE, {}) if state is None else state
    with file_lock(TRACE):
        return _follow_routed(state, now_s, pr_state)


def _said_s(rows):
    """発言の id → 本人が言った時刻 (秒)"""
    out = {}
    for w in rows:
        try:
            out[w['id']] = time.mktime(time.strptime(str(w.get('at'))[:19], '%Y-%m-%d %H:%M:%S'))
        except (KeyError, ValueError):
            pass
    return out


def revised_after(ref, state, said_s):
    """渡した先が一覧に開いたチケットで、本人の発言の後に作り直された (revised_at・reply_at) か"""
    if said_s is None:
        return False
    for x in state.get('todo') or []:
        for k in ('revised_at', 'reply_at') if x.get('id') == ref else ():
            try:
                if time.mktime(time.strptime(str(x.get(k))[:19], '%Y-%m-%d %H:%M:%S')) > said_s:
                    return True
            except ValueError:
                pass
    return False


def _follow_routed(state, now_s, pr_state, said=None):
    t = read_json(TRACE, {})
    said = _said_s(read_rows()) if said is None else said
    closed = stuck = unstuck = 0
    for wid, r in t.items():
        if r.get('state') not in ('routed', 'stuck'):
            continue
        c = ref_closed(r.get('ref') or '', state, pr_state)
        if c:
            t[wid] = {**r, 'state': 'handled', 'evidence': f"{r.get('ref')} が閉じた ({r.get('evidence', '')[:60]})", 'by': 'follow', 'checked_s': now_s}
            closed += 1
        elif c is False and revised_after(r.get('ref') or '', state, said.get(wid)):
            # 渡した先のチケットが、発言の後に作り直されて一覧に出ている。本人の判定待ちで、閉じれば片付く
            if r.get('state') == 'stuck':
                t[wid] = {**r, 'state': 'routed', 'left': '', 'checked_s': now_s}
                unstuck += 1
        # 止まりは本人が言った時刻から数える。確認した時刻から数えると、確認を始める前の古い発言が
        # 「今日渡した」扱いになり、閉じた担当に渡したまま止まる
        elif r.get('state') == 'routed' and now_s - min(float(r.get('routed_s') or now_s), said.get(wid, now_s)) > ROUTED_STUCK_S:
            kids = {c_.get('key') for c_ in state.get('children') or [] if isinstance(c_, dict)}
            if c is False:
                left = f"{r.get('ref')} に渡して 48 時間たっても閉じていない"
            elif r.get('ref') in kids:
                # 担当の名前に渡しただけの発言は、閉じたかを自動で見分けられない。「見当たらない」と書くと、担当がいるのに迷子に読める
                left = f"担当 {r.get('ref')} に渡しただけで 48 時間。タスクも一覧のチケットも無いので、片付いたかを自動で見分けられない (担当の報告で確認して words mark するか、タスクにする)"
            elif r.get('ref') in ('coord', layers.parent_word()):
                # 窓口そのものに渡した発言は担当の名前を探しても見つからない。「見当たらない」と書くと迷子に読める
                left = "窓口に渡しただけで 48 時間。タスクも一覧のチケットも無いので、窓口の返事で確認して words mark するか、タスクにする"
            else:
                left = f"渡した先 {r.get('ref')} が見当たらない"
            t[wid] = {**r, 'state': 'stuck', 'left': left, 'checked_s': now_s}
            stuck += 1
    if closed or stuck or unstuck:
        write_json_atomic(TRACE, t)
    return closed, stuck


RESEND_OVERDUE_S = 24 * 3600


def resend_target(ref, children, ledger_rows):
    """渡した先 (ref) から送り直す担当。担当の名前ならその担当、タスクならタスクを動かしている担当 (mover の kind=child)。
    人・会議が持つタスク、PR、見当たらない先は None (窓口がまとめて受ける)"""
    if ref in (children or {}):
        return ref
    row = (ledger_rows or {}).get(ref) or {}
    mover = row.get('mover') if isinstance(row.get('mover'), dict) else {}
    if mover.get('kind') == 'child' and mover.get('name') in (children or {}):
        return mover['name']
    return None


def stuck_resend_groups(trace, words_by_id, children, ledger_rows):
    """渡して 48 時間閉じていない発言 (stuck) のうち、まだ送り直していないものを、送り先ごとにまとめる {送り先: [(id, 本人の言葉, ref)]}"""
    groups = {}
    for wid, r in sorted(trace.items()):
        if r.get('state') != 'stuck' or r.get('resent_s'):
            continue
        ref = r.get('ref') or ''
        groups.setdefault(resend_target(ref, children, ledger_rows), []).append((wid, str(words_by_id.get(wid) or ''), ref))
    return groups


def overdue_after_resend(trace, now_s):
    """送り直して 1 日たっても閉じていない発言の id (本人の一覧に出す)"""
    return sorted(wid for wid, r in trace.items()
                  if r.get('state') == 'stuck' and r.get('resent_s') and now_s - float(r['resent_s']) > RESEND_OVERDUE_S
                  and not r.get('listed_s'))


def resend_text(rows):
    lines = ['本人の言葉で、あなたに渡してから 48 時間たっても閉じていないもの。片付いたら coord-report で「<id> 済み: <何で>」と 1 行ずつ書く。'
             f"片付けられないなら理由を {runtime.word('ask_kind')} で窓口へ。1 日たっても閉じなければ本人の一覧に出る" + layers.note('resend_text')]
    lines += [f'- {wid} (渡した先 {ref}): {text}' for wid, text, ref in rows]
    return '\n'.join(lines)


def mark_resent(word_ids, now_s, field='resent_s'):
    with file_lock(TRACE):
        t = read_json(TRACE, {})
        for wid in word_ids:
            if wid in t:
                t[wid] = {**t[wid], field: now_s}
        write_json_atomic(TRACE, t)


def mark(word_ids, state_, note):
    with file_lock(TRACE):
        t = read_json(TRACE, {})
        for wid in word_ids:
            t[wid] = {**(t.get(wid) or {}), 'state': state_, 'evidence': note[:120], 'checked_s': time.time(),
                      'checked_at': time.strftime('%Y-%m-%d %H:%M'), 'by': 'hand'}
        write_json_atomic(TRACE, t)


WORD_ID = re.compile(r'\bw-[0-9a-f]{10}\b')
SAID_DONE = re.compile(r'済み|済んだ|片付いた|対応した|答えた')
SAID_NOT_DONE = re.compile(r'未|まだ|残り|残る|途中|待ち')


def _status_of(text):
    """文の頭 60 字で先に出る語が「済み」側なら True・「まだ」側なら False・無ければ None"""
    d, n = SAID_DONE.search(text[:60]), SAID_NOT_DONE.search(text[:60])
    if not d and not n:
        return None
    return bool(d) and (not n or d.start() < n.start())


def done_ids_in(seg):
    """区切り 1 つの中で、直後 (・で並べた id はまとめて最後の id の直後) に「済み」が続く id。
    説明の中で触れただけの id (「(後に w-… の方針で)」) は数えない。区切りの頭の「済み: w-…」の形も読む"""
    parts = WORD_ID.split(seg)
    ids = WORD_ID.findall(seg)
    out, run = [], []
    for i, wid in enumerate(ids):
        run.append(wid)
        after = parts[i + 1]
        if re.fullmatch(r'[\s・、,，と]*', after) and i + 1 < len(ids):
            continue  # 次の id と並べただけ
        st = _status_of(after)
        if st is None and run[0] == ids[0] and re.search(r'(済み|済んだ)\s*[:：]?\s*$', parts[0]):
            st = True  # 「済み: w-…・w-…」の形
        if st:
            out += run
        run = []
    return out


def done_words_in_ledger(state):
    """タスクの状態で担当が「w-… 済み <根拠>」と返した発言 {id: 根拠}。
    担当はタスクに返すが発言の一覧は別に持つので、ここで写さないと残りとして挙がり続ける"""
    out = {}
    for rows in (state.get('ledger') or {}).values():
        for r in rows or []:
            for seg in re.split(r'\s/\s|\n', str(r.get('status') or '')):
                for wid in done_ids_in(seg):
                    out[wid] = f"{r.get('id')}: {seg[seg.index(wid):].strip()}"  # 根拠 (PR 番号など) が 120 字に入るよう id から
    return out


def done_words_in_reports(reports):
    """担当の報告 ({担当: [{at, text}]}) で「w-… 済み」と返した発言 {id: 根拠}。タスクでなく報告に返す担当もいる"""
    out = {}
    for child, rows in (reports or {}).items():
        for rep in rows or []:
            for seg in re.split(r'\s/\s|\n', str(rep.get('text') or '')):
                for wid in done_ids_in(seg):
                    out[wid] = f"{child} の報告 {str(rep.get('at'))[_MD_HM]}: {seg[seg.index(wid):].strip()}"
    return out


def close_said_done(state, reports=None):
    """残りの発言のうち、担当がタスクか報告で済みと返したものを片付いたと記録する。記録した id を返す"""
    with file_lock(TRACE):
        return _close_said_done(state, reports)


def _close_said_done(state, reports):
    t = read_json(TRACE, {})
    said = {**done_words_in_reports(reports), **done_words_in_ledger(state)}
    done = {wid: note for wid, note in said.items() if (t.get(wid) or {}).get('state') == 'open'}
    for wid, note in done.items():
        t[wid] = {**t[wid], 'state': 'handled', 'evidence': note[:120], 'checked_s': time.time(),
                  'checked_at': time.strftime('%Y-%m-%d %H:%M'), 'by': 'ledger'}
    if done:
        write_json_atomic(TRACE, t)
    return sorted(done)
