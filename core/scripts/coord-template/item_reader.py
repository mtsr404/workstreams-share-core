"""担当のチケットの下書きを、経緯を知らない軽いモデル (強さ light) に本人の立場で読ませ、item_reader の手間だけを見る。
差し戻されるチケットの多くは、内容の誤りではなく、item_reader に分からせる書き方になっていないもの (ジャーゴン・何を決めるかが見えない・
1 つで 2 つ以上を決めさせる・選んだら何が変わるかが無い・長いだけ)。窓口で読むと窓口が詰まるので、担当の coord-checkpoint check で掛ける。
渡すのはチケットの決めること・本文・選択肢・図の説明だけ (担当の会話や経緯は渡さない。渡すと item_reader が経緯で補って読めてしまう)。
同じ内容の 2 回目は呼ばずに前の結果を使う (下書きの隣の <名前>.reader.json)"""
import hashlib
import json
import re

import agent

MODEL = 'light'
TIMEOUT_S = 120
KINDS = {
    1: 'このチケットの中で説明していない呼び名・作った言葉・内部の番号',
    2: '決めることを読んでも、何を選べばよいかが分からない',
    3: '互いに関係の無い 2 つ以上の決めごとを 1 つのチケットで選ばせている',
    4: 'どれを選んでも、本人や製品・仕事に何が変わるかが書いていない',
    5: '長いだけ・数で束ねて名前を並べただけで、内容が読めない',
    6: '本人に操作・入力・確認を頼むのに、AI がそれをできない理由が書いていない',
    7: 'あなたが前に禁じた言い方・見せ方を使っている',
    8: 'この件へのあなたの前のコメントで言ったことが、この案に入っていない',
}
MAX_PROBLEMS = 3
COINED_FIX = '画面やコードにある名前に置き換える'  # 造語 (KINDS の 1) への直し方。説明を足させると、造語が残ったまま文が長くなる
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分
# item_reader の指摘が当たらないときの逃げ道 (item_reader は回によって揺れる。止めたままにしない)。理由はチケットに残り、窓口と監査役が読む
OVERRIDE = re.compile(r'読み手の指摘は当たらない\s*[:：]\s*\S')
SYSTEM = '指示どおりに JSON だけを返す'


def material(item, reply=True):
    """item_reader に渡す欄だけ (決めること・本文・返事・選択肢・図の説明)。題は、本文を読む AI が書き替えるので渡さない (coord_item_checks.put_title)。
    reply を False にすると返事を外す (止めるチェックの呼び名の確認は、返事では止めない)"""
    opts = [f"- {o.get('label', '')}: {o.get('description', '')}" for o in item.get('options') or [] if isinstance(o, dict)]
    imgs = [f"- {(i.get('title') or '')} {(i.get('caption') or '')}".rstrip() for i in item.get('images') or [] if isinstance(i, dict)]
    parts = [f"決めること: {item.get('decide', '')}", f"本文:\n{item.get('why', '')}"]
    if reply and str(item.get('reply') or '').strip():
        parts.append(f"返事 (あなたのコメントへの答え):\n{item['reply']}")
    if item.get('kind') == 'action':
        parts.insert(0, '種類: あなた (本人) に操作・入力・確認を頼むチケット')
    if opts:
        parts.append('選択肢:\n' + '\n'.join(opts))
    if imgs:
        parts.append('図の説明:\n' + '\n'.join(imgs))
    return '\n\n'.join(parts)


def owner_context():
    """本人が誰かと、本人が知っている語 (レイヤーの値 reading_owner_role・owner_context_and_words。窓口の読みのチェックと同じ)"""
    import layers
    words = layers.value_texts('owner_context_and_words')
    people = '・'.join(dict.fromkeys(p for k in ('outside_people', 'terms_people') for p in str(layers.value(k) or '').split('・') if p.strip()))
    if people:
        words += f'\n本人が知っている人: {people}'
    return (layers.value('reading_owner_role') or '本人 (仕事の持ち主)'), words


