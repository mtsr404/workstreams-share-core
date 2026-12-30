"""窓口を要約から再起動するときに読む要約の正本 (dashboard/brief.md)。

今の流れ (本人の答えを担当へその場で届ける形 (config の route が live)・キュー) に合わせた要約。会話の圧縮の後、窓口は一覧のチケットが下書き・待ち・開いているのどこにあるかを覚えておらず、
todo add/publish を何度も打ち直すことがある。そこで次を機械で書く:
  - 窓口の進行中の操作 (出しかけのチケットと、最後にどのチェックで止まったか)
  - 一覧のチケットのフォルダ (開いている・待ち・下書き)
  - 担当ごとの開いている質問 (1 担当 1 問の止めに当たらないように)
  - 本人の直近の発言とコメントの原文
  - 承認の範囲 (最近の本人の決定)
  - キューの先頭
窓口が書く本人の好み・会話の中だけで決まったこと (dashboard/brief-notes.md) があれば足す。
"""
import json
import os
import time

import agent
import coord_cut
import coord_decisions
import layers

from coord_common import DASH, STATE, ANSWERS, read_json, _epoch

BRIEF = os.path.join(DASH, 'brief.md')
NOTES = os.path.join(DASH, 'brief-notes.md')
BLOCKS = os.path.join(DASH, 'publish-blocks.jsonl')
WORDS = os.path.join(DASH, 'owner-words.jsonl')
DECISIONS = os.path.join(DASH, 'decisions.json')
QUEUE = os.path.join(DASH, 'coord-queue.json')
PLACES = (('todo', '開いている'), ('todo_waiting', '待ち'), ('todo_drafts', '下書き'))
BLOCK_WINDOW_S = 6 * 3600  # 出しかけとみる止まりの記録の範囲
WORDS_SHOWN = 12
ANSWERS_SHOWN = 10
DECISIONS_SHOWN = 15
NOTES_SHOWN = 2500


