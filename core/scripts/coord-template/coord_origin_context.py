"""一覧のチケットの出所のラベルを押した時に出す「その時の話の流れ」を構築する (/api/origin が呼ぶ)。

coord_origin がラベルの 1 句と一緒に返す元の記録 (origin_ref) から、元の発言と前後のやりとりを引く。窓口の記録を読む。
- 本人の発言の記録に会話の記録 (path と行の id) があるもの (窓口・ワーカーのチャット・スマホからの中継):
  その行の前後を、窓口とのやりとり (coord_chat) と同じ読み方で並べる。AI の本文は、次に何かが届くまでの最後の 1 つだけ
- チケットへの答え・コメント: そのチケットの質問と、あなたの答えと、窓口の受け止め (決定の記録)
- 会議: 作業の記録の from が指す議事録の要約のファイルから議事録を引き、文字起こしの同じ時刻の前後数分 (話し手と発言)。
  文字起こしが読めない会議は、要約の表の 時刻・話し手・原文の要所 の列だけ (表の残りの列とタスクの id は出さない)
引けないラベルは、何が記録に無いかを missing で返す。書くのは、読んだ議事録のコピー (MINUTES_CACHE) だけ。
"""
import mmap
import os
import re
import time

import agent
import coord_chat
import coord_intake
import coord_origin
import layers
from coord_common import DASH, STATE, read_json, resolve_worktree, load_config, worktree_parent, _epoch

BEFORE, AFTER = 3, 4            # 元の発言の前と後に並べる出来事の数
TEXT_CHARS = 700                # 元の発言の上限の字数 (長い本文は後ろを … にする)
AROUND_CHARS = 280              # 前後の発言の上限の字数 (窓口の長い返事で元の発言が画面の下に押し出されないように)
SCAN_BYTES = 6 * 1024 * 1024    # 会話の記録で、元の行の前と後に読む量の上限 (ツールの結果で大きい行が並ぶことがある)
MEET_LINES = 2                  # 議事録の要約の表で、同じ時刻の行の前と後に出す行の数
MEET_BEFORE_S, MEET_AFTER_S = 120, 180  # 文字起こしで、同じ時刻の前と後に出す範囲 (秒)
MEET_MAX = 24                   # 文字起こしから出す発言の数の上限
TABLE_HEAD_LINES = 12           # 議事録の要約のファイルで、議事録の URL を探す頭の行数
STAMP = re.compile(r'^\d{2}:\d{2}:\d{2}$')
# 話し手の行「名前：発言」。名前に数字・/ を含まず、区切りは全角の：か「: 」(URL や「時:分」の時刻を話し手と取り違えない)
SPEAKER = re.compile(r'^([^：:\d/]{1,24}?)(?:：|:\s)\s*(.+)$')
HMS = re.compile(r'\b(\d{1,2}):(\d\d):(\d\d)\b')
FILLER = re.compile(r'[\s、。,.!?！？ー〜…]')  # 相づちかを見るときに除く記号と伸ばし
BACKCHANNEL_WORDS = ('うん', 'ううん', 'はい', 'ええ', 'ねえ', 'ね', 'そう', 'ああ', 'あ', 'おお', 'お', 'へえ', 'ほう', 'はあ', 'ん')
TABLE_COLUMNS = {'at': '時刻', 'who': '発言者', 'said': '原文の要所'}
# 読んだ議事録のコピー。ダッシュボードのフォルダ (サーバーがそのまま配信する) の外に置く
MINUTES_CACHE = os.path.join(os.path.dirname(os.path.abspath(DASH)), 'origin-minutes')
MINUTES_CACHE_S = 6 * 3600      # コピーを使う期限 (会議の直後は文字起こしが途中のことがある)
MINUTES_RETRY_S = 600           # 読めなかった議事録を読み直すまでの間 (読むのに数秒〜数十秒かかり、押すたびに待たせない)
_MINUTES_FAILED = {}            # {文書の id: 読めなかった時刻 (epoch 秒)}
URL_CACHE = os.path.join(MINUTES_CACHE, 'urls.json')  # 題で探した議事録の URL の記録 {キー: {'url': URL か None, 'at': epoch 秒}}
URL_MISS_S = 6 * 3600           # 見つからなかった題を探し直すまでの間 (押すたびに Drive を引かない)
# 作業の記録の出所の「M/D HH:MM <会議の名前> の文字起こし|議事録」(議事録のファイルの場所が無い記録でも、会議を名前と時刻で探す)
MEETING_REF = re.compile(r'(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d\d) (.+?) ?の(?:文字起こし|議事録)')
DECISION_GAP_S = 600            # 本人の答えと決定の記録の答えた時刻の差の上限 (中継の時刻が入ることがある)
NO_RECORD = '元になった発言の記録が見つかりません。'
FOUND_NOTE = '人の発言から生まれたチケットではないため、話の流れはありません。'


