"""本人に出すチケット (一覧のカード) の文と添付を検める決まり。窓口のスクリプトの共通のエントリーポイント coord_common からも同じ名前で引ける。

ここにあるのは、どの持ち主・どの製品の窓口でもチケットをこう書くべきと言えるチェックだけ。持ち主の好み・製品の決まりから来たチェックは、
そのレイヤーのアダプター (layers/<種類>/impl.py) に置き、次の一覧に名前を並べる。コアは自分の一覧のあとにレイヤーの一覧を流す
(レイヤーの順は layers.KINDS)。どの一覧も省ける:
- ITEM_ERRORS: item_errors が形のチェックのあとに流す、チケットだけを受け取るチェック
- PUBLISH_ERRORS: publish_errors が流す、一覧に出す・出し直すときのチェック。引数はチケットと、名前で受け取る文脈 (CTX_KEYS)
- ITEM_WARNINGS: item_warnings が流す、止めない注意
- CHECK_MARKS: ((文の頭の文字列, 理由の名前), ...)。止めた回数を数えるときの見分け (check_marks)
- EDIT_RULES: {チェックの名前: (関わる欄, 前からの欠けでも返す欄)}。書き換えのときの掛け方 (edit_errors)
- WRITTEN_TEXT_ERRORS: written_text_errors が流す、窓口・担当が書いて残す文 (タスク・担当のカード・チケットの文・本人への応答の終わり・
  担当が窓口へ送る文) のチェック。引数は文だけ
- RELAY_TEXT_ERRORS: relay_text_errors が流す、窓口が担当へ送る文のチェック。引数は文と、本人の答え・本人の言葉を渡すか (carries_owner_answer)
- REJECTED_ITEM_ERRORS: rejected_item_errors が流す、本人の差し戻しが続いた担当のチケットのチェック。
  引数はチケット・直近の差し戻し (rejections)・本人の最近の原文 (owner_notes)・本人のコメントの時刻 (owner_times)
- OPEN_QUESTION_ERRORS: open_question_errors が流す、同じ担当のほかの開いた質問と並べて出すときのチェック。
  引数はチケット・ほかの開いたチケット (others)・残すと決めた id (keeps)・残す理由 (keep_reason)
- CHILD_DRAFT_ERRORS: child_draft_errors が流す、担当の下書きだけに掛けるチェック (窓口が書く行を担当が書いていないか)。引数はチケットだけ
レイヤーのチェックと定数は、コアからは名前で引かず、上の一覧を通してだけ流す
"""
import inspect, json, os, re, shutil, subprocess, sys, time
import agent
import codehost
import coord_lang
import coord_trials
import layers
import machine
import runtime

import coord_common as _coord_common  # 差し替えられる名前 (テストが patch する) は、ここから引く
from coord_findings import finding, tag
from coord_media import VIDEO_FILE


# ---- 一覧のチケットと送る文に残すチェック ----
# 秘密の値 (キー・トークン・パスワード)。画面と担当の会話に残るので、見つけたら書かせない。
# 「sk-」は、英数字の続きなら数えない (名前が sk で終わる語の入ったタスクの id を値と読み、その行の入った通知が毎回送れなかった)
SECRET_VALUE = re.compile(r'(?:sk-(?:ant|proj)-|(?<![A-Za-z0-9])sk-)[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|'
                          r'xox[abposr]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_-]{35}|'
                          r'(?:password|passwd|パスワード|secret|token|api[_-]?key)\s*[:=：]\s*[A-Za-z0-9_\-+/=!@#$%^&*.]{12,}', re.I)


ITEM_REQUIRED = ('id', 'kind', 'task', 'title', 'decide', 'why')  # ダッシュボードがチケットを描くのに要る欄

ITEM_LIST_FIELDS = ('options', 'steps', 'images', 'open', 'flows', 'acts', 'criteria')


PLACEHOLDERS = ('-', 'ー', '—', '–', 'なし', '無し', 'N/A', 'n/a', 'TBD')


