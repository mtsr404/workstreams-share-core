"""本人が一覧のチケットに付けたコメントを、差し戻しか・何を差し戻したか・理由で分け、統計のページに出す。

分けるのは経緯を知らない別の判定役 (分け役。エージェントの下位のエージェントで、会話の記録は agent.subagent_transcript で読む)。窓口が coord.py rejections request の文をそのまま渡し、
返ってきた会話の id を coord.py rejections record で残す。答えは分け役の会話の最後の返事から取る (coord_checkpoints と同じ確認の仕方)。
"""
import hashlib
import os
import re
import time

import agent
import coord_checkpoints
import layers
from coord_common import ANSWERS, DASH, STATE, file_lock, read_json, write_json_atomic

REJECTIONS = os.path.join(DASH, 'rejections.json')
BATCH_DIR = os.path.join(DASH, 'rejection-batches')
BATCH = 45
NOTE_SHOWN = 400
# 何を差し戻したか。製品の流れの言葉で分けたければ、値 rejection_whats が並び全体を置き換える (whats())
DEFAULT_WHATS = ('図・見本', '調査した結果の報告', '作り方・設計', 'PR・公開', 'あなたへの作業の依頼', '名前・言葉', '進め方・窓口の仕組み', 'その他')
# 分け役に伝える、コメントを付けた人の立場 (値 owner_role。owner_role())
DEFAULT_OWNER_ROLE = 'ある取り組みの責任者'


def whats():
    return tuple(layers.value('rejection_whats') or DEFAULT_WHATS)


def owner_role():
    return layers.value('owner_role') or DEFAULT_OWNER_ROLE


# なぜ差し戻したか (1 件に 2 つまで)。一般の分け方の既定。値 rejection_reasons が並び全体を置き換える (reasons())。最後は「その他」にする
REASONS = ('確認していない', '言葉が分からない', '言ったことと違う', '前に言ったことが抜けた', '使う場面を考えていない', '見た目が悪い',
           '聞かなくてよいことを聞いた', 'あなたの手間が増える', '長い・読みにくい', '判断の材料が足りない', 'その他')
# 理由ごとの手がかり (分け役に渡す)。持ち主がよく使う言い回しは、値 rejection_reason_hints で理由ごとに差し替える (reason_hints())
DEFAULT_REASON_HINTS = {
    '確認していない': '事実と違う・内容を読んでいない・動かして確認していない・ありもしない機能を前提にしている',
    '言葉が分からない': '作った呼び名・内輪の言い方',
    '言ったことと違う': '指示を読み替えた・言っていないことをした',
    '前に言ったことが抜けた': '前に言った・決めたことがまた抜けている・同じことを繰り返し言わされる',
    '使う場面を考えていない': '使う人の流れで困る',
    '見た目が悪い': '崩れている・整っていない・古く見える',
    '聞かなくてよいことを聞いた': '自分で決められる・調査すれば分かる・答え済みを聞き直した',
    'あなたの手間が増える': '操作や作業が増える・面倒',
    '長い・読みにくい': '文が長い・改行が無い・要点が分からない',
    '判断の材料が足りない': '図・比較・理由・数が無くて決められない',
}


def reasons():
    return tuple(layers.value('rejection_reasons') or REASONS)


def reason_hints():
    shown = reasons()
    return {k: v for k, v in {**DEFAULT_REASON_HINTS, **(layers.value('rejection_reason_hints') or {})}.items() if k in shown}

LINE = re.compile(r'^\s*\[?(\d+)\]?\s*[:：]\s*(差し戻し|差し戻しでない)\s*(?:/\s*何\s*[:：]\s*([^/]+?))?\s*(?:/\s*理由\s*[:：]\s*(.+?))?\s*$', re.M)


def read():
    return read_json(REJECTIONS, {'classified': {}, 'pending': []})


# 分ける側の理由 (既定の REASONS) のうち、監査の記録の種類と同じ意味のもの。入れた改善 (improvements.jsonl) は監査の種類の名前で残っているので、
# そろえないと効き目と比べられず、どれも「改善がまだ入っていない」に見える
SAME_AUDIT_KIND = {'確認していない': '確認せずに載せた', '言葉が分からない': '見出し・文脈が分からない', '言ったことと違う': '言葉の読み替え',
                   '前に言ったことが抜けた': '抜け・埋もれ', 'あなたの手間が増える': '本人の手間', '長い・読みにくい': '長い・重い'}