def _jsonl(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return [json.loads(l) for l in f if l.strip()]
    except (OSError, ValueError):
        return []


def one(text, n):
    t = ' '.join(str(text or '').split())
    return t if len(t) <= n else t[:n] + '…'


def last_blocks(blocks, now_s):
    """チケットの id ごとの、最後に止められた記録 (直近 6 時間)"""
    out = {}
    for b in blocks:
        t = _epoch(b.get('at'))
        if b.get('id') and t is not None and now_s - t <= BLOCK_WINDOW_S:
            out[b['id']] = b
    return out


def in_progress(state, blocks, now_s):
    """窓口の進行中の操作: 下書きのまま・止められた後に出し直していないチケット。[(id, 担当, 題, フォルダ, 止まった理由)]"""
    places = {t.get('id'): (label, t) for key, label in PLACES for t in state.get(key) or [] if isinstance(t, dict)}
    closed = {t.get('id') for t in state.get('questions') or [] if isinstance(t, dict)} - set(places)
    rows = []
    for i, b in last_blocks(blocks, now_s).items():
        if i in closed:
            continue  # 本人が答えた・閉じたチケット
        label, item = places.get(i, ('どこにも無い (出せていない)', {}))
        listed = _epoch(item.get('published_at') or item.get('revised_at'))
        if label == '開いている' and listed and listed >= (_epoch(b.get('at')) or 0):
            continue  # 止まった後に出し直せている
        rows.append((i, b.get('child') or item.get('child') or '', item.get('title') or '', label, one((b.get('errors') or [''])[0], 140), b.get('at')))
    for d in state.get('todo_drafts') or []:
        if isinstance(d, dict) and d.get('id') not in {r[0] for r in rows}:
            rows.append((d.get('id'), d.get('child') or '', d.get('title') or '', '下書き', '止まりの記録なし (まだ出していない)', d.get('drafted_at') or ''))
    return sorted(rows, key=lambda r: str(r[5]), reverse=True)


def in_progress_lines(state, blocks, now_s):
    rows = in_progress(state, blocks, now_s)
    if not rows:
        return ['(出しかけのチケットは無い)']
    return [f'- {i} [{child}] {one(title, 50)} / 今のフォルダ: {place} / 最後の止まり ({at}): {why}' for i, child, title, place, why, at in rows]


def brief_text(state, blocks, words, answers, decisions, queue, notes='', now_s=None):
    now_s = time.time() if now_s is None else now_s
    lines = ['# 窓口の要約の正本', f'作った時刻: {time.strftime("%Y-%m-%d %H:%M", time.localtime(now_s))}',
             '再起動した後は、本人が窓口に書いた話に答えてから、この順に続ける: 進行中の操作 → 順番待ちの列。チケットのフォルダはこの表で確認してから todo を打つ', '']
    lines += ['## 窓口の進行中の操作 (出しかけのチケットと止まった理由)'] + in_progress_lines(state, blocks, now_s)
    lines += ['', '## 一覧のチケットのフォルダ']
    for key, label in PLACES:
        items = [t for t in state.get(key) or [] if isinstance(t, dict)]
        lines.append(f'### {label} ({len(items)} 件)')
        for t in items:
            extra = f" / 待つ理由: {one(t.get('waiting_reason'), 60)}" if t.get('waiting_reason') else ''
            lines.append(f"- {t.get('id')} [{t.get('child') or t.get('task') or '窓口'}] {one(t.get('title'), 60)}{extra}")
    lines += ['', '## 担当ごとの開いている質問 (1 担当 1 問。新しい質問はこのチケットの作り直しで出す)']
    by_child = {}
    for key, label in PLACES:
        for t in state.get(key) or []:
            if isinstance(t, dict) and t.get('child'):
                by_child.setdefault(t['child'], []).append(f"{t.get('id')} ({label})")
    lines += [f'- {c}: {", ".join(v)}' for c, v in sorted(by_child.items())] or ['(無い)']
    lines += ['', '## 本人の直近の発言 (原文、新しい順)']
    # 記録の末尾には後から取り込んだ古い答えもあるので、ファイルの順でなく時刻で新しい順にする
    for w in sorted(words, key=lambda w: str(w.get('at') or ''), reverse=True)[:WORDS_SHOWN]:
        lines.append(f"- {w.get('at')} {layers.renamed_fields('owner_words', w).get('place') or ''} ({w.get('id')}): {coord_cut.cut(w.get('text'), 160, coord_cut.word_how(w.get('id')))}")
    lines += ['', '## 本人の直近の答え・コメント (原文、新しい順)']
    for i, a in list(reversed([(i, a) for i, a in enumerate(answers) if isinstance(a, dict)]))[:ANSWERS_SHOWN]:
        chose = ' / '.join(str(c) for c in a.get('choices') or [])
        lines.append(f"- {a.get('at')} {a.get('question_id')}: {('選択: ' + one(chose, 60) + ' ') if chose else ''}{coord_cut.cut(a.get('note'), 140, coord_cut.answer_how(i))}"
                     + ('' if a.get('processed_at') else ' (まだ渡していない)'))
    lines += ['', '## 承認の範囲 (最近の本人の決定。この範囲を超える操作は承認を取り直す)']
    rows = decisions.get('rows', []) if isinstance(decisions, dict) else decisions
    for r in sorted([r for r in rows if isinstance(r, dict)], key=lambda x: str(x.get('answered_at') or x.get('at') or ''), reverse=True)[:DECISIONS_SHOWN]:
        lines.append(f"- {r.get('id')} {one(r.get('title'), 50)}: {coord_cut.cut(coord_decisions.said_text(r), 140, coord_decisions.coord_how(r))}".rstrip())
    hook = agent.word('hook')  # エージェントのフックの呼び名 (無ければ一般の言い方)
    lines += ['', f"## キュー (窓口が応答を終えるたびに{' ' + hook + ' が' if hook else '、止まる前の処理が'}先頭を渡す)"]
    qrows = (queue or {}).get('rows') or []
    lines += [f"{n}. {r.get('title')} ({r.get('age_min')} 分)" for n, r in enumerate(qrows[:8], 1)] or ['(空)']
    shown = (notes or '').strip()
    if len(shown) > NOTES_SHOWN:
        shown = shown[:NOTES_SHOWN] + '\n(続きは brief-notes.md)'
    lines += ['', '## 本人の好み・会話の中だけで決まったこと (窓口が書く brief-notes.md)', shown or '(無い。再起動する前に、会話の中だけで決まったことがあれば書く)']
    return '\n'.join(lines) + '\n'


def write_brief(now_s=None):
    """dashboard/brief.md を書いて、そのパスを返す"""
    notes = ''
    if os.path.exists(NOTES):
        with open(NOTES, encoding='utf-8') as f:
            notes = f.read()
    text = brief_text(read_json(STATE, {}), _jsonl(BLOCKS), sorted(_jsonl(WORDS), key=lambda w: str(w.get('at') or ''))[-200:], read_json(ANSWERS, []),
                      read_json(DECISIONS, []), read_json(QUEUE, {}), notes, now_s)
    tmp = BRIEF + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, BRIEF)
    return BRIEF


def resume_lines(now_s=None):
    """resume に出す「窓口の進行中の操作」(圧縮の後に、出しかけのチケットを打ち直さないため)"""
    now_s = time.time() if now_s is None else now_s
    return ['窓口の進行中の操作 (出しかけのチケットと止まった理由):'] + ['  ' + l for l in in_progress_lines(read_json(STATE, {}), _jsonl(BLOCKS), now_s)]
