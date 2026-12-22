"""議事録の取り込みの突き合わせ (coord.py intake done --minutes)。

取り込みの記録 (intake done) が「読んだ」と件数を自己申告するだけだと、拾い漏れを誰も数えない。そこで会議ごとに
突き合わせの表 (Markdown の表。最後の列が作業の記録) を必ず添えさせ、窓口のスクリプトが次を確認する:
  - 表の行は、議事録にある次の作業 (アダプターの minutes_next_steps が返すもの。呼び名は値 minutes_next_steps_name) の件数より少なくない
  - 表の行は、会議 1 時間あたり rows_per_hour() 行より少なくない (文字起こしの最後の時刻から長さを出す)
  - どの行も、最後の列に作業の記録にあるタスクの id があるか、「タスクは不要: <理由>」と書いてある (前の書き方「行は不要」も受ける)。「無し」「一部」・id の無い「あり」は止める
  - 「タスクは不要」は not_needed_max_share() (既定は半分) まで
  - 表のファイルの 1 行目に、文字起こしの最後の時刻 (アダプターの minutes_last_stamp が返すもの) がある。まとめだけを読んで
    文字起こしを途中までしか読まない取り込みを止める
よくある漏れ: 本人宛てだけに絞る・本人に出さない件を作業の記録にも足さない・作ると決まっていない要望を 1 段落にまとめる・
要約で数件に縮める。全部の行のタスクの id と「タスクは不要」の上限、1 時間あたりの下限、表をファイルで渡すことで止める。
表の作り方: 文字起こしを全部読み、重なりを 1 件にまとめる (何人で読むかなどの渡し方はレイヤーの決まりに書く)。

議事録の読み方 (何で読むか・議事録の形) はアダプターの関数が持つ (layers.impl_value で読むので、どのレイヤーに置いてもよい。多くはプロジェクト):
  minutes_doc_id(ref) → 文書の id か None・read_minutes(id) → 本文か None・minutes_next_steps(本文) → [次の作業]・
  minutes_hours(本文) → 会議の長さ (時間)・minutes_last_stamp(本文) → 文字起こしの最後の時刻の文字か None・
  minutes_read_error() → 読めなかったときの文
アダプターが無ければ、議事録を読まずに表だけを確認する。
"""
import re

import layers

# タスクの id の形: 大文字 1 字-語-数 (例 S-alpha-12)。窓口ごとの id の付け方はレイヤーの値 ledger_id_pattern (正規表現。group(1) が id) で替える。
# 数の後ろに続く語 (-followups・-2 など) も id に含める。前後の境目は英数字とハイフンで見る (\b は日本語も語の文字と見るので、
# 「行S-x-12」や「S-x-12の」を拾えない)。後ろに語の続く id を、数までの短い id と拾うと intake done が止まる
LEDGER_ID_DEFAULT = r'(?<![A-Za-z0-9-])([A-Z]-[A-Za-z0-9][A-Za-z0-9-]*-\d+[a-z]?(?:-[A-Za-z0-9]+)*)(?!-?[A-Za-z0-9])'


def ledger_id():
    return re.compile(layers.value('ledger_id_pattern') or LEDGER_ID_DEFAULT)


NOT_NEEDED = re.compile(r'^\s*(?:タスク|行)は不要\s*[:：]\s*(\S.{5,})')
MINUTES_WORDS = ('議事録', 'ミーティング', '会議', 'メモ')


def minutes_word():
    """読んだものの名前に入っていたら議事録と見る語 (一般の語に、レイヤーの値 minutes_words の語を足す。大文字と小文字は見分けない)"""
    return re.compile('|'.join(re.escape(w) for w in MINUTES_WORDS + tuple(layers.value('minutes_words') or ())), re.I)
NOTHING_NEW = re.compile(r'新規なし|新しい(メモ|議事録)?\s*(無し|なし)|会議なし|会議無し|なし\)|無し\)')


def _call(name, *args, default=None):
    """アダプターの関数 name (後のレイヤーが勝つ) を呼ぶ。どのレイヤーにも無ければ default"""
    fn = layers.impl_value(name)
    return fn(*args) if fn else default


def can_read():
    """議事録を読むアダプター (read_minutes) があるか"""
    return layers.impl_value('read_minutes') is not None


def find_minutes(words):
    """題か本文に words を含む議事録の文書 [(日付, 題, URL)] (議事録を探すアダプター find_minutes。ショートカットなどのコピーは返さない)。
    アダプターが無い・読めなければ None"""
    return _call('find_minutes', words)


def doc_id(ref):
    """議事録の URL か id から文書の id。アダプターが無ければ ref をそのまま (空なら None)"""
    return _call('minutes_doc_id', ref, default=str(ref or '').strip() or None)


def next_steps(text):
    """議事録にある次の作業の箇条 (アダプターの minutes_next_steps)。アダプターが無ければ空"""
    return list(_call('minutes_next_steps', text, default=()) or ())


def rows_per_hour():
    """会議 1 時間あたりの表の行の下限 (要約で拾うと全件の数分の 1 に減る)。レイヤーの値 intake_rows_per_hour で替える"""
    return float(layers.value('intake_rows_per_hour', 5))


def not_needed_max_share():
    """「タスクは不要」の割合の上限。これを超えたら止める (拾わない理由で全件を流さない)。レイヤーの値 intake_not_needed_max_share で替える"""
    return float(layers.value('intake_not_needed_max_share', 0.5))