def clip(text, n=TEXT_CHARS):
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', str(text or '')).strip()  # 太字のフラグは画面では読めない記号になる
    return text if len(text) <= n else text[:n].rstrip() + ' …'


def _who_reply(place, window):
    return '窓口' if place and place == window else 'ワーカー (担当の AI)'


def transcript_window(path, uuid, reply_who, before=BEFORE, after=AFTER):
    """会話の記録 path の行 uuid の前後の出来事 [{'at', 'who', 'text', 'focus'}]。行が見つからなければ None"""
    try:
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            hit = mm.find(f'"uuid":"{uuid}"'.encode())
            if hit < 0:
                hit = mm.find(uuid.encode())
            if hit < 0:
                return None
            start = mm.rfind(b'\n', 0, max(0, hit - SCAN_BYTES)) + 1 if hit > SCAN_BYTES else 0
            end = mm.find(b'\n', min(len(mm), hit + SCAN_BYTES))
            chunk = mm[start:end if end >= 0 else len(mm)]
            focus_at = hit - start
    except (OSError, ValueError):
        return None
    # AI の本文は、次に何かが届くまでの最後の 1 つを、直前に届いた文への返事とみなす (coord_chat.read_new と同じ)。
    # 担当や仕組みから届いた連絡 (other) への返事は本人とのやりとりでないので並べない (窓口の通知が話の流れに混ざらないように)
    events, pending, last, pos = [], None, None, 0
    for line in chunk.split(b'\n'):
        here, pos = pos, pos + len(line) + 1
        got = agent.chat_items(line)
        if not got:
            continue
        at, items = got
        is_focus = here <= focus_at < pos
        for kind, text in coord_chat.entries(items):
            if kind == 'reply':
                pending = {'at': at, 'who': reply_who, 'text': text, 'focus': False}
                continue
            if pending and last == 'owner':
                events.append(pending)
            pending, last = None, kind
            if kind == 'owner':
                events.append({'at': at, 'who': 'あなた', 'text': text, 'focus': is_focus})
    if pending and last == 'owner':
        events.append(pending)
    i = next((k for k, e in enumerate(events) if e['focus']), None)
    if i is None:
        return None
    out = events[max(0, i - before):i + after + 1]
    return [dict(e, text=clip(e['text'], TEXT_CHARS if e['focus'] else AROUND_CHARS)) for e in out]


def _decision_for(word, decisions):
    """本人の答え word の決定の記録。同じチケットの決定のうち、答えた時刻がいちばん近いもの (10 分より離れていれば別の回の答えなので None)"""
    item, at = word.get('item'), _epoch(word.get('at'))
    rows = [(abs(_epoch(d.get('answered_at')) - at), d) for d in decisions or []
            if isinstance(d, dict) and d.get('question_id') == item and at is not None and _epoch(d.get('answered_at')) is not None]
    near = min(rows, key=lambda x: x[0], default=None)
    return near[1] if near and near[0] <= DECISION_GAP_S else None


def answer_flow(title, said_at, said, decision):
    """チケットへの答えの流れ: 質問・あなたの答え・窓口の受け止め"""
    flow = []
    if title:
        flow.append({'at': '', 'who': '窓口の質問', 'text': clip(title), 'focus': False})
    flow.append({'at': said_at, 'who': 'あなた', 'text': clip(said), 'focus': True})
    reason = ((decision or {}).get('mark') or {}).get('reason')
    if reason:
        flow.append({'at': ((decision or {}).get('mark') or {}).get('at', ''), 'who': '窓口', 'text': clip(reason), 'focus': False})
    return flow


def _answer_text(word):
    """[チケット x への答え] 選択: A / コメント を「選んだもの: A / コメント」の読める形に"""
    t = re.sub(r'^\[(?:項目|チケット) [^\]]*\]\s*', '', str(word.get('text') or ''))
    m = re.match(r'選択:\s*(.*?)\s*/\s*(.*)$', t, re.S)
    if not m:
        return t
    pick, note = m[1].strip(), m[2].strip()
    return '\n'.join(x for x in (f'選んだもの: {pick}' if pick else '', note) if x)


