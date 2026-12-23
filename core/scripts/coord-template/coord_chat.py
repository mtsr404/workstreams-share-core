# ダッシュボードの「窓口とのやりとり」: 本人が窓口に書いた発言と、窓口の返事の組を、窓口の会話記録から作る
# (本人が投げた質問とその答えの一覧を、切り替えて見られるようにする。発言は全部並べる)
# 会話記録は大きいので、画面を開くたびには読まない。sync_live が 1 分ごとに、前に読んだ所から先だけを読んで chat.json に貯める。
# 記録の 1 行の読み方 (どの行が届いた文・本文か) はエージェントのアダプター (agent.chat_items) が持つ
import hashlib
import re
import os
import time

import coord_lang
import agent
import layers
import runtime
from coord_common import AUTO_HEAD, COORD_HEAD, DASH, read_json, transcript_paths, write_json_atomic

CHAT_FILE = os.path.join(DASH, 'chat.json')
# 1 回に読む量の上限。初めの読み込みで sync_live の 1 分の輪を止めず、PC を重くしない。追いつくまで何周かに分けて読む
READ_BUDGET_BYTES = 256 * 1024 * 1024


def _prefixes(key):
    """エージェントと実行環境が会話に入れる文の見分け key (agent・runtime の chat_prefixes。使う時に読む)"""
    return agent.chat_prefixes()[key] + runtime.chat_prefixes()[key]


def ignored():
    """本人の発言でも窓口に届いた連絡でもない、会話の区切りにしない文 (エージェント・実行環境が入れる文): (文の頭, どこかに含む文)"""
    return _prefixes('ignored'), _prefixes('ignored_anywhere')


def other_prefixes():
    """本人以外から窓口に届いた連絡の頭。返事の区切りにする (この後の窓口の文は、本人への返事ではない)。
    頭の文はコアの監視・窓口が送る文の頭 (coord_common.AUTO_HEAD・COORD_HEAD・CHILD-WAKE と、窓口のスクリプトの通知)。
    窓口のスクリプトの呼び名は layers.scripts_heads() (窓口がその語で書いた通知の頭に当てる。前のバージョンの呼び名も含む。使う時に読む)"""
    return ((AUTO_HEAD, 'CHILD-WAKE', COORD_HEAD, *layers.scripts_heads())
            + _prefixes('other'))


def incoming_kind(text):
    """届いた文が 本人 (owner) / ほかから (other) / 数えない (None) のどれか"""
    text = text.strip()
    heads, anywhere = ignored()
    if not text or text.startswith(heads) or any(x in text for x in anywhere):
        return None
    return 'other' if text.startswith(other_prefixes()) else 'owner'


def entries(items):
    """記録の 1 行の [(種類, 本文)] (agent.chat_items) を [(kind, 本文)] に。kind は owner / other / reply (窓口の本文)"""
    out = []
    for kind, text in items or []:
        if kind == 'reply':
            out.append(('reply', text))
            continue
        who = incoming_kind(text)
        if kind == 'user' and who:
            out.append((who, text.strip()))
        elif kind == 'queued' and who == 'owner':
            # 作業の途中に届いたほかからの連絡では区切らない。窓口はそのまま本人への作業を続け、最後の本文が本人への返事になる
            # (区切ると、担当の連絡が届きやすい窓口では本人の発言の多くが「返事なし」になる)
            out.append((who, text.strip()))
    return out


def has_notice(items):
    """この行に、本人の発言でも窓口へ届いた連絡でもない、内容のある届いた文 (作業の終わりの通知など。ignored に当たる文) があるか。
    窓口の返事の区切りにはしないが、その後の本文が「前の返事への答え」でなく通知への対応かもしれないので、
    通知の前の返事を残しておくために使う"""
    for kind, text in items or []:
        if kind in ('user', 'queued') and text.strip() and incoming_kind(text) is None:
            return True
    return False


def event_key(at, kind, text):
    return f"{at}|{kind}|{hashlib.sha1(text.encode('utf-8')).hexdigest()[:16]}"


def quotes(reply, said):
    """窓口の文が本人の発言を引いている (空白を除いて 10 字続けて同じ所がある)。発言の頭の【…】(どこから来たかを示す頭の文字列) は見ない"""
    s = ''.join(re.sub(r'^【[^】]*】', '', str(said or '').strip()).split())
    r = ''.join(str(reply or '').split())
    return len(s) >= 10 and any(s[i:i + 10] in r for i in range(0, len(s) - 9, 5))