def context_text(context):
    """item_reader に渡す、チケットの外の材料 (本人が禁じた言い方・見せ方と、同じ件への本人の前のコメント)"""
    context = context or {}
    parts = []
    if context.get('banned'):
        parts.append('あなたが前に禁じた言い方・見せ方:\n' + '\n'.join(f'- {x}' for x in context['banned']))
    if context.get('comments'):
        parts.append('この件へのあなたの前のコメント (古い順):\n' + '\n'.join(f'- {at[_MD_HM]} {text}' for at, _, text in context['comments']))
    return '\n\n'.join(parts)


def prompt(item, context=None):
    role, words = owner_context()
    kinds = '\n'.join(f'{k}. {v}' for k, v in KINDS.items() if k < 7 or (k == 7 and (context or {}).get('banned')) or (k == 8 and (context or {}).get('comments')))
    extra = context_text(context)
    return f"""あなたは {role}。このチケットを初めて読む。経緯は何も知らない。
{words}
上の語と、開発の一般の用語、何をするものかが文から分かるコマンド・ファイル・サービスの名前は、説明が無くても読める。

チケットを読み、あなたが読んで止まる所だけを探す。内容の正しさ・案の良し悪し・言い回しの好みは見ない。
見ること:
{kinds}
1 の例: 「速さの監視」「仮置きの箱」のように、このチケットだけで作った呼び名。「X-1」「A-sample-0101」のような内部の番号。
「」で括って作った呼び名は、「本番と同じ」のような言い換えだけでは説明に数えない。何を指すかを本当の名前 (コマンド・画面・ファイル) で書いていなければ当たる。
1 の fix は、説明を足すのでなく、画面やコードにある名前に置き換える形で書く (その名前がチケットから分かれば、それも書く)。
「直し 6 つ」「前に答えた 6 つ」のように数だけで指し、その内容をこのチケットに書いていないものは 5 に当たる。
3 の例外: 「作るなら同じ PR に入れる」のような、1 つの決めごとに付いた条件は 1 つに数える。
4 の例外: 「今のまま」「作らない」のように、変わらないことが明らかな選択肢。
7 は、下の「あなたが前に禁じた言い方・見せ方」にはっきり当たるときだけ。8 は、下の「この件へのあなたの前のコメント」で直せ・入れろと言ったことが、この案の本文・選択肢・図の説明に見当たらないときだけ (quote にはチケットかコメントの文を引く)。
6 は、本人に何かを押す・入れる・開いて確認するよう頼むチケットだけに当てる。「種類: あなた (本人) に操作・入力・確認を頼むチケット」とあるチケットは必ず 6 を見る。「本人のパスワードが要る」「本人の判断が要る」のような、AI が代わりにできない理由の 1 行があれば当たらない。依頼の無いチケット (選ぶだけの質問) には当てない。
はっきり当たり、あなたが読むのをやめるほどのものだけを、最大 {MAX_PROBLEMS} 件。迷ったら挙げない。

返す形 (JSON だけ):
{{"problems": [{{"kind": 上の見ることの番号, "quote": "チケットの文からそのまま引いた語句", "fix": "どう直すかを 1 文で"}}]}}
当たらなければ {{"problems": []}}

{extra}

チケット:
{material(item)}"""


# ---- 出す前に止める 2 つの確認 (区切りの無い平文の塊の字数と、説明の無い呼び名) ----
# 読む手間は、文の量よりも、見出しも強弱も無い平文が続く見え方で増える。そこで本文の全体の字数でなく、
# 空行・見出し・箇条書き・太字の頭 (名前とコロンで始まる行) で区切られない塊の字数で止める
BLOCK_MAX = 200  # 読みにくいと差し戻された版の多くが超え、そのまま選ばれた版の多くが超えない線
LEAD = re.compile(r'^([^\s:：/]{1,12})[:：]\s*\S')  # 画面が太字の頭として描く行 (dashboard の mdLite と同じ形)
BREAK = re.compile(r'^(#{1,4}\s|[-・]\s|\d+[.)．]\s|\|)')  # 表の行も区切り (表は画面で罫線の付いた表になる)