def same_audit_kind():
    """{分ける側の理由: 同じ意味の監査の種類}。コアの既定の対応 SAME_AUDIT_KIND に、レイヤーの値 rejection_audit_kinds を重ねる
    (理由の並び rejection_reasons か監査の種類 audit_kinds を替えたレイヤーが、対応も合わせる。使う時に読む)"""
    return {**SAME_AUDIT_KIND, **{k: v for k, v in (layers.value('rejection_audit_kinds') or {}).items() if not str(k).startswith('_')}}


def owner_rejection_rows(audit_rows, classified=None, answers=None):
    """続けて良くする輪が数える本人の差し戻し: 監査の記録の by=owner と、コメントを分けた結果 (classified) の rejection。
    種類は監査の記録は AUDIT_KINDS、分けた結果は reasons() のまま。同じチケット・同じ分の差し戻しが監査の記録にあれば分けた結果は数えない。
    分けた結果も数える: 監査役が手で書く監査の記録だけを見ると、分け役が分けた差し戻しは書き写さない限り「次に直す候補」に出ない"""
    if classified is None:
        classified = read().get('classified') or {}
    answers = answers if answers is not None else read_json(ANSWERS, [])
    out = [r for r in audit_rows if r.get('by', 'owner') == 'owner']
    seen = {(r.get('item'), str(r.get('at') or '')[:16]) for r in out}
    for k, c in classified.items():
        if not (isinstance(c, dict) and c.get('rejection')):
            continue
        try:
            a = answers[int(k)]
        except (ValueError, IndexError):
            continue
        at, item = str(a.get('at') or ''), a.get('question_id')
        if (item, at[:16]) in seen:
            continue
        for reason in c.get('reasons') or ['その他']:
            out.append({'at': at, 'item': item, 'kind': same_audit_kind().get(reason, reason), 'quote': str(a.get('note') or '')[:120], 'by': 'owner', 'source': 'classified'})
    return out


def items_by_id(state):
    return {t['id']: t for k, v in state.items() if isinstance(v, list) for t in v if isinstance(t, dict) and t.get('id')}


def comments(answers):
    """コメントの付いた答え [(answers の番号, 答え)]"""
    return [(i, a) for i, a in enumerate(answers) if str(a.get('note') or '').strip()]


def unclassified(data=None, answers=None):
    data = data or read()
    answers = answers if answers is not None else read_json(ANSWERS, [])
    done = data.get('classified') or {}
    asked = {i for p in data.get('pending') or [] for i in p.get('idx') or []}
    return [(i, a) for i, a in comments(answers) if str(i) not in done and i not in asked]


def batch_text(rows, items):
    """分け役に読ませるコメントのまとめ (ファイルに書く)"""
    lines = []
    for i, a in rows:
        t = items.get(a.get('question_id')) or {}
        note = ' / '.join(x.strip() for x in str(a.get('note') or '').splitlines() if x.strip())
        if len(note) > NOTE_SHOWN:
            note = note[:NOTE_SHOWN] + '(以下略)'
        choice = ' / '.join(a.get('choices') or [])
        lines.append(f"[{i}] チケット「{' '.join(str(t.get('title') or a.get('question_id')).split())}」" + (f" 選んだ案: {choice}" if choice else '') + f"\n    コメント: {note}")
    return '\n'.join(lines) + '\n'