def strings_of(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings_of(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from strings_of(v)


@finding
def secret_errors(value):
    """文 (かチケットの全部の欄) に秘密の値が書かれていれば、その頭だけを見せて返す"""
    hits = [m.group(0) for text in strings_of(value) for m in SECRET_VALUE.finditer(text)]
    return [f'秘密の値らしいものが書いてある ({hits[0][:6]}…)。値は書かず、保存先 ({machine.word("secret_store")}のチケット名など) を書く'] if hits else []


# 手が空いているから振る、の言い方。担当の範囲からずれた振り方は、この言い方で始まることが多い
# (「空き時間に、調査を 1 つ」「答えを待つ間に、確認を 1 つ」「手が空いたので、この件をこの担当で持つ」「担当は重い作業中なので、あなたに依頼します」)
IDLE_ASSIGN = re.compile(r'空き時間|手が空い|待つ間に|待っている間に|合間に|空いたので|空いているので|重い作業中なので')


# 調査より先の作業の段階。製品の流れの段階 (検証の環境での確認・リリース待ちなど) はレイヤーの値 off_area_stages_extra で足す
# コアの段階の名前は、作業の段階 (WORK_STAGES) にあるものだけ (プロジェクトが段階の名前を替えたら、替えた名前を extra で足す)
def off_area_stages():
    return (tuple(s for s in ('設計', '実装', 'テスト', 'PR', '確認待ち') if s in _coord_common.work_stages())
            + tuple(layers.value('off_area_stages_extra') or ()))


def send_area_errors(text, child, areas, area, off_area):
    """新しい件を担当へ送るときの、担当の範囲の突き合わせ。止める理由の一覧"""
    errors = []
    mine = list((areas or {}).get(child) or [])
    if area:
        if area not in mine:
            errors.append(f"--area「{area}」は {child} の担当の範囲に無い (config の child_areas: {mine or '書かれていない'})。範囲の外なら --off-area \"<理由>\"")
    elif IDLE_ASSIGN.search(text) and not off_area:
        errors.append(f"本文に「{IDLE_ASSIGN.search(text).group(0)}」がある。手が空いていることは振る理由にしない。"
                      f"{child} の担当の範囲 ({' / '.join(mine) or '書かれていない'}) の件なら --area <範囲>、外なら --off-area \"<空いている以外の理由>\"")
    if off_area and IDLE_ASSIGN.search(off_area):
        errors.append(f"--off-area の理由に「{IDLE_ASSIGN.search(off_area).group(0)}」がある。手が空いていることは理由にしない")
    if off_area and area:
        errors.append('--area と --off-area は片方だけ')
    return errors


@finding
def off_area_stage_errors(item, open_rows):
    """範囲の外の件を持つ担当が、調査より先 (設計・実装・PR など) のチケットを出すときに止める理由"""
    child = _coord_common.item_child(item)
    rows = [r for r in open_rows if r.get('child') == child and not r.get('keep')]  # keep は窓口が続けさせると決めた件
    # 作業の段階が無いチケットも止める (段階を書かずに出すと素通りする)。調査なら --work-stage 調査
    stage = item.get('work_stage')
    if not rows or item.get('keep_off_area') or (stage and stage not in off_area_stages()):
        return []
    names = ' / '.join(f"{r['id']} ({r.get('reason')})" for r in rows)
    return [f"{child} は範囲の外の件を持っている: {names}。このチケットが調査なら work_stage を「調査」にする。"
            f"調査から {stage or '先'} に進むなら、担当の{layers.child_word()}か新しい{layers.child_word()}へ移し、"
            f"coord.py off-area done <id> --note \"<移した先>\" で閉じる。続けて持つなら todo edit {item.get('id')} --field keep_off_area --value \"<理由>\""]


@finding
def same_checked_errors(todo, item, min_chars=30):
    """ほかの開いたチケットと、確認したことが一字一句同じなら止める理由。
    1 つの確認の文を何件もの下書きに使い回すと、チケットごとに何を確認したかが分からない"""
    mine = ''.join(str(item.get('checked') or '').split())
    if len(mine) < min_chars:
        return []
    same = [t['id'] for t in todo if t.get('id') != item.get('id') and t.get('status', 'open') == 'open'
            and ''.join(str(t.get('checked') or '').split()) == mine]
    if not same:
        return []
    return [f"確認したことが {' '.join(same)} と一字一句同じ。このチケットで確認したことと数を書く (同じ確認なら、そのチケットにまとめる)"]


# 担当の question の id (実行環境の inbox のメッセージの id)。--reply-to に担当の名前を入れると、本人の答えを窓口のスクリプトが渡すとき
# 返事がメッセージを見つけられずに落ち、窓口が手で渡すことになる。id の形は実行環境のアダプター (runtime.pattern('message_id'))。
# 形が分からないとき (アダプターが無い) は、空白を含まない 1 語なら id とみなす。使うときに読む
def message_id_pattern():
    p = runtime.pattern('message_id')
    return re.compile(p if p != runtime.NEVER else r'\S+')


def option_number():
    """選択肢を番号で指す書き方 (「#12」と、PR 番号の前の記号 codehost.pr_mark を付けた「<記号>12」)。使う時に読む"""
    return re.compile('(?:#|' + _coord_common.pr_mark_re() + r')\s?\d+')


def is_message_id(value):
    return bool(message_id_pattern().fullmatch(str(value or '').strip()))


def publish_scope_errors(others, closes, keeps, keep_reason):
    """同じ担当のほかの開いたチケットを、閉じる (--closes) か残す (--keeps と理由) に全部振り分けたか。
    片方を選ぶと片方が無用になる、矛盾した質問を並べたまま残さない。一覧を見せるだけでは閉じ忘れが止まらない"""
    ids = [o['id'] for o in others]
    closes, keeps = list(closes or []), list(keeps or [])
    errors = []
    unknown = [i for i in closes + keeps if i not in ids]
    if unknown:
        errors.append(f"同じ担当の開いたチケットに無い id: {' '.join(unknown)}")
    both = [i for i in closes if i in keeps]
    if both:
        errors.append(f"閉じると残すの両方に書いた: {' '.join(both)}")
    missing = [o for o in others if o['id'] not in closes and o['id'] not in keeps]
    if missing:
        errors.append('同じ担当の開いたチケットを、このチケットで置き換わるなら --closes、別の質問として残すなら --keeps と --keep-reason "<矛盾しない理由>" に振り分ける:\n'
                      + '\n'.join(f"    {o['id']}: {str(o.get('title') or '')[:60]}" for o in missing))
    if keeps and not str(keep_reason or '').strip():
        errors.append('--keeps には --keep-reason (このチケットと矛盾せず両方に答えが要る理由) が要る')
    return errors


# 題の決まり文句 (重なりに数えない)。プロジェクトの決まり文句はレイヤーの値 title_boilerplate (正規表現) に書く
def title_boilerplate():
    """題の決まり文句の正規表現 (使うときに読む)"""
    return re.compile(''.join(x + '|' for x in [layers.value('title_boilerplate')] if x) + r'を出すか|するか|[:：、。「」()（）\s]')


def title_overlap(a, b):
    """2 つの題の文字の 2 字の並びの重なり (短い方に対する割合)。決まり文句と記号は除く"""
    boilerplate = title_boilerplate()

    def grams(t):
        t = boilerplate.sub('', str(t or ''))
        return {t[i:i + 2] for i in range(len(t) - 1)}
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / max(1, min(len(ga), len(gb)))


def unrelated_closes_warnings(item, others, closes, threshold=0.2):
    """--closes で閉じるチケットの題が、出すチケットの題とほとんど重ならなければ注意を出す (止めない)。
    題の重ならない別の話を「同じ話」として閉じる取り違えを拾う。--keeps だけ理由が要るので、別の話でも --closes に流れやすい"""
    by_id = {o['id']: o for o in others}
    bad = [by_id[c] for c in closes or [] if c in by_id and title_overlap(item.get('title'), by_id[c].get('title')) < threshold]
    return [f"--closes で閉じる {o['id']} (「{str(o.get('title') or '')[:40]}」) は、出すチケットと題がほとんど重ならない。"
            '置き換えでなく別の質問なら、閉じずに --keeps と --keep-reason で残す。閉じたなら todo reopen で戻す' + layers.note('unrelated_closes_warnings')
            for o in bad]


def mock_words():
    """モックや画面を見せる話の見分け。「モック」と、実行環境のアダプターの mock_shown (無ければ「本人の画面に開いて」などの一般の言い方)。使うときに読む"""
    return re.compile('モック|' + _runtime_pattern_or('mock_shown', r'本人の\s*画面(に|で|を)開いて'))


QUOTED = re.compile(r'「[^「」]*」')


def mock_without_images(item):
    """モックや画面を見せるチケットか (本文にモック・画面を本人の画面に開く話がある / 見るものに HTML がある)"""
    # 「」の中 (本人の原文の引用) は見ない。引いた原文の「モック」で、図の無い計画のチケットが見た目のチェックに掛かり、待ちから戻せなくなる
    # (本人の原文を説明の 1 行目に引く決まりと、見た目のチェックが行き止まりになる)
    shown = [QUOTED.sub('', str(item.get(k) or '')) for k in ('title', 'decide', 'why', 'body', 'checked')]
    words = mock_words()
    if any(words.search(t) for t in shown):
        return True
    return any(str(e).endswith(('.html', '.htm')) for e in item.get('evidence') or [] if isinstance(e, str))


@finding
def item_shape_errors(item):
    """チケットとして壊れていて画面に出せない理由: 必須の欄・JSON として書けるか・図のファイル (存在・動画でない)"""
    errors = [f"{k} の欄が無い" for k in ITEM_REQUIRED if not str(item.get(k) or '').strip()]
    # 本人に聞く理由と確認したことは「-」などの埋め草で出さない (埋め草のまま出すと、確認せずに載せたことになる)。
    # 欄を書かないのは今どおり通す (夜の整理など窓口のスクリプトが作るチケット)
    errors += [f"{k} が「{str(item[k]).strip()}」だけ。書けないなら欄ごと外す" for k in ('why_owner', 'checked')
               if k in item and str(item.get(k) or '').strip() in PLACEHOLDERS]
    if item.get('kind') not in (None, '', 'question', 'action'):
        errors.append('kind は question か action')
    if item.get('kind') == 'question' and not item.get('options'):
        errors.append('question には選択肢 (options) が要る')
    pick = item.get('pick')
    if pick is not None and not (item.get('multi') and isinstance(pick, list) and len(pick) == 2 and len({str(w).strip() for w in pick} - {''}) == 2):
        errors.append('pick は、いくつも選ぶチケット (multi) の、1 件ごとに押す 2 つのボタンの名前の配列 (["入れる", "直す"] の形。1 つ目が進める側)')
    for k in ITEM_LIST_FIELDS:
        v = item.get(k)
        if v is not None and not (isinstance(v, list) and all(isinstance(x, dict) for x in v)):
            errors.append(f'{k} は {{…}} の配列で書く (--json)')
    for o in item.get('options') or []:
        if isinstance(o, dict) and not str(o.get('label') or '').strip():
            errors.append('選択肢に label が無い')
        video = str(o.get('video') or '') if isinstance(o, dict) else ''
        if video and (not VIDEO_FILE.search(video) or not os.path.isfile(video)):
            errors.append(f"選択肢「{o.get('label')}」の動画が無いか動画でない: {video}")
    for im in item.get('images') or []:
        path = str(im.get('path') or '') if isinstance(im, dict) else ''
        if VIDEO_FILE.search(path):
            errors.append(f'動画を images に入れない (画面で壊れた画像になる: {os.path.basename(path)})。open に {{"kind":"file","label":"動画を見る","path":…}} で入れる')
        elif not path or not os.path.isfile(path):
            errors.append(f'図のファイルが無い: {path or "(path が空)"}')
    try:
        json.dumps(item, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        errors.append(f'JSON に書けない値がある ({e})')
    return errors


@finding
def option_number_errors(item):
    errors = []
    # 選択肢を PR などの番号だけで書かない (「PR #123 を見てから決める」では、本人は番号から内容が分からない)
    for o in item.get('options') or []:
        label = str(o.get('label') or '') if isinstance(o, dict) else ''
        if option_number().search(label):
            errors.append(f"選択肢「{label}」を番号で指している。何の PR・チケットかを言葉で書く (番号は本文に、内容と一緒に)")
    return errors


@finding
def mock_without_images_errors(item):
    # 画面のモック・本人の画面で見せる物には画像を付ける。一覧は画像しか開けない場所 (スマホのダッシュボードも含む) からも読まれるので、本人の画面や HTML だけでは見えない。
    if not item.get('images') and mock_without_images(item):
        return ['モック・画面を見せるチケットに画像が無い。パソコンの幅' + (f' ({px}px 以上)' if (px := layers.value('pc_screenshot_px')) else '') + ' で撮った画面のスクショを images に付ける (本人の画面や HTML だけでは一覧から見えない)。'
                      + layers.note('mock_without_images')]
    return []


@finding
def reply_to_errors(item):
    if item.get('reply_to') and not is_message_id(item['reply_to']):
        return [f"reply_to が「{item['reply_to']}」。{layers.child_word()}の{_coord_common.spaced(runtime.word('ask_kind'))}の id ({runtime.word('message_id')}) を書く。{layers.child_word()}の名前は task に書く"]
    return []


def item_errors(item):
    """一覧のチケットを出せない理由と注意の文 (どれで止めるかは coord_findings)"""
    item = with_option_images(item)
    errors = item_shape_errors(item) + option_number_errors(item) + mock_without_images_errors(item) + reply_to_errors(item)
    errors += secret_errors(item)
    for name, fn in registered('ITEM_ERRORS'):  # レイヤーの ITEM_ERRORS (持ち主の好み・製品の決まりから来た、チケットの形のチェック)
        errors += tag(name, fn(item))
    return errors


# 重要さ (important) は固定の基準で決めない。向きが変わりうるので、どの向きに効くかのラベルで書く。
# (1) 本人がその時に言った重要さの原文 (「」で囲む) (2) 無ければ、次のどれか (レイヤーの値 important_tags。先頭が「どの向きにも効く」)
def important_tags():
    return tuple(layers.value('important_tags') or ())


def important_rank(value):
    """重要さの並び: 本人の原文 0 / どちらの向きでも効く 1 / 片方の向きだけ 2 / 無し 3"""
    v = str(value or '').strip()
    if not v:
        return 3
    if '「' in v:
        return 0
    tags = important_tags()
    return 1 if tags and v == tags[0] else 2


@finding
def important_errors(value):
    v, tags = str(value or '').strip(), important_tags()
    if not v or '「' in v or v in tags:
        return []
    return [f"--important は、本人がその時に言った重要さの原文を「」で書く" + (f"か、{' / '.join(tags)} のどれか" if tags else '') + f" (今 {v!r})。"
            "本人の目標の層などの固定の基準では書かない"]


def quadrant(item):
    """重要さ × 急ぐ の 4 つ: 0 重要で急ぐ / 1 重要で急がない / 2 急ぐが重要でない / 3 どちらでもない"""
    imp, urgent = important_rank(item.get('important')) < 3, bool(item.get('due'))
    return 0 if imp and urgent else 1 if imp else 2 if urgent else 3


# 本人がコメントした時の本文の指紋を答えに残す (コメントの後に本文が変わったかを、レイヤーの REMAKE_ERRORS が見られる)
BODY_FIELDS = ('title', 'decide', 'why', 'options', 'images', 'flows')


def with_option_images(item):
    """選択肢の画像 (options の image) を images にも並べたチケット。図を見るチェックと指紋は、どちらに置いた図も同じに扱う"""
    more = [{'path': o['image']} for o in (item or {}).get('options') or [] if isinstance(o, dict) and o.get('image')]
    return {**item, 'images': [*(item.get('images') or []), *more]} if more else item


def item_body_hash(item):
    """チケットの本文 (題・決めること・説明・選択肢・図・操作の流れ) の指紋。図はファイルの更新時刻も入れる (同じ道で撮り直した図も変わったとみなす)"""
    import hashlib
    body = {k: (with_option_images(item) or {}).get(k) for k in BODY_FIELDS}
    images = [im for im in body.get('images') or [] if isinstance(im, dict) and not im.get('judge_round')]
    body['images'] = [{**im, 'mtime': os.path.getmtime(im['path']) if im.get('path') and os.path.isfile(str(im['path'])) else None} for im in images]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


# チケットに付けた動画が、本人が見る道で再生できる形かを出す前に確認する。本人の画面のブラウザの <video> がどこでも流せるのは h264/yuv420p か vp8/vp9、
# 動画を流せない画面 (一覧の図の通り道・外側のレイヤーが足すスマホのアプリなど) は GIF に変えて出す。どちらかで見えなければ出さない。同じ動画を mp4 と webm で 2 本付けない。
# 動画の形を読む ffprobe と GIF に変える ffmpeg は、入っていれば使うプログラム (場所は layers.tool で引く)。入っていなければ、その確認はしない
VIDEO_CHECK_MARK = '本人が見られない動画'

PLAYABLE_CODECS = {('h264', 'yuv420p'), ('vp8', 'yuv420p'), ('vp9', 'yuv420p')}


def item_videos(item):
    vids = [o.get('path') for o in (item or {}).get('open') or [] if isinstance(o, dict) and VIDEO_FILE.search(str(o.get('path') or ''))]
    vids += [o.get('video') for o in (item or {}).get('options') or [] if isinstance(o, dict) and VIDEO_FILE.search(str(o.get('video') or ''))]
    return [v for v in dict.fromkeys(vids) if v]


def tool_found(name):
    """入っていれば使うプログラム name (layers.tool で引く場所) が、この PC にあるか"""
    p = layers.tool(name)
    return bool(shutil.which(p) or (os.path.isabs(p) and os.access(p, os.X_OK)))


def probe_video(path):
    """(codec, pix_fmt, 長さの秒)。読めなければ None"""
    try:
        r = subprocess.run([layers.tool('ffprobe'), '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=codec_name,pix_fmt',
                            '-show_entries', 'format=duration', '-of', 'json', path], capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout or '{}')
        st = (d.get('streams') or [{}])[0]
        return st.get('codec_name'), st.get('pix_fmt'), float((d.get('format') or {}).get('duration') or 0)
    except Exception:  # noqa: BLE001
        return None


# スマホの再生の部品がどの機種でも流せる H.264 の level の上限 (ffprobe の level は 10 倍の整数。51 = 5.1)
PHONE_H264_LEVEL_MAX = 51


def probe_h264_level(path):
    """H.264 の level (10 倍の整数)。H.264 でない・読めなければ None"""
    try:
        r = subprocess.run([layers.tool('ffprobe'), '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=codec_name,level',
                            '-of', 'json', path], capture_output=True, text=True, timeout=30)
        st = (json.loads(r.stdout or '{}').get('streams') or [{}])[0]
        return int(st['level']) if st.get('codec_name') == 'h264' and int(st.get('level') or 0) > 0 else None
    except Exception:  # noqa: BLE001
        return None


def video_failures_now():
    """本人の画面で流せなかった動画の記録 {道: 行} (作り直した動画は外す)。ダッシュボードのフォルダが無ければ空"""
    try:
        import coord_open
        dash = getattr(_coord_common, 'DASH', None)
        return coord_open.video_failures(dash) if dash and os.path.isdir(dash) else {}
    except Exception:  # noqa: BLE001  記録が読めなくても、ほかのチェックは続ける
        return {}


def gif_ok(path):
    try:
        import coord_media
        b = coord_media.to_gif(path)
        return bool(b) and b[:3] == b'GIF'
    except Exception:  # noqa: BLE001
        return False


def frozen_seconds(path, length=None):
    """動画のうち、画面が動かなかった秒数の合計 (入っていれば使う ffmpeg の freezedetect)。読めなければ None。
    最後まで止まったままの動画は終わりの行が出ないので、止まり始めから動画の長さまでを数える"""
    try:
        r = subprocess.run([layers.tool('ffmpeg'), '-hide_banner', '-i', path, '-vf', 'freezedetect=n=-60dB:d=2', '-an', '-f', 'null', '-'],
                           capture_output=True, text=True, timeout=120)
        total = sum(float(x) for x in re.findall(r'freeze_duration:\s*([\d.]+)', r.stderr))
        starts, ends = re.findall(r'freeze_start:\s*([\d.]+)', r.stderr), re.findall(r'freeze_end:\s*([\d.]+)', r.stderr)
        if len(starts) > len(ends):
            end = length if length is not None else (probe_video(path) or (0, 0, 0))[2]
            total += max(0.0, end - float(starts[-1]))
        return total
    except Exception:  # noqa: BLE001
        return None


def frozen_video_warnings(item, probe=None, frozen=None):
    """チケットの動画の半分以上が、画面の動かないまま (読み込み中のスケルトン・白い画面) のときの注意 (止めない)。
    表やグラフが出る前に撮った動画を付けると、本人が見ても動きを確認できない。probe・frozen を渡さないときは ffprobe・ffmpeg を使い、
    入っていなければ見ない"""
    probe = probe or (probe_video if tool_found('ffprobe') else None)
    frozen = frozen or (frozen_seconds if tool_found('ffmpeg') else None)
    if not probe or not frozen:
        return []
    out = []
    for v in item_videos(item):
        info = probe(v) if os.path.isfile(v) else None
        if not info or info[2] < 4:
            continue
        sec = frozen(v)
        if sec and sec / info[2] >= 0.5:
            out.append(f'{os.path.basename(v)} は {info[2]:.0f} 秒のうち {sec:.0f} 秒、画面が動いていない。読み込み中のスケルトンや白い画面のまま撮っていないか、'
                       '表やグラフが出てから撮り直す')
    return out


def video_remake_command():
    """再生できない動画を h264 / yuv420p の mp4 に作り直すコマンドの例 (止める文に出す)。レイヤーの値 video_remake_command で替える。
    既定は入っていれば使うプログラム ffmpeg の書き方"""
    return layers.value('video_remake_command') or 'ffmpeg -i <元> -c:v libx264 -pix_fmt yuv420p -movflags +faststart <出力>.mp4'


def video_playable_errors(item, probe=None, gif=None, level=None, failed=None):
    """一覧のチケットに付ける動画のチェック: 再生できる形か・GIF にできるか・同じ動画の 2 本付け・スマホの再生の部品が流せる level か・
    本人の画面で流せなかった記録のある動画を作り直さずに付けていないか。
    動画の型 (製品ごとの決まりなど) のチェックはレイヤーの側に置く。
    probe・gif・level を渡さないときは ffprobe・ffmpeg を使い、入っていなければ、その確認はしない。failed を渡さないときはダッシュボードの開けなかった記録を読む
    形式が正しく GIF にもできる動画でも、本人の画面で流せないことがある。ファイルを見るだけのチェックでは止められないので、画面から届いた失敗の記録も見る"""
    probe = probe or (probe_video if tool_found('ffprobe') else None)
    gif = gif or (gif_ok if tool_found('ffmpeg') else None)
    level = level or (probe_h264_level if tool_found('ffprobe') else None)
    failed = video_failures_now() if failed is None else failed
    errors = []
    vids = item_videos(item)
    stems = {}
    for v in vids:
        stems.setdefault(os.path.splitext(v)[0], []).append(v)
    for stem, same in stems.items():
        if len(same) > 1:
            errors.append(f'{VIDEO_CHECK_MARK}: 同じ動画を {len(same)} 本 ({", ".join(os.path.basename(x) for x in same)}) 付けている。mp4 (h264) の 1 本にする')
    for v in vids:
        if not os.path.isfile(v):
            errors.append(f'{VIDEO_CHECK_MARK}: 動画のファイルが無い: {v}')
            continue
        info = probe(v) if probe else None
        if probe and (not info or (info[0], info[1]) not in PLAYABLE_CODECS or info[2] <= 0):
            errors.append(f'{VIDEO_CHECK_MARK}: {os.path.basename(v)} は {machine.word("machine")} の{runtime.word("view")}で再生できる形でない ({info[0] if info else "読めない"}/{info[1] if info else "-"})。'
                          f'{video_remake_command()} で作り直す')
            continue
        if failed.get(v):
            r = failed[v]
            errors.append(f'{VIDEO_CHECK_MARK}: {os.path.basename(v)} は {r.get("at")} に本人の画面で流せなかった ({r.get("error") or "理由の記録なし"})。'
                          f'{video_remake_command()} で作り直し、短く・小さくしてから付ける')
            continue
        lv = level(v) if level else None
        if lv and lv > PHONE_H264_LEVEL_MAX:
            errors.append(f'{VIDEO_CHECK_MARK}: {os.path.basename(v)} は H.264 の level {lv / 10:g} で、スマホでは流せないことがある (上限 {PHONE_H264_LEVEL_MAX / 10:g})。'
                          f'{video_remake_command()} に -level 4.1 を足して作り直す')
            continue
        if gif and not gif(v):
            errors.append(f'{VIDEO_CHECK_MARK}: {os.path.basename(v)} を GIF (動画を流せない画面で出す形) にできない。長さ・大きさを見直して撮り直す')
    return errors


# 「本人が良しとした」と書くチケットは、引いた原文が本人の発言に実在し、同じ発言の留保 (けど・足りない・多すぎ) も本文に書いてあるときだけ出す
# (良い所だけを引くと、本人の評価の切り取りになる)
ENDORSE_MARK = '本人の評価の切り取り'

ENDORSE_CLAIM = re.compile(r'(本人|あなた)が(良しと|良いと言|いいと言|気に入|評価し)')


ENDORSE_CAVEAT = re.compile(r'[^。\n？?]*(けど|けれど|ただ|しかし|足りな|多すぎ|ダメ|だめ|微妙|気になる|違和感)[^。\n？?]*')


def owner_endorsement_errors(item, owner_notes):
    """「本人が良しとした」と書いたのに、本人の原文を引いていない"""
    text = ' '.join(str((item or {}).get(k) or '') for k in ('title', 'decide', 'why', 'checked', 'owner_basis'))
    if not ENDORSE_CLAIM.search(text):
        return []
    squash = lambda t: re.sub(r'\s+', '', str(t or ''))
    body = squash(text)
    quotes = [q for q in re.findall(r'「([^「」]{6,})」', text)]
    notes = [n for n in owner_notes or () if n]
    hit = next(((q, n) for q in quotes for n in notes if squash(q) in squash(n)), None)
    if not hit:
        return [f'{ENDORSE_MARK}: 「本人が良しとした」と書いたが、本人の発言にある原文 (6 字以上) を「」で引いていない。原文を引くか、良しとしたと書かない']
    def covered(seg):
        seg = squash(re.sub(r'^\s*(けど|けれど|ただ|しかし|でも)', '', seg))
        return any(seg[i:i + 10] in body for i in range(max(1, len(seg) - 9)))
    missing = [m.group(0).strip() for m in ENDORSE_CAVEAT.finditer(hit[1]) if not covered(m.group(0))]
    if missing:
        return [f'{ENDORSE_MARK}: 本人は同じ発言で「{missing[0][:60]}」とも言っている。良しとした所だけを引かず、この留保も本文に書いて、今の案が答えているかを書く'
                + layers.note('owner_endorsement_errors')]
    return []


# 「N 場面を頼んだ・流した・通った」と試した数を挙げるチケットは、場面の内容と結果を本人が開ける形で付ける。数だけでは十分かを決められない
# (数を挙げても開く先が無いと、読む人は内容を確認できない)
SCENARIO_LIST_MARK = '試した場面の内容が無い'

VERIFY_COUNT = re.compile(r'(\d+)\s*(通り|場面|パターン|ケース)[^。\n]{0,24}?(頼|流|試し|試す|確かめ|確認|通っ|通る|崩れ|失敗|落ち)')


def scenario_list_errors(item):
    """試した場面の数だけを書き、場面ごとの結果の表を開けるようにしていない"""
    text = ' '.join(str((item or {}).get(k) or '') for k in ('title', 'decide', 'why'))
    m = VERIFY_COUNT.search(text)
    if not m or any(isinstance(o, dict) and (o.get('path') or o.get('url')) for o in item.get('open') or []):
        return []
    return [f'{SCENARIO_LIST_MARK}: 「{m.group(0)}」と試した数だけがあり、どんな場面で何が起きたかを本人が開けない。'
            '場面ごとの依頼・結果・崩れ方の表を open (開く先) に付ける' + layers.note('scenario_list_errors')]


# 推測の言い方 (「無い見込みです」「〜と見ています」)。確認できることを推測のまま本人に出さない。
# 本番のデータを見るなど、確認してから本人に返す
SPECULATION = re.compile(r'見込み(です|だ|で[、。]|が)|と見ています|と見ている|はずです|おそらく|多分|かもしれません|と思われ|推測')


SPECULATION_MARK = '推測のまま'


def speculation_errors(item):
    """本文・確認したこと・返事に推測の言い方があり、確認した物 (evidence) が無ければ注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    if item.get('evidence'):
        return []
    for field in ('title', 'decide', 'why', 'checked', 'reply'):
        m = SPECULATION.search(str(item.get(field) or ''))
        if m:
            return [f"{SPECULATION_MARK}: {field} に「{m.group(0)}」がある。確認できることは確認して事実で書く (本番のデータ・画面を開く・ログを読む)。"
                    "確認した物は --evidence に書く。確認できないなら、確認できない理由と、誰がいつ確認するかを書き、その上で --evidence に理由の出所を書く"]
    return []


# 新しい話を持ち出す質問には、いつの誰の言葉から来た話かを冒頭に書く。作業の記録の古いタスクをそのままチケットにして出すと、出所が無く、
# 本人には文脈の無い話が急に出てきたように見える (出所は議事録などにあることが多い)。実装・PR より後の段階の質問は続いている話なので見ない
ORIGIN_MARK = '出どころが無い'


# 続いている話の段階。製品の流れの段階はレイヤーの値 continuing_stages_extra で足す
def origin_stages_skip():
    return (tuple(s for s in ('PR', '実装', 'テスト', '確認待ち', '連絡') if s in _coord_common.work_stages())
            + tuple(layers.value('continuing_stages_extra') or ()))


ORIGIN_DATE = re.compile(r'\d{1,2}/\d{1,2}|\d{1,2}月\d{1,2}日|今日|昨日|さっき')


def origin_source():
    return re.compile(r'あなた|本人|前回|さっき|先ほど|さん|様|社(?!員)|定例|会議|議事録|文字起こし|打ち合わせ|出どころ'
                      + ''.join('|' + re.escape(w) for w in layers.value('chat_words', ['チャット']))  # チャットの呼び名
                      + ''.join('|' + x for x in [layers.value('origin_sources')] if x))  # プロジェクトの会の名前・使っているサービスの名前・チャンネルの書き方


def answering():
    """説明が本人の言葉への答えから始まるか (頭の見出しの行は飛ばす) を見分ける形"""
    return re.compile(r'^\s*(' + re.escape(layers.heading_mark()) + r'[^\n]*\n)?\s*(あなた|本人)の\s*(\d{1,2}/\d{1,2}\s*)?「')


ORIGIN_OVERRIDE = re.compile(r'出どころは当たらない\s*[:：]')


# 出所の書き方 (止める文と、タスクを担当へ渡す文 coord_movers.hand_text で同じ形を使う)
ORIGIN_HEAD = '「<日付> の <誰・どこ>「<原文>」から。今出す理由: …」'


def origin_missing_errors(item):
    """新しい話を持ち出す質問で、説明の冒頭 400 字に、いつ (日付) と誰・どこ (本人・お客さま・会議・チャットなど) の出所が無ければ注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    if item.get('kind') != 'question' or item.get('work_stage') in origin_stages_skip() or ORIGIN_OVERRIDE.search(_coord_common.override_text(item)):
        return []
    why = str(item.get('why') or '')
    body = re.sub(r'^\s*' + re.escape(layers.heading_mark()) + r'[^\n]*\n', '', why)  # 頭の「決めること:」の見出しの行は出所に数えない
    if answering().search(why) or answering().search(body):
        return []
    head = body[:400]
    if ORIGIN_DATE.search(head) or origin_source().search(head):
        return []
    missing = ['いつ (日付)', f'誰・どこの言葉か (あなた・お客さま・会議・{_coord_common.chat_name()}・前回のチケットなど)']
    return [f'{ORIGIN_MARK}: 新しい話を持ち出す質問の説明の冒頭に、{"・".join(missing)} が無い。本人には文脈の無い話が急に出てきたように見える。'
            f"冒頭に{ORIGIN_HEAD}を書く{layers.note('origin_missing_errors')}。"
            '続いている話で当たらないなら、確認したこと (checked) に「出どころは当たらない: <理由>」と 1 行書けば通る (reader_reply の欄へ移り本人には出ない)']


def origin_unknown_errors(item, state):
    """カードの頭の「どこから来たか」が「記録が無い」になるチケットを挙げる。元の言葉か見つけた経緯が、本文の頭か作業の記録にあれば通る。
    書き方の形は日本語だけなので、止めるかはレイヤーの CHECK_LEVELS で決める (コアでは注意)"""
    import coord_origin as o
    try:
        rec = o.Records(state, o.read_words(), _coord_common.read_json(o.DECISIONS, []), _coord_common.read_json(o.REQUESTS, {}), o.window_key())
        if rec.origin(item):
            return []
    except Exception as e:  # noqa: BLE001  記録が読めない時は止めない
        print(f'出所を引けなかった ({type(e).__name__}: {str(e)[:120]})', file=sys.stderr)
        return []
    return [f'カードの頭に「{o.NONE}」と出る。本文の頭に、元の言葉か見つけた経緯を {ORIGIN_HEAD} の形で書く '
            '(本人の言葉なら「あなたの M/D HH:MM の「<原文>」から。今出す理由: …」、AI が見つけた物なら「M/D の担当の調査で見つけた <何> から。今出す理由: …」。'
            '「から。今出す理由」までをこの字のまま続ける)']


# 挙動を決めさせる質問には動画を付ける (ほかの選択肢も含めて)。動画が無いと、読む人はどう動くかが分からず選べない
BEHAVIOR_CHOICE = re.compile(r'挙動|動き|動かし|押したとき|押すと|アニメ|跳ね|操作の流れ|遷移')


VIDEO_PATH = re.compile(r'\.(mp4|webm|mov|gif)(\?|#|$)', re.I)


NO_VIDEO_MARK = '挙動の動画が無い'

# 選択肢や本文が、チケットの外にある動画 (PR の本文の操作動画など) を見させる言い方。チケットに動画も PR のリンクも無いと、
# 本人が PR を探しに行くことになる
VIDEO_ELSEWHERE = re.compile(r'動画を[^。\n]{0,8}見て|(操作)?動画は\s*(PR|本文)|PR (の本文)?の(操作)?動画')


def item_has_video(item):
    """開く先・図・選択肢に動画 (mp4/webm/mov/gif) があるか、手順を追った図 (flows) があるか"""
    media = [str(x.get('path') or x.get('url') or '') for x in (item.get('open') or []) + (item.get('images') or []) if isinstance(x, dict)]
    media += [str(o.get('video') or '') for o in item.get('options') or [] if isinstance(o, dict)]
    return bool(item.get('flows')) or any(VIDEO_PATH.search(m) for m in media)


def video_told(item):
    """動画を見させる言い方を探す文 (説明・確認したこと・決めること・選択肢)"""
    return ' '.join([str(item.get(k) or '') for k in ('why', 'checked', 'decide')] +
                    [f"{o.get('label') or ''} {o.get('description') or ''}" for o in item.get('options') or [] if isinstance(o, dict)])


def no_video_message():
    """挙動の質問に動画が無いときの文 (レイヤーが足す同じ種類のチェックも使う)"""
    return (f"{NO_VIDEO_MARK}: 挙動を決めさせる質問に動画が無い。案ごとに操作を録った動画 ({layers.value('demo_recorder') or '画面の録画'} など、案の番号と名前つき) を open か images に付ける"
            "か、操作の順に撮った図を flows に並べる" + layers.note('behavior_without_video_errors'))


def behavior_without_video_errors(item):
    """題か決めることが挙動の質問で、開く先・図に動画 (mp4/webm/mov/gif) も、手順を追った図 (flows) も無ければ注意を返す。
    選択肢・本文・確認したことが動画を見させているのに、チケットに動画が無いときも注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    if item.get('kind') != 'question' or item_has_video(item):
        return []
    told = video_told(item)
    if VIDEO_ELSEWHERE.search(told):
        return [f"{NO_VIDEO_MARK}: 「{VIDEO_ELSEWHERE.search(told).group(0)}」と動画を見させているのに、チケットに動画が無い。"
                "その動画 (PR の本文の操作動画なら mp4 を落として) を open に付け、チケットの中で見られるようにする"]
    if not BEHAVIOR_CHOICE.search(f"{item.get('title') or ''} {item.get('decide') or ''}"):
        return []
    return [no_video_message()]


# 本人に聞く理由と確認したことを欄ごと外して出すのを止める。「-」などの埋め草を止めると、欄ごと外して出す道ができる
# (欄が無いと、読む人はなぜ聞かれたか・何を確認したかが分からない)。一覧のチケットは全部 todo publish を通る
def missing_basis_errors(item):
    # 書き方 (下書きの引数 --why-owner・--checked か、--item-file の JSON の一番外のキー) も添える。JSON の中の別の場所に書いて落ちる往復があった
    return [f"{k} の欄が無い ({label})。下書きの引数 --{k.replace('_', '-')} か、--item-file の JSON の一番外のキー \"{k}\" に書く。"
            "書けないなら、なぜ書けないかを書く" for k, label in (('why_owner', '本人に聞く理由'), ('checked', '確認したこと'))
            if not str(item.get(k) or '').strip()]


# 本人の言葉が指す範囲を広げない・ずらさない (一部の話を画面全体に広げる・本人自身への答えをお客さま向けの仕様にコピーする・場面を落とす)。
# 本人の言葉を引いた設計・実装・PR のチケットで、変えないものを書かないと、読む人は範囲が広がっていないかを確認できない。
# 確認する作業の段階はレイヤーの値 scope_stages で替えられる (作業の段階の名前 WORK_STAGES を替えたとき)
def scope_stages():
    return tuple(layers.value('scope_stages') or ('設計', '実装', 'PR', 'モック'))


OWNER_QUOTE = re.compile(r'(本人|あなた)[^。\n]{0,10}「')


UNCHANGED_LINE = re.compile(r'変えない(もの|所|こと)\s*[:：]')


SCOPE_MARK = '変えないものが無い'


def unchanged_scope_errors(item):
    """本人の言葉を引いて設計・実装・PR に進めるチケットで、本文に「変えないもの:」の行が無ければ注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    if item.get('work_stage') not in scope_stages():
        return []
    text = ' '.join(str(item.get(k) or '') for k in ('why', 'decide', 'owner_basis'))
    if not (item.get('owner_basis') or OWNER_QUOTE.search(text)):
        return []
    if UNCHANGED_LINE.search(text):
        return []
    return [f"{SCOPE_MARK}: 本人の言葉を引いて{item.get('work_stage')}に進めるチケットに「変えないもの: …」の行が無い。本人の言葉が指す範囲 ("
            f"{layers.value('scope_parts', 'どの画面・画面のどの部分・誰のための話か')}) を原文で確認、"
            "その外で今のまま残すものを 1 行で書く" + layers.note('unchanged_scope_errors')]


# 本人がダッシュボードを見る幅 (レイヤーの値 owner_view_px: 見る幅の範囲 min〜max・カードの中で図が縮む幅 card・
# 確認に開く幅 check・確認を求める図の幅 wide)。幅の広い図はカードの中で縮んで字が読めなくなる。
# 等倍か 2 倍の撮影かは図からは分からないので、広い図には「本人の幅で開いて読めた」の確認を求める。
# 本人の見る幅が書かれていなければ、この確認はしない。どれも使う時に読む
def owner_view_px():
    return layers.value('owner_view_px') or {}


def owner_width_checked():
    """確認したこと (checked) に書いた、本人の見る幅 (min〜max) の「<幅>px」"""
    v = owner_view_px()
    return re.compile(r'(?<!\d)(' + '|'.join(str(n) for n in range(v.get('min') or 0, (v.get('max') or -1) + 1))
                      + r')\s*px' if v.get('min') and v.get('max') else r'(?!x)x')


def owner_check_width():
    """本人の見る幅で読めるかを言う語 (「<幅>px」)。幅が書かれていなければ「本人の見る幅」"""
    v = owner_view_px()
    return f"{v['check']}px" if v.get('check') else '本人の見る幅'


WIDE_IMAGE_MARK = '広い図の確認が無い'


def image_px(path):
    """PNG・JPEG の (幅, 高さ)。読めなければ None"""
    try:
        with open(path, 'rb') as f:
            head = f.read(26)
            if head[:8] == b'\x89PNG\r\n\x1a\n':
                return int.from_bytes(head[16: 20], 'big'), int.from_bytes(head[20: 24], 'big')
            if head[:2] != b'\xff\xd8':
                return None
            f.seek(2)
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    return None
                length = int.from_bytes(f.read(2), 'big')
                if marker[1] in (0xC0, 0xC1, 0xC2):
                    f.read(1)
                    h, w = int.from_bytes(f.read(2), 'big'), int.from_bytes(f.read(2), 'big')
                    return w, h
                f.seek(length - 2, 1)
    except OSError:
        return None


def wide_images_unchecked_errors(item):
    """幅 (owner_view_px の wide) を超える図があるのに、確認したこと (checked) に本人の幅 (owner_view_px の min〜max) で開いて見た記述が無ければ注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    view = owner_view_px()
    wide_px = view.get('wide')
    wide = []
    for im in item.get('images') or []:
        path = im.get('path') if isinstance(im, dict) else im
        size = image_px(str(path or ''))
        if wide_px and size and size[0] > wide_px:
            wide.append(f'{os.path.basename(str(path))} ({size[0]}px)')
    if not wide or owner_width_checked().search(str(item.get('checked') or '')):
        return []
    card = f"幅約 {view['card']}px " if view.get('card') else '狭い幅'
    return [f'{WIDE_IMAGE_MARK}: 幅 {wide_px}px を超える図 {len(wide)} 枚 ({", ".join(wide[:3])}) は、本人の見るダッシュボード ({runtime.word("dashboard_pane")}) では{card}に縮む。'
            f'ダッシュボードを {owner_check_width()} で開いて字が読めるかを確認、確認したこと (checked) に「{owner_check_width()} で開いて読めた」のように幅を書く。読めなければ図を切り分けるか、本人の幅で撮り直す'
            + layers.note('wide_images_unchecked_errors')]


# 一覧に出す前に、チケットの文を 1 回読ませて、日本語として成り立たない文と、説明の無い社外のサービス名・略語・ジャーゴンを止める。
# 正規表現では拾えない。窓口の config.json の reading_check が true のときだけ動く
READING_MARK = '読みの指摘'

READING_OVERRIDE = re.compile(r'読みの指摘は当たらない\s*[:：]\s*\S')


READING_MODEL = 'standard'

READING_TIMEOUT_S = 90

# 読ませる種類と例は、レイヤーの値 reading_problems で替えられる (持ち主が差し戻した実例に替えるなど。無ければ一般の 5 種類)
READING_PROBLEMS = """次の 5 種類だけを探し、はっきり当たるものだけを最大 3 件、JSON で返す。当たらなければ {"problems": []}。
1. 日本語として文が成り立っていない・誤字で意味が通らない
2. 上の一覧に無く、説明も無い内輪の呼び名・内部の番号 (社外の製品名・カタカナ語・英語の用語は当てない。本人はエンジニアで、名前で読む)
3. 何を数えたか・どこの数かが、本文のどこにも書いていない数 (例: 「先月 42 あった」とだけあり、何が 42 なのか書いていない)
4. 本人が決めるのに要る結論を、本文が言い切っていない。条件や事実を並べただけで、だからどうなのかが無い
5. 技術の用語や識別子を、開発で使わない日本語に訳した造語。用語や識別子のまま書けば足りる
言い回しの好み・長さ・抽象度・内容の良し悪しは指摘しない。
形: {"problems": [{"quote": "<チケットの文からそのまま引いた語句>", "why": "<なぜ読めないか 40 字以内>"}]}

チケット:
"""


# 題は、書いた担当・窓口の題を使わず、題を見せずに本文を読ませた AI に 3 つの欄で書かせ、つなぐ (中身を知っている人には、題に抜けている物が見えない)
TITLE_MAX = 70
TITLE_RULES = """はじめに、このチケットの題になる 3 つの欄を書き、"title" に入れる。題は「<place>: <now>。<ask>」の形につなぐ。
題を見る人は、この件の経緯も、担当が何をしていたかも知らない。スマホの一覧で題だけを見る。本文には担当しか知らない言い方が混ざっているので、そのまま運ばない。
- place: その話が起きている画面・機能・資料・場所の名前。見る人が自分で開ける物の名前で、15 字まで。下に「場所の名前」の並びがあれば、その中から 1 つをそのまま選ぶ (括弧の中は当たる話の例で、題には括弧の前だけを書く)。どれにも当たらない時だけ、新しい名前を書く
- now: 今、だれが何をすると、何が起きて困るか (作る話なら、何ができるようになるか)。この件を知らない人に口で話すように、ふだんの言葉で 1 文、35 字まで。入り切らなければ、仕組み・直し方・条件・数を捨てて、起きることを残す。助詞を省いて詰め込まない
- ask: 何を決めてほしいか・してほしいか。「決めること」と同じ向きで、20 字まで。「〜してよいか」「〜するか」「〜してほしい」のどれかで終える。「直し」は「修正」と書く
書いた後、初めて見る人として読み直す。「それは何?」「どれのこと?」「だれが?」と聞かれる語句 (「この」「今までどおり」「残り」、担当が付けた呼び名、内部の処理・スクリプト・クラスの名前、PR の番号、何の数か無い数) があれば、起きることか、画面に出ている名前に書き直す。
本人 (題を見る人) の言葉が本文に引いてあれば、その語を変えずに使う。似た語にも替えない。本文に無いことを足さない。
次に、本文の読めない所を "problems" に入れる。題は見なくてよい。

"""
READING_SHAPE = """

返す形 (JSON だけ): {"title": {"place": "", "now": "", "ask": ""}, "problems": [{"quote": "", "why": ""}]}"""
# 題の外を指す言葉。名前の前の「この」は外せば読めるので外す (「その日の」の「その」は題の中を指すので残す)。ほかが残る題は使わない
TITLE_THIS = re.compile(r'(?<![ぁ-ん])この(?=[一-龠ァ-ヶA-Za-z「])')
TITLE_POINTS = re.compile(r'このまま|今まで(?:どおり|通り)')


# 本人が誰か (値 reading_owner_role)・本人が知っている語 (値 owner_context_and_words)・
# 識別子の例 (値 reading_identifier_examples) はレイヤーの値で替えられる
def reading_prompt():
    return (f"""次は、{layers.value('reading_owner_role') or '本人 (仕事の持ち主)'} に判断を頼むチケットの文。""" + layers.value_texts('owner_context_and_words')
            + f"""テーブル・カラム・ファイル・関数・環境変数の名前 ({layers.value('reading_identifier_examples') or 'users・created_at'} など)、開発の一般の用語 (スキーマ・migration・ミドルウェア・ロック・ログなど)。\n""" + TITLE_RULES
            + ''.join(f"場所の名前: {'・'.join(x)}\n\n" for x in [layers.value('title_places')] if x)
            + (layers.value('reading_problems') or READING_PROBLEMS))


def item_reading_text(item):
    parts = [f"決めること: {item.get('decide') or ''}", f"説明: {item.get('why') or ''}"]
    for o in item.get('options') or []:
        if isinstance(o, dict):
            parts.append(f"選択肢: {o.get('label') or ''} — {o.get('description') or ''}")
    return '\n'.join(parts)


def run_reading(prompt, model=None, timeout=None):
    """LLM に 1 回読ませる (設定・外のプログラムは読み込まない)"""
    return agent.ask(prompt, model or READING_MODEL, timeout or READING_TIMEOUT_S)


def owner_title(item):
    """本人が言葉を指定した題か。欄 title_said の「answers[<番号>]: <原文>」か「w-<id>: <原文>」が本人の記録にあり、その言葉が題に入っていれば真"""
    m = re.match(r'(answers\[(\d+)\]|w-\w+)\s*[:：]\s*(\S.{3,})$', str(item.get('title_said') or '').strip())
    if not m:
        return False
    if m.group(2):
        rows = _coord_common.read_json(_coord_common.ANSWERS, [])
        said = rows[int(m.group(2))].get('note') if int(m.group(2)) < len(rows) else ''
    else:
        words = _coord_common.read_jsonl(os.path.join(_coord_common.DASH, 'owner-words.jsonl'))
        said = next((w.get('text') for w in words if w.get('id') == m.group(1)), '')
    return m.group(3) in str(said or '') and m.group(3) in str(item.get('title') or '')


def put_title(item, parts):
    """本文を読んだ AI の 3 つの欄 (place・now・ask) をつないで題にする。欄が欠けた題・形が崩れた題は使わず、前の題を残す。
    本人が言葉を指定した題 (owner_title) は替えない"""
    if owner_title(item):
        return
    if item.get('title_said'):
        print('注意: title_said の言葉が、本人の記録か今の題に見つからない。題は本文から書く (形: answers[<番号>]: <原文>)', file=sys.stderr)
    place, now, ask = (re.sub(r'\s+', ' ', str(parts.get(k) or '')).strip(' 。:：') for k in ('place', 'now', 'ask')) if isinstance(parts, dict) else ('',) * 3
    title = TITLE_THIS.sub('', f'{place}: {now}。{ask}')
    if not (place and now and ask) or title == item.get('title'):
        return
    bad = [f'{len(title)} 字ある'] if len(title) > TITLE_MAX else []
    bad += [f'「{m.group(0)}」がある' for m in [TITLE_POINTS.search(title)] if m] + _coord_common.written_text_errors(title)
    if bad:
        print(f"注意: 本文から書いた題「{title}」は使わなかった ({bad[0][:80]})。前の題のまま: 「{item.get('title')}」", file=sys.stderr)
        return
    print(f"題を、本文だけから書いた物に替えた: 「{title}」 (前: 「{item.get('title')}」)。違うなら、題でなく本文を直す", file=sys.stderr)
    item['title'] = title


def reading_errors(item, enabled=False, run=None):
    """チケットの文を 1 回読ませ、題を本文から書いた物に替え (put_title)、読めない所を返す。注意の文のリスト (止めるかはチェックの名前で coord_findings が決める)。読ませられなかったときは何も返さない。
    run は呼ぶ時点で引く (既定の引数に関数を置くと、テストで run_reading を差し替えても本物のモデルを呼ぶ)"""
    if not enabled:
        return []
    run = run or _coord_common.run_reading
    text = item_reading_text(item)
    try:
        raw = re.sub(r'^```(?:json)?|```$', '', str(run(reading_prompt() + text + READING_SHAPE)).strip()).strip()
        got = json.loads(raw)
        problems = got.get('problems') or []
    except Exception:  # noqa: BLE001  読ませられなくても一覧に出すのは止めない
        return []
    put_title(item, got.get('title'))
    if READING_OVERRIDE.search(_coord_common.override_text(item)):
        return []
    hits = [p for p in problems if isinstance(p, dict) and str(p.get('quote') or '').strip() and str(p.get('quote')).strip() in text][:3]
    if not hits:
        return []
    lines = ' / '.join(f"「{p['quote']}」({str(p.get('why') or '')[:40]})" for p in hits)
    # 言い換えの例は、持ち主の差し戻しの実例 (値 reading_rename_example) と、製品の識別子 (値 reading_identifier_examples の先頭) と
    # それを訳した造語 (値 reading_identifier_mistranslation) があればそれを使う
    rename = layers.value('reading_rename_example') or '製品の名前は残し「Shelfy (棚を数えるアプリ)」のように'
    ident = str(layers.value('reading_identifier_examples') or 'created_at').split('・')[0]
    wrong = layers.value('reading_identifier_mistranslation') or '作成時刻の欄'
    return [f'{READING_MARK}: 本人が読めない所がある: {lines}。文が成り立たない所と数は直す。名前・カタカナ語・英語の用語は置き換えず、そのまま残して、初めて出る所に何かを括弧で短く添える '
            f'({rename})。技術の用語・識別子は訳さず、そのまま書く (「{wrong}」→「{ident}」)。当たらないなら、確認したこと (checked) に「読みの指摘は当たらない: <理由>」と書けば通る'
            + layers.note('reading_errors')]


# 窓口が本人の言葉を担当へ渡すとき、補足が原文の意味から外れていたら送る前に止める。担当は補足のとおりに動くので、外れはそのまま作業の外れになる
# (本人がひと続きで言った話を補足が別の作業の後に回す・意味を逆に取る・語を別の意味の語に言い換える)。
# 割り (ひと続きの話を別々にした) は読み落としやすいので、強いモデルで読む (読む時間は長くなる)
NOTE_CHECK_MARK = '補足の外れ'

NOTE_CHECK_MODEL = 'strong'


# 読ませる文。プロジェクトの決まり (note_check_house_rules) は使うときに読む (note_check_prompt)
# 本人が誰か (値 note_check_owner_role)・ひと続きの話の言い方の例 (値 note_check_together_words)・置き換えの例 (値 note_check_replace_example) は
# レイヤーの値で替えられる
def note_check_prompt_head():
    return f"""次は、{layers.value('note_check_owner_role') or '本人 (仕事の持ち主)'} の言葉の原文と、それを担当の AI へ渡すときに窓口の AI が添えた補足。担当は補足に書かれたとおりに動く。

手順:
1. 原文だけを読み、本人の意図を 1〜2 文で書く。「本人が答えたチケットに書いてあったこと」の欄があれば、本人はその選択肢の説明を読んで選んだので、説明に書いてある作業・順番・範囲も本人の意図に含める (説明どおりの補足は足しではない)。何が主な話か、何を何より先にしたいか、何と何をひと続きの話として言っているか ({layers.value('note_check_together_words') or '「まとめて」「続けて」「〜の前に」'})、何を止める・出さないと言っているか、本人が投げた質問は何か。
2. 補足を読み、担当が補足どおりに動いたら、1 の意図と違う動きになる所を挙げる。種類:
   - 逆: 意味を反対にした
   - 割り: 本人がひと続き・前後の関係で言ったものを、別々の作業や逆の順番にした
   - 足し: 原文に無い作業・優先・範囲を、本人の意図として書いた
   - 落とし: 本人の質問・求め・止める指示を拾っていない
   - 置き換え: 原文の語を別の意味の語に言い換えた (例: {layers.value('note_check_replace_example') or '「読みにくい」を「長い」に'})
   - 向き先: 不満や指示の相手を取り違えた
   担当の動きが変わらない違い (言い回し・要約・細部・自然な手順の補い・事実の確認の追加) は挙げない。
"""
NOTE_CHECK_PROMPT_TAIL = """
JSON だけを返す: {"owner_intent":"1 の文","problems":[{"kind":"逆|割り|足し|落とし|置き換え|向き先","note_quote":"補足からそのまま抜いた 10〜60 字 (落としなら空)","owner_quote":"原文からそのまま抜いた所","why":"担当の動きがどう変わるか 60 字まで"}]}。外れが無ければ problems は []"""


def note_check_prompt():
    """補足の外れを読ませる文。レイヤーの値 note_check_house_rules があれば、その決まりに沿った補いを挙げないと足す
    (決まりの持ち主の呼び名は値 note_check_house_name。既定「このプロジェクト」)"""
    rules = layers.value('note_check_house_rules')
    house = layers.value('note_check_house_name') or 'このプロジェクト'
    return note_check_prompt_head() + (f"   {house}の決まりに沿った補いも挙げない: {rules}。\n" if rules else '') + NOTE_CHECK_PROMPT_TAIL


@coord_trials.judged  # LLM を呼ぶ判定。試しの間は時間とトークンを残す
def note_fidelity_errors(owner_text, note, added='', enabled=False, run=None):
    """補足 (と窓口が足した作業) が本人の原文から外れている所を返す。止める理由のリスト。読ませられなかったときは止めない。
    抜いた文が補足 (落としなら原文) に本当に無いものは数えない (判定役の思い違いで止めない)"""
    body = '\n'.join(x for x in (str(note or '').strip(), str(added or '').strip()) if x)
    if not enabled or not body or not str(owner_text or '').strip():
        return []
    run = run or (lambda prompt: _coord_common.run_reading(prompt, NOTE_CHECK_MODEL))
    try:
        raw = str(run(f"{note_check_prompt()}\n\n【本人の言葉 (原文)】\n{owner_text.strip()}\n\n【窓口の補足】\n{body}")).strip()
        raw = re.sub(r'^```(?:json)?|```$', '', raw).strip()
        data = json.loads(raw)
    except Exception:  # noqa: BLE001  読ませられなくても送るのは止めない
        return []
    hits = []
    for p in data.get('problems') or []:
        if not isinstance(p, dict):
            continue
        nq, oq = str(p.get('note_quote') or '').strip(), str(p.get('owner_quote') or '').strip()
        if nq and _coord_common._squash(nq) in _coord_common._squash(body):
            hits.append(p)
        elif not nq and p.get('kind') == '落とし' and oq and _coord_common._squash(oq) in _coord_common._squash(owner_text):
            hits.append(p)
    if not hits:
        return []
    lines = ' / '.join(f"[{p.get('kind')}] 補足「{p.get('note_quote') or '(無し)'}」 原文「{str(p.get('owner_quote') or '')[:60]}」: {str(p.get('why') or '')[:70]}"
                       for p in hits[:3])
    return [f"{NOTE_CHECK_MARK}: 補足が本人の原文から外れている所がある。{lines}。"
            f"判定役が読んだ本人の意図: {str(data.get('owner_intent') or '')[:200]}。"
            '原文を読み直して補足を直す。当たらないなら --note-checked "<当たらない理由>" を付ければ送れる' + layers.note('note_fidelity_errors')]


# 人に送る文 (本人が相手に貼る・送る文) は、出す前に (1) 相手とのやりとりを原文で読んだ範囲 (2) 文の中の事実ごとの出典の表
# (3) 経緯を知らない item_reader が表と文を突き合わせた結果 が無いと一覧に出さない。文か表が変わったら突き合わせ直し、2 版目からは
# 説明の 1 行目に前の版のどこが誤りだったかを書かせる
# (推測を事実として書き、相手とのやりとりの原文を読まずに作ると、版ごとに相手の状態の読みが変わり、場当たり的な文になる)
OUTGOING_MARK = '人に送る文の裏付けが無い'

FACT_CERTAINTY = ('確か', '推測', '未確認')


def revision_head(why):
    """説明の 1 行目が「前の案の誤り:」か「前の案からは言い回しだけ:」か。todo publish が頭に足す「決めること」の見出しの行と空行は飛ばす。前に「前の版の…」と書いた下書きも受ける
    (1 行目に書いても、出すときに見出しの行が足されて下がる)"""
    mark = re.escape(layers.heading_mark())
    lines = [ln for ln in str(why or '').splitlines() if ln.strip() and not re.match(r'^\s*' + mark + r'\s*決めること', ln)]
    return bool(lines) and bool(re.search(r'^\s*(' + mark + r'\s*)?(前の[案版]の誤り|前の[案版]からは言い回しだけ)\s*[:：]\s*\S', lines[0]))


def facts_table_rows(text):
    """Markdown の表から (事実, 出典, 確かさ) の行。見出しに 3 つの列が無ければ None"""
    lines = [ln.strip() for ln in str(text or '').splitlines() if ln.strip().startswith('|')]
    if not lines:
        return None
    cells = lambda ln: [c.strip() for c in ln.strip('|').split('|')]  # noqa: E731
    head = cells(lines[0])
    idx = [next((i for i, c in enumerate(head) if name in c), None) for name in ('事実', '出典', '確かさ')]
    if None in idx:
        return None
    rows = []
    for ln in lines[1:]:
        c = cells(ln)
        if all(re.fullmatch(r':?-{2,}:?', x or '-') for x in c):
            continue
        rows.append(tuple(c[i] if i < len(c) else '' for i in idx))
    return rows


def outgoing_text_errors(item):
    """人に送る文のチケットに、読んだ範囲・事実の表・今の文と表での突き合わせ (食い違い無し)・2 回目の案からの前の案の誤りが無ければ注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    if not _coord_common.is_outgoing(item):
        return []
    lack = []
    reads = item.get('sources_read')
    if not isinstance(reads, list) or not reads or not all(isinstance(r, dict) and str(r.get('where') or '').strip() and str(r.get('range') or '').strip() for r in reads):
        lack.append(f'(1) 相手とのやりとりを原文で読んだ範囲: sources_read に [{{"where": "<{_coord_common.chat_name()} のチャンネル・メールの件名・議事録>", "range": "<{layers.value("outgoing_range_example") or "読んだ期間の始まり〜終わり"} の全件 など>"}}]')
    table = _coord_common._read(item.get('facts_table'))
    rows = facts_table_rows(table) if table is not None else None
    if table is None:
        lack.append('(2) 事実の表: facts_table に、文の中の事実ごとの | 事実 | 出典 | 確かさ | の表のファイル (絶対パス)')
    elif not rows:
        lack.append('(2) 事実の表に | 事実 | 出典 | 確かさ | の見出しと 1 行以上が要る')
    else:
        bad = [r[0][:20] for r in rows if not r[1].strip() or r[2].strip() not in FACT_CERTAINTY]
        if bad:
            lack.append(f"(2) 事実の表で出典が空か、確かさが {'・'.join(FACT_CERTAINTY)} でない行: {', '.join(bad[:3])}")
    text = _coord_common.outgoing_text(item)
    if not text:
        lack.append('文のファイル: acts に {"kind": "copy", "path": "<文のファイルの絶対パス>"} が要る')
    result = _coord_common.read_json(item.get('cross_check'), None) if item.get('cross_check') else None
    if text and table is not None:
        if not isinstance(result, dict):
            lack.append('(3) 経緯を知らない item_reader の突き合わせ: coord-checkpoint crosscheck <名前> (窓口のチケットなら coord.py outgoing crosscheck <id>) を流す')
        elif result.get('hash') != _coord_common.outgoing_hash(text, table):
            lack.append('(3) 文か事実の表が、突き合わせた後に変わった。crosscheck を流し直す')
        elif result.get('mismatches'):
            got = ' / '.join(f"[{m.get('kind')}]「{str(m.get('quote'))[:40]}」({str(m.get('why') or '')[:40]})" for m in result['mismatches'][:3])
            lack.append(f"(3) 突き合わせで食い違いが {len(result['mismatches'])} 件: {got}。原文を読み直して表か文を直し、crosscheck を流し直す")
    # 本人に見せた版 (shown) と今の文が違うときだけ、前の版の誤りを書かせる。出す前の修正の繰り返し (突き合わせ直し) は数えない
    shown = [h for h in (result.get('shown') or []) if h != result.get('hash')] if isinstance(result, dict) else []
    if shown and not revision_head(item.get('why')):
        lack.append('前の案がある: 説明 (why) の 1 行目を「前の案の誤り: <前の案のどこが・何を読み違えていたか>」にする。言い回しだけの直しなら「前の案からは言い回しだけ: <何を>」')
    if not lack:
        return []
    return [f'{OUTGOING_MARK}: 人に送る文は、相手とのやりとりを原文で読み、事実ごとに出典を付け、経緯を知らない item_reader に突き合わせてから出す。足りないもの: '
            + ' / '.join(lack) + '。人に送る文でなければ、確認したこと (checked) に「人に送る文ではない: <理由>」と書けば通る' + layers.note('outgoing_text_errors')]


# 本人に「貼ってほしい」と頼むチケットは、本人が直近に答えの欄へ貼ったものが無いかを先に読む
# (本人がもう貼ったものを、もう一度貼らせない)
STALLED_DECIDER_MARK = '止まった件を、前の結論を探さずに本人へ出している'


def stalled_decider_errors(item):
    """止まった件 (id が stalled- か作業の記録の担当の質問) を本人に出す前に、本人のその後の結論を探した範囲 (searched) を求める。注意 (止めない)。
    止まった件は、本人がもう結論を出していることが多い。
    選択肢に会議か人に回す道を求めると、本人の判断を先へ送るだけの後回しの選択肢になる。回す道は求めない。
    誰が決める話かも判定しない (決める人を外から正しく見分けられるとは限らない)"""
    # 見分け方は、id の stalled- か、止まった件を掘り起こす担当 (config かレイヤーの値の ledger_steward) の質問。config の route が live のとき (担当の下書きを窓口のスクリプトが自動で一覧に出すとき) id は下書きのファイル名から作るので名前だけに頼らない
    # 名前は窓口の config の ledger_steward を先に読み (coord.py・sync_notices と同じ)、無ければレイヤーの値
    try:
        steward = (_coord_common.load_config() or {}).get('ledger_steward')
    except (OSError, ValueError):
        steward = None
    steward = steward or layers.value('ledger_steward')
    stalled = str(item.get('id') or '').startswith('stalled-') or bool(steward and (item.get('child') or item.get('task')) == steward)
    if not stalled or item.get('kind', 'question') != 'question':
        return []
    if len(str(item.get('searched') or '').strip()) < 10:
        return [f'{STALLED_DECIDER_MARK}: searched に、本人のその後の結論を探した範囲 (決定の記録・本人の答え・本人の言葉・' + _coord_common.chat_name() + '・PR の期間) を書く。'
                '結論が見つかったら聞かずにそれで進める']
    return []


# localhost の画面の URL (localhost・127.0.0.1) を本人に開かせるチケットは、本人が開く本人の画面で開いたことを確認してから出す
# (担当が自分の画面で開けても、本人の画面ではログインの状態が違って開けないことがある)
LOCAL_URL_MARK = 'ローカルの URL の確認が無い'

LOCAL_URL = re.compile(r'https?://(?:localhost|127\.0\.0\.1)(?::\d+)?/\S*')


def _runtime_pattern_or(key, default):
    """実行環境のアダプターの見分け方 key。アダプターが持たなければ一般の言い方 default"""
    p = runtime.pattern(key)
    return p if p != runtime.NEVER else default


def owner_view_checked():
    """本人の画面で開いた・押したと書く言い方 (実行環境のアダプターの pattern の owner_view_checked。無ければ一般の言い方)。使うときに読む"""
    return re.compile(_runtime_pattern_or('owner_view_checked', r'本人の\s*画面で(開|押)'))



def local_url_unchecked_errors(item):
    """本文・手順・選択肢・開く先にローカルの URL があるのに、本人の画面で開いた確認が checked に無ければ注意を返す (止めるかはチェックの名前で coord_findings が決める。ここでは止めない)"""
    text = json.dumps({k: item.get(k) for k in ('why', 'how', 'decide', 'options', 'open', 'steps')}, ensure_ascii=False)
    urls = sorted(set(m.group(0).split('\\n')[0].rstrip('",') for m in LOCAL_URL.finditer(text)))
    if not urls or owner_view_checked().search(str(item.get('checked') or '')):
        return []
    return [f"{LOCAL_URL_MARK}: localhost の画面の URL ({', '.join(urls[:2])}) を本人に開かせるのに、{runtime.word('owner_view')}で開いた確認が無い。"
            f"{runtime.cmd('handoff')} で{runtime.word('owner_view_short') or runtime.word('owner_view')}を用意し、出た {runtime.word('handoff_ok')} と見えたものを確認したこと (checked) に書く"
            + layers.note('local_url_unchecked_errors')]


# ---- 本人がコメントを返したチケットを一覧へ戻すとき ----
# 何を求めるか (本文の作り直し・コメントの引き方など) は持ち主の好みなので、レイヤーの登録 REMAKE_ERRORS が決める
REMAKE_MARK = '本人のコメントへの作り直しが無い'
REMAKE_ERRORS = ()


@finding
def remake_after_comment_errors(item, answers):
    """本人の最後のコメントの後に一覧へ戻すとき、レイヤーが求めるもの (答えたコメントの時刻は quoted_comment_at)"""
    c = _coord_common.latest_comment((item or {}).get('id'), answers)
    if not c or (item.get('quoted_comment_at') or '') >= str(c.get('at') or ''):
        return []
    return _run('REMAKE_ERRORS', item, c, next((i for i, a in enumerate(answers) if a is c), None))


def appended_rewrite_warnings(old_why, new_why, min_kept=0.6):
    """説明 (why) の書き直しが前の案への継ぎ足しになっているか。前の案の文 (「あなたの…に答えて」の頭書きを除く) の
    6 割以上がそのまま残り、新しい案のほうが長ければ注意を出す (止めない)。チケットは継ぎ足しでなく丸ごと作り直す"""
    lines = lambda t: [x.strip() for x in str(t or '').splitlines() if len(x.strip()) >= 12 and not x.strip().startswith('あなたの')]
    old, new = lines(old_why), str(new_why or '')
    if len(old) < 2 or len(new) <= len(str(old_why or '')):
        return []
    kept = [x for x in old if x in new]
    if len(kept) / len(old) < min_kept:
        return []
    return [f'説明の書き直しが前の案への継ぎ足しになっている (前の案の文 {len(old)} 行のうち {len(kept)} 行がそのまま残り、長くなった)。'
            '本人の質問に答えるなら、答えを先頭に置いて説明を一から書き直す' + layers.note('appended_rewrite_warnings')]


def steps_not_procedure_warnings(item):
    """手順 (steps) の欄に、手順でない一覧 (推定・要件・本人の言葉の引用) を入れていれば注意を出す (止めない)。
    steps はダッシュボードで「手順を見る」の畳みの中に出るので、本人に見せたい一覧 (記号つきの番号 (A1・B2 など) で並べた要件、本人の原文と推定など) が隠れる"""
    steps = [x for x in (item.get('steps') or []) if isinstance(x, dict)]
    if len(steps) < 3:
        return []
    coded = sum(bool(re.match(r'^\s*[A-Z][0-9]', str(x.get('title') or ''))) for x in steps)
    quoted = sum('本人' in str(x.get('detail') or '') and '「' in str(x.get('detail') or '') for x in steps)
    if max(coded, quoted) * 2 < len(steps):
        return []
    return ['手順の欄 (steps) に手順でない一覧が入っている。ダッシュボードでは「手順を見る」の畳みの中に出て、本人には見えない。'
            f'一覧は {owner_check_width()} で読める 1 枚の画像にして images の先頭に置き、steps から外す' + layers.note('steps_not_procedure_warnings')]


def handed_to_owner():
    """本人の画面に開いた・引き渡したと書く言い方 (実行環境のアダプターの pattern の handed_to_owner。無ければ一般の言い方)。使うときに読む"""
    return re.compile(_runtime_pattern_or('handed_to_owner', r'本人の\s*画面に(開|用意|出)'))



def handoff_without_open_warnings(item):
    """「本人の画面に開いた・引き渡しの合図」と書いているのに、チケットに開くボタン (open) が無ければ注意を出す (止めない)。
    本人が一覧から開けるのは、チケットの開くボタンだけ。開いたと書くだけでは本人に届かない
    (実行環境ごとの届かない理由は、実行環境のアダプターの言葉 opened_unseen)"""
    text = '\n'.join(str(item.get(k) or '') for k in ('title', 'decide', 'why', 'checked', 'how'))
    opens = item.get('open')
    if not handed_to_owner().search(text) or (isinstance(opens, list) and opens) or (isinstance(opens, dict) and opens):
        return []
    return [f"{runtime.word('handed_place')}に開いた ({runtime.word('handoff_ok')}) と書いてあるのに、" f"チケットに開くボタン (open) が無い。{runtime.word('opened_unseen')}"
            '本人に見せる画面ごとに open (kind url か file、worktree つき) を足す' + layers.note('handoff_without_open_warnings')]


CHECK_FAILED = re.compile(r'落ち(る|た|て)|を除いて通|失敗(した|する|が)|通らな(い|かった)|赤のまま|未確認')


# 今出す・入れる選択肢の言い方。製品の流れの言い方 (検証の環境に入れる・リリースする) はレイヤーの値 ship_now_pattern で足す
def ship_now():
    return re.compile(r'今(配る|出す|入れる)|マージする|配る$' + ''.join('|' + x for x in [layers.value('ship_now_pattern')] if x))


def ship_with_failed_check_warnings(item):
    """確認したこと (checked) に落ちた・除いて通った確認があるのに、今出す・入れる選択肢を並べていれば注意を出す (止めない)。
    「ある場面を除いて通った」のまま「今配る」を置くと、すぐ後にその場面の修正のチケットが別に出る"""
    hit = CHECK_FAILED.search(str(item.get('checked') or ''))
    labels = [str(o.get('label') if isinstance(o, dict) else o) for o in (item.get('options') or [])]
    pattern = ship_now()
    ship = [x for x in labels if pattern.search(x)]
    if not hit or not ship:
        return []
    return [f'確認したことに通っていない所 (「{hit.group(0)}」) があるのに、選択肢「{ship[0]}」で今出せる。'
            '落ちた所を直してから聞くか、直しを待つ前提に書き換え、直しのチケットがあれば 1 つにまとめる' + layers.note('ship_with_failed_check_warnings')]


VISUAL_SUBJECT = re.compile(r'試作|モック|見た目|デザイン|動線|パターン|(の|な)画面(を|で|に|の形)|グラフの(形|見せ方|種類)')


def visual_without_picture_warnings(item):
    """画面・試作・グラフを決めさせるチケットに、図も動画も開くボタンも無ければ注意を出す (止めない)。
    図が無いと、本人は何について聞かれているのかが分からない"""
    text = ' '.join(str(item.get(k) or '') for k in ('title', 'decide'))
    m = VISUAL_SUBJECT.search(text)
    if not m or item.get('images') or item.get('open') or item.get('flows'):
        return []
    return [f'「{m.group(0)}」を決めさせるのに、図も動画も開くボタンも無い。本人は何の話かを絵で見て決める。'
            '今の画面か試作を撮った図を images に置く' + layers.note('visual_without_picture_warnings')]


def no_options_warnings(item):
    """選択肢が空のチケットに注意を出す (止めない)。本人は押して閉じられず、一覧に残り続ける。
    監査役・窓口が出すチケットも同じ"""
    opts = [o for o in (item.get('options') or []) if str(o.get('label') if isinstance(o, dict) else o).strip()]
    if opts:
        return []
    return ['選択肢が空。本人は押して閉じられない。やることのチケットなら「済んだ」(例: 「再起動した」「読んだ」) と「今はしない (コメントで理由)」を options に足す' + layers.note('no_options_warnings')]


ITEM_FIELD_NAME = re.compile(r'(?<![\w/.-])(evidence|why_owner|owner_basis|ledger_row|checked|decide|images|flows|options)(?![\w/.-])')


def field_name_in_text_warnings(item):
    """本人が読む文 (題・決めること・説明・選択肢) にチケットの欄の名前 (evidence など) があれば注意を出す (止めない)。
    「細部は evidence」のように書いても、本人の画面には欄の名前が出ないので通じない"""
    texts = [str(item.get(k) or '') for k in ('title', 'decide', 'why')] + [
        str(o.get('label', '')) + ' ' + str(o.get('description', '')) for o in (item.get('options') or []) if isinstance(o, dict)]
    m = ITEM_FIELD_NAME.search(' '.join(texts))
    if not m:
        return []
    return [f'本人が読む文にチケットの欄の名前「{m.group(0)}」がある。本人の画面には欄の名前が出ない。'
            '「下の○○のボタン」「確認したこと」など、画面に出ている言葉で指す' + layers.note('field_name_in_text_warnings')]


# 一覧のチケットを読むのは持ち主なので、持ち主を「本人」と呼ぶと第三者の話に読める。持ち主でない人 (社員など) を指す「本人」は除く
NOT_READER_PERSON = re.compile(r'本人確認|足した本人|作った本人|社員本人|部署や本人|本人のみ|本人だけ|本人の(名前|判定|範囲|端末|記録|メール)|本人に(届|返|入力)|本人が打っ|本人が残|本人を主語')


def reader_as_third_person_warnings(item):
    """題・決めること・本文・本人に聞く理由・選択肢に、読む人を指す「本人」があるときの注意"""
    texts = [str(item.get(k) or '') for k in ('title', 'decide', 'why', 'why_owner')] + [
        str(o.get('label', '')) + ' ' + str(o.get('description', '')) for o in (item.get('options') or []) if isinstance(o, dict)]
    for text in texts:
        rest = NOT_READER_PERSON.sub('', text)
        i = rest.find('本人')
        if i >= 0:
            around = rest[max(0, i - 10):i + 12].replace('\n', ' ')
            return [f'読むのは本人なのに「本人」と書いている (「{around}」)。「あなた」にする (社員など、読む人でない人を指すならそのままでよい)'
                    + layers.note('reader_as_third_person_warnings')]
    return []


# ---- チェックの登録 ----
# コアの一覧のあとに、レイヤーのアダプターの同じ名前の一覧を layers.KINDS の順で流す。足すときは一覧に名前を足せば、出すときと書き換えのときの両方に効く


# PUBLISH_ERRORS のチェックが名前で受け取れる文脈。answers: 本人の答えの一覧 / state: 窓口の状態 / items_by_id: チケットの id → チケット /
# owner_notes: 本人の最近の言葉の原文 / owner_times: 本人のコメントの時刻 / enabled: 読ませるチェック (LLM) を動かすか / now_s: 今の時刻
CTX_KEYS = ('answers', 'state', 'items_by_id', 'owner_notes', 'owner_times', 'enabled', 'now_s')


# チケットを出す・直すときに回す、止めない注意の一覧
ITEM_WARNINGS = ('frozen_video_warnings', 'steps_not_procedure_warnings', 'handoff_without_open_warnings', 'ship_with_failed_check_warnings', 'visual_without_picture_warnings',
                 'no_options_warnings', 'field_name_in_text_warnings', 'reader_as_third_person_warnings',
                 'stale_run_evidence_warnings', 'recommend_with_bad_counts_warnings',
                 'past_no_build_warnings', 'bundled_features_warnings', 'page_url_without_open_warnings')


# item_errors が形のチェックのあとに流すチェック (形のチェックは item_errors の中に書いてある)。ここに並べたチェックは todo add・publish・edit
# (書き換えで増えた文だけ)・担当の coord-checkpoint check・担当の下書きの受け取りの全部で流れる
ITEM_ERRORS = ('how_overload_errors',)


# 一覧に出す・出し直すときに流すチェック (item_errors・same_checked_errors・off_area_stage_errors・written_text_errors は呼ぶ側が別に呼ぶ)。
# 返した文を止めるか注意にするかは、チェックの名前で決まる (coord_findings)
PUBLISH_ERRORS = ('missing_file_errors', 'mechanism_how_errors', 'speculation_errors', 'origin_missing_errors', 'origin_unknown_errors', 'behavior_without_video_errors',
                  'missing_basis_errors', 'unchanged_scope_errors', 'wide_images_unchecked_errors', 'local_url_unchecked_errors', 'outgoing_text_errors',
                  'stalled_decider_errors', 'scenario_list_errors', 'video_playable_errors', 'owner_endorsement_errors', 'reading_errors',
                  'open_target_missing_errors', 'option_field_errors')


# 止めた文の頭の文字列と、止めた回数を数えるときの理由の名前
CHECK_MARKS = (('SPECULATION_MARK', 'speculation'), ('NO_VIDEO_MARK', 'no-video'), ('SCOPE_MARK', 'no-scope'),
               ('WIDE_IMAGE_MARK', 'wide-image'), ('READING_MARK', 'reading'), ('LOCAL_URL_MARK', 'local-url'), ('REMAKE_MARK', 'no-remake'),
               ('OUTGOING_MARK', 'outgoing'), ('STALLED_DECIDER_MARK', 'stalled-decider'),
               ('SCENARIO_LIST_MARK', 'scenario-list'), ('ENDORSE_MARK', 'endorse'), ('VIDEO_CHECK_MARK', 'video'),
               ('OPEN_TARGET_MARK', 'open-target'), ('HOW_OVERLOAD_MARK', 'how-overload'), ('OPTION_DESC_MARK', 'option-desc-overload'), ('OPTION_SPLIT_MARK', 'option-desc-overload'),
               ('OPTION_FIELD_MARK', 'option-field'))


# 書き換え (todo edit) のときの掛け方: {チェックの名前: (関わる欄, 前からの欠けでも返す欄)}。
# 書き換えた欄が関わる欄に当たれば流し、前からの欠けでも返す欄に当たればすべて、当たらなければ書き換えで増えた文だけを返す。
# ここに無い PUBLISH_ERRORS のチェックは書き換えでは流さない
READING_FIELDS = ('title', 'decide', 'why', 'options')
EDIT_RULES = {
    'reading_errors': (READING_FIELDS, READING_FIELDS),
    'origin_unknown_errors': (('why',), ()),  # 前から出所の無いチケットは、ほかの文を直すだけなら止めない
    'wide_images_unchecked_errors': (('images',), ('images',)),
    # 前から URL を載せたチケットは、ほかの文を直すだけなら止めない
    'local_url_unchecked_errors': (('why', 'how', 'options', 'open', 'steps'), ()),
    'open_target_missing_errors': (('title', 'decide', 'why', 'how', 'steps', 'options', 'open', 'acts'), ('open', 'acts')),
    'option_field_errors': (('options',),) * 2,
    'scenario_list_errors': (('title', 'decide', 'why', 'open'),) * 2,
    'owner_endorsement_errors': (('title', 'decide', 'why', 'checked', 'owner_basis'),) * 2,
    'video_playable_errors': (('open', 'options'),) * 2,
    # 人に送る文は、前からの欠けでも直すたびに止める (版を重ねても裏付けが無かった)
    'outgoing_text_errors': (('acts', 'title', 'decide', 'why', 'checked', 'sources_read', 'facts_table', 'cross_check'),) * 2,
}


def layer_impls():
    """チェックを持つレイヤーのアダプター [(種類, モジュール)]。layers.KINDS の順"""
    return [(k, m) for k in layers.KINDS for m in [layers.impl(k)] if m is not None]


def registered(list_name):
    """コアとレイヤーの一覧 list_name に並んだチェック [(名前, 関数)]。コアの名前は呼ぶ時点で引く (テストが差し替えた関数を使う)"""
    out = [(n, globals()[n]) for n in globals().get(list_name, ()) if n in globals()]
    for _, m in layer_impls():
        for e in getattr(m, list_name, ()) or ():
            fn = e if callable(e) else getattr(m, e, None)
            if fn is not None:  # レイヤーのチェックが落ちても、ほかのチェックと呼び手は続ける (落ちたチェックは何も返さない)
                out.append((getattr(fn, '__name__', str(e)), layers.guarded(fn, f'チェック ({list_name})')))
    out = [(n, coord_trials.measured(n, list_name, fn)) for n, fn in out]  # 試しのチェックは、かかった時間と LLM のトークンを残す
    order = check_order(list_name)
    if order:  # レイヤーが順を決めていれば、その順に並べ替える (並べていない名前は後ろに、元の順で)
        rank = {n: i for i, n in enumerate(order)}
        out.sort(key=lambda p: rank.get(p[0], len(rank)))
    return out


def check_order(list_name):
    """一覧 list_name のチェックを流す順 (名前の並び)。レイヤーの値 check_order の {一覧の名前: [チェックの名前, ...]} で決める。
    どの種類のレイヤーに置いてもよく、一覧ごとに後のレイヤー (KINDS の順で後ろ) の並びが勝つ。注意の文は流した順に出るので、
    表示の順を決めたいときに置く。無ければ None"""
    for kind in reversed(layers.KINDS):
        order = (layers.values(kind).get('check_order') or {}).get(list_name)
        if order:
            return list(order)
    return None


def _call_check(fn, item, ctx):
    """チェック fn にチケットと、引数の名前が合う文脈だけを渡す。既定の無い引数の文脈が無ければ流さず None"""
    kw = {}
    for p in list(inspect.signature(fn).parameters.values())[1:]:
        if p.name in ctx:
            kw[p.name] = ctx[p.name]
        elif p.default is p.empty and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            return None
    return fn(item, **kw) or []


def publish_error_pairs(item, **ctx):
    """PUBLISH_ERRORS (コアとレイヤー) を流した [(チェックの名前, 文)]"""
    out, item = [], with_option_images(item)
    for name, fn in registered('PUBLISH_ERRORS'):
        out += [(name, e) for e in tag(name, _call_check(fn, item, ctx))]
    return out


def publish_errors(item, **ctx):
    """一覧に出す・出し直すときのチェックの文の一覧。ctx のキーは CTX_KEYS"""
    return [e for _, e in publish_error_pairs(item, **ctx)]


def edit_rules():
    """コアとレイヤーの EDIT_RULES を合わせたもの"""
    out = dict(EDIT_RULES)
    for _, m in layer_impls():
        out.update(getattr(m, 'EDIT_RULES', None) or {})
    return out


def edit_errors(before, after, fields, **ctx):
    """書き換え (before → after、書き換えた欄 fields) で止める文。EDIT_RULES に従い、関わる欄を書き換えたチェックだけを流す"""
    rules, fields = edit_rules(), set(fields or ())
    before, after = with_option_images(before), with_option_images(after)
    out = []
    for name, fn in registered('PUBLISH_ERRORS'):
        rule = rules.get(name)
        if not rule or not fields & set(rule[0]):
            continue
        now = tag(name, _call_check(fn, after, ctx))
        if not fields & set(rule[1]):
            known = set(_call_check(fn, before, ctx) or [])
            now = [e for e in now if e not in known]
        out += now
    return out


def check_marks():
    """止めた文の頭の文字列と理由の名前 [(文字列, 理由)]。コアの CHECK_MARKS (文字列は定数の名前) とレイヤーの CHECK_MARKS (文字列そのもの)"""
    out = [(globals()[m], r) for m, r in CHECK_MARKS]
    for _, mod in layer_impls():
        out += [(m, r) for m, r in getattr(mod, 'CHECK_MARKS', ()) or () if m]
    return out


PAST_NO_BUILD_MIN_TERMS = 3


def past_no_build_warnings(item, decisions=None):
    """本人が前に「作らない・やめる」と答えたチケットと題の語が多く重なるのに、その決定 (チケットの id) に触れていなければ注意を出す (止めない)"""
    if decisions is None:
        decisions = _coord_common.read_json(os.path.join(_coord_common.DASH, 'decisions.json'), [])
    text = ' '.join(str(item.get(k) or '') for k in ('title', 'decide', 'why', 'checked'))
    mine = _coord_common.comment_terms(' '.join(str(item.get(k) or '') for k in ('title', 'decide', 'why')))
    hits = []
    for d in decisions if isinstance(decisions, list) else []:
        if not isinstance(d, dict) or d.get('question_id') == item.get('id'):
            continue
        if not any(coord_lang.pattern('no_build').search(str(c)) for c in d.get('choices') or []):
            continue
        if len(mine & _coord_common.comment_terms(d.get('title'))) >= PAST_NO_BUILD_MIN_TERMS and str(d.get('question_id')) not in text:
            chosen, day = ' / '.join(d.get('choices') or []), str(d.get('answered_at'))[slice(5, 10)]
            hits.append(f"{d.get('question_id')} ({day}「{chosen}」)")
    if not hits:
        return []
    return [f'本人が前に作らない・やめると答えたチケットと題が重なるのに触れていない: {", ".join(hits[:3])}。何が変わったから聞き直すのかを説明に書くか、出さない']


def bundled_features_warnings(item):
    """別々の機能 2 つ以上を 1 つのチケットにまとめ、「両方・どちらも」の選択肢で聞いていれば注意を出す (止めない)"""
    labels = ' '.join(str(o.get('label') or '') for o in item.get('options') or [] if isinstance(o, dict))
    text = str(item.get('title') or '') + ' ' + str(item.get('decide') or '')
    if not coord_lang.pattern('bundle_option').search(labels) or not coord_lang.pattern('bundle_title').search(text):
        return []
    return ['別々の機能をまとめて 1 つのチケットで聞いている (選択肢に「両方・どちらも」)。機能ごとにチケットを分け、それぞれ作り方と絵を付ける' + layers.note('bundled_features_warnings')]


OPEN_TARGET_MARK = '開く物へのリンクが無い'
# 本人に開く・押す・マージさせる言い方。「済んだ」などの答えのボタンを押すことは数えない
OPEN_DEMAND = re.compile(r'開(いて|く|き)|マージ(する|して)|押[すし]')
ANSWER_PRESS = re.compile(r'[「『]?(済んだ|送った|読んだ)[」』]?\s*を?\s*押[すし]\S*')
ANY_URL = re.compile(r'https?://[^\s)」』"\']+')


# 本人に、外のサイトでの操作を頼む言い方。作業のチケットは操作の語だけで、質問は頼む言い方まであるときに当てる
SITE_STEP = re.compile(r'ログイン(?:する|して|だけ)|サインイン|本人確認|(?:投稿|承認|許可)(?:する|して)|貼(?:る|って|り付け)|画面で[^。\n]{0,12}押')
SITE_ASK = re.compile(r'(?:ログイン|サインイン|本人確認|投稿|承認|許可)(?:を?[^。\n、]{0,6}して)(?:ほしい|ください)|画面で[^。\n]{0,10}押して(?:ほしい|ください)')
# サイトの外での操作と、AI が代わりにする操作。エージェントの名前 (そのプログラムへの操作) は使う時に足す
NOT_SITE = r'ターミナル|スマホ|仮想マシン|このチケットに|セッションに|AI があなたの|AI が[^。\n]{0,20}(?:押|開い|投稿し)て'
# 先に開いておいた画面を、本人に探させる言い方 (%s はブラウザの呼び名)
LEFT_OPEN = r'(?:タブ|ブラウザ|%s)(?:\s*[(（][^)）]*[)）])?\s*(?:に|で|を)[^。\n、]{0,8}(?:出て(?:いる|います)|出してあ|開いてあ|開いておい)|前面に出(?:ている|してあ)'


def item_opens(item):
    opens = (item or {}).get('open') or []
    return [o for o in (opens if isinstance(opens, list) else [opens]) if isinstance(o, dict)]


def opens_site(item):
    """本人のログインしたブラウザで、外のページを直に開くボタンがあるか。実行環境の画面で読むと決めたページとログインの引き渡しのページ、
    このマシンのページ (押すと承認の画面を出す物) も数える"""
    for o in item_opens(item):
        url = str(o.get('url') or o.get('path') or '')
        if url.startswith(('http://', 'https://')) and (machine.kind_of(o) == 'browser' or _coord_common.needs_handoff(url) or _coord_common.opens_in_view(url)
                                                        or re.match(r'https?://(?:localhost|127\.0\.0\.1)\b', url)):
            return True
    return False


def site_button_errors(item):
    """止める文。外のサイトでの操作を頼むのに押して開く先が無い物と、先に開いておいたタブを探させる物"""
    words = {k: json.dumps(item.get(k) or '', ensure_ascii=False) for k in ('title', 'decide', 'why', 'how', 'steps', 'options')}
    left = re.search(LEFT_OPEN % re.escape(machine.word('browser')), ' '.join(words.values()))
    if left:
        return [f'{OPEN_TARGET_MARK}: 「{left.group(0)}」は、本人がタブの中から探すことになる。先に開いておかず、押すとそのページが開くボタンを置く: '
                'open に {"kind": "browser", "label": "<何を開くか>", "url": "<URL>"}']
    text = ANSWER_PRESS.sub('', ' '.join(words[k] for k in ('title', 'decide', 'how', 'steps', 'options')))
    hit = (SITE_STEP if item.get('kind') == 'action' else SITE_ASK).search(text)
    if not hit or re.search(f'{NOT_SITE}|{re.escape(agent.name())}', text) or opens_site(item):
        return []
    return [f'{OPEN_TARGET_MARK}: 本人にサイトでの操作 (「{hit.group(0)}」) を頼むのに、そのページを本人の {machine.word("browser")} で開くボタンが無い。'
            'open に {"kind": "browser", "label": "<何を開くか>", "url": "<URL>"} を足す']


def open_target_missing_errors(item):
    """本人が手を動かすチケット (action か、承認の種類がレイヤーの値 open_target_approvals) で、開く PR・ページが文に出てくるのに、
    本人の画面の開くボタン (open・acts) に URL が 1 つも無ければ止める文。evidence は本人の画面に出ないので数えない。
    開く物の出てこない作業 (人に伝える・会って話すなど) と、人に貼る文を渡すチケット (文の中の URL は相手が開く) は止めない。
    外のサイトでの操作を頼む物は、先に site_button_errors で見る"""
    import coord_checkpoints
    found = site_button_errors(item)
    if found:
        return found
    if item.get('kind') != 'action' and not set(layers.value('open_target_approvals') or ()) & set(coord_checkpoints.approvals_of(item)):
        return []
    if ANY_URL.search(json.dumps([item.get('open'), item.get('acts')], ensure_ascii=False)) or _coord_common.is_outgoing(item):
        return []
    text = ANSWER_PRESS.sub('', ' '.join(str(item.get(k) or '') for k in ('title', 'decide', 'how')))
    if not OPEN_DEMAND.search(text):
        return []
    found = [_coord_common.pr_shown(r) for r in _coord_common.item_pr_refs({k: item.get(k) for k in ('pr', 'title', 'decide')})]
    found += ANY_URL.findall(' '.join(str(item.get(k) or '') for k in ('decide', 'why', 'how')))
    if not found:
        return []
    return [f'{OPEN_TARGET_MARK}: 本人が開く {found[0]} が文にあるのに、押して開くボタンが無い (確認した物 evidence は本人の画面に出ない)。'
            'open に {"kind": "url", "label": "<何を開くか>", "url": "<URL>"} を足す']


# 選択肢の欄。画面と、答えを担当へ渡す文が読むのはこの 5 つだけで、ほかの名前で書いた内容は本人にも担当にも届かない
OPTION_FIELDS = {'label': '選択肢の名前', 'description': '説明', 'video': 'その案の動画のパス', 'image': 'その案の画像のパス', 'commit': 'その変更の聞くコミット (40 桁)'}
OPTION_FIELD_FIXES = {'recommended': 'おすすめは label の終わりに「(おすすめ)」と書く', 'key': '消す (選択肢は label で見分ける)'}
OPTION_FIELD_MARK = '選択肢の欄が違う'


def option_field_errors(item):
    """選択肢に知らない欄があるか、説明 (description) が無ければ止める文。欄の名前を間違えた説明は、画面で空のまま出る"""
    options, out = item.get('options') or [], []
    if not isinstance(options, list):
        options = [options]
    for n, o in enumerate(options, 1):
        if not isinstance(o, dict):
            out.append(f'{n} 番目が {{"label": …, "description": …}} の形でない')
            continue
        name = f"「{o['label']}」" if str(o.get('label') or '').strip() else f'{n} 番目 '
        empty = not str(o.get('description') or '').strip()
        unknown = [k for k in o if k not in OPTION_FIELDS]
        for k in unknown:
            fix = OPTION_FIELD_FIXES.get(k) or ('説明なら description に書く' if empty else '要る内容は description に書いて、この欄は消す')
            out.append(f'{name}の {k} は知らない欄で、画面に出ない。{fix}')
        if empty and not [k for k in unknown if k not in OPTION_FIELD_FIXES]:
            out.append(f'{name}に説明 (description) が無い')
    if not out:
        return []
    fields = '・'.join(f'{k} ({v})' for k, v in OPTION_FIELDS.items())
    return [f"{OPTION_FIELD_MARK}: {' / '.join(out)}。書ける欄は {fields} だけ"]


def page_url_without_open_warnings(item):
    """説明・決めることに本人が触るページの URL (ローカルのサーバーと、レイヤーの値 page_url_patterns の形) を書いたのに、
    開くボタン (open) にその URL が無ければ注意を出す (止めない)"""
    text = ' '.join(str(item.get(k) or '') for k in ('title', 'decide', 'why', 'how'))
    pages = '|'.join([r'https?://localhost:\d+[^\s)」』]*', *(layers.value('page_url_patterns') or ())])
    urls = {m.group(0) for m in re.finditer(pages, text)}
    opens = item.get('open') if isinstance(item.get('open'), list) else ([item['open']] if isinstance(item.get('open'), dict) else [])
    targets = ' '.join(str(o.get('url') or o.get('path') or '') for o in opens if isinstance(o, dict))
    missing = sorted(u for u in urls if u.rstrip('/') not in targets)
    return [f'本人が触るページの URL ({missing[0]}) が文の中にだけあり、開くボタンに無い。open (kind url) に足す'] if missing else []


QUICK_REDO_LONG_CHARS = 200
QUICK_REDO_MIN_S = 15 * 60


def quick_redo_warning(comment, now_s):
    """本人の長いコメントから短い時間で作り直したチケットを一覧へ戻すときの注意の文。無ければ ''。長い言葉ほど、言い分を並べて考えてから作り直す"""
    note = str((comment or {}).get('note') or '')
    if len(note) < QUICK_REDO_LONG_CHARS:
        return ''
    try:
        gap = now_s - time.mktime(time.strptime(str(comment.get('at'))[:19], '%Y-%m-%d %H:%M:%S'))
    except (ValueError, TypeError):
        return ''
    if gap >= QUICK_REDO_MIN_S:
        return ''
    return (f'注意 (止めない): 本人の {len(note)} 字のコメントから {int(gap // 60)} 分で作り直して戻している。'
            '本人の言い分を 1 つずつ並べ、それぞれに作り直しのどこで答えたかを説明に書いたかを確認する' + layers.note('quick_redo_warning'))


def item_warnings(item, only=None):
    """ITEM_WARNINGS (コアとレイヤー) を順に回した注意の文の一覧。only があれば、その名前の注意だけ"""
    out = []
    item = with_option_images(item)
    for name, fn in registered('ITEM_WARNINGS'):
        if only is None or name in only:
            out += tag(name, fn(item))
    return out


# 次の一覧は、コアにはチェックが無く、レイヤーが並べたものだけを流す (どのレイヤーも無ければ、どれも空を返す)
WRITTEN_TEXT_ERRORS = ()
REJECTED_ITEM_ERRORS = ()
OPEN_QUESTION_ERRORS = ()
CHILD_DRAFT_ERRORS = ()


def _run(list_name, *args):
    out = []
    for name, fn in registered(list_name):
        out += tag(name, fn(*args))
    return out


def written_text_errors(text):
    """窓口・担当が書いて残す文 (タスク・担当のカード・チケットの文・本人への応答の終わり・担当が窓口へ送る文) を WRITTEN_TEXT_ERRORS で検めた止める理由"""
    return _run('WRITTEN_TEXT_ERRORS', str(text or ''))


# 窓口が自分の判断で担当にコミット・push を許す言い方。本人の答えが設計だけの件で許すと、担当が本人の確認の前にコミットする
COMMIT_PERMIT = re.compile(r'(commit|コミット|push|プッシュ)[^。\n]{0,12}?(して(も)?(よい|いい|構わない|OK)|許可)'
                           r'|\b(you (may|can)|(feel )?free to|ok(ay)? to|allowed to)\b[^.\n]{0,20}\b(commit|push)\b', re.IGNORECASE)


def commit_permit_errors(text, carries_owner_answer):
    """本人の答え・本人の言葉を渡さない文で、担当にコミット・push を許していたら止める理由"""
    hit = COMMIT_PERMIT.search(text or '')
    if not hit or carries_owner_answer:
        return []
    return [f"本文で「{hit.group(0)}」と許している。コミット・push を許すのは本人の答え ({layers.value('commit_permit_answers') or 'PR・配布'}) を渡すときだけ。"
            f"send --answer <番号> か --owner-words で本人の答えを添える。許さないなら「commit・push はしない」と書く"]


FAR_DEADLINE_S = 4 * 3600  # ここまでの先の待ち (カードの待つ時刻など) は、待つ理由を書かなくてよい
RELAY_FAR_DEADLINE_S = 45 * 60  # 担当へ送る文の期限は、ここより先なら待つ理由が要る


def wait_reason_given(why):
    """待つ理由に、待つ相手 (人・会議・決まった日・たまるデータなど。coord_lang の wait_party) が書いてあるか。時刻の言葉や、AI の側の都合だけの物は理由に数えない"""
    return bool(coord_lang.pattern('wait_party').search(str(why or '')))


def not_a_request(text, m):
    """期限に当たった文が、担当への依頼でないか。条件の文 (までに〜なければ) と、ほかの担当や仕組みが届ける時刻の案内 (coord_lang の deadline_not_request)"""
    clause = re.split(r'[。\n]', text[m.end():m.end() + 80])[0]
    return bool(coord_lang.pattern('deadline_not_request').search(clause))


def far_deadlines(text, now_s, limit_s=FAR_DEADLINE_S):
    """文に書いた「<日> <時:分> までに <出す・返すなど>」のうち、limit_s より先の物 [(書いてある文, 何時間先)]。
    依頼でない文 (not_a_request) を外すのは、FAR_DEADLINE_S までの物だけ"""
    out = []
    now = time.localtime(now_s)
    for m in coord_lang.pattern('deadline').finditer(text):
        g = m.groupdict()
        year, month, day, plus = now.tm_year, now.tm_mon, now.tm_mday, 1 if g.get('next') else 0
        if g.get('month'):
            month, day = int(g['month']), int(g['day'])
        try:
            due = (_coord_common.near_year_s(month, day, g['hour'], g['minute'], now_s) if g.get('month') else
                   time.mktime((year, month, day + plus, int(g['hour']), int(g['minute']), 0, 0, 0, -1)))
        except (ValueError, OverflowError):
            continue
        if not g.get('month') and not plus and not g.get('today') and due < now_s:
            due += 86400  # 日を書かない、もう過ぎた時刻は次の日
        if due - now_s > FAR_DEADLINE_S or (due - now_s > limit_s and not not_a_request(text, m)):
            out.append((m.group(0).strip(), (due - now_s) / 3600))
    return out


def far_deadline_errors(text, carries_owner_answer, now_s=None):
    """窓口が担当へ、待つ理由を書かずに先の期限を置いたら止める理由。期限が翌朝だと、すぐ返せる作業もその時刻まで置かれる。
    監視の自動の送り (COORD_AUTO_SEND) は、書いた文の受け渡しなので見ない。登録はしない (止めるなら、レイヤーの RELAY_TEXT_ERRORS のチェックから呼ぶ)"""
    if os.environ.get('COORD_AUTO_SEND'):
        return []
    line = coord_lang.pattern('wait_reason_line').search(text or '')
    if line and wait_reason_given(line.group(1)):
        return []
    hits = far_deadlines(text or '', time.time() if now_s is None else now_s, RELAY_FAR_DEADLINE_S)
    if not hits:
        return []
    ahead = f'{hits[0][1] * 60:.0f} 分' if hits[0][1] < 2 else f'{hits[0][1]:.0f} 時間'
    return [f"「{hits[0][0]}」は {ahead}先の期限で、待つ理由が無い。その時刻まで待つなら「待つ理由: <だれの何・会議・たまるデータなど>」の行を足す。"
            f'無ければ日時を外して「できたら」と書くか、{RELAY_FAR_DEADLINE_S // 60} 分以内にする']


RELAY_TEXT_ERRORS = ('commit_permit_errors',)


def relay_text_errors(text, carries_owner_answer):
    """窓口が担当へ送る文を RELAY_TEXT_ERRORS で検めた止める理由。carries_owner_answer: 本人の答え・本人の言葉を添えて渡すか"""
    return _run('RELAY_TEXT_ERRORS', str(text or ''), bool(carries_owner_answer))


def rejected_item_errors(item, rejections, owner_notes=(), owner_times=()):
    """本人の差し戻しが続いた担当のチケットを REJECTED_ITEM_ERRORS で検めた文 (呼ぶ側が注意として出す)。
    rejections: 直近の差し戻しの行 (coord_common.recent_owner_rejections) / owner_notes: 本人の最近の原文 / owner_times: 本人のコメントの時刻"""
    return _run('REJECTED_ITEM_ERRORS', item, rejections, owner_notes, owner_times)


def open_question_errors(item, others, keeps, keep_reason):
    """同じ担当のほかの開いたチケット others と並べて出すときに OPEN_QUESTION_ERRORS で検めた文。keeps: 残すと決めた id / keep_reason: 残す理由"""
    return _run('OPEN_QUESTION_ERRORS', item, others, keeps, keep_reason)


def child_draft_errors(item):
    """担当の下書き (担当が書いて窓口へ渡すチケット) だけに掛ける CHILD_DRAFT_ERRORS の止める理由"""
    return _run('CHILD_DRAFT_ERRORS', item)


def print_gate_warnings(warn, out=None):
    import sys
    if warn:
        print('注意 (止めない。直せるなら直して todo edit で出し直す):\n  ' + '\n  '.join(warn), file=out or sys.stderr)


# ---- チケットの文に出るファイルをチケットの中に出す (添付の場所が無いと、本人がファイルを探しに行くことになる) ----
# 止めずに、文に出るファイル名と attachments・evidence の
# ファイルを窓口のスクリプトがチケットの中に開く・ファイルの一覧で見せるボタンと絵 (PDF は 1 枚目) で出す。見つからないファイル名は注意として返す。
# 拡張子はレイヤーの値 attachment_exts で足す
def file_ext():
    return r'(?:pdf|png|jpe?g|gif|webp|html?|md|csv|tsv|xlsx|docx|pptx|zip|txt' + ''.join('|' + re.escape(x) for x in layers.value('attachment_exts') or ()) + ')'


def abs_file():
    """文の中の絶対パスのファイル。絶対パスと見なす頭は PC のアダプターの abs_path_roots (無ければ一般の home・tmp・var)"""
    return re.compile(r'(/(?:' + '|'.join(re.escape(r) for r in machine.abs_path_roots()) + r')/[^\s「」『』"\'<>()（）、。,]+?\.' + file_ext() + r')(?![\w.])')


def bare_file():
    return re.compile(r'(?<![/\w.@-])([^\s/\\「」『』"\'<>()（）、。,:：|*`]{1,80}\.' + file_ext() + r')(?![\w.])')


THUMB_EXT = ('.pdf', '.png', '.jpg', '.jpeg', '.gif', '.webp')


ITEM_TEXT_KEYS = ('title', 'decide', 'why', 'how', 'checked')


def _item_texts(item):
    out = [str(item.get(k) or '') for k in ITEM_TEXT_KEYS]
    for o in item.get('options') or []:
        if isinstance(o, dict):
            out += [str(o.get(k) or '') for k in ('label', 'description', 'detail')]
    for st in item.get('steps') or []:
        out.append(st if isinstance(st, str) else ' '.join(str(st.get(k) or '') for k in ('title', 'detail')) if isinstance(st, dict) else '')
    for a in item.get('acts') or []:  # コピーする文の内容 (手順書) に出るファイル名も拾う
        if isinstance(a, dict) and a.get('kind') == 'copy' and a.get('path'):
            try:
                with open(a['path'], encoding='utf-8', errors='replace') as f:
                    out.append(f.read(20000))
            except OSError:
                pass
    return out


def _listed_paths(item, key):
    out = []
    for e in item.get(key) or []:
        p = e.get('path') if isinstance(e, dict) else e
        if isinstance(p, str) and p.startswith('/'):
            out.append(p)
    return out


def item_files(item):
    """(出すファイル [{path, name, ext, thumb, opened}], 見つからないファイル名)。images に載った絵は除く"""
    # 開く先は URL だけの欄 (kind url・path なし) もある。ファイルの道だけを集める
    # (path が None のまま os.path.basename に渡ると、チケットを出す処理が落ちる)
    shown = {im.get('path') for im in item.get('images') or [] if isinstance(im, dict) and isinstance(im.get('path'), str) and im.get('path')}
    opened = {o.get('path') for o in item.get('open') or [] if isinstance(o, dict) and isinstance(o.get('path'), str) and o.get('path')}
    attached = _listed_paths(item, 'attachments') + _listed_paths(item, 'evidence')
    near = [p for p in attached + list(opened) + list(shown) + [a.get('path') for a in item.get('acts') or [] if isinstance(a, dict)] if isinstance(p, str) and p.startswith('/')]
    dirs = list(dict.fromkeys(os.path.dirname(p) for p in near))
    found, missing = list(attached), []
    # 正規表現は 1 回だけ作る。文ごとに作り直すと、レイヤーの値の読み取り (ファイルの時刻の確認) が何度も走り、
    # 一覧の取得が遅くなる
    abs_re, bare_re = abs_file(), bare_file()
    for text in _item_texts(item):
        for m in abs_re.finditer(text):
            (found if os.path.isfile(m.group(1)) else missing).append(m.group(1))
        for m in bare_re.finditer(abs_re.sub(' ', text)):
            name = m.group(1)
            hit = next((os.path.join(d, name) for d in dirs if os.path.isfile(os.path.join(d, name))), None)
            if hit:
                found.append(hit)
            elif not any(os.path.basename(p) == name for p in found + list(opened) + list(shown)):
                missing.append(name)
    files = []
    for p in dict.fromkeys(found):
        if p in shown or not os.path.isfile(p):
            if not os.path.isfile(p) and p not in missing:
                missing.append(p)
            continue
        ext = os.path.splitext(p)[1].lower()
        files.append({'path': p, 'name': os.path.basename(p), 'ext': ext.lstrip('.'), 'thumb': ext in THUMB_EXT, 'opened': p in opened})
    return files, list(dict.fromkeys(m for m in missing if os.path.basename(m) not in {f['name'] for f in files}))


def missing_file_errors(item):
    """文に出るのに見つからないファイル名 (注意。止めない)"""
    _, missing = item_files(item or {})
    return [f'添付: 文に出るファイル {"・".join(missing[:5])} が見つからない。本人の画面に出せない。'
            'attachments か evidence に絶対パスで置くか、文のファイル名を直す'] if missing else []


# ---- 仕組みを決めさせるチケットに仕組みの説明が無い (判断の材料が足りない。注意で止めない) ----
# how (画面では題の下に出る灰色の欄) が空だと、本人がロジック・設計を聞き返すことになる
MECHANISM_WORDS = re.compile(r'仕組み|作り方|設計|ロジック|検証|どう渡す|どう作る|どう出す|どう処理|方式|アルゴリズム|判定の')


MECHANISM_HOW_MARK = '仕組みを決めさせるチケットに、仕組みの説明 (how) が無い'


def mechanism_how_errors(item):
    """決めることか題に仕組みの語があり、how が空なら注意を返す"""
    if str(item.get('how') or '').strip():
        return []
    if not MECHANISM_WORDS.search(f"{item.get('title') or ''} {item.get('decide') or ''}"):
        return []
    return [f'{MECHANISM_HOW_MARK}: 仕組みを決めさせるチケットは how に「選ぶと AI が次に何をするか」を短く書き、仕組み (何を入れて・どう処理して・何が出るか) は本文か図で見せる。本人が仕組みを読めないと判断できない']


# ---- 灰色の欄 (how) と選択肢の説明に説明を詰め込まない (ITEM_ERRORS。止める) ----
# how は画面で題の下に、選択肢の説明は選択肢の名前の下に、灰色の小さい字で出る。ここに説明を詰め込むと、読む側は読まずに流すか、
# 小さい字を読み込む手間を負う。how は「選ぶと AI が次に何をするか」の 1 文、選択肢の説明は選ぶと何が良く・何が悪くなるかの 1 行にし、
# 説明・手順・比較・数字の内訳は本文の HTML (開く先 open) か図 (images) へ移す。線は値 gray_text_limits で替える
# (how_chars・how_sentences・option_chars・option_sentences)。字の数に空白と改行は入れない。文の数は、括弧の中を除いた文の終わりの記号 (句点・感嘆符・疑問符) で区切る
HOW_OVERLOAD_MARK = '灰色の欄 (how) に説明を詰め込んでいる'
OPTION_DESC_MARK = '選択肢の説明 (灰色の字) に説明を詰め込んでいる'
OPTION_SPLIT_MARK = '選択肢と同じ物の説明が、本文にもある'
OVERLOAD_LIST_LINE = re.compile(r'^\s*([-・*•●■]|\d+[.)．、]|[①-⑩])')
_SENTENCE_END = '。．!！?？'
_OPEN, _CLOSE = '「『（(【［[', '」』）)】］]'


def gray_text_chars(text):
    """空白と改行を除いた字の数"""
    return len(''.join(str(text or '').split()))


def gray_text_sentences(text):
    """括弧と鉤括弧の外の文の終わり (。!?) で区切った、空でない文の数。URL の中の ? (後ろに英数字や記号が続く) は数えない"""
    text = str(text or '')
    depth, n, cur = 0, 0, ''
    for i, ch in enumerate(text):
        if ch in _OPEN:
            depth += 1
        elif ch in _CLOSE:
            depth = max(0, depth - 1)
        in_url = ch in '!?' and i + 1 < len(text) and (text[i + 1].isascii() and not text[i + 1].isspace())
        if depth == 0 and ch in _SENTENCE_END and not in_url:
            n += bool(cur.strip())
            cur = ''
        else:
            cur += ch
    return n + bool(cur.strip())


def how_without_old_tails(how):
    """how から、以前のスクリプトが how の後ろに書き足した段階 (値 how_old_tail_heads の見出しから後ろ) を除いた文"""
    how = str(how or '')
    for head in layers.value('how_old_tail_heads', ()) or ():
        if head and head in how:
            how = how[:how.index(head)].rstrip()
    return how


def _overload(text, max_chars, max_sentences):
    """線を超えた点の文 (無ければ空)。改行・箇条書き・字の数・文の数"""
    text = str(text or '').strip()
    lines = [x for x in text.splitlines() if x.strip()]
    over = []
    if len(lines) > 1 or any(OVERLOAD_LIST_LINE.match(x) for x in lines):
        over.append(f'{len(lines)} 行' + ('・箇条書き' if any(OVERLOAD_LIST_LINE.match(x) for x in lines) else ''))
    chars, sentences = gray_text_chars(text), gray_text_sentences(text)
    if chars > max_chars:
        over.append(f'{chars} 字 (線は {max_chars} 字)')
    if sentences > max_sentences:
        over.append(f'{sentences} 文 (線は {max_sentences} 文)')
    return '・'.join(over)


GRAY_TEXT_LIMITS = {'how_chars': 60, 'how_sentences': 1, 'option_chars': 60, 'option_sentences': 2}


def gray_text_limits():
    """灰色の字の欄の線 (値 gray_text_limits で一部を替えられる)。値は 1 回だけ読む (窓口の 1 回の処理を重くしない)"""
    out = dict(GRAY_TEXT_LIMITS)
    out.update({k: int(v) for k, v in (layers.value('gray_text_limits') or {}).items() if k in out})
    return out


def options_also_in_body(item):
    """本文の表の行・箇条の行・図の題と、名前が重なる選択肢の名前。名前の 2 字の組の 6 割が、行の頭 (表は 1 列目、箇条は「:」の前) にあれば重なりとする"""
    heads = [str(im.get(k) or '') for im in item.get('images') or [] if isinstance(im, dict) for k in ('title', 'label', 'caption')]
    for line in str(item.get('why') or '').splitlines():
        if line.lstrip().startswith('|'):
            heads.append(line.strip().strip('|').split('|')[0])
        elif OVERLOAD_LIST_LINE.match(line):
            heads.append(re.split('[:：]', line, maxsplit=1)[0])
    rows, out = [_coord_common.text_grams(h) for h in heads], []
    for o in item.get('options') or []:
        name = re.sub(r'[(（]おすすめ[)）]', '', str(o.get('label') or '')).strip() if isinstance(o, dict) else ''
        grams = _coord_common.text_grams(name)
        if len(grams) > 2 and any(len(grams & r) >= 0.6 * len(grams) for r in rows):
            out.append(name)
    return out


def how_overload_errors(item):
    """how が 1 行・how_sentences 文・how_chars 字を超える、または箇条書きなら止める。選択肢の説明も 1 行・
    option_sentences 文・option_chars 字まで (いくつも選ぶチケットは除く)。空の how は見ない (空の注意は mechanism_how_errors)"""
    lim, out = gray_text_limits(), []
    how = str(item.get('how') or '').strip()
    over = _overload(how, lim['how_chars'], lim['how_sentences']) if how else ''
    if over:  # 前の版が how の後ろに書き足した段階は数えない (線を超えたときだけ切って数え直す)
        how = how_without_old_tails(how).strip()
        over = _overload(how, lim['how_chars'], lim['how_sentences']) if how else ''
    if over:
        out.append(f'{HOW_OVERLOAD_MARK} ({over})。how は画面で題の下に灰色の小さい字で出る欄で、選ぶと AI が次に何をするかだけを 1 文で書く。'
                   '縮めて内容を消すのでなく、説明・手順・比較・数字は本文の HTML (開く先 open) か図 (images) へ移す')
    if item.get('multi'):  # いくつも選ぶチケットは、1 件ぶんの説明を全部その選択肢に書く。長さは見ず、説明が本文にも分かれた形を止める
        both = options_also_in_body(item)
        if len(both) > 1:
            out.append(f'{OPTION_SPLIT_MARK}: {"・".join(f"「{x[:24]}」" for x in both[:4])} の {len(both)} 件。本文と選ぶ所を行き来しないと答えられない。'
                       '1 件ぶんの説明を全部その選択肢の description に書き (改行・太字・表・箇条書きを使える。長さの上限は無い)、図は image に入れ、本文と images からその並びを消す')
    for o in [] if item.get('multi') else item.get('options') or []:
        if not isinstance(o, dict):
            continue
        over = _overload(o.get('description'), lim['option_chars'], lim['option_sentences'])
        if over:
            out.append(f'{OPTION_DESC_MARK}: 「{str(o.get("label") or "")[:30]}」({over})。選択肢の説明は名前の下に灰色の小さい字で出る。'
                       '選ぶと何が良く・何が悪くなるかを 1 行で書き、細部・数字の内訳は本文の HTML (開く先 open) か図 (images) へ移す')
    if out:
        out[-1] += layers.note('how_errors')
    return out


# ワークフローの回の番号の形 (コードホストのアダプター)。アダプターが無ければ回の番号を見ない
def run_id_re():
    """文の中のワークフローの回の番号 (コードホストのアダプターの RUN_ID。無ければ何にも当たらない)"""
    return codehost.run_id_pattern() or re.compile(runtime.NEVER)


RECOMMEND_LABEL = re.compile(r'推奨|おすすめ|推し')
BAD_COUNT = re.compile(r'(\d+)\s*(回|件|本)[^。\n]{0,40}(失敗|出せず|出せない|落ち|悪くなった|誤り|崩れ)')
NET_REASON = re.compile(r'差し引き|全体で(は)?(良く|悪く)|それでも|推す理由|おすすめ(の|にする)理由|推奨(の|する)理由|ので推|ため推|直した後は')


def recommend_with_bad_counts_warnings(item):
    """おすすめの選択肢があるチケットで、確認したこと・本文に失敗や悪化の数があるのに、差し引きやおすすめの理由が無いとき注意を出す (止めない)。
    失敗の数を残したまま理由なしにおすすめにすると、本人は良くなるのかを判断できない"""
    if not any(RECOMMEND_LABEL.search(str(o.get('label') or '')) for o in item.get('options') or [] if isinstance(o, dict)):
        return []
    text = ' '.join(str(item.get(k) or '') for k in ('why', 'checked', 'decide'))
    bad = BAD_COUNT.search(text)
    opt_text = ' '.join(str(o.get('description') or '') for o in item.get('options') or [] if isinstance(o, dict))
    if not bad or NET_REASON.search(text + ' ' + opt_text):
        return []
    return [f'おすすめの選択肢があるのに、本文に「{bad.group(0)}」がある。おすすめの形で直ったか (直した後の数)、差し引きで良くなるか、推す理由を 1 行書く']


def stale_run_evidence_warnings(item, run=subprocess.run):
    """確認したことに挙げたワークフローの回が、同じチケットの PR のブランチで流れたのに、PR の今の先頭より前のコミットのとき注意を出す (止めない)。
    「<回の番号> で通った」と書いても、その後に直しが入った今の先頭では流れていないことがある。コードホストに聞くのは回の番号と PR の番号が両方あるときだけ"""
    checked = str(item.get('checked') or '')
    text = ' '.join(str(item.get(k) or '') for k in ('title', 'decide', 'why', 'checked'))
    runs, prs = run_id_re().findall(checked), _coord_common.pr_num_re().findall(text)
    if not runs or not prs:
        return []
    heads = {}
    for n in dict.fromkeys(prs):
        p = codehost.pr_view(n, run=run, repo=_coord_common.pr_repos().get('', ''), fields='head_sha,head,state')
        if p and p.get('state') == 'open':
            heads[p.get('head')] = (n, p.get('head_sha'))
    out = []
    for rid in dict.fromkeys(runs):
        r = codehost.run_view(rid, run=run, repo=_coord_common.pr_repos().get('', ''), fields='head_sha,head_branch,workflow')
        if not r or r.get('head_branch') not in heads:
            continue
        n, head = heads[r['head_branch']]
        if head and r.get('head_sha') and r['head_sha'] != head:
            out.append(f"確認したことの回 {rid} ({r.get('workflow')}) は {codehost.pr_mark()}{n} の前のコミット {r['head_sha'][:9]} で流れた。"
                       f"今の先頭 {head[:9]} で流し直して確認するか、その後に足した変更を本文に書く")
    return out
