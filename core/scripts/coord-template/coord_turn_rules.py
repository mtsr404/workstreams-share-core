"""窓口・担当・監査役のセッションの節目 (届いた文・応答の終わり・会話の始め直し・選択肢のウィンドウ) で、窓口の決まりを機械で確認する。

エージェントのフックが、節目ごとに次を呼ぶ (どれも文を返し、何もしないなら None):
- 届いた文: ack_context (窓口からの連絡の受け取りを記録する)・interrupt_note (割り込みを止める指示と読み違えさせない。レイヤーの登録 INTERRUPT_NOTES)・
  answers_context (本人の答えの話に、今の答えを添える)
- 応答の終わり: stop_turn (窓口: キューの次の 1 件・担当: 待ち先の無い止まり方・監査役: 次の 1 件と長い報告・どの役でも: 止められたという読み違い)・
  owner_reply_gate (窓口: 本人の言葉に答えないまま終えない)
- 会話の始め: session_start_context (圧縮・始め直しの後に、窓口の決まりと要約と製品の言葉を戻す)
- 選択肢のウィンドウ: ask_ui_reason (窓口・担当・監査役は、本人に問うことを一覧のチケットにする)
- 下位のエージェントを立てる: subagent_step_reason (担当は、渡す作業を分けた作業 (step) として記録してから渡す)
- PR を ready にするコマンド: pr_ready_refusal (レイヤーの登録 PR_READY_CHECKS が、ready の前に済ませる手順の抜けを止める)
本人に見せる文は shown を通す (本人の原文の引用を外す。レイヤーが登録 SHOWN_TEXT_SCRUBS で消す言い方を足せる)。
レイヤーの登録の並び (README の「登録できる名前」。全部の種類を KINDS の順につなぐ): SHOWN_TEXT_SCRUBS (文 → 直した文)・
INTERRUPT_NOTES (届いた文 → 添える文か None)・STOP_MISREAD_CHECKS ((最後の文, 本人の文の一覧) → 差し戻す文か None)・
PR_READY_CHECKS ((PR の番号か None, コマンドを流すフォルダ) → 止める理由の文か None)。
"""
import glob
import hashlib
import importlib.util
import json
import os
import re
import sys
import time

import agent
import codehost
import coord_roles
import layers
import coord_trials
import runtime

read_json = coord_roles.read_json
REPEAT_LIMIT = 2  # 同じ件で 2 度続けて止めたら 3 度目は止めない (何もできない件で止め続けない)


# ---- レイヤーのアダプター ----

def layer_fns(name):
    """どのレイヤーのアダプター (impl.py) にもある登録の並び name (関数の並び) を、種類の順 (layers.KINDS) につないだ一覧。無ければ空"""
    out = []
    for kind in layers.KINDS:
        m = layers.impl(kind)
        out += [fn for fn in (getattr(m, name, None) or ()) if callable(fn)] if m else []
    return out


def layer_list(key):
    """どのレイヤーの値 key (文の並び) も、種類の順 (layers.KINDS) につないだ一覧 (並びを重ねる。layers.value は後ろが勝つだけなので使わない)"""
    out = []
    for kind in layers.KINDS:
        out += [x for x in (layers.values(kind).get(key) or []) if isinstance(x, str) and x] if layers.present(kind) else []
    return out


def scrub(text):
    """本人に見せる文から、本人の原文の引用と日付の経緯を外す (規則はコアの coord_common.scrub_owner_quotes)。
    レイヤーが登録 SHOWN_TEXT_SCRUBS で消す言い方を足せる"""
    if not isinstance(text, str):
        return text
    try:
        from coord_common import scrub_owner_quotes
        text = scrub_owner_quotes(text)
    except Exception:  # noqa: BLE001  消せなくても文は出す
        pass
    for fn in layer_fns('SHOWN_TEXT_SCRUBS'):
        try:
            text = fn(text)
        except Exception:  # noqa: BLE001
            pass
    return text