def from_word(word, rec, decisions):
    place = word.get('place') or ''
    if not place and rec.window and rec.window in (word.get('path') or ''):
        place = rec.window
    if word.get('item'):
        d = _decision_for(word, decisions)
        return {'source': 'チケットへのあなたの答え', 'flow': answer_flow((d or {}).get('title') or word.get('item'), word.get('at', ''), _answer_text(word), d)}
    if word.get('path') and word.get('uuid'):
        flow = transcript_window(os.path.expanduser(word['path']), word['uuid'], _who_reply(place, rec.window))
        if flow:
            return {'source': '窓口のチャットの記録' if place and place == rec.window else 'ワーカー (担当の AI) のチャットの記録', 'flow': flow}
    one = [{'at': word.get('at', ''), 'who': 'あなた', 'text': clip(word.get('text')), 'focus': True}]
    if place == '会議':
        return {'source': f"{word.get('meeting') or ''} の議事録".strip(), 'flow': one, 'missing': '文字起こしのファイルの場所が記録に無いため、前後は出せません。'}
    return {'source': 'あなたの発言の記録', 'flow': one, 'missing': '会話の記録が見つからないため、前後は出せません。'}


def _secs_of(hms):
    h, m, sec = (int(x) for x in hms.split(':'))
    return h * 3600 + m * 60 + sec


def backchannel():
    """相づちの語だけでできた発言に当たる正規表現。語はレイヤーの値 backchannel_words で替える (使う時に読む)"""
    words = layers.value('backchannel_words', None) or BACKCHANNEL_WORDS
    return re.compile('^(?:' + '|'.join(sorted(map(re.escape, words), key=len, reverse=True)) + ')+$')


def table_columns():
    """議事録の要約の表の、時刻・話し手・原文の要所の列の見出し。レイヤーの値 minutes_table_columns で替える (使う時に読む)"""
    return {**TABLE_COLUMNS, **(layers.value('minutes_table_columns', None) or {})}


