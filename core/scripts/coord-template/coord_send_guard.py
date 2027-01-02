"""担当と窓口がシェルで打つコマンドを、流す前に確認する (エージェントのフックが呼ぶ。止める理由の文を返し、通すなら None)。

確認すること:
- 担当が窓口の受信箱へ送る区切りの通知 (受信箱の一般の形の種類 status。担当に見せる文では runtime.word('status_kind') で呼ぶ) は、窓口に頼むことが要る区切りだけを通し、確認だけの報告は担当のカード (dashboard/reports/<担当>.jsonl) に書く。
  受信箱の 1 通ごとに窓口が起き、文脈を全部読み直すので、途中経過を受信箱に入れると窓口が詰まる。
  通すもの: 本文か件名に「窓口に頼むこと: <窓口にしてほしいこと>」の行がある・止まっている・安全の事故・本番への書き込み・
  承認・違反・本人への作業の話・窓口の連絡への返事 (thread)・question など status 以外の種類・本人の言葉を渡す文 (【本人の言葉】)。
  「窓口に頼むこと: なし」と書いた報告と返事はカードへ (前の書き方「窓口の手: なし」も同じ)。監査役・config の script_fixers (窓口のスクリプトを直す担当)・status_children は、途中経過も送れる代わりに 30 分に 1 通まで。
  送った時刻は流れ終えた後 (after_run) で数える。流す前に数えると、ほかの確認に止められて届かなかった 1 通も数える
- 担当が窓口へ送る文: 自分の窓口でない取り組みへ送らない・一覧のチケットを番号で指さない・受付の記録を正本にする窓口 (flow が events) では受信箱へ送らない・
  question には本人の過去の答えを探した跡 (探した決定:) を書く・本人の判断が要る質問は下書き (チケット: <下書き>) で送り、下書きは窓口が一覧に出すときの止める検査
  (注意だけの検査は除く) を通す・書いて残す文の検査 (coord_item_checks.written_text_errors。レイヤーが並べたもの) を通す・
  割り込みで取り消されたツールを本人の拒否と書かない
- 担当は、窓口の決めた順番の表で自分の番が来るまで PR を入れない (merge_order_refusal)
- どのセッションでも: 文を送るコマンドの二重引用符の中にバッククォートを書かない (シェルが実行する)・窓口の一覧を窓口のスクリプトを通さず (StateEdit を直に) 書き換えない・
  窓口の画面のポートを止めない・kill の相手に全員が使うアプリやほかの担当のプロセスを入れない (coord_kill_guard)・本文を入れるファイルが無い・空のまま送らない・担当の worktree に 2 つ目のセッションを立てない・担当は worktree を自分で作らない
実行環境のコマンドの読み方 (どれが送る・返す・worktree を作る・エージェントを起動するコマンドか) はインターフェース runtime.py が持つ。
git はコアの前提で、git のコマンド (git commit・git worktree add) はここで字句のまま読む。
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time

import agent
import coord_lang
import codehost
import coord_kill_guard
import coord_roles
import layers
import machine
import runtime

NOT_RUN_NOTE = '【止めた: この呼び出しは 1 行も実行されていない (&& や ; でつないだ後ろの物も全部)。直して出し直すまで、何も変わっていない】\n'

NEEDS_COORD = coord_lang.pattern('needs_coordinator')
# 「窓口に頼むこと: なし」と書いてあっても inbox に届ける語: 今も止まっている・待っている・安全の事故・本番への書き込み。
# 確認だけの報告の「止まった所を直した」「消したことを確認した」には当てない。製品の流れ・使う仕組みの言い方 (本番へ反映する操作の名前など) は
# レイヤーの値 urgent_anyway (正規表現の並び) で足す (urgent_anyway())
URGENT_ANYWAY_CORE = coord_lang.phrase('urgent')
# 「窓口に頼むこと: なし」「窓口に頼むこと:」(空) は、窓口に頼むことが要らないと担当が書いたもの。同じ行に文を続けた形も読む
NO_COORD_WORK = coord_lang.pattern('no_coordinator_work')


def keep_pattern():
    """窓口に頼むことが要る status の語: 承認・違反・合図・本人への作業・窓口に頼む・待つ・止まっている・判断を求める・PC の資源の空きを待つ"""
    return coord_lang.pattern('keep', CONTAINER=machine.word('container'))


STUCK = coord_lang.pattern('stuck')
DONE_OR_STUCK = coord_lang.pattern('done_or_stuck')
OWNER_WORDS = re.compile(r'【本人の言葉')
# 一覧のチケットを番号で指す言い方。番号は閉じるたびにずれ、窓口がそのまま本人に書くと通じない。本人の言葉を渡す引用の中は見ない
ITEM_NUMBER_REF = re.compile(r'(一覧|ダッシュボード)\s*の?\s*\d+\s*番|\d+\s*番\s*(に|を|で|の項目)')
OWNER_QUOTE_BLOCK = re.compile(r'【本人の言葉[^】]*】.*?(?=【|\Z)', re.S)
STATUS_INTERVAL_S = 1800
STATUS_SENT = 'status-sent.json'  # 30 分に 1 通の担当が最後に送った時刻 (dashboard の下)
DIRECT_SHADOW = 'direct-publish-shadow.jsonl'
SEARCHED = re.compile(r'探した決定\s*[:：]')
DRAFT_PATH = re.compile(r'(?:項目|チケット)\s*[:：]\s*(\S+?\.json)')
# 本人の判断が要る質問 (決めること・本人の承認や判断が要る)。下書き無しで送ると窓口がチケットに書き起こし、担当の言葉が言い直される。
# コードホストの言い方 (PR を出す・マージするなど) と製品の流れ (本番のリリース・検証の環境へ入れるなど) の言い方は、
# どのレイヤーにも置ける値 owner_decision_ask (正規表現の並び) で足す
OWNER_DECISION_ASK = r'本人に聞|本人の(承認|答え|判断)が要る|あなたの(承認|答え|判断)'  # 頭に「<見出しの文字列> 決めること」を使う時に足す (owner_decision_ask)
COORD_DECIDES = re.compile(r'窓口が決める\s*[:：]\s*\S')
CAT_BODY = re.compile(r'^\$\(\s*cat\s+([^\s)]+)\s*\)$')
ASSIGN = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)=([^$`]+)$')
BODY_FROM_FILE = re.compile(r'\$\(\s*cat\s+("[^"]+"|\'[^\']+\'|[^\s)]+)\s*\)')
CORE_BODY_OPTIONS = ((('coord.py', 'send'), '--text'),)
# 文を送る・書くコマンド。git はコアの前提 (git commit の文も書いて残す文として見る)
CORE_TEXT_SENDING = re.compile(r'\bcoord\.py\b|\bcoord-checkpoint\b|\bcoord-decision\b|\bgit\s+commit\b')
STATE_EDIT_CALL = re.compile(r'StateEdit\s*\(')
STATE_EDIT_LOAD = re.compile(r'spec_from_file_location\([^)]*coord\.py|^\s*import\s+coord\b|^\s*from\s+coord\s+import', re.M)
STATE_EDIT_ESCAPE = re.compile(r'#\s*スクリプトの外の書き換え\s*[:：]\s*\S.{5,}')
# ツールの実行が取り消された理由を本人の拒否と書く言い方 (エージェントの取り消しの文は agent.tool_denial_text で足す)
DENIAL_MISREAD = (r'(本人|あなた|ユーザー|利用者)[^。\n]{0,12}(が|に)[^。\n]{0,8}(止め|拒否|断っ|断ら|取り消|キャンセル)|止められ|拒否され|断られ|止めたのは|'
                  r'(取り消し|キャンセル)(た|し)の(は|が)')
# 仕組み (フック・チェック・決まり・制限) に断られた事実の説明の文は、本人の拒否と書いた文として見ない (「送る間隔の決まりにより止められた」)
DENIAL_META = re.compile(r'hook|フック|検査|コマンド|権限|決まり|制限|上限|仕組み|送る前', re.I)
ITEM_REF = re.compile(r'(?:項目|チケット)\s*[:：]\s*(/\S+\.json)')
CORE_SEND_TEXT = r'coord\.py\s+(send|relay|todo\s+edit|broadcast)\b'


def _ask():
    """担当が窓口へ答えを待つ質問として送るメッセージの種類の呼び名 (実行環境の言葉 ask_kind)"""
    return runtime.word('ask_kind')


def _resend_as_ask(text):
    """上限で止めた status の本文に「窓口に頼むこと: <内容>」があれば、質問で送り直すよう言う 1 行 (無ければ空)。
    窓口に頼むことは急ぎでなくても窓口の手が要るので、報告に残しただけだと窓口に届くのが遅れる"""
    if not text or not NEEDS_COORD.search(text) or NO_COORD_WORK.search(text):
        return ''
    return (f'本文に「窓口に頼むこと:」があるので、同じ本文を {_ask()} で送り直す (件名・本文はそのまま。'
            '本文を絶対パスのファイルで渡せば、送る時のチェックが「探した決定:」の行を足す)。')


def _status():
    """担当が窓口へ区切りを通知するメッセージの種類の呼び名 (実行環境の言葉 status_kind)"""
    return runtime.word('status_kind')


def scripts_dir():
    return layers.skill_path('scripts')


def script(name):
    return os.path.join(scripts_dir(), name)


def layer_patterns(key):
    """どのレイヤーにも置ける値 key (正規表現の文字列の並び) を、種類の順 (layers.KINDS) に全部つないだもの"""
    out = []
    for kind in layers.KINDS:
        out += [p for p in (layers.values(kind).get(key) or []) if isinstance(p, str) and p]
    return out


def owner_decision_ask():
    return re.compile('|'.join([re.escape(layers.heading_mark()) + r'\s*決めること', OWNER_DECISION_ASK] + layer_patterns('owner_decision_ask')))


def urgent_anyway():
    return re.compile('|'.join([coord_lang.URGENT_FIELD, f'(?:{URGENT_ANYWAY_CORE})'] + layer_patterns('urgent_anyway')))


def find_child(session_id):
    if scripts_dir() not in sys.path:
        sys.path.insert(0, scripts_dir())
    import coord_report
    return coord_report.find_child(session_id, coord_roles.registry_paths())


def save_report(coord_dir, child, text):
    if scripts_dir() not in sys.path:
        sys.path.insert(0, scripts_dir())
    import coord_report
    coord_report.append_report(coord_dir, child, text)


def message(command):
    return runtime.message_command(command or '')


def is_send(m, *types):
    return bool(m) and m['verb'] == 'send' and (not types or m.get('type') in types)


def option(words, name):
    for i, w in enumerate(words):
        if w == name and i + 1 < len(words):
            return words[i + 1]
        if w.startswith(name + '='):
            return w.split('=', 1)[1]
    return None


def read_text_file(path):
    try:
        with open(os.path.expanduser(path), encoding='utf-8') as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def expand_assigned(path, words):
    """同じコマンドの中で F=<道> と決めた変数を内容に置き換える (F=…; send --body "$(cat $F)" の形)"""
    names = {}
    for w in words:
        m = ASSIGN.match(w.rstrip(';'))
        if m:
            names[m.group(1)] = m.group(2)
    return re.sub(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?', lambda m: names.get(m.group(1), m.group(0)), path)


CD_HEAD = re.compile(r'\s*cd\s+("[^"]*"|\'[^\']*\'|[^\s;&|]+)\s*(?:&&|;)')


def command_dir(command, cwd=None):
    """コマンドの頭の「cd <場所> &&」(「;」も、いくつ続いても) を当てた後の場所。相対の本文のファイルはここから読む。
    cwd は呼び出しの前の場所 (無ければこの処理の場所)。置き換えきれない変数があれば、そこで当てるのをやめる"""
    here = cwd or os.getcwd()
    at = 0
    while True:
        c = CD_HEAD.match(command or '', at)
        if not c:
            return here
        to = shell_path(os.path.expanduser(c.group(1).strip('"\'')), here)
        if not to:
            return here
        here = os.path.normpath(os.path.join(here, to))
        at = c.end()


def file_at(path, command, cwd=None):
    """本文のファイルの道を、コマンドの頭の cd を当てた後の場所から読んだ絶対の道にする"""
    path = os.path.expanduser(path)
    return path if os.path.isabs(path) else os.path.join(command_dir(command, cwd), path)


# 送る時のチェックが本文のファイルの末尾に足す「探した決定:」の区切り (search_into_body_file)。中は本人の過去の答えのコピーで、担当が書いた文ではない
AUTO_SEARCHED_HEAD = '探した決定: (送る時のチェックが '
AUTO_SEARCHED = re.compile(r'\n*(?:' + re.escape(AUTO_SEARCHED_HEAD) + r'|探した決定: \(送る時の検査が )[^\n]*\)[\s\S]*\Z')  # 後ろは前の見出し (残っている本文のファイルのため)


def message_text(command, m=None, cwd=None, own=False):
    """送る・返す文の件名と本文。本文は本文の欄の文字・本文のファイル・"$(cat <ファイル>)" のファイルから読む。
    own: 担当が書いた文だけを見るチェックのとき、送る時のチェックが足した「探した決定:」の区切りを外す (中の本人の過去の答えを、担当の質問や言い方と読み違えない)
    相対の道は、コマンドの頭の「cd <場所> &&」を当てた後の場所から読む (cwd は呼び出しの前の場所)。
    ほかのシェルの置き換え (ヒアドキュメント・`…`・内容の分からない変数) があれば読めないので None"""
    m = message(command) if m is None else m
    if not m or not m.get('parsed') or '<<' in command or '`' in command:
        return None
    try:
        all_words = shlex.split(command)
    except ValueError:
        return None
    subject, body, body_file = m.get('subject'), m.get('body'), m.get('body_file')
    if body_file is not None:
        body = read_text_file(file_at(expand_assigned(body_file, all_words), command, cwd))
        if body is None:
            return None
    elif body is not None and '$' in body:
        c = CAT_BODY.match(body.strip())
        body = read_text_file(file_at(expand_assigned(c.group(1), all_words), command, cwd)) if c else None
        if body is None:
            return None
    if subject is not None and '$' in subject:
        return None
    if subject is None and body is None:
        return None
    if own and body:
        body = AUTO_SEARCHED.sub('', body)
    return '\n'.join(x for x in (subject, body) if x)


def item_number_ref(text):
    text = OWNER_QUOTE_BLOCK.sub(' ', text)
    text = '\n'.join(x for x in text.splitlines() if not x.lstrip().startswith('>'))
    m = ITEM_NUMBER_REF.search(text)
    return m.group(0) if m else None


def to_coordinator(command, config, m=None):
    """宛先が窓口か。窓口の取り組み宛て・宛先をシェルの変数で書いたもの (担当が送る相手は窓口だけ)・窓口のセッション宛て"""
    own = runtime.run_handle(config.get('run_id'))
    if own in command:
        return True
    m = message(command) if m is None else m
    to = (m or {}).get('to') or ''
    if '$' in to:
        return True
    sess = coord_roles.coordinator_session(config)
    norm = lambda v: re.sub(r'[^0-9a-z]', '', runtime.session_key(v))  # noqa: E731
    return bool(sess) and bool(norm(sess)) and norm(sess) in norm(to.split(':', 1)[-1])


def last_sent(coord_dir):
    return coord_roles.read_json(os.path.join(coord_dir, 'dashboard', STATUS_SENT), {}) or {}


def record_sent(coord_dir, child, now):
    sent = last_sent(coord_dir)
    sent[child] = now
    path = os.path.join(coord_dir, 'dashboard', STATUS_SENT)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(sent, f)
    os.replace(path + '.tmp', path)


def rate_limited(config):
    """窓口へ status を送ってよいが 30 分に 1 通までの担当"""
    return coord_roles.script_fixers(config) | set(config.get('status_children') or []) | ({config['auditor']} if config.get('auditor') else set())


def _no_coord_work(text):
    return text is not None and NO_COORD_WORK.search(text) and not urgent_anyway().search(text) and not OWNER_WORDS.search(text)


def _card_report_note():
    return (f'窓口に頼むことの無い報告 (進捗・確認・済んだ・差し替え不要・答え待ちのまま) は、次から {script("coord-report")} "<何をした・次に何をする>" で残す'
            '(区切りの通知で送ると、この呼び出しごと止まる)。')


def reply_decision(command, session_id, find, save, m, cwd=None):
    """担当が窓口の連絡に返す文も、「窓口に頼むこと: なし」ならカードに書いて inbox に入れない。行の無い返事・窓口に頼むことが要る返事は今どおり届ける"""
    found = find(session_id) if session_id else None
    if not found:
        return None, None
    coord_dir, config, child = found
    if not config.get('child_reports'):
        return None, None
    text = message_text(command, m, cwd)
    if _no_coord_work(text):
        save(coord_dir, child, text[:2000])
        return (f'「窓口に頼むこと: なし」の返事は窓口の inbox に入れず、{child} のカードに書いた (窓口は coord.py reports でまとめて読む)。送り直さない。'
                f'この呼び出しにつないだ後ろのコマンドは流れていないので、それだけ流し直す。{_card_report_note()}'
                '窓口に判断・作業を頼むなら「窓口に頼むこと: <窓口にしてほしいこと>」と書いて送り直す。'), text
    return None, None


# 本文が読めないときに「coord-report で残す」と案内すると、従った後に「質問で送り直す」と返り、同じ文を 3 回書かせた
UNREADABLE_BODY = ('本文のパスを変数や置き換えで書いているので、チェックが読めない。本文を先にファイルに書き、'
                   '--body-file に変数を使わない絶対パスを書いて、同じ送信を流し直す。')


def decision(command, session_id, find=find_child, save=save_report, now=None, record=record_sent, cwd=None):
    """(止める理由, カードに残した本文) を返す。通すなら (None, None)。
    record は 30 分に 1 通の数に入れる関数。流す前の確認では何もしない関数を渡し、流れ終えた後 (after_run) で数える"""
    m = message(command)
    wrong = wrong_run_refusal(command, session_id, find)
    if wrong:
        return wrong, None
    if is_send(m, 'status', 'question'):
        numbered = number_refusal(command, session_id, find)
        if numbered:
            return numbered, None
    events = events_refusal(command, session_id, find)
    if events:
        return events, None
    if is_send(m, 'question') and not m['thread']:
        unsearched = unsearched_question_refusal(command, session_id, find, cwd=cwd)
        if unsearched:
            return unsearched, None
    if is_send(m, 'question'):
        draft = draft_refusal(command, session_id, find, cwd=cwd) or direct_ask_refusal(command, session_id, find) or missing_draft_refusal(command, session_id, find)
        if draft:
            return draft, None
    if is_send(m, 'status', 'question'):
        stop = self_service_refusal(command, session_id, find, cwd=cwd) or written_text_refusal(command, session_id, find)
        if stop:
            return stop, None
    if m and m['verb'] == 'reply':
        return reply_decision(command, session_id, find, save, m, cwd)
    if not is_send(m, 'status'):
        return None, None
    found = find(session_id) if session_id else None
    if not found:
        return None, None
    coord_dir, config, child = found
    if not config.get('child_reports') or not to_coordinator(command, config, m):
        return None, None
    text = message_text(command, m, cwd)
    seen = command if text is None else text
    # 「窓口に頼むこと: なし」と担当が書いた確認だけの報告は、窓口の連絡への返事でも、30 分に 1 通の担当でも、カードに書いて inbox に入れない
    if _no_coord_work(text):
        save(coord_dir, child, text[:2000])
        return (f'「窓口に頼むこと: なし」の報告は窓口の inbox に入れず、{child} のカードに書いた (窓口は coord.py reports でまとめて読む)。送り直さない。'
                f'この呼び出しにつないだ後ろのコマンド (カードの更新など) は流れていないので、それだけ流し直す。{_card_report_note()}'
                f'窓口に判断・作業を頼むなら「窓口に頼むこと: <窓口にしてほしいこと>」と書いて送り直し、本人に決めてもらうことは {_ask()} で送る。'), text
    # status には「窓口に頼むこと: <窓口にしてほしいこと>」か「窓口に頼むこと: なし」の行を必ず書かせる。確認だけかは担当が一番知っている (語で見分けると取りこぼす)。
    # 窓口の連絡への返事は窓口が答えを待っているので、行が無くても今どおり届ける
    stuck_now = text is not None and STUCK.search(text.split('\n', 1)[0])  # 件名の「止まった」は今の止まり
    if text is not None and not m['thread'] and not NEEDS_COORD.search(text) and not OWNER_WORDS.search(text) and not urgent_anyway().search(text) and not stuck_now:
        save(coord_dir, child, text[:2000])
        return (f'「窓口に頼むこと」の行の無い {_status()} は、窓口の inbox に入れず {child} のカードに書いた。送り直さない。'
                '窓口に判断・作業を頼むときだけ「窓口に頼むこと: <窓口にしてほしいこと>」の行を書いて送り直す。'
                f'この呼び出しにつないだ後ろのコマンドは流れていないので、それだけ流し直す。{_card_report_note()}本人に決めてもらうことは {_ask()} で送る。'), text
    if m['thread']:
        return None, None
    if child in rate_limited(config):
        if OWNER_WORDS.search(seen):
            return None, None
        now = time.time() if now is None else now
        last = last_sent(coord_dir).get(child)
        if last is not None and now - last < STATUS_INTERVAL_S:
            return (f'窓口への {_status()} は 30 分に 1 通にまとめる (前の 1 通から {int((now - last) // 60)} 分)。'
                    f'{int((STATUS_INTERVAL_S - (now - last)) // 60) + 1} 分後の 1 通にまとめて書く。急ぎ・判断が要るものは {_ask()} で送る。本人の言葉を渡す文 (【本人の言葉】) は通る。'
                    + _resend_as_ask(seen)), None
        record(coord_dir, child, now)
        return None, None
    # 「完了」「止まった」は件名 (本文が読めなければコマンドの件名の欄) だけで見る。本文の「テスト完了、続けて実装」は途中経過
    first_line = seen.split('\n', 1)[0] if text is not None else (m.get('subject') or '')
    if urgent_anyway().search(seen) or STUCK.search(first_line):
        return None, None
    if not NO_COORD_WORK.search(seen) and (NEEDS_COORD.search(seen) or keep_pattern().search(seen) or DONE_OR_STUCK.search(first_line)):
        # 窓口に頼むことが要る status も、担当ごとに 30 分に 1 通まで。2 通目からは報告に残す。急ぎは question、本人の言葉は【本人の言葉】で通る
        now = time.time() if now is None else now
        last = last_sent(coord_dir).get(child)
        if last is not None and now - last < STATUS_INTERVAL_S:
            if text is None:
                return (f'窓口への {_status()} は{layers.child_word()}ごとに 30 分に 1 通まで (前の 1 通から {int((now - last) // 60)} 分)。{UNREADABLE_BODY}'
                        f'急ぎ・判断が要るものは {_ask()} で送る。' + _resend_as_ask(seen)), None
            save(coord_dir, child, text[:2000])
            return (f'窓口への {_status()} は{layers.child_word()}ごとに 30 分に 1 通まで (前の 1 通から {int((now - last) // 60)} 分)。この本文は {child} の報告に残した。'
                    + (_resend_as_ask(text) or f'送り直さない。急ぎ・判断が要るものは {_ask()} で送る')), text
        record(coord_dir, child, now)
        return None, None
    resend = ('窓口に頼むことが要るなら (止まった・範囲外を見つけた・手を入れる前など)、本文に「窓口に頼むこと: <窓口にしてほしいこと>」の 1 行を書いて送り直す。'
              f'完了・止まった・承認・違反・本人への作業の話、{_ask()}、窓口の連絡への返事はそのまま届く。')
    head = '窓口に頼むことの要らない途中経過は、窓口の inbox に入れず報告に回す (inbox の 1 通ごとに窓口が文脈全部を読み直す)。'
    if text is None:
        return f'{UNREADABLE_BODY}' + resend, None
    save(coord_dir, child, text[:2000])
    return head + f'この本文は {child} の報告に残した (coord-report と同じ。ダッシュボードの{layers.child_word()}のカードに最後の 1 件が出て、窓口は coord.py reports でまとめて読む)。送り直さない。' + resend, text


def after_run(command, session_id, cwd=None, find=find_child, now=None):
    """流れ終えた (失敗でない) コマンドの後: 送った status を 30 分に 1 通の数に入れ、記録だけの流れと窓口の直の返しを残す。数えたら True"""
    counted = []

    def record(coord_dir, child, at):
        record_sent(coord_dir, child, at)
        counted.append(child)
    decision(command, session_id, find=find, save=lambda *a: None, now=now, record=record, cwd=cwd)
    try:
        record_direct_shadow(command, session_id, find=find, now=now)
    except Exception:  # noqa: BLE001  記録だけの流れが壊れても数えるほうは止めない
        pass
    try:
        record_coord_reply(command, session_id, cwd=cwd, now=now)
    except Exception:  # noqa: BLE001  記録できなくても窓口の返しは止めない
        pass
    return bool(counted)


def record_direct_shadow(command, session_id, find=find_child, now=None):
    """記録だけの流れ: チェックを通った下書きを担当が question で送ったとき、「担当が直接一覧に出していたら」の時刻と内容を残す
    (窓口が実際に出したものと比べ、窓口に集めない形を確認する)。流れ終えた後にだけ呼ぶ"""
    m = message(command)
    if not is_send(m, 'question'):
        return None
    found = find(session_id) if session_id else None
    if not found or not to_coordinator(command, found[1], m):
        return None
    d = DRAFT_PATH.search(message_text(command, m) or command)
    if not d or not os.path.isfile(d.group(1)):
        return None
    with open(d.group(1), encoding='utf-8') as f:
        item = (json.load(f) or {}).get('item') or {}
    row = {'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)), 'child': found[2], 'draft': d.group(1),
           'title': item.get('title'), 'decide': item.get('decide'), 'options': [o.get('label') for o in item.get('options') or [] if isinstance(o, dict)]}
    with open(os.path.join(found[0], 'dashboard', DIRECT_SHADOW), 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    return row


def reply_parts(command, cwd=None):
    """返すコマンドの (返す先の文の id, 本文)。読めなければ None"""
    m = message(command)
    if not m or m['verb'] != 'reply' or '`' in command or not m.get('parsed'):
        return None
    body, body_file = m.get('body'), m.get('body_file')
    if body is None and body_file and '$' not in body_file:
        body = read_text_file(file_at(body_file, command, cwd))
    if not m.get('reply_id') or body is None or re.search(r'\$[({A-Za-z_]', body):  # シェルが展開する本文は、書いた文字と届いた文が違う
        return None
    return m['reply_id'], body


def record_coord_reply(command, session_id, cwd=None, find=coord_roles.coord_dir_of, now=None):
    """窓口が担当へ直に返した文を、受付の記録 (events.jsonl) に coord_send で残す (coord.py send を通らない返しも記録に入れる)。
    返した先の文の id を持つ担当の出来事から、どの担当への返しかを引く。流れ終えた後にだけ呼ぶ"""
    parts = reply_parts(command, cwd)
    if not parts:
        return None
    coord_dir = find(session_id) if session_id else None
    if not coord_dir:
        return None
    msg, body = parts
    path = os.path.join(coord_dir, 'dashboard', 'events.jsonl')
    child = None
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                if msg not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get('child') and msg in (e.get('msg_id'), e.get('thread_id')):
                    child = e['child']
    except OSError:
        return None
    if not child:
        return None
    sys.path.insert(0, coord_dir)
    try:
        import coord_events  # 窓口のフォルダのコピー (番号・同じキーの重なりはそちらに任せる)
        key = f"reply:{msg}:{hashlib.sha1(body.encode('utf-8')).hexdigest()[:12]}"
        return coord_events.add('coord_send', path=path, now_s=now, key=key, child=child, body=body[:500], reply_to=msg, via='reply')
    finally:
        sys.path.remove(coord_dir)


def wrong_run_refusal(command, session_id, find):
    """担当が、自分の窓口でない取り組みへ question・status を送るのを止める (別の窓口に届くと、自分の窓口が取りこぼす)"""
    m = message(command)
    if not is_send(m, 'status', 'question'):
        return None
    found = find(session_id) if session_id else None
    if not found:
        return None
    _, config, child = found
    to = m.get('to') or ''
    own = runtime.run_handle(config.get('run_id'))
    # 宛先をシェルの変数で書いたものは、この時点で値が分からないので見ない
    if not to.startswith(runtime.run_handle('')) or '$' in to or '`' in to or not config.get('run_id') or to == own:
        return None
    return (f'{child} の窓口の宛先は {own}。{to} はほかの窓口の宛先なので、送っても窓口に届かない。宛先を {own} にして送る '
            '(窓口の宛先は、窓口のフォルダの config.json の run_id から作る)')


def events_refusal(command, session_id, find):
    """受付の記録を正本にする窓口 (config の flow が events) の担当が、窓口の inbox へ status・question を送るのを止め、受付の記録に残る道へ案内する。
    inbox は読んだら済みの扱いで、読み落とした件が残らない"""
    m = message(command)
    if not is_send(m, 'status', 'question'):
        return None
    found = find(session_id) if session_id else None
    if not found:
        return None
    _, config, _ = found
    if config.get('flow') != 'events' or not to_coordinator(command, config, m):
        return None
    return ('この窓口は受付の記録を正本にしている。窓口の inbox へは送らず、記録に残る道で渡す: '
            f'本人に聞くことは {script("coord-checkpoint")} ask <名前> (coord-checkpoint list --kind で作ったチケット)、'
            f'窓口に頼むことが要る区切り (止まった・範囲外・ぶつかる・窓口に頼む・完了) と窓口の連絡への返事・手の要らない途中経過は '
            f'{script("coord-report")} "<本文>" (担当のカードに残り、窓口が coord.py reports で読む)')


SEARCH_WORD = re.compile(r'[A-Za-z][A-Za-z0-9_-]{3,}')


PWD_VAR = re.compile(r'\$\{?PWD\}?')


def body_file_path(command, cwd=None):
    """本文のファイル (--body-file) の道を、同じ呼び出しの 変数=…・$PWD・頭の cd を当てた絶対の道にする。
    本文をファイルで渡していなければ None。置き換えきれない変数が残れば、残したまま返す"""
    path = (message(command) or {}).get('body_file')
    if not path:
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        words = []
    path = PWD_VAR.sub(lambda _: command_dir(command, cwd), expand_assigned(path, words))
    return path if '$' in path else file_at(path, command, cwd)


def search_into_body_file(command, coord_dir, child, limit=5, cwd=None):
    """本文をファイルで渡した question なら、件名と本文のチケット・作業の名前 (英数字の語) と担当の名前で本人の過去の答えを探し、
    「探した決定:」の行を本文のファイルに足す。足したら True。担当が coord-decision find を打ち、止められて送り直す往復を、送る時のチェックが代わりにする。窓口は足した行を読んで、当てはまる答えがあれば質問を一覧に出さずに返す"""
    m = message(command)
    path = body_file_path(command, cwd)
    if not path or not os.path.isabs(path) or not os.path.isfile(path) or not coord_dir:
        return False
    try:
        import coord_decisions as cd
        dash = os.path.join(coord_dir, 'dashboard')
        rows = cd.read_rows(dash)
        rows = rows + cd.answer_rows(dash, rows)
        reports, items = cd.read_reports(dash), cd.read_items(dash)
        text = f"{m.get('subject') or ''}\n{read_text_file(path) or ''}"
        words = list(dict.fromkeys([child] + [w for w in SEARCH_WORD.findall(text) if '-' in w or '_' in w]))[:6]
        hits = list(dict.fromkeys(h for w in words for h in cd.search(rows, [w], limit, reports, items, chars=200, how=cd.coord_how)))[:limit]
    except Exception:
        return False  # 探せなければ今までどおり担当に探させる
    head = f"{AUTO_SEARCHED_HEAD}coord-decision find {' '.join(words)} で探した) "
    line = head + ('\n' + '\n'.join('  ' + ' '.join(str(h).split()) for h in hits) if hits else f"無し ({' '.join(words)})")
    try:
        with open(path, 'a', encoding='utf-8') as f:
            f.write('\n\n' + line + '\n')
    except OSError:
        return False
    return True


def unsearched_question_refusal(command, session_id, find, cwd=None):
    """担当が窓口へ送る question に「探した決定:」の行が無ければ止める (窓口に聞く前に、本人の過去の答えを自分で探す)。
    監査役・窓口のスクリプトを直す担当と、本人の言葉を渡す文は除く"""
    found = find(session_id) if session_id else None
    if not found or not to_coordinator(command, found[1]):
        return None
    _, config, child = found
    if child in rate_limited(config):
        return None
    seen = message_text(command, cwd=cwd) or command
    if SEARCHED.search(seen) or OWNER_WORDS.search(seen):
        return None
    if search_into_body_file(command, found[0], child, cwd=cwd):
        return None
    path = body_file_path(command, cwd)
    if path and ('$' in path or not os.path.isfile(path)):
        # 作るのと送るのを 1 回の呼び出しでつなぐと、チェックが動く時にはまだファイルが無い
        return (f'止めた理由: 本文のファイル {path} がまだ無い (同じ呼び出しで作っているか、道の変数をチェックが読めない)。'
                '送る時のチェックは呼び出しの前に動くので、まだ無いファイルには「探した決定:」の行を足せない。'
                'ファイルを別の呼び出しで先に作ってから、送るだけを呼び直す (道は絶対パスか、同じ呼び出しで 変数=… と決めた変数で書く)。'
                '先にあるファイルなら、送る時のチェックが本人の過去の答えを探して行を足す')
    return ('止めた理由: 窓口への質問の件名と本文 (本文のファイルを含む) に「探した決定:」の行が無い (このチェックは、coord-decision find を流したかではなく、この行があるかだけを見る)。'
            f'窓口に聞く前に、本人の過去の答えを探す: {script("coord-decision")} find <語>... (全部の担当への本人の答えから探す)。'
            '見つかったら、それに従って進め、窓口には聞かない。見つからない・当てはまらないときだけ、質問の本文に'
            '「探した決定: <見つかった id と、当てはまらない理由>」か「探した決定: 無し (<探した語>)」の 1 行を足して送り直す。'
            '本文を絶対パスのファイル (--body-file) で渡せば、送る時のチェックがチケット・作業の名前で探して行を足す')


def draft_errors(coord_dir, path):
    """担当の下書きに、窓口が一覧に出すときと同じ止めるチェックだけを掛ける (coord-checkpoint check と同じ)。注意だけのチェックでは止めない"""
    if scripts_dir() not in sys.path:
        sys.path.insert(0, scripts_dir())
    import coord_checkpoint
    with open(path, encoding='utf-8') as f:
        item = (json.load(f) or {}).get('item') or {}
    common = coord_checkpoint.load_common(coord_dir)
    import coord_trials
    with coord_trials.quiet():  # 担当の下書きを先に見るだけ。窓口が出すときに数える
        return common.split_gate(coord_checkpoint.item_errors(common, item))[0]


PWD_HEAD = re.compile(r'^\$(?:PWD\b|\{PWD\})')


def quote_at(command, at):
    """コマンドの at 文字目が単引用符の中 ('single')・二重引用符の中 ('double')・どちらでもない (None) か"""
    state, i = None, 0
    while i < min(at, len(command)):
        ch = command[i]
        if state == 'single':
            state = None if ch == "'" else state
        elif ch == '\\':
            i += 1
        elif state is None and ch == "'":
            state = 'single'
        elif ch == '"':
            state = None if state == 'double' else 'double'
        i += 1
    return state


def shell_path(path, cwd):
    """シェルが二重引用符の中で置き換えた後のパス ($PWD は担当の場所、ほかの変数は環境)。置き換えきれなければ None"""
    path = PWD_HEAD.sub(lambda _: cwd, path, count=1)
    path = os.path.expandvars(path)
    return None if '$' in path else path


def not_absolute_draft(path, cwd=None):
    """「チケット:」の下書きのパスが絶対パスでないときの文。単引用符の中の $PWD・~・相対のパスは、窓口がこの文を読む場所では開けない
    (「下書きが無い」と返すと、担当が下書きを作り直す往復が起きる)"""
    cwd = cwd or os.getcwd()
    fixed = shell_path(path, cwd)
    if fixed is not None:
        fixed = os.path.normpath(os.path.join(cwd, os.path.expanduser(fixed)))
    if fixed is None:
        hint = ''
    elif os.path.isfile(fixed):
        hint = f'置き換えた後のパス: {fixed}'
    else:
        hint = f'置き換えた後のパス: {fixed} (そのパスにも下書きが無い。coord-checkpoint list で作る)'
    return (f'「チケット:」の下書きのパス {path} を絶対パスで書く。窓口はこの文を別の場所で読むので、$PWD・~・相対のパスのままでは下書きを開けない。'
            + hint)


def draft_refusal(command, session_id, find, check=draft_errors, cwd=None):
    """担当が「チケット: <下書き>」を書いた question を送るとき、下書きが窓口のチェックを通らなければ止める (担当が自分で直せる欠けを窓口に見つけさせない)"""
    found = find(session_id) if session_id else None
    if not found or not to_coordinator(command, found[1]):
        return None
    text = message_text(command)
    d = DRAFT_PATH.search(text or command)
    if not d:
        return None
    path = d.group(1).strip('\'"')
    cwd = cwd or os.getcwd()
    # 本文がコマンドの中にそのまま書いてあり、単引用符の外なら、シェルが $PWD などを置き換えてから送る (窓口には絶対パスで届く)
    if text is None and '$' in path and quote_at(command, d.start(1)) != 'single':
        expanded = shell_path(path, cwd)
        if expanded is None:
            return None  # 同じコマンドで決めていない変数は、この時点で分からない
        path = expanded
    if not os.path.isabs(path):
        return not_absolute_draft(path, cwd)
    if not os.path.isfile(path):
        return f'チケットの下書き {path} が無い。coord-checkpoint list で作ってから送る'
    errors = check(found[0], path)
    if not errors:
        return None
    return ('チケットの下書きが、窓口が一覧に出すときのチェックを通らない。直してから送る (coord-checkpoint check <名前> で同じチェックを掛けられる):\n  '
            + '\n  '.join(errors[:8]))


COORD_ASK_LINE = re.compile(r'窓口に頼むこと\s*[:：]\s*([^\n]+)')
SELF_SERVICE_ASK = re.compile(r'(?:し|流し|回し|起動し|実行し)て(?:ほしい|欲しい|ください|下さい|もらえ|くれ)|(?:流す|回す|起動する|実行する)\s*[。、]?\s*(?:通ったら|$)')
SELF_CANNOT = re.compile(r'担当でできない理由\s*[:：]\s*\S')
COORD_JUDGES = re.compile(r'よいか|決めて|判断して|順番|[A-Z] か [A-Z] を返')


def self_service_refusal(command, session_id, find, cwd=None):
    """担当が自分で流せる作業 (どの作業かはレイヤーの値 self_service_work の正規表現の並び) を窓口に頼む連絡を止める。
    判断を頼む文・担当でできない理由を書いた文・本人の言葉を渡す文・監査役など (rate_limited) は通す"""
    work = layer_patterns('self_service_work')
    found = find(session_id) if work and session_id else None
    if not found or not to_coordinator(command, found[1]) or found[2] in rate_limited(found[1]):
        return None
    return self_service_error(message_text(command, cwd=cwd, own=True) or '')


def self_service_error(text):
    work = layer_patterns('self_service_work')
    if SELF_CANNOT.search(text) or OWNER_WORDS.search(text):
        return None
    for line in COORD_ASK_LINE.findall(text):
        if any(re.search(w, line) for w in work) and SELF_SERVICE_ASK.search(line) and not COORD_JUDGES.search(line):
            return (layers.note('self_service_refusal', 'この作業は窓口が代行しない。') + '自分で流し、結果も自分で見る (窓口に結果を送らない)。'
                    '自分ではできない事情があるなら、本文に「担当でできない理由: <何が無い・何に断られた>」の 1 行を書けば通る。'
                    'ほかの頼みが一緒なら、その行だけ残して送り直す')
    return None


DIRECT_DRAFT = re.compile(r'/\.scratch/coord-points/([^/]+)\.json$')


def direct_ask_refusal(command, session_id, find):
    """route が live の窓口では、下書きの付いた質問を手で送らず coord-checkpoint ask で一覧に出させる (手で送ると、窓口が先に読んで手で出してしまう)"""
    m = message(command)
    if not is_send(m, 'question'):
        return None
    found = find(session_id) if session_id else None
    if not found or (found[1] or {}).get('route') != 'live' or not to_coordinator(command, found[1], m):
        return None
    d = DRAFT_PATH.search(message_text(command, m) or command)
    name = DIRECT_DRAFT.search(d.group(1).strip('\'"')) if d else None
    if not name:
        return None
    return (f'下書きの付いた質問は手で送らず、{script("coord-checkpoint")} ask {name.group(1)} を流す (その場で一覧に出る。出せないときだけ、理由を付けて窓口へ送る)。'
            '窓口に別に頼むことがあれば、「チケット:」の行を書かずに分けて送る。前のチケットを閉じるなら下書きの closes に書く')


def missing_draft_refusal(command, session_id, find):
    """担当が本人の判断が要る質問を「項目: <下書き>」無しで送るのを止める。監査役・窓口のスクリプトを直す担当・本人の言葉を渡す文・窓口に決めてほしい質問は除く"""
    found = find(session_id) if session_id else None
    if not found or not to_coordinator(command, found[1]):
        return None
    _, config, child = found
    if child in rate_limited(config):
        return None
    return missing_draft_error(message_text(command, own=True) or command)


def missing_draft_error(seen):
    if DRAFT_PATH.search(seen) or OWNER_WORDS.search(seen) or COORD_DECIDES.search(seen):
        return None
    hit = owner_decision_ask().search(seen)
    if not hit:
        return None
    return (f'本人の判断が要る質問 (「{hit.group(0)}」) を下書き無しで送ろうとしている。下書きが無いと窓口がチケットに書き起こし、あなたの言葉が言い直される。'
            f'{script("coord-checkpoint")} list <名前> --kind question --title … --decide … --why … --option "<案>|<説明>" で下書きを作り、'
            'coord-checkpoint check <名前> で直してから、本文に「チケット: <下書きのファイル>」の 1 行を書いて送る。'
            '窓口に決めてほしい質問なら、本文に「窓口が決める: <何を>」の 1 行を書けば通る')


def written_text_refusal(command, session_id, find):
    """担当が窓口へ送る文が、書いて残す文のチェック (窓口のフォルダの coord_common.written_text_errors。レイヤーが並べたもの) に当たれば止める"""
    found = find(session_id) if session_id else None
    if not found or not to_coordinator(command, found[1]):
        return None
    seen = message_text(command, own=True) or command
    if OWNER_WORDS.search(seen):
        return None
    if scripts_dir() not in sys.path:
        sys.path.insert(0, scripts_dir())
    import coord_checkpoint
    common = coord_checkpoint.load_common(found[0])
    errors = common.written_text_errors(seen) if hasattr(common, 'written_text_errors') else []
    if hasattr(common, 'noted'):  # 窓口のコピーが古いと、まだ無い
        common.noted(errors, 'block')
    if not errors:
        return None
    import coord_rewrite
    words = len(set(coord_rewrite.rewrite(seen)[1]))
    fix = f'。このうち {words} 語は、先に coord-report check --fix <本文のファイル> を流すと置き換わる' if words else ''
    return errors[0] + fix + '。本人の答えが要るなら下書きで質問を出す (質問を出しても、答えを待たずに進められる作業は進める)'


def number_refusal(command, session_id, find):
    """担当が窓口へ送る status・question の本文で、一覧のチケットを番号で指していれば止める"""
    found = find(session_id) if session_id else None
    if not found or not to_coordinator(command, found[1]):
        return None
    return number_error(message_text(command, own=True) or command)


def number_error(text):
    hit = item_number_ref(text)
    if not hit:
        return None
    return f'「{hit}」: チケットは題 (何の話か) で指す。番号は閉じるたびにずれ、窓口がそのまま本人に書くと本人には何の話か分からない。題に書き直して送り直す。'


def text_errors(found, text, kind=None):
    """窓口へ送る前の文 text に、送る時と同じ文のチェックを全部掛けた直すことの並び (coord-report check)。
    kind (送る種類) を渡すと、ほかの種類で送るときだけの直すことを外す。渡さなければ、どの種類の分も出す。
    送る時は最初に当たった 1 つで止まるので、ここでは全部を出す。記録・カード・本文のファイルには書かない"""
    coord_dir, config, child = found
    if scripts_dir() not in sys.path:
        sys.path.insert(0, scripts_dir())
    import coord_checkpoint
    import coord_trials
    limited = child in rate_limited(config)
    out = [number_error(text)]
    with coord_trials.quiet():
        common = coord_checkpoint.load_common(coord_dir)
        if not OWNER_WORDS.search(text) and hasattr(common, 'written_text_errors'):
            out += common.written_text_errors(text)
        d = DRAFT_PATH.search(text)
        path = d.group(1).strip('\'"') if d else None
        if path and os.path.isfile(path):
            out += [f'下書き {os.path.basename(path)}: {e}' for e in draft_errors(coord_dir, path)]
    if not limited:
        out.append(self_service_error(text))
        ask = missing_draft_error(text) if kind in (None, _ask()) else None
        out.append(ask and f'{_ask()} で送るとき: {ask}')
    if kind in (None, _status()) and not NEEDS_COORD.search(text):
        out.append(f'{_status()} で送るとき: 「窓口に頼むこと: <窓口にしてほしいこと>」の行が無いので、inbox に入らずカードに残る。頼むことが無ければ coord-report で残す')
    return [str(x) for x in out if x]


# ---- 担当の worktree に 2 つ目のセッションを立てない ----

def parallel_launch_refusal(command, cwd, children=None, ps=None, coords=None):
    """担当か窓口の worktree に、エージェントのセッションがもう開いているのに、もう 1 つ起動するコマンドなら止める理由"""
    selector = runtime.launch_target(command, cwd)
    if not selector:
        return None
    children = coord_roles.coordinator_children() if children is None else children
    coords = coord_roles.coordinator_worktrees() if coords is None else coords
    ps = runtime.worktree_ps(None) if ps is None else ps
    name = runtime.worktree_name_of(selector, ps)
    if name not in children and name not in coords:
        return None
    agents = runtime.open_agent_sessions(ps, name)
    if not agents:
        return None
    # 最後に動いたセッションを出す。1 つ目は止まったままの古いセッションのことがあり、そこへ送ると放置したセッションを動かす
    a = max(agents, key=lambda x: x.get('started') or 0)
    if name not in children:
        # 閉じる前の振り返りは、値 retro_command (担当を閉じる前に流すコマンド) があるときだけ求める。結果のフォルダは値 retro_output (無ければフォルダを言わない)
        retro = bool(layers.value('retro_command'))
        retro_output = str(layers.value('retro_output') or '')
        return (f"{name} は窓口の worktree で、エージェントのセッション「{a.get('title')}」(状態 {a.get('state')}) がまだ開いている。"
                '新しく起動せず、そのセッションへ入力する' + (' (振り返りを流すときも同じ)' if retro else '') + '。'
                'セッションが残っていないときだけ 1 つ起動し、'
                + ((f'振り返りの結果を {retro_output} に残したら' if retro_output else '振り返りを残したら') if retro else '済んだら') + 'そのセッションを閉じる')
    return (f"{name} の worktree には、エージェントのセッション「{a.get('title')}」(状態 {a.get('state')}) がもう開いている。"
            '同じ worktree に 2 つ目のセッションを立てない' + layers.note('parallel_launch_refusal', ' (片方が止まったまま放置になる)') + '。'
            f'役割を分けるなら{agent.word("subagent", "下位のエージェント")}か別の{layers.child_word()}にする。落ちたように見えたら {runtime.cmd("worktree_ps")} で状態を見て、今のセッションに {runtime.cmd("send")} で送る'
            + reset_hint(name))


def reset_hint(name):
    """会話を空にして立て直す案内 (coord.py child reset)。エージェントに会話を空にするコマンドが無ければ空"""
    command = agent.restart_command()
    if not command:
        return ''
    import coord_common  # 引き継ぎの文書の保存先 (HANDOFF_DOC) を coord.py child reset と揃える
    return (f'。会話が長くなって空にしたいなら、新しく起動せず coord.py child reset {name} (今のセッションに {command} を送り、'
            f'{coord_common.HANDOFF_DOC} と取り決めを読ませる{layers.note("reset_hint")})')


# ---- 本文をファイルから入れるコマンド ----

def written_earlier(command, raw_path, option_name):
    """本文の欄より前で、同じパスへ > ・>> ・tee で書いているか"""
    head = command[:command.find(option_name)] if option_name in command else command
    pat = r'(?:>>?|\btee\s+(?:-a\s+)?)\s*["\']?' + re.escape(raw_path) + r'["\']?(?:\s|$|;|<)'
    return re.search(pat, head) is not None


def backtick_in_double_quotes(command):
    """二重引用符の中の、エスケープされていないバッククォートの位置 (無ければ None)。ヒアドキュメントの内容は見ない"""
    state, i = None, 0
    while i < len(command):
        ch = command[i]
        if state is None and command.startswith('<<', i):
            return None  # ここから先はヒアドキュメント。区切りを引用すれば内容はそのまま渡る
        if state == 'single':
            state = None if ch == "'" else state
        elif state == 'double':
            if ch == '\\':
                i += 1
            elif ch == '"':
                state = None
            elif ch == '`':
                return i
        elif ch == "'":
            state = 'single'
        elif ch == '"':
            state = 'double'
        elif ch == '\\':
            i += 1
        i += 1
    return None


def sends_text(command):
    """文を送る・書くコマンド (inbox へ送る・返す・窓口のスクリプト・コードホストへ書く・git commit) か"""
    return bool(CORE_TEXT_SENDING.search(command) or re.search(runtime.pattern('send_or_reply'), command) or codehost.posts_text(command))


def backtick_refusal(command):
    """文を送るコマンドの二重引用符の中のバッククォートは、シェルがコマンドとして実行する (本文に書いたコマンドが送る側で実際に走る)"""
    if not sends_text(command):
        return None
    at = backtick_in_double_quotes(command)
    if at is None:
        return None
    return ('送る文の二重引用符 "…" の中にバッククォート ` がある。シェルが内容をコマンドとして実行する (本文に書いたコマンドが実際に走る)。'
            f'該当: …{command[max(0, at - 30):at + 30]}… 本文を単引用符 \'…\' で囲むか、本文のファイル / "$(cat <ファイル>)" にするか、バッククォートを外す')


def cat_outside_single_quotes(command):
    """単引用符の外に $(cat があるか (シェルが本当にファイルを読むか)"""
    state, i = None, 0
    while i < len(command):
        ch = command[i]
        if state == 'single':
            state = None if ch == "'" else state
        elif ch == '\\':
            i += 1
        elif state is None and ch == "'":
            state = 'single'
        elif ch == '"':
            state = None if state == 'double' else 'double'
        elif command.startswith('$(cat', i):
            return True
        i += 1
    return False


def empty_body_file_refusal(command, cwd=None):
    """担当を作る依頼文・送る文の本文を入れるファイルが無いか空なら、止める理由 (字数では見ない)"""
    if not cat_outside_single_quotes(command):
        return None  # 単引用符の中の "$(cat <ファイル>)" は文字のまま送られる
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    body_options = tuple(runtime.body_options()) + CORE_BODY_OPTIONS
    for i, w in enumerate(words):
        for run, name in body_options:
            if (os.path.basename(w),) + tuple(words[i + 1:i + len(run)]) != run:
                continue
            for c in BODY_FROM_FILE.finditer(option(words[i:], name) or ''):
                path = os.path.expanduser(expand_assigned(c.group(1).strip('"\''), words))
                if '$' in path:
                    continue  # 同じコマンドで決めていない変数の道は、この時点で分からない
                path = file_at(path, command, cwd)  # 頭の「cd <場所> &&」の後の場所から読む
                what = '依頼文' if runtime.creates_workspace(' '.join(run)) else '送る文'
                if not os.path.isfile(path) and written_earlier(command, c.group(1).strip('"\''), name):
                    continue  # 同じコマンドの前の方で書くファイル (cat > q.txt <<EOF …; send --body "$(cat q.txt)")
                if not os.path.isfile(path):
                    return f'{what}の本文を入れるファイル {path} が無い。このまま流すと本文が空になる。ファイルを書いてから流す'
                with open(path, encoding='utf-8', errors='replace') as f:
                    if not f.read().strip():
                        return f'{what}の本文を入れるファイル {path} が空。内容を書いてから流す'
    return None


# ---- worktree を作る ----

def git_worktree_add(command):
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    for i, w in enumerate(words):
        if os.path.basename(w) != 'git':
            continue
        j = i + 1
        while j < len(words) and words[j] in ('-C', '-c', '--git-dir', '--work-tree'):  # git -C <道> worktree add
            j += 2
        if words[j:j + 2] == ['worktree', 'add']:
            return True
    return False


def worktree_create_refusal(command, session_id, find=None):
    """担当のセッションが worktree を作るコマンド (実行環境の CLI・git worktree add) と、実行環境が困るなら担当でないセッションの git worktree add を止める理由"""
    git_add = git_worktree_add(command)
    if not git_add and not runtime.creates_workspace(command):
        return None
    found = (find or find_child)(session_id) if session_id else None
    if not found or found[2] == (found[1] or {}).get('auditor'):
        return runtime.raw_worktree_note() if git_add else None
    return (f'{found[2]} は窓口の{layers.child_word()}なので、 worktree を自分で作らない。孫の worktree は窓口から見えず、マージ済みのブランチや別のリポジトリのまま放置になる。'
            f'別の worktree が要るなら、何のためかを書いて {runtime.cmd("ask")} で窓口に頼む。'
            f'担当のリポジトリでない所に小さな修正を 1 本入れるだけなら、{layers.child_word()}の取り決めの git clone --shared のコピーを使う')


def workspace_placement_refusal(command, session_id, cwd=None, coord_dir=None, checks=None):
    """窓口が打った、この機械に worktree を増やすコマンドの止める理由。判定はレイヤーの登録 WORKSPACE_PLACEMENT
    ((new_workspace の形, 窓口のフォルダ, cwd) → 理由か None)。窓口でないセッションと、別の機械に増やすものには掛けない"""
    new = runtime.new_workspace(command)
    if not new or new.get('elsewhere'):
        return None
    coord_dir = coord_dir or coord_roles.coord_dir_of(session_id)
    if not coord_dir:
        return None
    if checks is None:
        checks = [fn for kind in layers.KINDS for fn in (getattr(layers.impl(kind), 'WORKSPACE_PLACEMENT', None) or ())]
    return next((r for fn in checks for r in [layers.guarded(fn, 'WORKSPACE_PLACEMENT')(new, coord_dir, cwd)] if r), None)


HEREDOC = re.compile(r'^([^\n]*?)(?<!<)<<-?[ \t]*(["\']?)(\w+)\2([^\n]*)\n(?:.*?\n)??[ \t]*\3[ \t]*$', re.M | re.S)
RUNS_BODY = re.compile(r'\b(?:ba|z|da|k)?sh\b|\b(?:ssh|eval|source)\b')


def without_heredocs(command):
    """ヒアドキュメントの本文を外したコマンド。中に例として書いたコマンドは流れない。シェルに渡す・シェルのファイルに書く行の本文は残す"""
    return HEREDOC.sub(lambda m: m.group(0) if RUNS_BODY.search(m.group(1) + m.group(4)) else m.group(1) + m.group(4), command)


def merge_targets(command, patterns, unclear, repo=None, cwd=None, run=subprocess.run):
    """PR を入れるコマンドの (PR の番号か組の並び, 番号を読めない書き方があるか)。1 つの呼び出しに並んだ物を全部見る。
    順番の表のリポジトリ (repo: 値 ordered_merge_repo) でない PR は数えない。コマンドに書いたリポジトリ、無ければ cwd の origin で決め、
    どちらでも決まらないとき (変数・途中で場所が変わる・origin を読めない) は数える。別の PC のフックにもこの関数を写すので、ほかの関数を呼ばない"""
    repo, here = repo or {}, []
    if repo:  # マージの本文と題に書いた番号と URL は、入れる PR ではない
        command = re.sub(repo['command'], lambda c: re.sub(repo['prose'], ' ', c.group(0)), command)

    def other(name):
        return bool(name) and name.lower() != str(repo.get('name') or '').lower()

    def elsewhere():
        if not here:
            here.append(False)
            if cwd and not re.search(r'\b(?:cd|pushd|popd)\b|\s-C\s|[A-Z]_REPO=', command):
                try:
                    url = run(['git', '-C', cwd, 'remote', 'get-url', 'origin'], capture_output=True, text=True, timeout=5).stdout or ''
                except (OSError, subprocess.SubprocessError):
                    url = ''
                m = re.search(repo['origin'], url.strip())
                here[0] = other(m.group(1) if m else '')
        return here[0]

    def ours(m):
        if not repo:
            return True
        text = command[m.start():m.end() + re.search(r'[\n;&|]|\Z', command[m.end():]).start()]
        names = [n for p in repo['written'] for n in re.findall(p, text)]
        if names or re.search(repo['mark'], text):
            return not names or not all(other(n) for n in names)
        return not elsewhere()
    found = [m.group(1) for p in patterns for m in re.finditer(p, command, re.M) if ours(m)]
    return list(dict.fromkeys(found)), any(ours(m) for p in unclear for m in re.finditer(p, command, re.M))


UNCLEAR_MERGE = 'どの PR を入れるコマンドか読めないので、順番を見られない。PR の番号を変数でなく数字で、1 行に書いて流し直す'


def merge_order_refusal(command, session_id, find, is_merged=None, cwd=None):
    """担当が、順番の表 (窓口の coord.py merge-order) で自分の番の来ていない PR を入れるコマンド (レイヤーの値 ordered_merge_commands。
    最初の括弧が PR の番号) と、番号の読めない書き方 (値 ordered_merge_unclear) を止める。マージのスクリプトは順番の表を見ないので、順番はここで守る"""
    if sends_to_people(command):
        return None
    command = without_heredocs(command or '')
    prs, unclear = merge_targets(command, layer_patterns('ordered_merge_commands'), layer_patterns('ordered_merge_unclear'),
                                 layers.value('ordered_merge_repo'), cwd)
    found = find(session_id) if (prs or unclear) and session_id else None
    if not found:
        return None
    if unclear:
        return UNCLEAR_MERGE
    import coord_ask_gates
    me, children = coord_ask_gates.session_names(found[1], found[2]), found[1].get('children') or {}
    return next((why for why in (coord_ask_gates.turn_refusal(pr, os.path.join(found[0], 'dashboard'), is_merged, me, children) for pr in prs) if why), None)


# ---- 窓口の画面と一覧 ----

def dashboard_port_refusal(command, session_id, targets=None):
    """本人の画面 (窓口の server.py) を止める・同じポートで別のサーバーを立てる操作を止める。窓口と、窓口の restart.sh を流すときは通す"""
    if 'restart.sh' in command:
        return None
    for port, pids, coord_session in (coord_roles.dashboard_targets() if targets is None else targets):
        if not port or (coord_session and session_id and coord_roles.key(coord_session) == coord_roles.key(session_id)):
            continue
        kills = re.search(r'\b(kill|pkill|killall|fuser)\b', command)
        hits_port = re.search(rf'(?<!\d){re.escape(port)}(?!\d)', command)
        hits_pid = any(re.search(rf'(?<!\d){p}(?!\d)', command) for p in pids)
        serves = re.search('|'.join([r'http\.server|serve\b|--port|listen'] + layer_patterns('dev_server_patterns')), command)
        if (kills and (hits_port or hits_pid)) or (serves and hits_port):
            return (f'ポート {port} は本人の画面 (窓口の server.py) が使っている。止めたり、同じポートで別のサーバーを立てたりしない。'
                    '自分のサーバーは空いているポートで立てる (python3 -m http.server 0 のようにポート 0 で空きを選ばせるか、使う前に空きを確認する)。'
                    'kill するときは、自分で立てた pid を $! で記録しておいて、それだけを止める')
    return None


def kill_target_refusal(command, session_id, cwd=None):
    """巻き込んで止めてはいけない相手が入る kill なら、止める理由。止めた回は窓口のフォルダに残す (見分け方は coord_kill_guard)"""
    hit = coord_kill_guard.found(command, cwd or os.getcwd())
    if not hit:
        return None
    coord_dir = coord_roles.coord_dir_of(session_id) or (find_child(session_id) or (None,))[0] if session_id else None
    if coord_dir:
        coord_kill_guard.record(coord_dir, session_id, *hit)
    return coord_kill_guard.reason(*hit)


def state_edit_refusal(command):
    """coord.py の StateEdit を直に呼んで一覧の state を書き換えるコマンドを止める (出す前のチェックを通らない)。coord.py に無い書き換えは理由をコメントで書けば通る"""
    # coord を読み込んで動かすコマンドだけを見る。スクリプトのソースを書き換える命令の文字列に StateEdit( が入るのは止めない
    if not STATE_EDIT_CALL.search(command) or not STATE_EDIT_LOAD.search(command):
        return None
    if STATE_EDIT_ESCAPE.search(command):
        return None
    return ('coord.py の StateEdit を直に呼んで一覧を書き換えない。出す・戻す・直すときのチェック (別の目・読みのチェック・本人のコメントへの作り直し) を通らず、'
            '本人に見えるものが確認できないまま出る。'
            'coord.py todo edit <id> --field <欄> (待ちから戻すのは --field reply、種類は --field kind --value question)・todo publish・todo close を使う。'
            '説明・選択肢・図などをまとめて差し替えるなら todo edit <id> --set-file <{"欄": 値} の JSON> で、差し替えた後のチケットにチェックを 1 回掛ける。'
            'coord.py に無い書き換えがどうしても要るときだけ、コマンドに「# スクリプトの外の書き換え: <何を・なぜ coord.py で足りないか>」を書けば通る (監査役が数える)')


# ---- 取り消されたツールを本人の拒否と書かない ----

def denial_pattern():
    extra = agent.tool_denial_text()
    return re.compile(DENIAL_MISREAD + ('|' + extra if extra else ''))


def denial_misread_refusal(command, transcript_path, session_id=None, find=None):
    """担当が、割り込みで取り消されたツールの呼び出しを、本人に止められた・断られたと書いて送るのを止める"""
    m = message(command)
    if not is_send(m, 'status', 'question'):
        return None
    if find and session_id and not find(session_id):
        return None
    text = message_text(command, m, own=True) or ''
    for path in ITEM_REF.findall(text):
        text += '\n' + (read_text_file(path) or '')
    said = re.sub(r'「[^「」]*」', '', text)  # 「…」の中は言い方の引用 (決まりの説明・本人の原文) なので見ない
    said = '。'.join(x for x in re.split(r'[。\n]', said) if not DENIAL_META.search(x))
    if not denial_pattern().search(said):
        return None
    last = agent.last_tool_denial(transcript_path)
    if not last or not last.get('interrupt'):
        return None
    return (f"この会話で最後に取り消されたツールの呼び出しは、取り消しの種類が {last['kind']} ({last.get('at') or '時刻不明'})。これは窓口の連絡が実行の最中に届いた割り込みで、"
            '本人が止めた・断ったのではない。届いた連絡を片付けたら、取り消された同じ実行をやり直す。本人や窓口に「止めたか」「断ったか」を聞かず、'
            '文から「本人に止められた・断られた」の言い方を外して送り直す (担当の取り決め child-protocol.md の「実行が理由なしに取り消されたら」)')


# ---- 窓口が自分への自動の通知に返さない ----

def self_reply_reason(command, own_session, find=None):
    """窓口が、窓口の仕組みが窓口自身に送った自動の通知に返すのを止める理由 (返すと自分の inbox に戻り、窓口がもう 1 回動き出す)。
    返す先の通知の送り手が自分のセッションのときだけ。読めないときは止めない"""
    m = message(command)
    if not own_session or not m or m['verb'] != 'reply' or not m.get('reply_id'):
        return None
    msg = (find or runtime.inbox_message)(m['reply_id'])
    subject = runtime.notice_from_self(msg, own_session)
    if subject is None:
        return None
    return (f"{m['reply_id']} ({subject}) は窓口の仕組みが窓口自身に送った自動の通知。返すと自分の inbox に戻り、"
            f'窓口がもう 1 回動き出す。返さずに次の作業へ進む。{layers.child_word()}や本人に伝えることは send・relay・todo で相手に送る')


# ---- まとめ: 流す前の確認 ----

def note_coord_replying(command, session_id, find=coord_roles.coord_dir_of, now=None):
    """窓口が担当の質問へ返事を流す直前に、その質問の id を残す (coord_child_msgs.mark_replying)。監視はこの記録がある間、保留の文を送らない。
    1 つのコマンドで何件かに返すこともあるので、区切りごとに読む。残した id の一覧を返す"""
    if not (message(command) or {}).get('reply_id'):
        return []
    parts = [message(x) or {} for x in re.split(r'\n|&&|[;|]', command)]
    ids = list(dict.fromkeys(m['reply_id'] for m in parts if m.get('verb') == 'reply' and re.fullmatch(r'[\w-]+', str(m.get('reply_id') or ''))))
    coord_dir = find(session_id) if session_id else None
    if not coord_dir or not ids:
        return []
    import coord_child_msgs
    coord_child_msgs.mark_replying(ids, 'reply', dash=os.path.join(coord_dir, 'dashboard'), now_s=now)
    return ids


def before_run(command, session_id, cwd=None, transcript_path=None):
    """流す前に止める理由 (NOT_RUN_NOTE を付けた文)。通すなら None。確認できなければ通す"""
    try:
        reason = (backtick_refusal(command) or state_edit_refusal(command) or dashboard_port_refusal(command, session_id)
                  or kill_target_refusal(command, session_id, cwd)
                  or worktree_create_refusal(command, session_id) or workspace_placement_refusal(command, session_id, cwd)
                  or empty_body_file_refusal(command, cwd)
                  or parallel_launch_refusal(command, cwd)
                  or merge_order_refusal(command, session_id, find_child, cwd=cwd)
                  or denial_misread_refusal(command, transcript_path, session_id, find_child))
    except Exception:  # noqa: BLE001  確認できなければ止めない
        reason = None
    if not reason:
        try:
            reason, _ = decision(command, session_id, record=lambda *a: None, cwd=cwd)  # 数えるのは流れ終えた後
        except Exception:  # noqa: BLE001  壊れても担当の送信は止めない
            reason = None
    if not reason:
        try:
            note_coord_replying(command, session_id)
        except Exception:  # noqa: BLE001  記録できなくても窓口の返事は止めない
            pass
    return NOT_RUN_NOTE + reason if reason else None


def sends_to_people(command):
    """担当や本人へ文を送るコマンド (inbox へ送る・返す・窓口の coord.py send/relay/todo edit/broadcast) か"""
    return bool(re.search(runtime.pattern('send_or_reply'), command or '') or re.search(CORE_SEND_TEXT, command or ''))
