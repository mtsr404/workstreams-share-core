"""担当と窓口がやり取りする文 (報告・ほかの担当への連絡・カード・窓口へ送る本文) の言い換えを、送る前に置き換える。
どの語を何に替えるかはレイヤーの関数 WRITTEN_TEXT_REWRITE (文 → (替えた文, [(前, 後)]))。無ければ何も替えない。
本人に見せる文 (チケット・PR の本文・製品の画面) には使わない。意味が変わっても、本人が読むまで誰も気づかないため"""
import re

import layers

OWNER_WORDS = re.compile(r'【本人の言葉')
# 替える前と後で、並びが同じでなければならない物 (数字・時刻・コミット・承認の言葉)。1 つでも違えば、替えずに元の文を返す
FIXED = re.compile(r'[0-9A-Fa-f]*[0-9][0-9A-Fa-f]*|承認|許可|(?:入れ|進め|出し|送っ|消し|使っ|作っ|マージし)てよい|禁止')


def rewrite(text):
    """(替えた文, [(前, 後)])。本人の言葉を伝える文と、レイヤーの関数が無い・落ちたときは元のまま"""
    text = str(text or '')
    fn = layers.guarded(layers.impl_value('WRITTEN_TEXT_REWRITE'), 'WRITTEN_TEXT_REWRITE')
    if not callable(fn) or OWNER_WORDS.search(text):
        return text, []
    got = fn(text)
    if not got or not got[1] or FIXED.findall(got[0]) != FIXED.findall(text):
        return text, []
    return got[0], list(got[1])


def note(pairs):
    """替えた語を伝える 1 行。無ければ空"""
    return '言い換えを置き換えた: ' + '、'.join(f'{a}→{b}' for a, b in dict.fromkeys(pairs)) if pairs else ''