def minutes_text(ref):
    """議事録の URL か id の本文 (議事録を読むアダプター read_minutes)。読んだ本文はコピーを置き、MINUTES_CACHE_S の間はそれを読む
    (読むのに数秒〜数十秒かかる)。アダプターが無い・読めない・落ちたら None (呼び手は要約の表に戻る)"""
    try:
        did = coord_intake.doc_id(ref)
        if not did or not coord_intake.can_read():
            return None
    except Exception:  # noqa: BLE001  レイヤーのアダプターが落ちても、要約の表でラベルを開く
        return None
    cache = os.path.join(MINUTES_CACHE, re.sub(r'[^\w-]', '_', did) + '.txt')
    try:
        if time.time() - os.path.getmtime(cache) < MINUTES_CACHE_S:
            with open(cache, encoding='utf-8') as f:
                return f.read()
    except OSError:
        pass
    if time.time() - _MINUTES_FAILED.get(did, 0) < MINUTES_RETRY_S:
        return None
    try:
        text = coord_intake._call('read_minutes', did)
    except Exception:  # noqa: BLE001
        text = None
    if not text:
        _MINUTES_FAILED[did] = time.time()
        return None
    try:
        os.makedirs(MINUTES_CACHE, exist_ok=True)
        with open(cache + '.tmp', 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(cache + '.tmp', cache)
    except OSError:
        pass
    return text


def transcript_flow(text, at):
    """文字起こし (時刻だけの行 HH:MM:SS の後に「話し手：発言」の行が続く形) の、時刻 at の前 MEET_BEFORE_S 秒から後 MEET_AFTER_S 秒までの発言。
    at の区切り (at 以前でいちばん近い時刻の区切り) の発言に focus を付ける。文字起こしが無ければ None"""
    blocks, cur = [], None
    for line in text.split('\n'):
        line = line.strip()
        if STAMP.match(line):
            cur = [_secs_of(line), line, []]
            blocks.append(cur)
        elif cur is not None and line:
            m = SPEAKER.match(line)
            if m:
                cur[2].append([m[1].strip(), m[2].strip()])
            elif cur[2]:
                cur[2][-1][1] += ' ' + line
    if not blocks:
        return None
    filler = backchannel()
    t = _secs_of(at)
    focus = max((b[0] for b in blocks if b[0] <= t), default=blocks[0][0])
    out = []
    for sec, stamp, said in blocks:
        if not (t - MEET_BEFORE_S <= sec <= t + MEET_AFTER_S or sec == focus):
            continue
        for who, words in said:
            if filler.match(FILLER.sub('', words) or 'ん'):  # 相づち (「うん。」「はい。」) は話の流れを読みにくくするだけなので出さない
                continue
            if out and out[-1]['who'] == who and out[-1]['stamp'] == stamp:  # 相づちを抜いて続いた同じ話し手の発言は 1 つにまとめる
                out[-1]['text'] += ' ' + words
                continue
            out.append({'stamp': stamp, 'who': who, 'text': words, 'focus': sec == focus})
    if not out:
        return None
    if not any(e['focus'] for e in out):  # 元の区切りが相づちだけだったら、その後の最初の発言を元にする
        nxt = next((e for e in out if _secs_of(e['stamp']) >= focus), out[-1])
        for e in out:
            e['focus'] = e['stamp'] == nxt['stamp']
    if len(out) > MEET_MAX:  # 長い会議の区切りは、元の区切りを中心に MEET_MAX まで
        i = next(k for k, e in enumerate(out) if e['focus']) if any(e['focus'] for e in out) else 0
        lo = max(0, min(i - MEET_MAX // 3, len(out) - MEET_MAX))
        out = out[lo:lo + MEET_MAX]
    # 時刻は区切りの最初の発言にだけ出す (切った後の頭の発言にも出す)
    return [{'at': e['stamp'] if k == 0 or out[k - 1]['stamp'] != e['stamp'] else '', 'who': e['who'],
             'text': clip(e['text'], TEXT_CHARS if e['focus'] else AROUND_CHARS), 'focus': e['focus']} for k, e in enumerate(out)]


def _row_secs(cell):
    """表の時刻の欄 (「H:MM:SS」「HH:MM:SS〜HH:MM:SS」) の始まりの秒。無ければ None"""
    m = HMS.search(cell or '')
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def table_flow(lines, key):
    """議事録の要約の表 (時刻・話し手・原文の要所の列) の、時刻 key で始まる行の前後。表の残りの列 (種類・誰が・作業の記録) は出さない"""
    cols_want = table_columns()
    split = lambda x: [c.strip() for c in x.strip().strip('|').split('|')]  # noqa: E731
    head = next((i for i, x in enumerate(lines) if x.lstrip().startswith('|') and set(cols_want.values()) <= set(split(x))), None)
    if head is None:
        return None
    cols = split(lines[head])
    idx = {k: cols.index(v) for k, v in cols_want.items()}
    rows = []
    for x in lines[head + 1:]:
        if not x.lstrip().startswith('|'):
            break
        cells = split(x)
        if len(cells) > max(idx.values()) and not set(''.join(cells)) <= set('-: '):
            rows.append({k: cells[i] for k, i in idx.items()})
    t = _secs_of(key)
    hits = [i for i, r in enumerate(rows) if _row_secs(r['at']) == t]
    if not hits:
        return None
    i = hits[0]
    return [{'at': r['at'].split('〜')[0].strip(), 'who': r['who'], 'text': clip(r['said'], TEXT_CHARS if k == i else AROUND_CHARS), 'focus': k == i}
            for k, r in enumerate(rows) if i - MEET_LINES <= k <= i + MEET_LINES]


def _minutes_lines(fr, config):
    """作業の記録の from が指す議事録のファイルの (行の並び, 道, 読めない理由)。 worktree の外は読まない"""
    m = re.search(r'(/?[\w.-]+/[\w./-]+\.(?:md|txt))', fr)  # 絶対パスは頭の / ごと取る (落とすと worktree の名前と読み違える)
    if not m:
        return None, None, '作業の記録には会議の名前と時刻だけがあり、議事録のファイルの場所が無いため、前後は出せません。'
    rel = m[1]
    path = None
    if rel.startswith('/'):
        # 絶対パスも、担当の worktree を並べるフォルダの中だけを読む (worktree の外を読まない)
        path, base = os.path.realpath(rel), worktree_parent(config)
        if not base or not path.startswith(os.path.realpath(base) + os.sep):
            return None, rel, f'議事録のファイル ({rel}) が worktree の外を指しているため、読みません。'
    else:
        head, _, rest = rel.partition('/')
        root = resolve_worktree(head, config)
        path = os.path.realpath(os.path.join(root, rest)) if root else None
        if path and not path.startswith(os.path.realpath(root) + os.sep):  # 「..」で worktree の外を読まない
            return None, rel, f'議事録のファイル ({rel}) が worktree の外を指しているため、読みません。'
    if not path or not os.path.isfile(path):
        return None, rel, f'議事録のファイル ({rel}) が見つかりません。'
    try:
        with open(path, encoding='utf-8') as f:
            return [x.rstrip('\n') for x in f], rel, None
    except OSError:
        return None, rel, f'議事録のファイル ({rel}) を読めませんでした。'


def _header_url(lines):
    """議事録の要約のファイルの頭に書かれた、元の議事録の URL (無ければ None)"""
    return next((u for x in lines[:TABLE_HEAD_LINES] for u in re.findall(r'https?://\S+', x)), None)


def header_url(fr, config):
    """作業の記録の from が指す議事録のコピーの頭に書いた、元の URL (コピーが読めない・書いていなければ None)"""
    lines, _, _ = _minutes_lines(fr, config)
    return _header_url(lines) if lines else None


def _title_of(lines):
    """議事録のコピーの 1 行目の題 (頭の # を除く)。題らしくなければ None"""
    first = next((x.strip() for x in lines or [] if x.strip()), '')
    title = first.lstrip('#').strip()
    return title if len(title) >= 8 and not title.startswith('|') else None


def _url_cache():
    """URL_CACHE の内容 (無い・壊れていれば空)"""
    import json
    try:
        with open(URL_CACHE, encoding='utf-8') as f:
            got = json.load(f)
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _remember_url(key, url):
    import json
    got = _url_cache()
    got[key] = {'url': url, 'at': int(time.time())}
    try:
        os.makedirs(MINUTES_CACHE, exist_ok=True)
        tmp = URL_CACHE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(got, f, ensure_ascii=False)
        os.replace(tmp, URL_CACHE)
    except OSError:
        pass


def find_url(fr, lines):
    """コピーの頭に URL が無い議事録の、元の URL を題で探す (議事録を探すアダプター find_minutes。読み取りだけ)。
    コピーの 1 行目の題と全く同じ題か、出所の「M/D HH:MM <会議>」の会議の名前と日付・時刻を題に含む文書がちょうど 1 つの時だけ返す。
    2 つ以上なら取り違えるので出さない。見つけた URL と見つからなかったことを URL_CACHE に記録、見つからなかった題は URL_MISS_S の間探し直さない"""
    title = _title_of(lines)
    m = None if title else MEETING_REF.search(fr or '')
    if not title and not m:
        return None
    key = title or f'{m[5].strip()} {int(m[1])}/{int(m[2])} {int(m[3])}:{m[4]}'
    hit = _url_cache().get(key)
    if isinstance(hit, dict) and (hit.get('url') or time.time() - float(hit.get('at') or 0) < URL_MISS_S):
        return hit.get('url')
    try:
        docs = coord_intake.find_minutes(title or m[5].strip())
    except Exception:  # noqa: BLE001  アダプターが落ちてもラベルは開く (記録せずに次の押しで探し直す)
        return None
    if docs is None:
        return None
    if title:
        want = lambda t: t.strip() == title  # noqa: E731
    else:
        when = f'/{int(m[1]):02d}/{int(m[2]):02d} {int(m[3]):02d}:{m[4]}'
        want = lambda t: m[5].strip() in t and when in t  # noqa: E731
    urls = {str(u) for _, t, u in docs if want(str(t)) and str(u).startswith(('http://', 'https://'))}
    url = urls.pop() if len(urls) == 1 else None
    _remember_url(key, url)
    return url


def minutes_url(fr, config):
    """作業の記録の from が指す議事録の、元の URL。コピーの頭に書いた物を先に使い、無ければ題で探す (find_url)。見つからなければ None。
    前後の発言を出すときに、本人が元の議事録を開けるよう一緒に出す"""
    lines, _, _ = _minutes_lines(fr, config)
    return (_header_url(lines) if lines else None) or find_url(fr, lines)


def meeting_excerpt(fr, config):
    """作業の記録の from (「<会議> M/D HH:MM:SS (< worktree >/<道>.md)」) が指す会議の、同じ時刻の前後の発言と、何の記録から出したか。
    要約のファイルに議事録の URL があり文字起こしが読めれば、文字起こしの前後数分 (話し手と発言)。読めなければ要約の表の 時刻・話し手・原文 の列"""
    ts = re.search(r'\b(\d{1,2}:\d\d:\d\d)\b', fr)
    lines, rel, err = _minutes_lines(fr, config)
    if err:
        return None, None, err
    key = ts[1].zfill(8) if ts else ''
    if not key:
        return None, None, '作業の記録に会議の時刻が無いため、前後は出せません。'
    url = _header_url(lines)
    text = minutes_text(url) if url else None
    flow = transcript_flow(text, key) if text else None
    if flow:
        return flow, '文字起こし', None
    flow = transcript_flow('\n'.join(lines), key)  # 作業の記録が文字起こしのファイルそのものを指すとき
    if flow:
        return flow, '文字起こし', None
    flow = table_flow(lines, key)
    if flow:
        return flow, '議事録の要約', '文字起こしを読めなかったため、議事録の要約の表から、話し手と発言の要所を出しています。'
    return None, None, f'議事録のファイル ({rel}) に、同じ時刻 ({key}) の行がありません。'


def context(item_id, state=None, config=None):
    """一覧のチケット item_id の {'origin': ラベルの 1 句, 'source': 何の記録か, 'flow': [...], 'missing': 足りないもの, 'url': 元の議事録 (議事録から来た時だけ)}。チケットが無ければ None"""
    state = state if state is not None else read_json(STATE, {})
    t = next((x for k in coord_origin.ITEM_KINDS for x in state.get(k) or [] if isinstance(x, dict) and x.get('id') == item_id), None)
    if not t:
        return None
    decisions = read_json(coord_origin.DECISIONS, [])
    rec = coord_origin.Records(state, coord_origin.read_words(), decisions, read_json(coord_origin.REQUESTS, {}), coord_origin.window_key(config))
    phrase, src = rec.origin_ref(t)
    out = {'origin': phrase or coord_origin.NONE, 'source': '', 'flow': [], 'missing': None}
    src = src or {}
    word = rec.words.get(src.get('word')) if src.get('word') else None
    if (not word and (src.get('quote') is not None or src.get('row')) and not src.get('meeting')
            and phrase and phrase != coord_origin.FOUND):
        # 本文や作業の記録に引用が無くても、要求の記録がチケットと本人の発言を結んでいれば、同じ日のその発言を元にする
        w = rec.first_word(t.get('id'), (t.get('task') or '').replace('ledger:', ''))
        if w and coord_origin.md(w.get('at')) == phrase.split(' ')[0]:
            word = w
    if word:
        out.update(from_word(word, rec, decisions))
    elif src.get('decision'):
        d = next((x for x in decisions if isinstance(x, dict) and x.get('id') == src['decision']), None)
        if not d:
            out['missing'] = '決定の記録が見つからないため、質問と答えは出せません。'
            return out
        said = '\n'.join(x for x in ('選んだもの: ' + ' / '.join(d.get('choices') or []) if d.get('choices') else '', d.get('note') or '') if x)
        out.update(source='チケットへのあなたの答え', flow=answer_flow(d.get('title'), d.get('answered_at', ''), said, d))
    elif src.get('meeting'):
        flow, kind, miss = meeting_excerpt(src['meeting'], config if config is not None else (load_config() or {}))
        name = phrase.removesuffix('の議事録から').strip()
        out.update(source=f"{name}{' ' if name[-1:].isascii() else ''}の{kind or '議事録'}", flow=flow or [], missing=miss)
        url = minutes_url(src['meeting'], config if config is not None else (load_config() or {}))
        if url:
            out['url'] = url  # 元の議事録を本人が開けるように (前後の発言だけで URL を出さないと、元を確認できない)
    elif src.get('quote'):
        out.update(source='チケットの本文の引用', flow=[{'at': src.get('on', ''), 'who': 'あなた', 'text': clip(src['quote']), 'focus': True}],
                   missing='引用の元の発言が記録に見つからないため、前後は出せません。')
    elif src.get('found') or phrase == coord_origin.FOUND and not src.get('row'):
        out['missing'] = FOUND_NOTE
    elif src.get('row') and src['row'] in rec.rows:
        r = rec.rows[src['row']]
        out.update(source='作業の記録', flow=[{'at': '', 'who': 'AI', 'text': clip(r.get('from') or r.get('title') or ''), 'focus': True}],
                   missing=FOUND_NOTE)
    else:
        out['missing'] = NO_RECORD
    return out
