"""持ち主 (本人) の言葉の原文の引用を見つける。本人の原文は作業の材料にとどめ、PR・commit・コード・リポジトリの文書には写さない。

形 (どれか 1 つに当たれば引用): 日付の近くの「本人…「」・本人の直後か 30 字以内に日付・時刻・決定の番号・決定/答え/指摘などの語があって
鉤括弧が続く・「本人:「」・「…」(本人 日付)。引用でない決まった言い回しは、レイヤーの値 owner_quote_allow (正規表現の並び) で外す
"""
import re

import layers

DATE = r'(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}|\d{1,2}-\d{1,2})'
WORDS = r'決定|答え|指定|選択|依頼|選び直し|要望|頼み|判断|言葉|指摘|コメント|返事|発言|曰く|いわく|言った|一言|声'
PATTERNS = (
    re.compile(DATE + r'[^「」\n]{0,12}本人[^「」\n]{0,30}「'),
    re.compile(r'本人(?:[\s(（]*|[^「」\n]{0,30}?(?:' + DATE + r'|d\d{3,5}|\d{1,2}:\d[\dx]|' + WORDS + r')[^「」\n]{0,15}?)「'),
    re.compile(r'本人[:：]\s*「'),
    re.compile(r'」\s*[(（]\s*(?:' + DATE + r'\s*)?本人(?:\s*' + DATE + r')?\s*[)）、,]'),
)


def _allowed(text):
    for p in layers.value('owner_quote_allow', ()) or ():
        try:
            text = re.sub(p, '', text)
        except re.error:
            continue
    return text


def hits(text):
    """本人の言葉の引用に当たった行 [行の文]"""
    out = []
    for line in str(text or '').splitlines():
        if any(p.search(_allowed(line)) for p in PATTERNS):
            out.append(line.strip())
    return out