def owner_text(item):
    """本人が読む欄の文 (題・決めること・本文・灰色の欄・選択肢の名前と説明)。記録に字数を残すのに使う"""
    parts = [item.get(k) or '' for k in ('title', 'decide', 'why', 'how')]
    parts += [f"{o.get('label', '')} {o.get('description', '')}" for o in item.get('options') or [] if isinstance(o, dict)]
    return '\n'.join(str(x) for x in parts)


def plain_blocks(text):
    """区切りの無い平文の塊の字数の並び。空行・見出し・箇条書き・番号つきの行・表の行で切り、太字の頭の行は新しい塊の始まり"""
    out, cur = [], 0
    for line in str(text or '').split('\n'):
        t = line.strip()
        if not t or BREAK.match(t):
            if cur:
                out.append(cur)
            cur = 0
        elif LEAD.match(t):
            if cur:
                out.append(cur)
            cur = len(t)
        else:
            cur += len(t)
    if cur:
        out.append(cur)
    return out


def block_max():
    import layers
    try:
        return int(layers.value('item_block_max_chars') or BLOCK_MAX)
    except (TypeError, ValueError):
        return BLOCK_MAX


def length_errors(item):
    """本文と灰色の欄に、区切りの無い平文の塊が長く続けば止める (モデルを使わない)。確認したことに「読み手の指摘は当たらない: <理由>」があれば通す"""
    limit = block_max()
    longest = max((n, k) for k in ('why', 'checked', 'how') for n in plain_blocks(item.get(k)) or [0])
    if longest[0] <= limit or OVERRIDE.search(str(item.get('checked') or '') + '\n' + str(item.get('reader_reply') or '')):
        return []
    where = {'why': '本文', 'checked': '確認したこと', 'how': '灰色の欄'}[longest[1]]
    return [f'{where}に、区切りの無い平文の塊が {longest[0]} 字ある。{limit} 字以内ごとに、太字の頭 (名前とコロンで始まる行)・空行・箇条書きで区切る (並ぶものは箇条書きにする)',
            '当たらないなら、確認したこと (checked) に「読み手の指摘は当たらない: <理由>」と 1 行書く (reader_reply の欄へ移り本人には出ない。記録には残る。確認したこと自体は別に書く)']


def name_prompt(item):
    """説明の無い呼び名だけを見る、狭い質問。迷ったら当てない"""
    role, words = owner_context()
    return f"""あなたは {role}。このチケットを初めて読む。経緯は何も知らない。
{words}
上の語と、開発の一般の用語、何をするものかが文から分かるコマンド・ファイル・サービスの名前は、説明が無くても読める。

見るのは 1 つだけ: このチケットの中で説明していない、あなたが知らない呼び名・記号・内部の番号があり、そのせいで文の意味が取れないか。
当たる例: このチケットの中に内容が書いていない記号や番号 (英字と数字の組み合わせ、「案」や「表」に付けた記号) で何かを指している。このチケットだけで作った「」付きの呼び名で、何を指すかが書いていない。
当たらない例: 上の語にある呼び名。一般の言葉。チケットの中で内容を書いてから使う呼び名。図の題に付いた番号で、その図がチケットに付いているもの。
あなたが読んで意味が取れないと確実に言えるときだけ当てる。少しでも迷ったら当てない。

返す形 (JSON だけ):
{{"hit": true か false, "quote": "当てたときだけ、チケットの文からそのまま引いた呼び名"}}

チケット:
{material(item, reply=False)}"""


