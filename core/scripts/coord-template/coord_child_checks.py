"""担当の側だけで掛ける、チケットの下書きの確認 (coord-checkpoint check)。窓口が一覧に出すときの検査には足さない。
持ち主が過去に禁止した表現・見せ方が、次の担当のチケットにまた出る (本人が同じことを何度も言わされる) のを、出す前に止める。

- 禁じた語: レイヤーの値 owner_banned_words [{"pattern": 正規表現, "why": 本人の原文と日付}] が項目の文に当たれば止める
- 暗い図: チケットの図 (PNG・JPEG) の平均の明るさが DARK_LUMA より暗い、または開くページ (HTML) が OS の暗い配色に切り替わる書き方なら止める。
  文を読む確認では地の色が見えないため、画素で測る
- 同じ件への本人の前のコメント: 読み手 (item_reader) に渡し、言われたことが入っていないかを読ませる"""
import json
import os
import re

import layers

DARK_LUMA = 110  # 0 (黒)〜255 (白)。明るい地の画面は 200 を超え、暗い配色の画面は 60 前後
DARK_HTML = re.compile(r'prefers-color-scheme\s*:\s*dark|data-theme\s*=\s*["\']dark|color-scheme\s*:\s*dark', re.I)
COMMENTS_MAX = 5
_STEM = re.compile(r'-(?:\d{3,4}[a-z]?|v\d+|[a-z])$')


def item_text(item):
    """本人が読む欄の文 (題・決めること・本文・選択肢・やり方・図の題と説明・開くボタンの名前)"""
    parts = [item.get(k) or '' for k in ('title', 'decide', 'why', 'how')]
    parts += [f"{o.get('label', '')} {o.get('description', '')}" for o in item.get('options') or [] if isinstance(o, dict)]
    parts += [f"{i.get('title', '')} {i.get('caption', '')}" for i in item.get('images') or [] if isinstance(i, dict)]
    parts += [str(o.get('label') or '') for o in item.get('open') or [] if isinstance(o, dict)]
    return '\n'.join(str(p) for p in parts)


def banned_words():
    """[(正規表現, なぜ)]。形の崩れた行は飛ばす"""
    out = []
    for row in layers.value_lists('owner_banned_words'):  # 個人とプロジェクトの両方のレイヤーに置いた語をつなぐ
        try:
            out.append((re.compile(str(row['pattern'])), str(row.get('why') or '')))
        except (KeyError, TypeError, re.error):
            continue
    return out


QUOTED = re.compile(r'「[^「」]*」')
LABEL_NUMBER = re.compile(r'^\s*[(（]?[0-9０-９]+\s*[.．、:：)）]')  # 「1. 作る」「(2) 作らない」。「12 画面を…」のような数は番号に数えない


def banned_word_errors(item):
    """本人の原文を「」で引いた所は当てない (本人の言葉はそのまま引く)"""
    text = QUOTED.sub('「」', item_text(item))
    rows = [f"選択肢「{o.get('label')}」の頭に番号がある。番号を外し、選択肢の名前で指す" for o in item.get('options') or []
            if isinstance(o, dict) and LABEL_NUMBER.match(str(o.get('label') or ''))]
    for rx, why in banned_words():
        m = rx.search(text)
        if m:
            rows.append(f'あなた (本人) が前に禁じた言い方「{m.group(0)}」がある: {why}' if why else f'あなた (本人) が前に禁じた言い方「{m.group(0)}」がある')
    return rows


def image_luma(path):
    """図の平均の明るさ (0〜255)。読めない・画像でなければ None"""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            small = im.convert('L').resize((64, 64))
            px = list(small.getdata())
            return sum(px) / len(px)
    except Exception:  # noqa: BLE001  画像でない・壊れている
        return None


def dark_errors(item):
    rows = []
    for i in item.get('images') or []:
        path = i.get('path') if isinstance(i, dict) else i
        luma = image_luma(str(path or ''))
        if luma is not None and luma < DARK_LUMA:
            rows.append(f'図 {os.path.basename(str(path))} の地が暗い (平均の明るさ {luma:.0f}/255)。明るい配色で撮り直す'
                        + layers.note('dark_errors_image'))
    for o in item.get('open') or []:
        path = o.get('path') if isinstance(o, dict) else None
        if not path or not str(path).endswith(('.html', '.htm')):
            continue
        try:
            with open(path, encoding='utf-8', errors='replace') as f:
                m = DARK_HTML.search(f.read())
        except OSError:
            continue
        if m:
            rows.append(f'開くページ {os.path.basename(str(path))} に「{m.group(0)}」があり、本人の画面の配色で暗く出る。明るい配色だけで書く'
                        + layers.note('dark_errors_html'))
    return rows


def banned_styles():
    """読み手に渡す、持ち主が過去に禁止した表現・見せ方の一覧 (レイヤーの値 owner_banned_styles。語で当てられないもの)"""
    return [str(x) for x in layers.value('owner_banned_styles') or [] if str(x).strip()]


def errors(item):
    """止める文の並び (禁じた語・暗い図)"""
    return banned_word_errors(item) + dark_errors(item)


def stem(name):
    """同じ件のチケットの名前の幹 (末尾の日付・バージョンのフラグを外す)。item-redo-0101b → item-redo"""
    s = str(name or '')
    for _ in range(3):
        t = _STEM.sub('', s)
        if t == s:
            break
        s = t
    return s


def past_comments(dash, child, name, limit=COMMENTS_MAX):
    """同じ担当の同じ件 (名前の幹が同じチケット) への本人のコメント [(時刻, チケット, 原文)]、古い順の最後の limit 件"""
    try:
        with open(os.path.join(dash, 'answers.json'), encoding='utf-8') as f:
            answers = json.load(f)
        with open(os.path.join(dash, 'state.json'), encoding='utf-8') as f:
            state = json.load(f)
    except (OSError, ValueError):
        return []
    owners = {t.get('id'): (t.get('child') or t.get('task')) for k in ('todo', 'todo_waiting', 'questions') for t in state.get(k) or [] if isinstance(t, dict)}
    want = stem(name)
    if not want:
        return []
    rows = [(str(a.get('at') or ''), a.get('question_id'), ' '.join(str(a.get('note')).split()))
            for a in answers if isinstance(a, dict) and str(a.get('note') or '').strip()
            and stem(a.get('question_id')) == want and owners.get(a.get('question_id'), child) == child]
    rows.sort()
    return rows[-limit:]