def digest(path):
    try:
        with open(path, 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def request_text(path, count):
    hints = reason_hints()
    lines = [f'あなたは、{owner_role()}が、AI の作業者が出した確認のチケットに付けたコメントを分ける担当です。作業の経緯は知りません。'
             'コメントとチケットの題だけを見て、1 件ずつ次を決めます。',
             '1. 差し戻しか: 作業者の出した物や進め方に直しを求めている・不満を言っている → 差し戻し。'
             '答え・新しい指示・ただの質問・了承 → 差し戻しでない',
             f"2. 何を差し戻したか (差し戻しのときだけ、1 つ): {' / '.join(whats())}",
             '3. 理由 (差し戻しのときだけ、近いものを 1〜2 つ。読点で区切る):']
    lines += [f'   - {r}: {hints[r]}' for r in reasons() if r in hints] + ['   - その他: どれにも当たらない']
    lines += ['', f"コメント {count} 件は次のファイルにある。{agent.subagent_words()['read_all']} (ほかのファイルは読まない): {path}",
              '', '答えは 1 件 1 行で、ほかは書かない:', '<番号>: 差し戻し / 何: <何> / 理由: <理由>[、<理由>]', '<番号>: 差し戻しでない']
    return '\n'.join(lines)


def make_request(limit=BATCH, now_s=None):
    """まだ分けていないコメントから 1 回分の依頼文を作り、頼んだ記録を残す。無ければ None"""
    with file_lock(REJECTIONS):
        data = read()
        rows = unclassified(data)[:limit]
        if not rows:
            return None
        # コメントはまとめのファイルに書き、依頼文にはそのパスを書く (依頼文に 45 件を埋めると窓口が毎回長い文を書き写す)。
        # ファイルの内容は記録のときに確認する (後から書き換えたまとめの答えは残さない)
        path = os.path.join(BATCH_DIR, f'batch-{int(time.time() * 1000)}-{rows[0][0]}.txt')
        os.makedirs(BATCH_DIR, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(batch_text(rows, items_by_id(read_json(STATE, {}))))
        text = request_text(path, len(rows))
        data.setdefault('pending', []).append({'t': time.time() if now_s is None else now_s, 'idx': [i for i, _ in rows], 'request': text,
                                               'file': path, 'sha256': digest(path)})
        write_json_atomic(REJECTIONS, data)
    return text


def parse(answer, idx):
    """分け役の答えを {番号: {rejection, what, reasons}} に。頼んだ番号だけを読む"""
    out, known = {}, reasons()
    for n, kind, what, said in LINE.findall(answer or ''):
        n = int(n)
        if n not in idx:
            continue
        if kind == '差し戻しでない':
            out[n] = {'rejection': False}
            continue
        what = (what or '').strip()
        picked = [r for r in (x.strip() for x in re.split(r'[、,，]', said or '')) if r in known][:2]
        out[n] = {'rejection': True, 'what': what if what in whats() else 'その他', 'reasons': picked or ['その他']}
    return out


def record(agent_id, now_s=None):
    """分け役の会話の最初の依頼が頼んだまとめのどれかと同じで、最後の返事に全部の番号の行があれば残す。返り値は (残した件数, エラー)"""
    tr = coord_checkpoints.judge_transcript(agent_id) if agent_id else None
    if tr:  # 担当が頼むときは、頭に「step: <id>」の行が付く (coord_turn_rules.subagent_step_reason)
        tr = {**tr, 'first': re.sub(r'\A\s*step\s*[:：].*\n', '', str(tr.get('first') or ''), flags=re.I)}
    with file_lock(REJECTIONS):
        data = read()
        pending = data.get('pending') or []
        batch = next((p for p in pending if tr and coord_checkpoints.squash_text(p.get('request')) == coord_checkpoints.squash_text(tr.get('first'))), None)
        if batch is None:
            errors = coord_checkpoints.judge_transcript_errors(agent_id, (pending[-1] if pending else {}).get('request'), (tr or {}).get('last'),
                                                                (pending[-1] if pending else {}).get('t'), (), tr)
            return 0, errors or ['分け役の会話の最初の依頼が、頼んだどのまとめとも違う']
        errors = coord_checkpoints.judge_transcript_errors(agent_id, batch['request'], tr.get('last'), batch.get('t'),
                                                           [x.get('agent_id') for x in (data.get('classified') or {}).values()], tr)
        if batch.get('file') and digest(batch['file']) != batch.get('sha256'):
            errors.append('コメントのまとめのファイルが、頼んだ後に変わった (または消えた)。rejections request で依頼し直す')
        got = parse(tr.get('last'), set(batch['idx']))
        missing = [i for i in batch['idx'] if i not in got]
        if missing:
            errors.append(f"分け役の答えに番号 {' '.join(map(str, missing[:10]))} の行が無い。依頼し直す")
        if errors:
            return 0, errors
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() if now_s is None else now_s))
        for i, v in got.items():
            data.setdefault('classified', {})[str(i)] = {**v, 'agent_id': agent_id, 'at': at}
        data['pending'] = [p for p in pending if p is not batch]
        write_json_atomic(REJECTIONS, data)
    return len(got), []


def summary(state=None, answers=None, data=None):
    """統計のページに出す差し戻しの行と、まだ分けていない件数"""
    state = state if state is not None else read_json(STATE, {})
    answers = answers if answers is not None else read_json(ANSWERS, [])
    data = data or read()
    items = items_by_id(state)
    done = data.get('classified') or {}
    rows = []
    for i, a in comments(answers):
        c = done.get(str(i))
        if not c or not c.get('rejection'):
            continue
        t = items.get(a.get('question_id')) or {}
        rows.append({'at': a.get('at'), 'item': a.get('question_id'), 'title': t.get('title') or a.get('question_id'),
                     'child': t.get('child') or t.get('task'), 'what': c.get('what'), 'reasons': c.get('reasons') or [], 'note': a.get('note')})
    return {'rows': rows, 'whats': list(whats()), 'reasons': list(reasons()), 'colors': list(layers.value('rejection_colors') or ()), 'comments': len(comments(answers)),
            'classified': sum(1 for i, _ in comments(answers) if str(i) in done), 'unclassified': len(unclassified(data, answers))}