def read_names(item, cache_path=None):
    """呼び名の確認の結果 {hit, quote, cost, cached, overridden}。引いた語句がチケットの文に無ければ当てない (item_reader の作り話で止めない)"""
    if OVERRIDE.search(str(item.get('checked') or '') + '\n' + str(item.get('reader_reply') or '')):
        return {'hit': False, 'quote': '', 'cost': 0, 'cached': False, 'overridden': True}
    key = hashlib.sha256(('names\n' + material(item, reply=False)).encode('utf-8')).hexdigest()[:16]
    if cache_path:
        try:
            with open(cache_path, encoding='utf-8') as f:
                saved = json.load(f)
            if saved.get('digest') == key:
                return {**saved['result'], 'cost': 0, 'cached': True}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    text, cost = ask(name_prompt(item))
    m = re.search(r'\{.*\}', str(text or ''), re.S)
    if not m:
        raise ValueError(f'呼び名の確認の答えが JSON でない: {str(text)[:120]}')
    data = json.loads(m.group(0))
    quote = str(data.get('quote') or '').strip()
    result = {'hit': bool(data.get('hit')) and bool(quote) and quote in material(item, reply=False), 'quote': quote}
    if cache_path:
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump({'digest': key, 'result': result, 'cost': cost}, f, ensure_ascii=False, indent=1)
    return {**result, 'cost': cost, 'cached': False}


def name_errors(result):
    if not result.get('hit'):
        return []
    return [f"説明の無い呼び名: 「{result.get('quote')}」が何を指すかがチケットに書いていない。本当の名前か内容を 1 文で書く",
            '当たらないなら、確認したこと (checked) に「読み手の指摘は当たらない: <理由>」と 1 行書く (reader_reply の欄へ移り本人には出ない。記録には残る。確認したこと自体は別に書く)']


def digest(item, context=None):
    return hashlib.sha256((material(item) + context_text(context)).encode('utf-8')).hexdigest()[:16]


def parse(text, item=None, context=None):
    """item_reader の答えから指摘を取り出す。チケットの文に無い語句を引いた指摘は捨てる (item_reader の作り話で止めない)"""
    m = re.search(r'\{.*\}', str(text or ''), re.S)
    if not m:
        raise ValueError(f'item_reader の答えが JSON でない: {str(text)[:120]}')
    data = json.loads(m.group(0))
    body = material(item) + context_text(context) if item is not None else None
    problems = [p for p in data.get('problems') or [] if isinstance(p, dict) and str(p.get('quote') or '').strip()
                and (body is None or str(p.get('quote')).strip() in body)][:MAX_PROBLEMS]
    return {'ok': not problems, 'problems': problems}


def ask(text):
    """(答えの文, 費用のドル or None)。差し替えられる名前 (テストが patch する)"""
    return agent.ask_usage(text, MODEL, TIMEOUT_S, SYSTEM)


def read(item, cache_path=None, context=None):
    """item_reader に読ませた結果 {ok, problems, cost, cached}。同じ内容で前に読ませていれば、その結果を返す"""
    if OVERRIDE.search(str(item.get('checked') or '') + '\n' + str(item.get('reader_reply') or '')):
        return {'ok': True, 'problems': [], 'cost': 0, 'cached': False, 'overridden': True}
    key = digest(item, context)
    if cache_path:
        try:
            with open(cache_path, encoding='utf-8') as f:
                saved = json.load(f)
            if saved.get('digest') == key:
                return {**saved['result'], 'cost': 0, 'cached': True}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    text, cost = ask(prompt(item, context))
    result = parse(text, item, context)
    if cache_path:
        with open(cache_path, 'w', encoding='utf-8') as f:
            json.dump({'digest': key, 'result': result, 'cost': cost}, f, ensure_ascii=False, indent=1)
    return {**result, 'cost': cost, 'cached': False}


def fix_of(p):
    fix = str(p.get('fix') or '').strip()
    return fix if p.get('kind') != 1 or '置き換え' in fix else COINED_FIX + (f' ({fix})' if fix else '')


def errors(result):
    """止める文の並び。item_reader が見つけた所ごとに 1 行"""
    rows = [f"item_reader ({KINDS.get(p.get('kind'), '読みにくい')}): 「{p.get('quote', '')}」 → {fix_of(p)}" for p in result.get('problems') or []]
    if rows:
        rows.append('item_reader の指摘が当たらないなら、確認したこと (checked) に「読み手の指摘は当たらない: <理由>」と 1 行書く (reader_reply の欄へ移り本人には出ない。記録には残る。確認したこと自体は別に書く)')
    return rows
