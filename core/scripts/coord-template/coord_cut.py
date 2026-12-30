"""本人の言葉を、一覧・検索・通知の 1 行に収める切り方。

黙って切ると、読んだ側は切れた所までを全文だと思い、続きに書いてあった指摘を落としたまま「入れた」と記録する。
切るときは必ず、残りの字数と全文を読むコマンドを付ける。1 件を開く表示では切らない。
"""


def cut(text, n, how, lines=False):
    """n 字を超える文を切り、残りの字数と全文の読み方 how を付ける。lines なら改行を残す。
    少しだけ超える文は、付ける文の方が長くなるので全文を出す"""
    whole = str(text or '').strip() if lines else ' '.join(str(text or '').split())
    if len(whole) <= n:
        return whole
    mark = f'…(残り {len(whole) - n} 字。全文: {how})'
    return whole if len(whole) <= n + len(mark) else whole[:n] + mark


def answer_how(idx):
    """答えの番号から全文を読む窓口のコマンド"""
    return f'coord.py answers show {idx}'


def item_how(item_id):
    """チケット・決定の id から、答えの全文を読む窓口のコマンド"""
    return f'coord.py decisions show {item_id}'


def word_how(word_id):
    """発言の id から全文を読む窓口のコマンド"""
    return f'coord.py words show {word_id}'


def chat_how(at, who='coordinator'):
    """会話での発言の全文を読むコマンド"""
    return f'coord-transcript {who} --since "{str(at)[:16]}" --who owner --full'