def shown(obj):
    """dict・list の中の文を全部 scrub に通す"""
    if isinstance(obj, str):
        return scrub(obj)
    if isinstance(obj, dict):
        return {k: shown(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [shown(v) for v in obj]
    return obj


# ---- 会話の記録 ----
# 窓口の仕組みが担当・窓口の会話に入れる文の頭 (本人の発言でない)。窓口のスクリプトの呼び名は layers.scripts_word (使う時に読む)。
# 本人の言葉の記録 (coord_owner_words.not_owner) も、この頭に記録だけの頭を足して使う (定義はここの 1 か所)
def core_injected_heads():
    """窓口の仕組みが会話に入れる文の頭の正規表現の部品 (文字列。頭の ^ は付けない)"""
    return r'ダッシュボードからの自動通知|窓口から(です|:|：|\s*\()|窓口の(?:' + '|'.join(re.escape(w) for w in layers.scripts_words_read()) + rf')からの自動の(?:通知|知らせ)|{re.escape(layers.parent_word())}からの連絡|窓口の担当 \S{{1,40}} (の監視|の見張り)?からです'


def core_not_owner():
    return re.compile(r'^\s*(' + core_injected_heads() + ')')


def injected(text):
    """本人の打った文でない (窓口の仕組み・実行環境・エージェントが入れた) 文か"""
    t = str(text or '')
    return bool(core_not_owner().match(t)) or t.lstrip().startswith(tuple(agent.injected_prefixes()) + tuple(runtime.injected_prefixes()))


def strip_owner_mark(text):
    """本人の文の頭に付く文字列 (レイヤーの値 owner_text_marks。別の端末から送ったことを示す文字列など) を外す"""
    for mark in layer_list('owner_text_marks'):
        if text.startswith(mark):
            return text[len(mark):].lstrip()
    return text


def _epoch(at):
    try:
        return time.mktime(time.strptime(str(at)[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return 0


def turns(path):
    """会話の記録の出来事を [(時刻の秒, 行の id, 種類, 本文)] で (agent.transcript_events の形)。読めなければ空"""
    if not path:
        return []
    try:
        return [(_epoch(at), uid, kind, text) for at, uid, kind, text in agent.transcript_events(path)]
    except (OSError, TypeError, ValueError):
        return []


def human_texts(path, limit=5):
    """会話の記録の、人が打った直近の文 (新しい順。仕組みが入れた文は除く)"""
    out = []
    for _, _, kind, text in reversed(turns(path)):
        if kind == 'user' and text.strip() and not injected(text):
            out.append(text)
            if len(out) >= limit:
                break
    return out


def last_user_text(path):
    return next((text for _, _, kind, text in reversed(turns(path)) if kind == 'user' and text), '')


# ---- 届いた文: 受け取りの記録 ----
ACK_LINE = re.compile(r'\[受け取りの番号 (ev-\d{6}) / ([^\]\n]+)\]')


def acks_in(prompt):
    return ACK_LINE.findall(prompt or '')


def record_ack(ev_id, coord_dir, child):
    """記録に受け取りを書く。初めてなら True、前に受け取り済みなら False、窓口が取り消した連絡なら 'cancelled'。窓口のフォルダが読めなければ None"""
    if not os.path.isfile(os.path.join(coord_dir, 'coord_events.py')):
        return None
    sys.path.insert(0, coord_dir)
    try:
        import coord_events  # noqa: E402
        return coord_events.ack(ev_id, child, path=os.path.join(coord_dir, 'dashboard', 'events.jsonl'))
    finally:
        sys.path.remove(coord_dir)


def ack_context(prompt, child=None, record_fn=record_ack):
    """窓口のスクリプトが担当へ届ける文の末尾の「[受け取りの番号 ev-… / <窓口のフォルダ>]」を拾って受け取りを記録し、
    2 度目の配達・取り消された連絡なら、そう伝える文を返す (同じ指示をもう一度処理させない)"""
    again, cancelled = [], []
    for ev_id, coord_dir in acks_in(prompt):
        try:
            first = record_fn(ev_id, coord_dir.strip(), child)
        except Exception:  # noqa: BLE001  記録に書けなくても担当の作業は止めない
            continue
        if first is False:
            again.append(ev_id)
        elif first == 'cancelled':
            cancelled.append(ev_id)
    parts = []
    if again:
        parts.append(f"【受け取り済みの連絡】{', '.join(again)} は前に受け取って処理した連絡が、送り直しで 2 度届いたもの。"
                     f'同じ指示をもう一度処理しない (送る・直す・作るを繰り返さない)。内容が前と違えば、窓口に {runtime.cmd("ask")} で確認する')
    if cancelled:
        parts.append(f"【取り消された連絡】{', '.join(cancelled)} は、届く前に窓口が取り消した連絡。この連絡のとおりに動かない。"
                     f'迷うなら窓口に {runtime.cmd("ask")} で、受け取りの番号を添えて確認する')
    return '\n'.join(parts) or None


# ---- 届いた文: 割り込み ----

def interrupt_note(prompt, session, paths=None):
    """窓口・担当・監査役のセッションに本人の文が届いたとき、レイヤーの登録 INTERRUPT_NOTES が添える文 (最初の 1 つ) と、
    窓口には NO_QUESTION。無ければ None"""
    text = str(prompt or '')
    if not text.strip() or injected(text) or not coord_roles.in_coord(session, paths):
        return None
    notes = (layers.guarded(fn, '割り込みに添える文')(text) for fn in layer_fns('INTERRUPT_NOTES'))
    out = [next((n for n in notes if n), None), NO_QUESTION if coord_roles.is_coordinator(session, paths) else None]
    return '\n'.join(x for x in out if x) or None


# 窓口が返事を質問で終えないようにする (質問で終えた後の手当ては sync_notices.chat_question_notification)
NO_QUESTION = '【返事を質問で終えない】本人に決めてほしいことは、返事の文で聞かずに一覧のチケットに出す。調査すれば分かることは調査して決める'


# ---- 届いた文・送る文: 本人の答え ----

def answers_context(text, coord_dir):
    """文が本人の答えの話でチケットの id が出てくるなら、そのチケットの answers.json の最新を窓口のフォルダの coord_common.answers_context で引いて返す"""
    if not coord_dir or not os.path.isfile(os.path.join(coord_dir, 'coord_common.py')):
        return None
    sys.path.insert(0, coord_dir)
    try:
        import coord_common as cc  # noqa: E402
        if not cc.ANSWER_TALK.search(text or ''):
            return None
        answers = cc.read_json(os.path.join(coord_dir, 'dashboard', 'answers.json'), [])
        state = cc.read_json(os.path.join(coord_dir, 'dashboard', 'state.json'), {})
        return cc.answers_context(text, answers, state)
    finally:
        sys.path.remove(coord_dir)


# ---- 選択肢のウィンドウ ----
def asked_for_choices():
    """本人が選択肢で聞いてと頼む言い方 (値 owner_asked_for_choices。使う時に読む。無ければ空で、どの担当も外さない)。
    sync_live.owner_asked_for_choices と同じ値"""
    return tuple(w for w in (layers.value('owner_asked_for_choices') or ()) if isinstance(w, str) and w)


def ask_ui_reason(session, cwd=None, transcript_path=None, paths=None):
    """窓口・担当・監査役の会話に選択肢のウィンドウを出させない理由。本人がその会話で選択肢で聞くよう言ったときと、ほかのセッションは None。
    窓口の会話にウィンドウを出すと、窓口がそこで止まり、担当の連絡も本人の答えも捌けなくなる"""
    if coord_roles.is_coordinator(session, paths):
        coord_dir = coord_roles.coord_dir_of(session, paths) or '<窓口のフォルダ>'
        return ('窓口のチャットに選択肢のウィンドウは出さない (窓口がそこで止まり、担当の連絡も本人の答えも捌けなくなる)。本人に決めてほしいことは、'
                f'一覧のチケットにする: {coord_dir}/coord.py todo add (決めること・選択肢・図をチケットに書く)。'
                '本人がチャットで問うたことへの答えは、チャットの本文で返す (選択肢にしない)')
    who = coord_roles.child_role(session, paths, cwd)
    if not who:
        return None
    words = asked_for_choices()
    if any(w in last_user_text(transcript_path) for w in words):
        return None
    # 例外 (本人が頼んだときだけ使える) は、依頼の仕方の値があるときだけ案内する (値が無ければ例外も無い)
    allowed = f'。本人がこの会話で「{words[0]}」と言ったときだけ使える' if words else ''
    if who == 'auditor':
        return ('監査役の会話にも選択肢のウィンドウは出さない。本人に決めてほしいことは coord-checkpoint list で下書きにし、'
                f'check を通して {runtime.cmd("ask")} で窓口へ送る (本文に「チケット: <下書き>」と「探した決定:」){allowed}')
    return (f'窓口の{layers.child_word()}の会話に選択肢のウィンドウは出さない (担当の決まり)。会話で本人に質問を出さない (本文の疑問文も)。'
            f'本人に決めてほしいことは coord-checkpoint list で下書きにし、{runtime.cmd("ask")} で窓口へ送る{allowed}')


# ---- 担当が下位のエージェントに作業を渡す ----
STEP_LINE = re.compile(r'(?mi)^\s*step\s*[:：]\s*(\S+)')


def open_steps_of(coord_dir, child):
    """担当の開いた作業の id の集合。中央が動いていない・読めなければ None"""
    import ledger_central
    return ledger_central.steps_open_if_running(os.path.join(coord_dir, 'dashboard'), child, coord_roles.config_of(coord_dir) or {})


def held_rows_of(coord_dir, child):
    """担当が動かす開いたタスクの id (窓口の state.json のコピーから読む。中央は見ない)"""
    state = read_json(os.path.join(coord_dir, 'dashboard', 'state.json'), {}) or {}
    return [str(r.get('id')) for rows in (state.get('ledger') or {}).values() if isinstance(rows, list) for r in rows
            if isinstance(r, dict) and (r.get('mover') or {}).get('kind') == 'child' and (r.get('mover') or {}).get('name') == child]


def ci_watch_rewrite(command):
    """裏の監視に渡すコマンドの書き換え。書き換えなければ None。
    - coord-ci-watch を名前だけで呼んでいれば、絶対パスにする (スクリプトは PATH に無く、command not found で落ちてから絶対パスで呼び直していた)
    - プロジェクトの CI 待ちのスクリプト (レイヤーの値 ci_watch_script) を直に流すなら、coord-ci-watch を通す形にする。直に流すと通知なくてよい行
      (ci_watch_quiet、通った回の行) も 1 行ごとに担当を起こす"""
    import shlex
    script, cmd = str(layers.value('ci_watch_script', '') or '').strip(), str(command or '')
    watch = shlex.quote(os.path.join(layers.skill_path('scripts'), 'coord-ci-watch'))
    bare = re.sub(r'(?<![\w/.-])coord-ci-watch(?![\w.-])', lambda _m: watch, cmd)
    if bare != cmd:
        return bare
    if not script or 'coord-ci-watch' in cmd:
        return None
    m = re.search(r'(?<![\w/.-])(?:(/[^\s;&|]+?)/|\./)?' + re.escape(script) + r'(?![\w.-])', cmd)
    if not m:
        return None
    return cmd[:m.start()] + watch + (f' --repo-dir {shlex.quote(m.group(1))}' if m.group(1) else '') + cmd[m.end():]


def pr_ready_refusal(command, cwd=None):
    """PR を ready にするコマンド (コードホストのインターフェース codehost.pr_command の 'ready') の前に、レイヤーの登録 PR_READY_CHECKS を
    順に流し、最初に止める理由の文。ready にしないコマンド・登録が無い・どれも止めなければ None。
    ready の後にチェックが流れ直す往復を作らないよう、プロジェクトが ready の前に済ませると決めた手順 (ローカルのチェックの結果を残すなど) の抜けを止める"""
    found = codehost.pr_command(command)
    if not found or found[0] != 'ready':
        return None
    for fn in layer_fns('PR_READY_CHECKS'):
        reason = layers.guarded(fn, 'ready の前のチェック')(found[1], cwd)
        if reason:
            return str(reason)
    return None


def subagent_step_reason(session, tool_name, tool_input, paths=None, lookup=open_steps_of, held=held_rows_of):
    """担当が下位のエージェントに作業を渡すとき、その作業を分けた作業として記録していなければ止める理由。
    依頼の文に「step: <id>」の行が要り、id はその担当の開いた作業。
    通すもの: 窓口・監査役・ほかのセッション / 動かす開いたタスクが無い担当 (分ける先のタスクが無い。調査物・評価の担当など) /
    中央に届かないとき (step: の行の有る無しにかかわらず。記録できないのに止めない)。
    理由: 担当の中の細かい作業が記録に出ないと、分けた細部ができていないのにタスクが済んだ扱いになる (開いた作業が残るタスクは中央が閉じない)"""
    if tool_name not in agent.subagent_tools():
        return None
    found = coord_roles.child_of(session, paths)
    if not found:
        return None
    coord_dir, child = found
    try:
        if not held(coord_dir, child):
            return None
        live = lookup(coord_dir, child)
    except Exception:  # noqa: BLE001  読めなければ止めない
        return None
    if live is None:
        return None
    field = agent.subagent_prompt_field()
    prompt = str((tool_input or {}).get(field) or '') if isinstance(tool_input, dict) else ''
    add = f'{layers.scripts_word()}の coord-report step add "<この依頼で何をするか>" (タスクの下。さらに分けるなら --parent <作業の id>)'
    ids = STEP_LINE.findall(prompt)
    if not ids:
        return (f'下位のエージェントに渡す作業は、先に{add}で記録し、出た id を依頼の文に「step: <id>」の 1 行で書く。'
                '済んだら coord-report step done <id> --evidence "<何で確認したか>"。'
                '開いた作業が残るタスクは閉じないので、分けた細部が済まないまま終わった扱いにならない')
    bad = [i for i in ids if i not in live]
    if bad:
        return (f'依頼の文の step: {", ".join(bad)} は、{child} の開いた作業に無い (閉じたか、別の担当の作業)。'
                f'coord-report step list で開いた作業を見るか、{add}で足す')
    return None


# ---- 会話の始め: 圧縮・始め直しの後 ----
MAX_CHARS = 10000  # 会話の始めに戻す文の上限の既定 (エージェントのフックが自分の上限を渡す)
BRIEF_FRESH_S = 3 * 3600  # restart が要約を書いてから始め直すまでの猶予
BRIEF_SHARE = 5000  # 始め直しで戻す要約の正本の上限 (残りを決まりと製品の言葉に回す)


def rules_path():
    """毎回の判断に効く窓口の決まりの要点 (全文は上限を超えるので、戻すのは要点)"""
    return layers.skill_path('references', 'coordinator-rules-core.md')


def rules_full_path():
    """決まりの全文の場所。コアの全文の後に、レイヤーの決まり layers/<種類>/rules/coordinator-rules.md (あるものだけ) を「、」で並べる
    (持ち主・製品の決まりはレイヤーの rules にあるので、コアの全文だけを読み直しても全文は戻らない)"""
    return '、'.join([layers.skill_path('references', 'coordinator-rules.md')] + layers.rule_files('coordinator-rules.md'))


def layer_rules():
    """外側のレイヤー (個人・プロジェクト・実行環境・エージェント) の要点 layers/<レイヤー>/rules/coordinator-rules-core.md を、
    コアの要点の後ろに付ける。コアの要点にはそこを指す 1 行しか無く、圧縮の後に内容が戻らないため"""
    out = ''
    for kind in reversed(layers.KINDS):  # 効く順の強いもの (後の種類) から
        try:
            with open(os.path.join(layers.doc_dir(kind), 'rules', 'coordinator-rules-core.md'), encoding='utf-8') as f:
                out += '\n\n' + f.read().strip()
        except OSError:
            continue
    return out


def coord_is_outdated(coord_dir):
    """決まりは全部の窓口で共有するが coord.py は窓口ごとのコピーなので、決まりのコマンドが無い古いコピーを見つける"""
    try:
        with open(os.path.join(coord_dir, 'coord.py'), encoding='utf-8') as f:
            return "'publish'" not in f.read()
    except OSError:
        return True


def section(text, heading):
    """heading の行から、同じか上の階層の次の見出しの手前まで"""
    lines = text.split('\n')
    start = next((i for i, line in enumerate(lines) if line.strip() == heading.strip()), None)
    if start is None:
        return ''
    level = len(heading) - len(heading.lstrip('#'))
    end = next((j for j in range(start + 1, len(lines)) if lines[j].startswith('#') and len(lines[j]) - len(lines[j].lstrip('#')) <= level), len(lines))
    return '\n'.join(lines[start:end]).strip()


def domain_excerpt(coord_dir):
    """config.json の domain_docs [{path, heading, git_ref?, file?}] のセクションを抜き書きして (本文, 全文の道の一覧) を返す。
    git_ref があれば git を使って (git はコアの前提) リポジトリのそのコミットから読む"""
    import subprocess
    docs = (read_json(os.path.join(coord_dir, 'config.json'), {}) or {}).get('domain_docs') or []
    parts, paths = [], []
    for d in docs:
        path = os.path.expanduser(d.get('path') or '')
        try:
            if d.get('git_ref'):
                # 作業ツリーのコピーは古いことがあるので、リポジトリの ref から読む
                text = subprocess.run(['git', '-C', path, 'show', f"{d['git_ref']}:{d['file']}"], capture_output=True, text=True, timeout=5, check=True).stdout
                path = f"{path} の {d['git_ref']}:{d['file']}"
            else:
                with open(path, encoding='utf-8') as f:
                    text = f.read()
        except (OSError, subprocess.SubprocessError):
            continue
        if path not in paths:
            paths.append(path)
        part = section(text, d['heading']) if d.get('heading') else text
        if part:
            parts.append(part)
    return '\n\n'.join(parts), paths


def context_after_compact(coord_dir, rules, outdated=False, domain=('', []), limit=MAX_CHARS):
    head = (f'【窓口の決まりを戻した】圧縮の直後なので、次の決まりに沿って動く。最初に {coord_dir} で ./coord.py resume を流し、'
            f'要対応を片付ける。下は要点だけで、全文は {rules_full_path()} にある。次に本人に出す・{layers.child_word()}へ送る前に{agent.word("read_whole", "全文を読む")}。\n')
    if outdated:
        head += f"この窓口の coord.py は決まりより古い。{layers.skill_path('scripts', 'update-coord.sh')} {coord_dir} で差を見て揃える。\n"
    excerpt, paths = domain
    if paths:
        head += f'製品の言葉は要約で薄れる。{layers.child_word()}の題・依頼文・一覧のチケットを書く前に、使う語を下の抜き書きと {" / ".join(paths)} で確認する。\n'
    body = rules[:limit - len(head) - 1]
    if excerpt:
        room = limit - len(head) - len(body) - 40
        body += '\n\n【製品の言葉の抜き書き】\n' + excerpt[:max(room, 0)]
    return f'{head}\n{body}'


def context_after_clear(coord_dir, brief, rules, domain=('', []), limit=MAX_CHARS):
    """始め直しの直後: 要約の正本を先に、決まりの要点を後に戻す"""
    head = (f'【窓口を始め直した】会話は空になった。下の要約の正本 ({coord_dir}/dashboard/brief.md) が続きの正本。'
            f'下は先頭だけなので、最初に{agent.word("read_whole", "全文を読む")}。本人が会話で話した件に答えてから、要約の「進行中の操作」(出しかけのチケットと今の場所) を続け、'
            f'その後はキュー ({coord_dir}/coord.py queue。応答を終えるたびに先頭が渡る) を 1 件ずつ処理する。'
            f'決まりの全文は {rules_full_path()}。\n\n')
    body = brief[:BRIEF_SHARE]
    rest = context_after_compact(coord_dir, rules, False, domain, limit)
    room = limit - len(head) - len(body) - 2
    return f'{head}{body}\n\n' + rest[:max(room, 0)]


def child_context(session, paths=None):
    """担当の会話が圧縮された後に戻す数行 (取り決めの文書の場所・カードの段階・開いたチケット)。担当でなければ None"""
    me = coord_roles.key(session)
    for _, entry in coord_roles.entries(paths) if me else ():
        coord_dir = entry.get('coord_dir') or entry.get('dir')
        cfg = coord_roles.config_of(coord_dir) or {}
        child = next((name for name, sid in (cfg.get('children') or {}).items() if coord_roles.key(sid) == me), None)
        if not child:
            continue
        state = read_json(os.path.join(coord_dir, 'dashboard', 'state.json'), {}) or {}
        card = next((c for c in state.get('children') or [] if isinstance(c, dict) and c.get('key') == child), {})
        items = [f"{t.get('id')}「{str(t.get('title') or '')[:50]}」" for t in state.get('todo') or []
                 if isinstance(t, dict) and t.get('status', 'open') == 'open' and (t.get('child') or t.get('task')) == child]
        lines = [f"この会話は要約された。あなたは窓口「{cfg.get('title') or cfg.get('run_id') or ''}」の{layers.child_word()} {child}。",
                 f"窓口との取り決め (質問・報告・本人の判断の渡し方) は {layers.skill_path('references', 'child-protocol.md')}。要約で細部が抜けたので、送る・止まる前に迷ったら読み直す。",
                 # スクリプトは PATH に無い。名前だけで呼んで command not found になる往復があった
                 'スクリプトは絶対パスで呼ぶ (PATH に無い): ' + ' / '.join(layers.skill_path('scripts', n) for n in ('coord-report', 'coord-checkpoint', 'coord-decision', 'coord-ci-watch'))]
        if card.get('stage'):
            lines.append(f"カードの段階: {card['stage']}")
        if items:
            lines.append('本人の一覧に開いているチケット: ' + ' / '.join(items[:5]) + '。答えは窓口が渡してくる。届くまで同じ質問を出し直さない')
        # 要約で抜けやすい、今の手順と決まり (値 child_compact_lines。例: 確認の環境へ入れるコマンド)。
        # 後のレイヤーが勝つ読み方だと、個人のレイヤーの行がプロジェクトのレイヤーの行を消すので、全部のレイヤーの行をレイヤーの順に足す
        for kind in layers.KINDS:
            lines += [str(x) for x in layers.values(kind).get('child_compact_lines') or [] if x and str(x) not in lines]
        return '\n'.join(lines)
    return None


def session_start_context(session, kind, limit=MAX_CHARS, now=None, paths=None):
    """窓口の会話の始めに戻す文。kind は会話の始まりの一般の種類 (エージェントの起点の名前は、フックがインターフェース agent.session_start_kind で読み替えて渡す):
    'summarized' (圧縮の後)・'cleared' (始め直しの後)・'started' (新しく始めた。要約が直前に書かれていれば始め直しとみなす)・
    None (分からない。圧縮と同じに扱う)。担当には圧縮の後だけ child_context の数行。窓口でも担当でもなければ None"""
    coord_dir = coord_roles.coord_dir_of(session, paths)
    if not coord_dir:
        return child_context(session, paths) if kind in (None, 'summarized') else None
    with open(rules_path(), encoding='utf-8') as f:
        rules = f.read()
    rules += layer_rules()
    brief_path = os.path.join(coord_dir, 'dashboard', 'brief.md')
    now = time.time() if now is None else now
    fresh = os.path.exists(brief_path) and now - os.path.getmtime(brief_path) <= BRIEF_FRESH_S
    if (kind == 'cleared' and os.path.exists(brief_path)) or (kind == 'started' and fresh):
        with open(brief_path, encoding='utf-8') as f:
            return context_after_clear(coord_dir, f.read(), rules, domain_excerpt(coord_dir), limit)
    if kind in (None, 'summarized'):
        return context_after_compact(coord_dir, rules, coord_is_outdated(coord_dir), domain_excerpt(coord_dir), limit)
    return None


# ---- 応答の終わり: 窓口のキュー ----
SEEN = 'stop-hook.json'
QUEUE_FRESH_S = 300  # coord_busy.QUEUE_FRESH_S と同じ。監視が止まって古い列は渡さない


def remember_and_limit(coord_dir, key, reason):
    """同じ key で止めた回数を数え、REPEAT_LIMIT を超えたら止めない"""
    seen_path = os.path.join(coord_dir, 'dashboard', SEEN)
    seen = read_json(seen_path, {}) or {}
    count = seen.get('count', 0) + 1 if seen.get('key') == key else 1
    with open(seen_path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({'key': key, 'count': count}, f)
    os.replace(seen_path + '.tmp', seen_path)
    return None if count > REPEAT_LIMIT else reason


def live_queue(coord_dir, now_s=None):
    """config の coord_queue が live の窓口で、監視が書いた列 (dashboard/coord-queue.json) のうちまだ済んでいない件を渡す順に。
    監視が書いた後に済んだ件 (child-asks done・答えを渡した・下書きを出した) は、ここで読み直して外す。live でなければ None"""
    now_s = time.time() if now_s is None else now_s
    if (read_json(os.path.join(coord_dir, 'config.json'), {}) or {}).get('coord_queue') != 'live':
        return None
    dash = os.path.join(coord_dir, 'dashboard')
    q = read_json(os.path.join(dash, 'coord-queue.json'), {}) or {}
    if not q.get('rows') or now_s - float(q.get('at') or 0) > QUEUE_FRESH_S:
        return []
    done = read_json(os.path.join(dash, 'child-asks.json'), {}) or {}
    pending = {a.get('question_id') for a in read_json(os.path.join(dash, 'answers.json'), []) or [] if isinstance(a, dict) and not a.get('processed_at')}
    drafts = {d.get('id') for d in ((read_json(os.path.join(dash, 'state.json'), {}) or {}).get('todo_drafts') or []) if isinstance(d, dict)}
    still = {'answer': lambda r: r['id'] in pending, 'ask': lambda r: r['id'] not in done, 'draft': lambda r: r['id'] in drafts}
    return [r for r in q['rows'] if still.get(r.get('kind'), lambda r: False)(r)]


def queue_reason(rows):
    head = rows[0]
    rest = f'列にはほかに {len(rows) - 1} 件。' if len(rows) > 1 else ''
    return ('本人が会話で話した件があれば、先にそれに答える (本人の話は列より先)。その後で、キューの次の 1 件: '
            f"{head['title']} ({head['age_min']} 分待ち)。片付け方: {head['how']}。{rest}"
            f'済みは一覧に出した・--re・child-asks done で窓口の{layers.scripts_word()}が見分ける (返信の有無では見ない)')


def coordinator_stop(coord_dir, now_s=None):
    """窓口が応答を終えようとしたとき、キュー (config の coord_queue が live) に件が残っていれば次の 1 件を渡す文。
    config の flow (前のバージョンとの互換の値。legacy・events) は見ない: 今の窓口のスクリプトには作業列 (貸し出し) が無いので、どちらでも止めない"""
    rows = live_queue(coord_dir, now_s)
    if rows:
        return remember_and_limit(coord_dir, f"queue:{rows[0]['kind']}:{rows[0]['id']}", queue_reason(rows))
    return None


# ---- 応答の終わり: 担当の待ち先の無い止まり方 ----
CHILD_SEEN = 'child-stop-hook.json'


def load_wake(coord_dir):
    """見分けの決まりは窓口のフォルダの coord_wake.py (監視が再開させるかの判定と同じもの)。無いフォルダでは止めない"""
    path = os.path.join(coord_dir, 'coord_wake.py')
    if not os.path.exists(path):
        return None
    spec = importlib.util.spec_from_file_location('coord_wake', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def child_stop(coord_dir, child, transcript_path, state=None, answers=None, final_text=None):
    """担当が応答を終えようとしたとき、待ち先の無い止まり方なら続けさせる文。止まってよいのは、答えを待つ質問を出して返っていない・
    カードが終わった・窓口と本人以外の待つ相手がある (見分けは coord_wake.stop_reason)。同じ本文で 2 度止めたら 3 度目は止めない"""
    wake = load_wake(coord_dir)
    if wake is None:
        return None
    dash = os.path.join(coord_dir, 'dashboard')
    state = read_json(os.path.join(dash, 'state.json'), {}) if state is None else state
    answers = read_json(os.path.join(dash, 'answers.json'), []) if answers is None else answers
    open_asks = read_json(os.path.join(dash, 'dep-asks.json'), [])  # 窓口が返していない担当の質問 (監視が書く)
    reason = wake.stop_reason(state, answers, child, transcript_path, open_asks if isinstance(open_asks, list) else [], final_text=final_text)
    if reason is None:
        return None
    text = str(final_text or '').strip() or wake.transcript_tail(transcript_path)['text']
    seen_path = os.path.join(dash, CHILD_SEEN)
    seen = read_json(seen_path, {}) or {}
    key = hashlib.sha1(text[-500:].encode('utf-8')).hexdigest()
    count = seen.get(child, {}).get('count', 0) + 1 if seen.get(child, {}).get('key') == key else 1
    seen[child] = {'key': key, 'count': count}
    try:
        with open(seen_path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(seen, f)
        os.replace(seen_path + '.tmp', seen_path)
    except OSError:
        pass
    return None if count > REPEAT_LIMIT else reason


# ---- 応答の終わり: 監査役 ----
# 定期チェックの通知は手が空いてから届くので、通知の合間に応答を終えると止まったままになる。監査役が応答を終えようとしたら、次の 1 件を上から選ぶ:
#   (1) 期限の来た監査役の点検 (2) 担当へ渡していない本人の発言 (3) 改善の記録が 2 時間無く、次に直す候補がある → patrol
# どれも無ければ止めない (定期チェックを強いても空振りが多い)。同じ件で 2 度止めたら 3 度目は止めない
AUDITOR_SEEN = 'auditor-stop-hook.json'
IMPROVE_QUIET_S = 2 * 3600
AUDITOR_REPORT_MAX = 600


def _ts(at):
    try:
        return time.mktime(time.strptime(str(at)[:16], '%Y-%m-%d %H:%M'))
    except ValueError:
        return None


def improvement_candidates(coord_dir):
    """窓口のフォルダの coord.py で数えた patrol の「次に直す候補」の数。数えられなければ None (今までどおり求める)"""
    if not os.path.isfile(os.path.join(coord_dir, 'coord.py')):
        return None
    sys.path.insert(0, coord_dir)
    try:
        spec = importlib.util.spec_from_file_location('coord_for_stop_hook', os.path.join(coord_dir, 'coord.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, 'improvement_candidate_count', None)
        return fn() if fn else None
    except Exception:  # noqa: BLE001
        return None
    finally:
        sys.path.remove(coord_dir)


def auditor_next(coord_dir, name, now_s):
    """(key, 止める文) か None"""
    dash = os.path.join(coord_dir, 'dashboard')
    state = read_json(os.path.join(dash, 'state.json'), {}) or {}
    # 任せた先の結果を待っている点検 (coord.py check start) は、始めたときに決めた時刻 (started_until) まで数えない
    due = sorted((c for c in state.get('scheduled_checks') or [] if c.get('owner') == name and not c.get('done')
                  and (_ts(c.get('due')) or 0) <= now_s and (_ts(c.get('started_until')) or 0) <= now_s), key=lambda c: str(c.get('due')))
    if due:
        c = due[0]
        return f"check:{c['id']}", (f"期限の来た点検 {c['id']} ({c.get('due')}) をやる: {str(c.get('what'))[:300]} "
                                    f"済んだら {coord_dir}/coord.py check done {c['id']} --note \"<結果>\"。ほかに期限の来た点検 {len(due) - 1} 件")
    trace = read_json(os.path.join(dash, 'owner-words-trace.json'), {}) or {}
    left = [w for w, r in trace.items() if isinstance(r, dict) and r.get('state') == 'open']
    if left:
        held = json.dumps(state.get('ledger') or {}, ensure_ascii=False)
        for f in glob.glob(os.path.join(dash, 'words', '*.md')):
            try:
                with open(f, encoding='utf-8') as fh:
                    held += fh.read()
            except OSError:
                pass
        loose = [w for w in left if w not in held]
        if loose:
            return f"words:{loose[0]}", (f"担当へ渡していない本人の発言が {len(loose)} 件 ({', '.join(loose[:5])})。{coord_dir}/coord.py words list で読み、"
                                         "担当へ渡す (ledger add … --to child:<担当>)・本人に聞くチケットの下書きにして窓口へ・片付いていれば words mark")
    last = 0
    try:
        with open(os.path.join(dash, 'improvements.jsonl'), encoding='utf-8') as f:
            for line in f:
                try:
                    last = max(last, _ts(json.loads(line).get('at')) or 0)
                except ValueError:
                    continue
    except OSError:
        pass
    # 次に直す候補が 0 件なら、改善の記録が無くても求めない (候補が無いのにチェックをこしらえさせない)
    if now_s - last > IMPROVE_QUIET_S and improvement_candidates(coord_dir) != 0:
        return f"improve:{int(last)}", (f"改善の記録が {int((now_s - last) // 3600)} 時間無い。{coord_dir}/coord.py patrol を流し、次に直す候補の上から 1 つ、"
                                        "同じ差し戻しを減らす改善 (注意・自動化・作業の流れ・決まり) を入れて coord.py improve record で残す。止めるチェックを足すかは窓口のチェックの決まりに従う")
    return None


def auditor_report_in_session(coord_dir, final_text):
    """監査役が本人への報告を会話の本文に長く書いて終えるのを差し戻し、一覧のチケットにさせる (同じ本文で 2 回まで)"""
    if len(final_text) <= AUDITOR_REPORT_MAX:
        return None
    seen_path = os.path.join(coord_dir, 'dashboard', 'auditor-report-hook.json')
    seen = read_json(seen_path, {}) or {}
    key = hashlib.sha1(final_text[-800:].encode('utf-8')).hexdigest()
    seen[key] = seen.get(key, 0) + 1
    try:
        with open(seen_path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(seen, f)
        os.replace(seen_path + '.tmp', seen_path)
    except OSError:
        pass
    if seen[key] > REPEAT_LIMIT:
        return None
    return (f'本人への報告を会話の本文に {len(final_text)} 字で書いている。報告はダッシュボードのチケットにする: 下書きの JSON を作り '
            f'{coord_dir}/coord.py todo add --id <id> --task <監査役> --from-child <JSON> → todo publish <id>。'
            '会話の本文は、本人が会話で聞いたことへの返事を 3 行以内にし、チケットの題を添える')



def auditor_stop(coord_dir, name, now_s=None):
    now_s = time.time() if now_s is None else now_s
    found = auditor_next(coord_dir, name, now_s)
    if not found:
        return None
    key, reason = found
    seen_path = os.path.join(coord_dir, 'dashboard', AUDITOR_SEEN)
    seen = read_json(seen_path, {}) or {}
    count = seen.get('count', 0) + 1 if seen.get('key') == key else 1
    try:
        with open(seen_path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump({'key': key, 'count': count}, f)
        os.replace(seen_path + '.tmp', seen_path)
    except OSError:
        pass
    return None if count > REPEAT_LIMIT else '監査役は手が空いても止まらない。' + reason


# ---- 応答の終わり: 止められたという読み違い (どの役でも) ----

def stop_misread(final_text, transcript_path):
    """応答の最後の文が「止められた」と言って終えようとしているのを差し戻す文。何を止める指示と読むかはレイヤーの登録 STOP_MISREAD_CHECKS"""
    fns = layer_fns('STOP_MISREAD_CHECKS')
    if not fns:
        return None
    texts = human_texts(transcript_path)
    for fn in fns:
        reason = layers.guarded(fn, '止められたという読み違いの判定')(str(final_text or ''), texts)
        if reason:
            return reason
    return None


def stop_turn(session, final_text, transcript_path, paths=None, now_s=None):
    """応答の終わりに差し戻す文 (無ければ None)"""
    paths = coord_roles.registry_paths() if paths is None else paths
    coord_dir = coord_roles.coord_dir_of(session, paths)
    auditor = coord_roles.auditor_of(session, paths)
    child = None if coord_dir or auditor else coord_roles.child_of(session, paths)
    found_any = coord_dir or (auditor or [None])[0] or (child or [None])[0]
    misread = stop_misread(final_text, transcript_path) if found_any else None
    if misread:
        return remember_and_limit(found_any, 'stop-misread:' + hashlib.sha1(str(final_text).encode()).hexdigest()[:10], misread)
    if coord_dir:
        return coordinator_stop(coord_dir, now_s)
    if auditor:
        return auditor_report_in_session(auditor[0], str(final_text or '')) or auditor_stop(*auditor, now_s)
    return child_stop(child[0], child[1], transcript_path, final_text=final_text) if child else None


# ---- 応答の終わり: 窓口が本人の言葉に答えないまま終えない ----
# まだ確認していない本人の言葉ごとに、その後の窓口の本文が答えているか (答えた・何をいつするかを具体的に言った) を LLM に見させる。
# 本人の言葉が無いターン (担当の中継・自動の通知だけ) では LLM を呼ばない。同じ言葉で差し戻すのは 2 回まで
WINDOW_S = 6 * 3600
BLOCK_LIMIT = 2
JUDGE_TIMEOUT_S = 50
JUDGE_PROMPT = """AI の窓口が本人 (責任者) とチャットしている。下の各「本人の言葉」について、その後に窓口が書いた本文が、本人に答えているかを判定する。
答えている: 質問に答えた / 依頼を受けて何をしたか・何をいつするかを具体的に書いた / 指摘を受けて直した内容か直し方を書いた。
答えていない: 本文がその言葉に触れていない / 別の件の報告だけ / 「確認します」「調査します」とだけ書いて結果も次の通知の時も無い。
相づち・感想だけの言葉 (「了解」「いいね」) は答えが要らないので answered にする。
JSON だけを返す: {"unanswered": [{"id": "", "why": "20〜60 字"}]}
材料:
"""


def owner_text(kind, text):
    """本人が会話に書いた言葉 (中継・仕組みの通知・ツールの結果は除く)。無ければ None"""
    if kind != 'user' or not text or not text.strip() or injected(text):
        return None
    return strip_owner_mark(text).strip() or None


def pending(events, checked, now_s, final_text=''):
    """まだ答えを確認していない本人の言葉: [{id, owner, after}]。after はその後の窓口の本文。events は turns の形"""
    out = []
    for i, (at, uid, kind, text) in enumerate(events):
        said = owner_text(kind, text)
        if not said or not uid or checked.get(uid) == 'ok' or now_s - at > WINDOW_S:
            continue
        after = '\n'.join(t for _, _, k, t in events[i + 1:] if k == 'text' and t.strip())
        if final_text and final_text not in after:
            after += '\n' + final_text
        out.append({'id': uid, 'owner': said[:1500], 'after': after[-4000:]})
    return out


def run_judge(items):
    raw = agent.ask(JUDGE_PROMPT + json.dumps(items, ensure_ascii=False), 'standard', JUDGE_TIMEOUT_S)
    return json.loads(re.sub(r'^```(?:json)?|```$', '', str(raw).strip()).strip()).get('unanswered') or []


QUOTE_MIN_CHARS = 10  # これより短い本人の文 (「OK」など) は引かなくてよい (coord_chat.quotes が 10 字続きで見分けるため)


def quote_missing(it, checked):
    """答えた本人の言葉を、その後の本文のどこにも引いていなければ差し戻しの 1 行 (同じ言葉で BLOCK_LIMIT 回まで)。
    「窓口とのやりとり」のタブは、本人の文を頭に引いた本文をその文の答えとして組に入れる (coord_chat.pairs)。引かないと、連絡をはさんだ答えが組から外れる"""
    import coord_chat
    said = ''.join(str(it.get('owner') or '').split())
    if len(said) < QUOTE_MIN_CHARS or coord_chat.quotes(it.get('after'), it.get('owner')):
        return None
    key = 'quote:' + str(it['id'])
    n = int(checked.get(key) or 0) + 1
    checked[key] = n
    if n > BLOCK_LIMIT:
        return None
    head = ' '.join(str(it['owner']).split())[:30]
    return f"「{head}」(答えているが、本人の文を引いていない。答える本文の 1 行目に `> {head}` のように本人の文の頭を引く)"


def owner_reply_decide(events, checked, now_s, judge=run_judge, final_text=''):
    """差し戻す文 (無ければ None)。checked を書き換える"""
    items = pending(events, checked, now_s, final_text)
    if not items:
        return None
    silent = [it for it in items if not it['after'].strip()]
    try:
        judged = judge([it for it in items if it['after'].strip()]) if len(silent) < len(items) else []
    except Exception:  # noqa: BLE001  判定できなければ止めない (本文の無いものだけは止める)
        judged = []
    bad = {u.get('id'): u.get('why') for u in judged if isinstance(u, dict)}
    bad.update({it['id']: '窓口がその後に本文を 1 行も書いていない' for it in silent})
    lines, quote_lines = [], []
    for it in items:
        if it['id'] not in bad:
            reason = quote_missing(it, checked)
            if reason:
                quote_lines.append(reason)
                continue
            checked[it['id']] = 'ok'
            continue
        n = int(str(checked.get(it['id']) or 'blocked:0').split(':')[-1]) + 1
        checked[it['id']] = 'ok' if n >= BLOCK_LIMIT else f'blocked:{n}'
        lines.append(f"「{' '.join(it['owner'].split())[:80]}」({bad[it['id']]})")
    if not lines:
        return ('本人の文を引かずに答えている: ' + ' / '.join(quote_lines) + '。引くと「窓口とのやりとり」のタブで、答えがその文の組に入る') if quote_lines else None
    return ('本人の言葉に答えないままターンを終えようとしている: ' + ' / '.join(lines + quote_lines) +
            '。それぞれに、答え・したこと・何をいつするかを本文で書いてから終える (作業中の割り込みでも、別の件を片付けて終えると本人の言葉はどこにも残らない)')


# 窓口が返事の文で本人に質問を書いて終えると、本人はチャットで答えるしかなく、質問は一覧に残らない。
# 質問は一覧のチケットに出す。引用 (「」・> の行・コードの塊) の中の質問は数えない
OWNER_QUESTION_END = re.compile(r'(?:[?？]|ますか|でしょうか|[てで]よいか|[てで]よいですか|よろしいですか)\s*[)）]*\s*$')
OWNER_QUESTION_WORDS = re.compile(r'決めていただきたい|お聞きしたい|ご判断ください|選んでください')


def unquoted(text):
    """引用を除いた本文 (コードの塊・> で始まる行・「」『』の中)"""
    text = re.sub(r'```.*?```', ' ', str(text or ''), flags=re.S)
    text = '\n'.join(line for line in text.split('\n') if not line.lstrip().startswith('>'))
    for _ in range(3):  # 括弧の中に括弧があれば、内側から外す
        text = re.sub(r'「[^「」]*」|『[^『』]*』', '', text)
    return text


def owner_question(final_text):
    """返事の文 (引用を除く) にある、本人に決めてもらう質問の文。無ければ None"""
    for sentence in re.split(r'(?<=[。！!])|(?<=[?？])(?=\s|$)|\n', unquoted(final_text)):  # URL の ?a=b では切らない
        s = sentence.strip()
        if s and (OWNER_QUESTION_END.search(s) or OWNER_QUESTION_WORDS.search(s)):
            return s[:80]
    return None


def owner_question_reason(final_text, checked):
    """窓口が返事の文で本人に質問を書いたら差し戻す (同じ文で BLOCK_LIMIT 回まで)"""
    found = owner_question(final_text)
    if not found:
        return None
    key = 'owner-question:' + hashlib.sha1(final_text[-800:].encode('utf-8')).hexdigest()
    checked[key] = checked.get(key, 0) + 1
    if checked[key] > BLOCK_LIMIT:
        return None
    return (f'返事の文で本人に質問を書いている (「{found}」)。質問は todo add で一覧のチケットに出し、返事にはそのチケットの題を書く。'
            '引用するなら「」か > の行に入れる')


def written_text_reason(final_text, checked):
    """窓口が本人へ書いて終える文が、書いて残す文のチェック (coord_item_checks.written_text_errors。レイヤーが並べたもの) に当たれば差し戻す (同じ文で 2 回まで)"""
    import coord_common
    errors = coord_common.written_text_errors(final_text)
    if not errors:
        return None
    key = 'written-text:' + hashlib.sha1(final_text[-800:].encode('utf-8')).hexdigest()
    checked[key] = checked.get(key, 0) + 1
    if checked[key] > BLOCK_LIMIT:
        return None
    coord_common.noted(errors, 'block')
    return errors[0] + '。本人への本文を書き直してからターンを終える'


def owner_reply_state_dir():
    """判定を残すフォルダ (環境変数 COORD_HOOK_STATE_DIR で替えられる。試験で一時のフォルダを差すとき)"""
    return os.environ.get('COORD_HOOK_STATE_DIR') or layers.pc_state(os.path.join('state', 'coord-owner-reply'))


@coord_trials.judged  # LLM を呼ぶ判定。試しの間は時間とトークンを残す
def owner_reply_gate(session, transcript_path, final_text, now_s=None, judge=run_judge, paths=None):
    """窓口が応答を終えようとしたときの差し戻しの文 (止めずに続ける形に書き直させる・本人の言葉に答えさせる)。窓口でなければ None。
    判定は状態のフォルダ (owner_reply_state_dir) に残す"""
    if not session or not transcript_path or not coord_roles.is_coordinator(session, paths):
        return None
    events = turns(transcript_path)
    state_dir = owner_reply_state_dir()
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, re.sub(r'[^\w-]', '_', session) + '.json')
    checked = read_json(path, {}) or {}
    final_text = str(final_text or '')
    reason = owner_question_reason(final_text, checked) or written_text_reason(final_text, checked) or owner_reply_decide(events, checked, time.time() if now_s is None else now_s, judge, final_text)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(checked, f, ensure_ascii=False)
    os.replace(path + '.tmp', path)
    with open(os.path.join(state_dir, 'gate.log'), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'blocked': bool(reason), 'reason': (reason or '')[:300]}, ensure_ascii=False) + '\n')
    return reason