def transcript_hours(text):
    """文字起こしから会議の長さ (時間)。分からなければ 0"""
    return float(_call('minutes_hours', text, default=0.0) or 0.0)


def transcript_end(text):
    """議事録の本文から、アダプターの minutes_last_stamp が返す終わりの時刻。アダプターが無いか、返さなければ None"""
    return _call('minutes_last_stamp', text, default=None) or None


def first_line(md):
    return next((l.strip() for l in str(md or '').split('\n') if l.strip()), '')


def end_stamp_error(end, md):
    """表のファイルの 1 行目に文字起こしの最後の時刻が無ければ、止める理由。先頭の 0 は無くてもよい (01:02:03 と 1:02:03)"""
    if not end:
        return None
    head = first_line(md)
    if any(re.search(rf'(?<![\d:]){re.escape(x)}(?![\d:])', head) for x in {end, re.sub(r'^0(?=\d)', '', end)}):
        return None
    return (f'表のファイルの 1 行目に、文字起こしの最後の時刻 ({end}) が無い。まとめだけでなく文字起こしを最後まで読み、'
            f'1 行目に「文字起こしの最後: {end}」と書いてから表を続ける')


def table_rows(md):
    """Markdown の表の本文の行 (見出しと区切りを除く) の、セルの並び"""
    rows = []
    lines = [l.strip() for l in md.split('\n')]
    sep = lambda x: bool(re.match(r'^\|[\s:|-]+\|$', x))  # noqa: E731
    for i, s in enumerate(lines):
        if not s.startswith('|') or sep(s):
            continue
        # すぐ下が区切りの行なら見出し。表が 2 つ以上あると 2 つ目の見出し (「| 次の作業 | 入れた所 |」) を行と読み、
        # 「作業の記録の欄が『入れた所』」で intake done が止まる
        if i + 1 < len(lines) and sep(lines[i + 1]):
            continue
        cells = [c.strip() for c in s.strip('|').split('|')]
        if cells and cells[0] in ('#', '番号'):
            continue
        rows.append(cells)
    return rows


def row_errors(rows, ledger_ids):
    errs = []
    for cells in rows:
        last = cells[-1] if cells else ''
        head = f"{cells[0]} {cells[3] if len(cells) > 3 else (cells[2] if len(cells) > 2 else '')}"[:50]
        if NOT_NEEDED.match(last):
            continue
        known = [i for i in ledger_ids if re.search(rf'(?<![\w-]){re.escape(i)}(?![\w-])', last)]
        unknown = [i for i in ledger_id().findall(last) if i not in ledger_ids]
        if known and not unknown and not re.match(r'^\s*(無し|なし|一部)', last):
            continue
        if unknown:
            errs.append(f'{head}: 作業の記録に無い id ({", ".join(unknown)})')
        else:
            errs.append(f'{head}: 作業の記録の欄が「{last[:20]}」。タスクを足して id を書くか、「タスクは不要: <理由>」と書く')
    return errs


def check_minutes(pairs, ledger_ids, read_doc=None):
    """pairs: [(議事録の URL か ID, 表の Markdown の本文)]。止める理由の一覧を返す"""
    read_doc = read_doc or (fetch_doc if can_read() else None)
    errs = []
    for ref, md in pairs:
        did = doc_id(ref)
        if not did:
            errs.append(f'{ref}: 議事録の URL か ID が読めない')
            continue
        text = read_doc(did) if read_doc else ''
        if text is None:
            errs.append(f"{ref}: {_call('minutes_read_error', default=None) or '議事録を読めない'}")
            continue
        steps, rows = next_steps(text), table_rows(md)
        if not rows:
            errs.append(f'{ref}: 突き合わせの表に行が無い')
            continue
        if (e := end_stamp_error(transcript_end(text), md)):
            errs.append(f'{ref}: {e}')
        hours = transcript_hours(text)
        floor = max(len(steps), int(hours * rows_per_hour()))
        if len(rows) < floor:
            errs.append(f'{ref}: 表は {len(rows)} 行で、下限 {floor} 行 (「{layers.value("minutes_next_steps_name") or "次の作業"}」{len(steps)} 件・会議 {hours:.1f} 時間 × {rows_per_hour():g} 行) より少ない。'
                        '文字起こしを全部読み、本人以外の宿題・作ると決まっていない要望も 1 件 1 行にする (要約や段落にまとめない)')
        skipped = sum(1 for c in rows if c and NOT_NEEDED.match(c[-1]))
        share = not_needed_max_share()
        if skipped > len(rows) * share:
            over = '半分' if share == 0.5 else f'上限 ({share:.0%})'
            errs.append(f'{ref}: 「タスクは不要」が {skipped}/{len(rows)} 行で{over}を超える。本人に出さない件も作業の記録には足す (出すかと作業の記録に足すかは別)')
        errs += [f'{ref}: {e}' for e in row_errors(rows, ledger_ids)]
    return errs


def needs_minutes(reads):
    """読んだものに議事録が入っていて、「新規なし」でないもの"""
    return [r for r in reads if minutes_word().search(r) and not NOTHING_NEW.search(r)]


def fetch_doc(did):
    """議事録の本文。読めない・アダプターが無ければ None"""
    return _call('read_minutes', did)