def read_new(path, offset, pending, budget):
    """offset から先の完全な行を読み、(新しい出来事, 次の offset, 返事の候補, 読んだバイト数)。
    窓口の本文は、次に何かが届くまでの最後の 1 つが返事になる。届いた時点で候補を出来事にし、途中の本文は貯めない (頭に「>」で発言を引いた本文だけは残す)。
    ただし本人の発言を引いて答えた本文の後に、引いていない別件の本文が続いたら、引いた方を返事に残す
    (質問に答えた直後に別のチケットの通知を書くと、通知の方が返事として出ていた)。
    もう 1 つ: 作業の終わりの通知など (区切りにはしない届いた文) が間に入ったら、その前の本文は別の返事として残す
    (残さないと、通知への対応の本文が答えを上書きし、答えが一覧に出ない)。
    候補は [時刻, 本文, 本人の発言, それ以前の返事 [[時刻, 本文], ...]]"""
    events, said_last = [], (pending[2] if pending and len(pending) > 2 else '')
    with open(path, 'rb') as f:
        f.seek(offset)
        chunk = f.read(budget)
    end = chunk.rfind(b'\n') + 1  # 書きかけの最後の行は次に読む

    def flush(p):
        for e in (p[3] if len(p) > 3 else []):
            events.append([e[0], 'reply', e[1]])
        if p[1]:
            events.append([p[0], 'reply', p[1]])

    for line in chunk[:end].splitlines():
        got = agent.chat_items(line)
        if not got:
            continue
        at, items = got
        if pending and pending[1] and has_notice(items):
            pending = [pending[0], '', pending[2], (pending[3] if len(pending) > 3 else []) + [[pending[0], pending[1]]]]
        for kind, text in entries(items):
            if kind == 'reply':
                said = pending[2] if pending and len(pending) > 2 else said_last
                cur = pending[1] if pending else ''
                if cur and cur.lstrip().startswith('>') and text != cur:
                    # 頭に「>」で発言を引いた答えは、後の本文で上書きせずに別の返事として残す (続けて 2 つの発言に答えたとき、前の答えが消えていた)
                    pending = [at, text, said, (pending[3] if len(pending) > 3 else []) + [[pending[0], cur]]]
                elif not (cur and quotes(cur, said) and not quotes(text, said)):
                    pending = [at, text, said, (pending[3] if pending and len(pending) > 3 else [])]
                continue
            if pending:
                flush(pending)
                pending = None
            # ほかからの連絡は区切りにだけ使うので、本文は残さない (chat.json を太らせない)
            events.append([at, kind, text if kind == 'owner' else ''])
            said_last = text if kind == 'owner' else ''
    return events, offset + end, pending, end


def refresh(worktree_name, path=CHAT_FILE, budget=READ_BUDGET_BYTES, paths_of=transcript_paths):
    """窓口の会話記録の続きを読んで chat.json を更新する。返す: まだ読み残しのバイト数"""
    data = read_json(path, {}) or {}
    files, events = data.get('files') or {}, data.get('events') or []
    keys = {event_key(*e) for e in events}
    left = 0
    for p in sorted(paths_of(worktree_name), key=os.path.getmtime):
        size = os.path.getsize(p)
        st = files.get(p) or {'offset': 0, 'pending': None}
        if size < st['offset']:  # 作り直された記録は頭から
            st = {'offset': 0, 'pending': None}
        if size > st['offset'] and budget > 0:
            new, st['offset'], st['pending'], used = read_new(p, st['offset'], st['pending'], budget)
            budget -= used
            for e in new:
                k = event_key(*e)
                if k not in keys:  # 同じ行が別の記録に写ることがある (別のセッションで会話を続けたとき)
                    keys.add(k)
                    events.append(e)
        files[p] = st
        left += max(0, size - st['offset'])
    events.sort(key=lambda e: e[0])
    write_json_atomic(path, {'files': files, 'events': events, 'left_bytes': left, 'updated_at': time.strftime('%Y-%m-%d %H:%M:%S')})
    return left


REPORTS_MAX = 30  # 組の下に畳む「この間の窓口の報告」の上限 (古い方を落とす)
REPORT_CHARS = 400  # 畳む報告は頭だけ持つ (タブは頭の 1 行しか出さない。全文を持つと /api/chat が重くなる)


QUOTE_SEARCH_PAIRS = 50  # 引いた発言を探すのは直近のこの数の組まで


def quoted_pair(text, rows):
    """窓口の本文の頭 (最初の 3 行) の「>」で始まる行が本人の発言を引いていれば、その組 (新しい方を優先)。無ければ None。
    「>」の行が無い本文は、言い回しが前の発言とたまたま 10 字重なっても引いたと見ない (重なりで見ると、報告が何日も前の組に入った)"""
    head = [x for x in str(text or '').splitlines() if x.strip()][:3]
    cited = '\n'.join(x.lstrip()[1:] for x in head if x.lstrip().startswith('>'))
    if not cited.strip():
        return None
    return next((p for p in reversed(rows[-QUOTE_SEARCH_PAIRS:]) if quotes(cited, p['said'])), None)


def pending_replies(data):
    """まだ出来事にしていない窓口の返事の候補 [[時刻, 'reply', 本文]] (次に何かが届くまでの最後の本文)"""
    waiting = []
    for st in (data.get('files') or {}).values():
        p = st.get('pending')
        if p:
            waiting += [[e[0], 'reply', e[1]] for e in (p[3] if len(p) > 3 else [])]
            if p[1]:
                waiting.append([p[0], 'reply', p[1]])
    return waiting


def replies(data):
    """窓口が本人へ返した本文 [(時刻, 本文)] (古い順。同じ本文は 1 つ)"""
    return sorted({(e[0], e[2]) for e in (data.get('events') or []) + pending_replies(data) if e[1] == 'reply' and e[2]})


def pairs(data):
    """本人の発言と窓口の返事の組を、新しい順に。
    返事は、頭に本人の発言を引いた本文 (引いた発言の組に入る。前の発言でもよい) と、本人の発言から次に連絡が届くまでの間の本文。
    連絡の後に来た、どの発言も引いていない本文は、その時点の一番新しい組の reports (この間の窓口の報告) に畳む
    (前は連絡の後の本文を組に入れず、連絡をはさんだ答えがどの組にも出なかった)"""
    events = sorted((data.get('events') or []) + pending_replies(data), key=lambda e: e[0])
    out, current = [], None

    def answer(pair, at, text):
        # 通知をはさんで返事が分かれたときは、最後の 3 つを並べる (最後だけだと、本人への答えが落ちる)
        if text in (pair.get('_parts') or []):
            return
        pair['_parts'] = (pair.get('_parts') or []) + [text]
        pair['reply'], pair['reply_at'] = '\n\n'.join(pair['_parts'][-3:]), at

    for at, kind, text in events:
        if kind == 'reply':
            if not text:
                continue
            target = quoted_pair(text, out)
            if target is not None:
                answer(target, at, text)
            elif current is not None:
                answer(current, at, text)
            elif out:
                out[-1]['reports'] = (out[-1]['reports'] + [{'at': at, 'text': text[:REPORT_CHARS]}])[-REPORTS_MAX:]
            continue
        current = {'at': at, 'said': text, 'reply': None, 'reply_at': None, 'reports': []} if kind == 'owner' else None
        if current is not None:
            out.append(current)
    for p in out:
        p.pop('_parts', None)
    # 返事の候補が本人の発言と同じ記録のコピーから二重に来ても、同じ発言は 1 つにする
    seen, unique = set(), []
    for p in reversed(out):
        k = (p['at'][:16], p['said'])
        if k not in seen:
            seen.add(k)
            unique.append(p)
    return unique


QUESTION_SETTLE_S = 120       # 返事の途中の本文を返事と取り違えないよう、これだけ置いて見る
QUESTION_RECENT_S = 30 * 60   # これより古い返事はさかのぼらない


def last_question(reply):
    """返事の最後の文が質問なら、その文。違えば None。文末の飾り (太字・括弧) は外して見る。箇条書きの「〜するか」は質問でないことが多いので数えない"""
    lines = [x for x in str(reply or '').strip().splitlines() if x.strip()]
    last = re.sub(r'[\s*_`）)」』]+$', '', lines[-1]).strip() if lines else ''
    if not coord_lang.pattern('question_end').search(last):
        return None
    return re.split(r'(?<=[。？?])', last.rstrip('。？?'))[-1].strip(' *_') + last[len(last.rstrip('。？?')):]


def open_question(data, now_s):
    """本人への一番新しい返事が質問で終わっていれば (返事の時刻, 質問の文)。本人が次の文を打っていれば None"""
    newest = next(iter(pairs(data)), None)
    question = last_question((newest or {}).get('reply'))
    if not question:
        return None
    age = now_s - time.mktime(time.strptime(newest['reply_at'], '%Y-%m-%d %H:%M:%S'))
    return (newest['reply_at'], question) if QUESTION_SETTLE_S <= age <= QUESTION_RECENT_S else None


def view(path=CHAT_FILE, limit=None):
    """limit があれば新しい方からその数だけ返す。total はいつも全部の組の数"""
    data = read_json(path, {}) or {}
    rows = pairs(data)
    return {'pairs': rows[:limit] if limit else rows, 'total': len(rows), 'updated_at': data.get('updated_at'), 'left_bytes': data.get('left_bytes', 0)}
