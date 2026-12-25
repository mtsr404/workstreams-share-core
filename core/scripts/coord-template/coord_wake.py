"""担当の止まり方の見分けと、手の空いた担当を外から再開させるかの判定。

  (a) 答えを待つ質問を自分で出していて、まだ返っていない (質問を送った跡があり、その後に窓口から届いた文が無い。一覧・下書きに自分のチケットがある)
  (b) カードが終わり・閉じた
  (c) 窓口・本人以外の待つ相手と物がある (裏で走らせた作業の終わり、本文に書いたほかの人の確認・CI・外部の返事など)
1 段階目は担当が止まる前のエージェントのフック (この部品を窓口のフォルダから読む)。フックは効かないことがあり、担当が書いた待ちが嘘や古いこともあるので
手の空いた担当を見て、待つ理由が見えなければ窓口を通さず担当へ直接送って再開させる。2 回再開させても動かない担当だけ窓口へ 1 行で上げる。
再開させたことは events に child_wake で残す (監査役が回数と外れを見る)。

外側 (会話の記録の形・届いた連絡の形・worktree の一覧の形・コードホスト・PC のプロセス) はインターフェース (agent.py・runtime.py・codehost.py・machine.py) で読み、
レイヤーの値は layers で読む。止まる前のフックはこのファイルを窓口のフォルダから読むので、隣の部品 (インターフェース・layers・coord_movers) を探せるよう
フォルダを sys.path に入れる。アダプターが無ければ、記録は読めないものとして一般の既定で動く。
git はコアの前提で、 worktree のブランチの名前 (main・master) を読む。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.join(HERE, 'dashboard')
if HERE not in sys.path:  # 止まる前のフックはこのファイルを場所から直に読むので、隣の部品を探せるようにする
    sys.path.insert(0, HERE)
import agent  # noqa: E402
import coord_lang
import coord_trials  # noqa: E402
import codehost  # noqa: E402
import layers  # noqa: E402
import machine  # noqa: E402
import runtime  # noqa: E402
try:
    import coord_movers  # noqa: E402
except ImportError:  # 部品の無い古いフォルダでは、持っているタスクの確認だけを飛ばす (止まる前の検査そのものは止めない)
    coord_movers = None

CLOSED_STAGES = ('閉じた', '本人が消した')  # coord_common と同じ。フックがこのファイルだけを読むのでコピーする
# 本人の保留で待っている担当のカードの stage の頭 (保留の担当を止まるたびに再開させない)
# 「保留:」「保留 (本人)」「保留中」「保留」のどれでも (コロンだけに当てていて、本人が保留にした担当を止まるたびに差し戻した)。
# 「保留のラベルを外す作業」のように保留が作業の名前の一部のときは当てない
HELD_STAGE = re.compile(r'^\s*保留(?:$|[:：\s(（]|中)')


def is_held(stage):
    return bool(HELD_STAGE.match(str(stage or '')))


# 作業をほかの担当へ引き継ぎ、窓口に閉じられるのを待つ担当のカードの stage の頭。
# 持っているタスクが無ければ止まってよい (止まるたびに差し戻され、閉じられるまで止まれなかった)
HANDED_STAGE = re.compile(r'^\s*引き継ぎ済み')


def is_handed(stage):
    return bool(HANDED_STAGE.match(str(stage or '')))


# アダプターの値は使う時に読む (テストや組み立てでレイヤーを替えたとき、先に読み込んだこのモジュールにも効くように)
def ask_kind():
    """担当が窓口へ答えを待つ質問を送るメッセージの種類の呼び名 (実行環境の言葉)"""
    return runtime.word('ask_kind')


def ask_cmd():
    """担当が窓口へ質問を送るコマンドの書き方 (実行環境のコマンド)"""
    return runtime.cmd('ask')


def ask_sent():
    """会話の記録の中の、質問を送ったコマンド (実行環境が見分ける)"""
    return re.compile(runtime.pattern('ask_sent') or runtime.NEVER)


def from_coord():
    """窓口から届いた文の頭: 実行環境が届けた連絡・窓口のスクリプトが送る文・ダッシュボードの自動の通知。
    後の 2 つは coord_common の COORD_HEADER・AUTO_HEADER の頭と同じ (フックがこのファイルだけを読むのでコピーする。片方を替えたらもう片方も替える)"""
    mark = runtime.word('sent_marker')
    return re.compile(r'^\s*(?:' + '|'.join(([re.escape(mark)] if mark else []) + ['窓口からです', 'ダッシュボードからの自動通知']) + ')', re.M)

# 待つ言い方。待つ相手が窓口・本人 (答え・承認・判断) なら、質問を出していることが要る (「commit と PR は答えが出てから」のような待ち)
SCHEDULED_WAKE = coord_lang.pattern('scheduled_wake')
SCHEDULED_TRUST_S = 26 * 3600  # 予約は翌朝までが多い。これより古い予約・本文の「予約済み」は待ちと見ない (古いまま残ると担当をずっと再開させない)


def scheduled_wait(tail, main, now_s=None):
    """自分を再開させる予約 (エージェントの予約のツール) を入れたか、本文・カードの本筋に予約を書いて止まったか。止まる判定と再開させる判定で同じものを使う
    (予約して止まった担当を、監視が外から再開させない)"""
    now_s = now_s or time.time()
    if tail.get('scheduled') and now_s - tail['scheduled'] < SCHEDULED_TRUST_S:
        return True
    fresh = not tail.get('at') or now_s - tail['at'] < SCHEDULED_TRUST_S
    return fresh and bool(SCHEDULED_WAKE.search(str(tail.get('text') or '')) or SCHEDULED_WAKE.search(main or ''))
WAIT_VERB = coord_lang.pattern('wait')
def field_waits_on_coord(field):
    """waiting: の欄が窓口・本人を待つか。窓口・本人の名があれば待つ。承認・答えの語だけなら、ほかの人・物の名が無いときに限り待つと読む
    (「waiting: 取引先の担当者さんの承認」を、承認の語で窓口待ちと読んで差し戻していた)"""
    if coord_lang.pattern('wait_on_coordinator_who').search(field):  # 言語の値は使う時に読む
        return True
    return bool(coord_lang.pattern('wait_on_coordinator').search(field)) and not coord_lang.pattern('wait_on_other_party').search(field)
# 窓口の受け取りの返事 (返事の形で届き (インターフェース runtime.delivered_message の is_reply)、本文が「受けた」「受け取りました。内容を確認して一覧に出します。」だけ) は、質問への返事に数えない
# 「受けた。進めてよい」のような答えを含む返事は、返事に数える (受け取りの言い方だけのものに限る)
ACK_BODY = coord_lang.pattern('acknowledged')
# 本人の決定が「やめる」(窓口の補足に「作業はここでやめる」「閉じる」とある)。止めた担当は再開させず、カードの閉じ忘れを窓口へ上げる
# ただの「やめる」「閉じる」は決まりの文 (〜するのをやめる) にも出るので、作業・カード・担当を止める言い方 (「<担当の呼び名>を閉じる」も含む) だけを見る
COORD_WAIT = coord_lang.pattern('told_to_wait')
# 窓口のスクリプトが送る文の末尾に添える「今の記録」(coord_common.facts_block) は、タスクの状態の文などのコピーなので見ない
FACTS_BLOCK = re.compile(r'【今の記録[^】]*】.*', re.S)
# 件名の「カードを閉じるか、次の作業を渡すか」と本文の「閉じない」でも鳴るので、件名は見ず、打ち消しがあれば止める指示と読まない
# 同じ文に担当がまだ持っている仕事があれば、「閉じてよい」は 1 件を閉じる話で、担当を止める指示ではない
# (「#<番号> の確認は受けた。済みで閉じてよい。今持っているのは <ほかの仕事>…」のような文)
NOT_STOP = coord_lang.pattern('not_stopping')


def delivered(text):
    """届いた連絡の文を {subject: 件名か None, body: 本文, text: 件名の行を除いた全体, is_reply: 返事か} にする (インターフェース runtime.delivered_message)"""
    return runtime.delivered_message(str(text or ''))


def stop_order_pattern():
    """止める指示の言い方 (上の注。担当の呼び名は使う時に読む)"""
    return coord_lang.pattern('stop_order', CHILD=layers.child_word())


def stop_order(text):
    body = FACTS_BLOCK.sub('', delivered(text)['text'])
    return bool(stop_order_pattern().search(body)) and not NOT_STOP.search(body)


def owner_said_stop(text):
    """担当へ届いた文の、本人の言葉の部分に止める語があるか。窓口の補足だけにある止める語は数えない
    (補足の「まとめた元の PR は、入った後に閉じてよい」を、本人が担当を止めたと読んで通知した)"""
    body = FACTS_BLOCK.sub('', delivered(text)['text'])
    parts = [g for m in coord_lang.pattern('owner_part').finditer(body) for g in m.groups() if g]
    return any(coord_lang.pattern('owner_stop').search(coord_lang.pattern('owner_part_skip').sub('', p)) for p in parts)


# 本人の返事・答えを待つ書き方。本人を待つなら質問か一覧のチケットが要り、ほかの待ちが並んでいても止まってよい理由にしない
OWNER_REPLY = coord_lang.pattern('owner_reply')
OWNER_REPLY_DONE = coord_lang.pattern('owner_reply_done')
WAIT_CONTEXT = coord_lang.pattern('wait_context')
# 待っていないと打ち消す文
WAIT_DENIED = coord_lang.pattern('wait_denied')
QUOTED_PART = re.compile(r'「[^「」]*」|『[^『』]*』|“[^“”]*”')
BACKGROUND_WINDOW_S = 2 * 3600  # これより前に始めたバックグラウンドの作業は、終わりの通知を取りこぼしたものとみなす


def ci_wait():
    """PR のチェックの終わりを待つ書き方。PR の番号の書き方はインターフェース codehost.pr_ref_pattern (group(1) が番号)"""
    ref = codehost.pr_ref_pattern()
    return coord_lang.pattern('checks_wait', PR=coord_lang.Raw(ref))


WAKE_IDLE_S = 300  # 手が空いてこれだけたった担当を見る (5 分ごとの監視で 5〜10 分のうちに再開させる)
WAKE_GAP_S = 600  # 同じ担当を続けて再開させる最短の間隔
WAKE_WINDOW_S = 1800
WAKE_LIMIT = 2  # 30 分に再開させる回数の上限。この回数再開させても動かなければ窓口へ上げる
SUBAGENT_RECENT_S = 300  # バックグラウンドの作業 (下位のエージェント・裏の処理) の出力がこの時間内に書かれていれば、手は空いていない
PROCESS_MAX_AGE_S = 2 * 3600  # 担当の worktree で動くプロセスのうち、これより長く動くもの (開発のサーバーなど) は数えない
TAIL_BYTES = 8 * 1024 * 1024  # 会話記録は後ろだけ読む (5 分ごとに全部の担当を読むので、何十 MB の記録を毎回読まない)
WAKE_STATE = 'child-wake.json'
JUDGE_MODEL = 'light'  # 強さ。エージェントのモデルの名前には agent.ask が引く
JUDGE_TIMEOUT_S = 120


def coord_ack(text):
    """窓口からの文が、受け取りの返事だけか"""
    d = delivered(text)
    if not d.get('is_reply'):
        return False
    return bool(ACK_BODY.match(d['body']))


# 担当の質問への返事だと示す行。send・relay の --re が、送る文の終わりに付ける (coord_relay_cmd)。届いた文だけでは、どの質問への返事かが分からない
REPLY_LINE = '【この連絡は、あなたの質問への返事: {ids}】'
REPLY_LINE_FOUND = re.compile(r'^' + re.escape(REPLY_LINE).replace(re.escape('{ids}'), r'([^】\n]+)') + r'\s*$', re.M)
# 送信キューの文をまとめた 1 通の頭 (coord_common.outbox_body と同じ。片方を替えたらもう片方も替える)。
# 担当の最新の質問への返信の形で届くが、その質問への返事とは限らない
OUTBOX_HEAD = re.compile(r'^\s*窓口からです。作業中に届いた連絡 \d+ 件をまとめて送る')
SUBJECT_ARG = re.compile(r'--subject[=\s]+("(?:[^"\\]|\\.)*"|\'[^\']*\')')


def reply_line(ids):
    return REPLY_LINE.format(ids=' '.join(ids))


def answers_ask(text, ask_id, command):
    """窓口から届いた文 text が、担当が最後に送った質問への返事か。返事と数えるのは、質問の id を書いた送り (send・relay の --re) と、
    その質問への返信 (reply。件名が質問の件名と同じ) だけ。決まりの一斉連絡や別の件の連絡を返事と数えると、
    質問を出して待っている担当を止まる前のフックが差し戻し、同じ質問を送り直させる"""
    ids = [i for found in REPLY_LINE_FOUND.findall(str(text or '')) for i in found.split()]
    if ids:
        return ask_id in ids if ask_id else True  # 質問の id が会話の記録から読めなければ、返事とみなす
    d = delivered(text)
    if not d.get('is_reply') or OUTBOX_HEAD.search(d['body']):
        return False
    asked = SUBJECT_ARG.findall(str(command or ''))
    if not asked or any(q[0] == '"' and re.search(r'(?<!\\)[$`]', q) for q in asked):
        return True  # 質問の件名が読めない (変数で書いた・件名の無い送り方)。返信なら返事とみなす
    return plain_subject(d.get('subject')) in [plain_subject(re.sub(r'\\(.)', r'\1', q[1:-1]) if q[0] == '"' else q[1:-1]) for q in asked]


def plain_subject(text):
    """件名から頭の Re: と余分な空白を外す"""
    return ' '.join(re.sub(r'^\s*(?:Re:\s*)+', '', str(text or '')).split())


def transcript_rows(lines):
    """会話記録の行を一般の形の行にする (インターフェース agent.transcript_row)。読めない行は飛ばす"""
    for line in lines:
        row = agent.transcript_row(line)
        if row:
            yield row


CHECKPOINT_ASK = re.compile(r'\bcoord-checkpoint\s+ask\b')
CHECKPOINT_SENT = '一覧に出せないので窓口へ質問を送った'  # coord_checkpoint.ASK_SENT と同じ文 (テストが一致を確認する)


def transcript_tail(path, tail_bytes=TAIL_BYTES):
    """会話記録から {text: 最後の本文, role: 最後の発言, at: その時刻, asked: 最後に質問を送った時刻, heard: 最後に窓口から届いた時刻,
    answered: その質問への返事が届いた時刻 (answers_ask。届いていなければ 0),
    background: まだ終わりの通知が来ていないバックグラウンドの作業の数, scheduled: 自分を再開させる予約を入れた時刻 (入れていれば)}。下位のエージェントの行は見ない"""
    out = {'text': '', 'role': None, 'at': 0, 'asked': 0, 'answered': 0, 'heard': 0, 'heard_text': '', 'background': 0, 'heard_ids': []}
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.path.getsize(path) - tail_bytes))
            lines = f.read().decode('utf-8', 'replace').splitlines()
    except (OSError, TypeError):
        return out
    started, launched, finished, latest = {}, {}, set(), 0
    submitted = {}  # coord-checkpoint ask の呼び出し {id: 時刻}
    sent, heard_mark = ask_sent(), from_coord()
    msg_id = runtime.pattern('message_id_written')
    ask = {}  # 最後に送った質問 {call: 呼び出しの id, id: 質問の id (送った結果の文から), command}
    for row in transcript_rows(lines):
        finished.update(row['finished'])
        if row['at']:
            latest = max(latest, row['at'])
        queued = row.get('queued') or ''  # 作業中に届いてツールの合間に入った文 (role は無い)。質問への返事かだけを見る
        if ask and not row['side'] and heard_mark.search(queued) and not coord_ack(queued) and answers_ask(queued, ask['id'], ask['command']):
            out['answered'] = row['at'] or out['asked']
        # 要約の行は発言に数えない。手の空いた担当の会話を要約にすると、これが最後の行になり、担当が話し終えたと読めずに起こされなくなる
        if row['side'] or row['meta'] or row.get('summary') or row['role'] is None:
            continue
        role, at = row['role'], row['at']
        out['role'], out['at'] = role, at
        for b in row['blocks']:
            if role == 'assistant' and b['type'] == 'call':
                if b.get('self_wake'):
                    out['scheduled'] = at
                if sent.search(b.get('command') or ''):
                    out['asked'] = at
                    ask = {'call': b.get('id'), 'id': None, 'command': b.get('command')}
                if CHECKPOINT_ASK.search(b.get('command') or ''):
                    submitted[b.get('id')] = at
                started[b.get('id')] = at
            if role == 'assistant' and b['type'] == 'text' and b['text'].strip():
                out['text'] = b['text']
            if role == 'user' and b['type'] == 'result' and b.get('call_id') in started and b.get('background'):
                # 裏に回った作業。呼び出しの引数でなく、結果の文で見る (アダプターが background を付ける)
                launched[b['call_id']] = started[b['call_id']]
            if role == 'user' and b['type'] == 'result' and b.get('call_id') in submitted and CHECKPOINT_SENT in str(b.get('content') or ''):
                # coord-checkpoint ask が一覧に出せず、代わりに窓口へ質問を送った
                out['asked'], ask = submitted[b['call_id']], {'call': b['call_id'], 'id': None, 'command': str(b.get('content') or '')}
            if role == 'user' and b['type'] == 'result' and ask and b.get('call_id') == ask['call'] and msg_id:
                ask['id'] = (re.findall(msg_id, str(b.get('content') or '')) or [None])[-1]
            body = b['text'] if b['type'] == 'text' else ''
            if role == 'user' and heard_mark.search(body) and not coord_ack(body) and 'CHILD-WAKE' not in body:
                # 再開させる通知は答えではないので、窓口から届いた文に数えない (数えると前の「待って」が消え、再開させ続ける)
                out['heard'], out['heard_text'] = at, body
                if ask and answers_ask(body, ask['id'], ask['command']):
                    out['answered'] = at
            if role == 'user' and body and msg_id:
                out['heard_ids'] += [i for i in re.findall(msg_id, REPLY_LINE_FOUND.sub('', body)) if i not in out['heard_ids']]  # 届いた連絡の inbox の id (返事の宛先)
    out['background'] = len([i for i, t in launched.items() if t >= latest - BACKGROUND_WINDOW_S and i not in finished])
    return out


def names_wait_other(text):
    """窓口・本人以外の待つ相手と物を書いた文 (ほかの人の確認・CI・外部の返事など)。無ければ None"""
    for sentence in re.split(r'[。\n]', str(text or '')):
        m = WAIT_VERB.search(sentence)
        # 「取引先の承認を待つ」の承認を窓口待ちと読まない (waiting: の欄と同じ見分け方。窓口・本人の名か、ほかの相手の無い承認・答えだけを窓口待ちに数える)
        if m and not field_waits_on_coord(sentence[:m.start()]):
            return sentence.strip()
    return None


BULLET = re.compile(r'^\s*(?:[-*・]|\d+[.)．])\s*')


def waits_on_owner(text):
    """最後の本文が本人の返事・答えを待つと書いているか (済んだ答えに触れただけの文は数えない)"""
    # 待つ語は同じ行か、待つ語のある見出しの下の箇条書きで見る。
    # 引いた文 (前に書いた「本人の答え待ち」など) と、待っていないと打ち消す文は数えない。
    # 引いた文は同じ長さの埋め字にする (縮めると「本人の質問「…」への答えを置いた」の本人と答えが近づいて当たる)
    text = QUOTED_PART.sub(lambda m: '〓' * len(m.group()), str(text or ''))
    heading = False
    for line in text.split('\n'):
        waits = bool(WAIT_CONTEXT.search(WAIT_DENIED.sub(' ', line)))
        bullet = BULLET.match(line)
        if not line.strip():
            continue
        if not bullet:
            heading = waits
        if not (waits or (bullet and heading)):
            continue
        for part in line.split('。'):
            if WAIT_DENIED.search(part):
                continue
            for m in OWNER_REPLY.finditer(part):
                if not OWNER_REPLY_DONE.search(part[m.end():]):
                    return True
    return False


def open_items(state, answers):
    """一覧 (本人がまだ答えていないチケット) と窓口の下書きにあるチケット"""
    last = {}
    for a in answers or []:
        # コメントだけの書き込み (選択肢なし・「コメント」) は答えでない。チケットは開いたまま本人の一覧に残る
        # (コメントを答えと数えると、質問を出している担当を差し戻してしまう)
        if 'choices' in a and not [c for c in (a.get('choices') or []) if c and c != 'コメント']:
            continue
        last[a.get('question_id')] = max(str(a.get('at') or ''), last.get(a.get('question_id'), ''))
    todo = [t for t in (state or {}).get('todo') or [] if not last.get(t.get('id')) or str(t.get('revised_at') or '') > last[t.get('id')]]
    return todo + list((state or {}).get('todo_drafts') or [])


def listed_items(state, answers, child):
    """一覧 (本人がまだ答えていないチケット) と窓口の下書きにある、その担当のチケット"""
    return [t for t in open_items(state, answers) if (t.get('child') or t.get('task')) == child]


def named_items(state, answers, text):
    """本文かカードの「待」のある行に id が書いてある、一覧の開いたチケット (担当の名前で結ばれていなくてよい)。
    窓口が書き起こしたチケットや、担当の名前が替わる前に出したチケットは child の欄で結べず、質問を出した担当を「出していない」と差し戻していた
    (閉じた担当の振り返り: 本文にチケットの id を書いても通らなかった)。ほかのチケットに触れただけの行は待ちに数えない。
    本人に見えない待ちのチケット (todo_waiting) は数えない (答えは来ないので、stop_reason が作り直しを返す)"""
    rows = [t for t in open_items(state, answers) if isinstance(t, dict) and t.get('id') and t.get('status', 'open') == 'open']
    lines = [ln for ln in str(text or '').splitlines() if '待' in ln]
    return [t for t in rows
            if any(re.search(r'(?<![\w-])' + re.escape(str(t['id'])) + r'(?![\w-])', ln) for ln in lines)]


# 担当の外の待ち。窓口の側に加え、監査役・スクリプトの直し待ち・担当の側に作り直す物が無いと書いた待ちも止めない
# (「監査役の開く処理の直し待ち。直ったら窓口が一覧に戻す (担当の側に作り直すものは無い)」のような待ちで担当を止め続けない)
# 修正の担当の名前など、ほかの外の待ちの書き方は値 coord_side_wait_extra (正規表現)。
# スクリプトの修正の呼び名は、窓口のスクリプトの呼び名 (layers.scripts_word) から作る
def script_fix_wait():
    return '(?:' + '|'.join(re.escape(w) for w in layers.scripts_words_read()) + ')の直し'


def coord_side_wait():
    extra = layers.value('coord_side_wait_extra')
    return re.compile(r'作り直しは届いた|窓口の[^。\n]{0,30}(順番待ち|待ち|手|作業)|窓口が[^。\n]{0,30}(差し替え|出す|撮|確かめ|確認|流す|待つ|戻す)'
                      r'|監査役[^。\n]{0,40}(直し|調べ|調査|待ち)|' + script_fix_wait() + r'|担当の側に作り直す(もの|物)は(無|な)い'
                      + (('|' + extra) if extra else ''))


def waiting_items(state, child):
    """本人に見えない待ち (todo_waiting) にある、その担当のチケット。本人の答えは来ない (担当か窓口の作り直しを待っている)"""
    return [t for t in (state or {}).get('todo_waiting') or [] if isinstance(t, dict) and (t.get('child') or t.get('task')) == child]


def later_marks(child, now_s=None, decisions=None):
    """その担当の決定のうち、見直しの時刻がまだ来ていない「後で (later)」の記録。
    本人が今は聞かないでと言って後でと記録した担当を、止まる前の検査が待ち先の無い停止と読むと、
    担当は抜けるために同じ質問を作り直して本人の言葉に逆らう"""
    if decisions is None:
        try:
            with open(os.path.join(DASH, 'decisions.json'), encoding='utf-8') as f:
                decisions = json.load(f)
        except (OSError, ValueError):
            return []
    now = time.strftime('%Y-%m-%d %H:%M', time.localtime(now_s or time.time()))
    out = []
    for r in decisions if isinstance(decisions, list) else []:
        mark = (r or {}).get('mark') or {}
        if r.get('child') == child and mark.get('kind') == 'later' and str(mark.get('when') or '') > now:
            out.append({'id': r.get('id'), 'when': mark.get('when')})
    return out


def card_of(state, child):
    return next((c for c in (state or {}).get('children') or [] if c.get('key') == child), {})


WAIT_UNTIL = re.compile(r'^\s*(\d{4}-\d\d-\d\d \d\d:\d\d)\s*(.*)$', re.S)
WAIT_UNTIL_MAX_S = SCHEDULED_TRUST_S  # カードの時刻の待ちで止まってよいのは、この先までの時刻だけ (それより先は窓口に質問で出す)


def until_s(text):
    return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M'))


def wait_until(card):
    """担当がカードに書いた時刻の待ち (coord-report card wait-until "<YYYY-MM-DD HH:MM> <何を待つか>")。(時刻, 何を待つか)。無ければ None"""
    m = WAIT_UNTIL.match(str((card or {}).get('wait_until') or ''))
    if not m:
        return None
    try:
        until_s(m.group(1))
    except ValueError:
        return None  # 日付として読めない (13 月など)
    return m.group(1), m.group(2).strip()


COORD_NOTICE_MAX_S = 6 * 3600  # 窓口の通知を待って止まってよいのは、止まってからこの間だけ (過ぎたら定期チェックが起こす)


def coord_notice_wait(field, tail, now_s):
    """「waiting: 窓口 <受信箱の id> <何の通知>」の欄なら、その欄 (窓口が「通知する」と返した通知を待つ)。無ければ None。
    窓口が返した通知待ちを本人待ちと読み、担当を 2 回差し戻した (閉じた担当の振り返り)。
    欄は窓口で始まり本人を含まないこと、id はこのセッションに届いた連絡のもの、止まってから COORD_NOTICE_MAX_S の間だけ"""
    if not field or not coord_lang.pattern('coord_notice_wait').search(field):
        return None
    msg_id = runtime.pattern('message_id_written')
    ids = re.findall(msg_id, field) if msg_id else []
    if not ids or not set(ids) & set(tail.get('heard_ids') or ()):
        return None
    if tail.get('at') and now_s - tail['at'] > COORD_NOTICE_MAX_S:
        return None
    return field


def may_stop(state, answers, child, tail, open_asks=(), now_s=None):
    """止まってよい理由 (種類, 内容)。無ければ None。種類: closed / held / wait_until / handed / stopped / coord_wait / listed / later / asked / background / coord_notice / named"""
    card = card_of(state, child)
    if card.get('phase') == 'done' or str(card.get('stage') or '').startswith(CLOSED_STAGES):
        return 'closed', str(card.get('stage') or 'done')
    # 窓口がカードを外した担当は終わっている (外した後も止まる前の検査で止め続けると、担当から終わりを伝える手段が無い)
    if not card and any(c.get('key') == child for c in (state or {}).get('children_archived') or []):
        return 'closed', '窓口がカードを外した'
    if is_held(card.get('stage')):
        return 'held', str(card.get('stage')).strip()
    if is_handed(card.get('stage')) and not (coord_movers and coord_movers.rows_of_child(state or {}, child)):
        return 'handed', str(card.get('stage')).strip()
    if tail.get('role') == 'assistant' and tail['at'] >= tail['heard'] and stop_order(tail.get('heard_text')):
        return 'stopped', f'窓口が送った最後の本人の決定が「やめる」で、{layers.child_word()}がその後に返事をして止まった'
    if tail.get('role') == 'assistant' and tail['at'] >= tail['heard'] and COORD_WAIT.search(tail.get('heard_text') or ''):
        return 'coord_wait', f'窓口が待つ相手を決めて「このまま待って」と返し、{layers.child_word()}がその後に返事をして止まった'
    until = wait_until(card)
    now_s = now_s or time.time()
    if until and now_s < until_s(until[0]) <= now_s + WAIT_UNTIL_MAX_S:
        return 'wait_until', f'カードに書いた時刻 {until[0]} まで待つ ({until[1]})'
    if listed_items(state, answers, child):
        return 'listed', '本人の一覧にチケットがある'
    named = named_items(state, answers, '\n'.join([str(tail.get('text') or '')] + [str(card.get(k) or '') for k in ('stage', 'now', 'next')]))
    if named:
        return 'listed', f"本文かカードに書いたチケット {named[0].get('id')} が本人の一覧で開いている"
    # 出した質問に窓口が「一覧に出した」と返した後 (チケットの id と担当の結び付きが state に無くても)。
    # 送った質問を「出ていない」と言って起こしに来る往復があった
    if tail.get('asked') and tail.get('heard', 0) >= tail['asked'] and coord_lang.pattern('listed_reply').search(str(tail.get('heard_text') or '')):
        return 'listed', '出した質問を窓口が一覧に出したと返した'
    later = later_marks(child)
    if later:
        return 'later', f"本人の決定に後で (later) の記録があり、{later[0].get('when')} まで待つ ({later[0].get('id')})"
    if (tail['asked'] and tail['asked'] > tail.get('answered', tail['heard'])) or any(a.get('child') == child for a in open_asks or ()):
        return 'asked', f'窓口へ出した {ask_kind()} がまだ返っていない'
    if tail['background']:
        # バックグラウンドの作業が動いている間は、本人待ちの決まりより先に見る。「commit と PR は本人の答えが出てから」は作り終えた後の段階の話
        return 'background', f"裏で走らせた作業 {tail['background']} 件の終わりを待っている"
    field = coord_lang.waiting_on(tail['text'])  # 待つ相手を欄で書いた (言い回しに頼らない)
    notice = coord_notice_wait(field, tail, now_s)
    if notice:
        return 'coord_notice', notice
    if field and not field_waits_on_coord(field) and not coord_lang.WAITING_ON_US.search(field):
        return 'named', field
    if waits_on_owner(tail['text']):
        return None  # 本人を待つのに質問を出していない。ほかの待ち (ほかの人・CI) が並んでいても止まってよい理由にしない
    named = names_wait_other(tail['text'])
    if named:
        return 'named', named
    return None


def rows_to_continue(state, answers, child, text):
    """本人の答えを待つ間に続けられるタスク: その担当が持つ開いたタスクから、答えを待つチケットのタスク・保留・ほかを待つタスク・待つ PR のあるタスク・済みと報告したタスクと、
    何を待つかを担当が書いたタスク (本文・カード・持たせた後の報告の、待ちを書いた行に id がある) を除いた物"""
    if not coord_movers:
        return []
    import coord_common
    asked = {str(t.get(k)) for t in listed_items(state, answers, child) + named_items(state, answers, text) for k in ('ledger_row', 'task') if t.get(k)}
    waits = coord_common.row_waits(state or {})
    wait = coord_lang.pattern('wait_context')
    reports = coord_movers.child_said(child, DASH)
    lines = [('9', ln) for ln in str(text or '').splitlines()] + reports
    skip = coord_movers.sections_without_mover()
    held = {str(r.get('id')) for sec, r in coord_movers.open_rows(state or {}) if sec in skip}
    out = []
    for r in coord_movers.rows_of_child(state or {}, child):
        rid = str(r.get('id'))
        if rid in asked or rid in waits or rid in held or r.get('blocked_by') or r.get('pr') or coord_common.pr_waits(r):
            continue
        if coord_movers.said_done(r, reports) or coord_movers.status_says_done(r):
            continue  # 済みと報告した後は、確認して閉じるのは窓口の作業
        named = re.compile(r'(?<![\w-])' + re.escape(rid) + r'(?![\w-])')
        since = str((r.get('mover') or {}).get('handed_at') or (r.get('mover') or {}).get('at') or '')[:16]
        if not any(named.search(ln) and wait.search(ln) for at, said in lines if at[:16] >= since for ln in said.splitlines()):
            out.append(r)
    return out


def main_line(card):
    return str(card.get('stage') or card.get('now') or '').strip()


def stop_reason(state, answers, child, transcript_path, open_asks=(), final_text=None):
    """担当が止まる前のフックの返す文。止まってよければ None。open_asks は監視が書く窓口の返していない担当の質問 (dashboard/dep-asks.json)。
    final_text はフックが受け取った最後の本文。会話記録にまだ書かれていないことがあり、記録の末尾だと 1 つ前の本文 (waiting: の無い途中の文) を読んでいた"""
    tail = transcript_tail(transcript_path)
    if str(final_text or '').strip():
        tail['text'] = str(final_text)
    # 持たされたタスクの見直しの時刻を過ぎたまま止まらない。タスクの進みを返すまで止めない (タスクが担当のカードに載らずに止まったままにしない)
    kind = (may_stop(state, answers, child, tail, open_asks) or (None,))[0]
    rows = coord_movers.waiting_on_child(state or {}, child, time.time(), coord_movers.child_said(child, DASH)) if coord_movers else []
    if rows and kind not in ('closed', 'held', 'stopped'):
        ids = ' '.join(r['id'] for r in rows[:8])
        return (f'あなたが持っているタスクの見直しの時刻が過ぎている: {ids}。タスクごとに、進めるか、済んだら coord-report で「<タスクの id> 済み: <何で>」、'
                f'引き受けられないならタスクの id を書いて {ask_kind()} で窓口へ返してから止まる (返さずに止まるとタスクは誰も動かさない)')
    if kind == 'listed':
        # 答えを待つチケットが 1 枚あるだけで、その答えの要らないタスクまで止めない
        card = card_of(state, child)
        rows = rows_to_continue(state, answers, child, '\n'.join([str(tail.get('text') or '')] + [str(card.get(k) or '') for k in ('stage', 'now', 'next')]))
        if rows:
            shown = ' / '.join(f"{r['id']}「{str(r.get('what') or '')[:40]}」" for r in rows[:8]) + (f' ほか {len(rows) - 8} 件' if len(rows) > 8 else '')
            return (f'本人の答えを待つ間も、その答えが要らないタスクは続ける: {shown}。止めてよいのは、その答えが要る作業だけ。'
                    '承認の要る操作は、そのタスクの承認が済んでいる物だけ進める。どれも今は進められないなら、最後の本文かカードの next に'
                    '「<タスクの id>: <何を待つか> 待ち」をタスクごとに 1 行書いてから止まる')
    if kind:
        return None
    # 本人に見えない待ちのチケットを「本人の答え待ち」と読んで止まる担当に、何を待っているのかを返す
    held = waiting_items(state, child)
    # 窓口の側の待ち (窓口の順番待ち・窓口が差し替える・作り直しは届いた) は、担当が作り直して送る物が無い。止めると同じ下書きを送り直す
    if held and all(coord_side_wait().search(str(t.get('waiting_reason') or '')) for t in held):
        return None
    if held:
        rows = ' / '.join(f"{t.get('id')}「{str(t.get('title') or '')[:40]}」(窓口が書いた待つ理由: {str(t.get('waiting_reason') or t.get('reply') or '')[:150]})" for t in held[:3])
        return (f'本人の一覧から外れた待ちのチケットがある: {rows}。このチケットは本人には見えていないので、本人の答えは来ない。'
                '待っているのは作り直し。待つ理由のとおりに作り直し、coord-checkpoint で下書きにして ' + ask_cmd() + ' で窓口へ送ってから止まる')
    if waits_on_owner(tail['text']):
        return (f'本人の返事・答えを待つと書いているが、その質問を {ask_kind()} でも一覧のチケットでも出していない。'
                '本人の答えを待つなら ' + ask_cmd() + ' で窓口に出してから止まる (この' + runtime.word('session_place') + 'で本人に聞いても一覧に出ない)。'
                'ほかに続けられる作業があれば、その間に続ける')
    main = main_line(card_of(state, child))
    # 自分を再開させる予約 (エージェントの予約のツール) を入れて待つのは待ち先がある (「<月/日 時:分> の予約済み」のような書き方)
    if scheduled_wait(tail, main):
        return None
    return (f'待ち先の無いまま止まろうとしている。止まってよいのは、(a) 答えを待つ質問を {ask_kind()} か一覧のチケットで出していてまだ返っていない、(b) カードが終わった、'
            '(c) 窓口・本人以外の待つ相手と物 (ほかの人の確認・CI・外部の返事など) を本文に書いた (「waiting: <相手と物>」の行なら確か)、'
            f'(d) 決まった時刻まで待つことをカードに書いた ({layers.skill_path("scripts", "coord-report")} card wait-until "<YYYY-MM-DD HH:MM> <何を待つか>")、のどれかのときだけ。'
            + (f'カードの本筋は「{main}」。' if main else '')
            + '続けられる作業があれば続ける。答えが要るなら ' + ask_cmd() + ' で窓口に聞いてから止まる (coord-report だけでは窓口に届くのが遅れる)')


# ---- 2 段階目: 外から再開させるかの判定 ----

def newest_transcript(worktree_name, paths_of, now_s=None):
    """worktree で最後に話した会話記録のパス。書き換えの時刻でなく最後の発言の時刻で選ぶ (付帯の行だけ書き足された記録を拾わない)"""
    import coord_common
    best, best_at = None, -1
    for p in paths_of(worktree_name):
        if now_s and os.path.getmtime(p) < now_s - 86400:
            continue
        try:
            tail = coord_common.tail_of_file(p)
        except OSError:
            continue
        if tail and tail[2] > best_at:
            best, best_at = p, tail[2]
    return best


def process_lines(run=subprocess.run):
    """[(動いている秒, コマンド)] (インターフェース machine.process_ages)。読めない・PC のアダプターが無ければ []"""
    return machine.process_ages(run)


COMMAND_WORD = re.compile(r'[\s\'"=:,]+')
PATH_MAX_CHARS = 4096  # これより長い語はパスでない


def words_naming(command, child):
    """コマンドのうち、担当の名前を含む語。パスの形を探す時間は文字の数の 2 乗で伸び、探している間はほかのスレッドも進まないので、短く切ってから当てる"""
    return [w for w in COMMAND_WORD.split(command) if child in w and len(w) <= PATH_MAX_CHARS] if child in command else []


def busy_reason(child, transcript_path, now_s, processes=(), recent_s=SUBAGENT_RECENT_S):
    """担当が自分で流している処理がまだ動いているか。動いていれば何が動いているかの文、無ければ None。
    バックグラウンドの作業 (下位のエージェント・裏の処理) が書き出すファイル (インターフェース agent.side_work_files) と、
    担当の worktree で動くテスト・ブラウザの自動操作・アプリのプロセス (通しテストと録画など) を見る"""
    for why, paths in agent.side_work_files(transcript_path):
        if any(now_s - os.path.getmtime(p) < recent_s for p in paths if os.path.exists(p)):
            return why
    # worktree のパスの形はインターフェース runtime.worktree_path_pattern。実行環境が決めていなければプロセスでは見分けない (どの道が worktree かを決め打ちしない)
    mark = re.compile(runtime.worktree_path_pattern()) if runtime.worktree_path_pattern() else None
    for age, command in processes if mark else ():
        if age < PROCESS_MAX_AGE_S and any(m.group(2) == child for w in words_naming(command, child) for m in mark.finditer(w)):
            return f'worktree でプロセスが動いている: {command[:80]}'
    return None


def ci_pending(pr, run=subprocess.run):
    """PR のチェックがまだ終わっていないか。True / False / None (コードホストから読めない。インターフェース codehost.pr_checks)"""
    rows = codehost.pr_checks(pr, run=run, fields='result')
    if rows is None:
        return None
    return any(x.get('result') == 'pending' for x in rows)  # インターフェース codehost の一般の形 (result: pass・fail・pending・skipping・cancel)


# <CHILD> は担当の呼び名 (layers.child_word。使う時に埋める)
JUDGE_PROMPT = '''チームの<CHILD>の AI が手を止めた。最後の返答に書いた待ちが、いま本当に続いていそうかを判定する。
<CHILD>が止まってよいのは、窓口・本人以外の相手や物 (人の確認・外部の返事・デプロイ・裏で走る作業など) の終わりを待つときだけ。
窓口・本人の答えを待つのに %s を出していない、待つ物がもう終わっている、または続けられる作業が残っているなら「再開させる」。
JSON だけを返す: {"wake": true か false, "why": "再開させるなら、何が無いので止まる理由が見えないかを 1 文で"}

カードの本筋: %s
<CHILD>の最後の返答:
%s
'''


@coord_trials.judged  # LLM を呼ぶ判定。試しの間は時間とトークンを残す
def judge(card, text, cache, ask=None):
    """機械で決まらない待ち (人・外部・デプロイなど) を安いモデルに判定させる。同じ返答は 1 回だけ読む。(wake, why)"""
    key = hashlib.sha1(f'{main_line(card)}\n{text}'.encode('utf-8')).hexdigest()
    if key in cache:
        return tuple(cache[key])
    if ask is None:
        import coord_common
        ask = lambda prompt: coord_common.run_reading(prompt, JUDGE_MODEL, JUDGE_TIMEOUT_S)  # noqa: E731
    try:
        raw = str(ask(JUDGE_PROMPT.replace('<CHILD>', layers.child_word()) % (ask_kind(), main_line(card) or '(無し)', str(text)[-2000:]))).strip()
        got = json.loads(raw[raw.find('{'):raw.rfind('}') + 1])
        verdict = (bool(got.get('wake')), str(got.get('why') or '').strip())
    except Exception:  # noqa: BLE001  判定できなければ再開させない (外れて再開させるより、次の回に読み直す)
        return False, ''
    cache[key] = list(verdict)
    return verdict


def wake_reason(state, answers, child, tail, open_asks=(), ci=ci_pending, judged=None, ask=None, now_s=None):
    """再開させる理由の文 (「<何が無いので止まる理由が見えない>」)。再開させなければ None"""
    ground = may_stop(state, answers, child, tail, open_asks, now_s=now_s)
    if ground is None:
        if scheduled_wait(tail, main_line(card_of(state, child))):
            return None
        if waits_on_owner(tail['text']):
            return f'本人の返事を待つと書いているが、その質問が {ask_kind()} にも一覧にも出ていないので、本人の答えを待つなら {ask_kind()} で窓口に出す'
        return '出した質問・カードの終わり・窓口と本人以外の待ちのどれも無いので、止まる理由が見えない'
    kind, detail = ground
    if kind != 'named':
        return None
    m = ci_wait().search(detail)
    if m:
        pr = m.group(1) or m.group(2)
        pending = ci(pr)
        if pending is False:
            return f'待っていると書いた PR {codehost.pr_mark()}{pr} のチェックはもう終わっているので、止まる理由が見えない'
        if pending:
            return None
    wake, why = judge(card_of(state, child), tail['text'], judged if judged is not None else {}, ask)
    return (why or '書いた待ちが続いていると読めないので、止まる理由が見えない') if wake else None


def wake_due(config, state, answers, live_children, now_s, open_asks=(), paths_of=None, ci=ci_pending, ask=None, seen=None, processes=None, has_pr=None):
    """再開させる担当・上げる担当・カードを閉じ忘れた担当。返す: ([(担当, 理由)], [(担当, 理由)], [担当])。seen (再開させた記録) を更新する。
    has_pr(担当) は、開いた PR か順番待ちの PR があるか。あれば閉じ忘れに数えない (閉じると作業が消える)"""
    if paths_of is None:
        import coord_common
        paths_of = coord_common.transcript_paths
    seen = {} if seen is None else seen
    judged = seen.setdefault('judged', {})
    wake, escalate, forgot = [], [], []
    for child in config.get('children') or {}:
        if child == config.get('auditor'):
            continue
        card = card_of(state, child)
        if card.get('phase') == 'done':
            continue
        live = (live_children or {}).get(child) or {}
        if live.get('working'):
            continue
        path = newest_transcript(child, paths_of, now_s)
        if not path:
            continue
        tail = transcript_tail(path)
        if tail['role'] != 'assistant' or now_s - tail['at'] < WAKE_IDLE_S:
            continue
        if processes is None:
            processes = process_lines()
        if busy_reason(child, path, now_s, processes):
            continue
        mine = seen.setdefault('children', {}).setdefault(child, {})
        ground = may_stop(state, answers, child, tail, open_asks, now_s=now_s)
        if ground and ground[0] == 'stopped':
            # 本人が止めた担当は再開させない (ほかの外れより害が大きい)。カードが開いたままなのを窓口へ 1 度だけ上げる。
            # 上げるのは、本人の言葉に止める語があり、入れる前の PR も無いときだけ
            if mine.get('forgot_close') != tail['heard'] and owner_said_stop(tail.get('heard_text')) and not (has_pr and has_pr(child)):
                mine['forgot_close'] = tail['heard']
                forgot.append(child)
            continue
        until = wait_until(card)
        if until and until_s(until[0]) <= now_s and mine.get('woke_until') != until[0] and not (ground and ground[0] in ('closed', 'held', 'handed')):
            # カードに書いた待つ時刻が来た: 1 度だけ起こす。その時刻より後に担当がもう動いていれば起こさない (後はいつもの止まる理由で見る)
            mine['woke_until'] = until[0]
            if tail['at'] < until_s(until[0]):
                mine['times'] = [t for t in mine.get('times') or [] if now_s - t < WAKE_WINDOW_S] + [now_s]  # いつもの再開と同じ間隔を空ける
                wake.append((child, f'カードに書いた待つ時刻 {until[0]} になった ({until[1]})。待っていたものを確認して進める'))
                continue
        reason = wake_reason(state, answers, child, tail, open_asks, ci, judged, ask, now_s=now_s)
        if not reason:
            mine.update(streak=0, escalated=False)  # 待つ理由が見えた: 再開させた回数を数え直す
            continue
        times = [t for t in mine.get('times') or [] if now_s - t < WAKE_WINDOW_S]
        mine['times'] = times
        last = max(mine.get('times') or [0])
        if now_s - last < WAKE_GAP_S:
            continue
        # 再開させても待つ理由の無いまま止まるのが続いた (返事だけして止まるのも含む)。窓口へ上げるのは 1 度だけ
        if mine.get('streak', 0) >= WAKE_LIMIT:
            if not mine.get('escalated'):
                mine['escalated'] = True
                escalate.append((child, reason))
            continue
        if len(times) >= WAKE_LIMIT:
            continue
        mine['times'] = times + [now_s]
        mine['streak'] = mine.get('streak', 0) + 1
        wake.append((child, reason))
    if len(judged) > 500:
        seen['judged'] = dict(list(judged.items())[-200:])
    return wake, escalate, forgot


def busy_of(processes, paths_of=None, now_s=None):
    """child_states に渡す、担当が自分で流している処理の見分け (担当の名前 → 何が動いているか / None)。"""
    def busy(child):
        import coord_common
        path = newest_transcript(child, paths_of or coord_common.transcript_paths, now_s or time.time())
        return busy_reason(child, path, now_s or time.time(), processes) if path else None
    return busy


# ---- 1 つの worktree に並行のセッション ----
PARALLEL_WINDOW_S = 86400
PARALLEL_IDLE_S = 1800


def workspace_rows(ps):
    """worktree の一覧の答え ps を一般の形の行にする (インターフェース runtime.workspace_rows)。アダプターが無ければ空"""
    return runtime.workspace_rows(ps)


def worktree_agents(ps):
    """worktree の一覧の答えから { worktree の名前: [{'sid', 'state', 'since_s', 'title'}]}。 worktree に開いている、担当でないエージェントのセッション"""
    out = {}
    for w in workspace_rows(ps):
        for a in w.get('agents') or []:
            out.setdefault(w['name'], []).append(dict(a))
    return out


def _short_sid(sid):
    return str(runtime.session_key(sid))[:8]


def parallel_sessions(child, paths_of, now_s, agents=None):
    """worktree に並行のセッションがあり、最後に動いたもの以外で 30 分以上止まっているもの [(呼び名, 止まった分, 止まった時刻の秒)]。
    開いているセッション (worktree の一覧) が読めればそれで見る。閉じた 2 つ目の記録が残っているだけなら出さない。
    会話記録の最後の発言では、閉じたセッションと開いたセッションを分けられない (閉じた記録の時刻だけが新しくなることがある)。読めないときだけ会話記録の直近 24 時間で見る"""
    if agents is not None:
        panes = agents.get(child) or []
        if len(panes) < 2:
            return []
        panes = sorted(panes, key=lambda x: (x['state'] in ('working', 'blocked'), x['since_s']), reverse=True)
        return [(f"{x['title'] or x['sid']} ({_short_sid(x['sid'])})", int((now_s - x['since_s']) // 60), int(x['since_s'])) for x in panes[1:]
                if x['state'] not in ('working', 'blocked') and now_s - x['since_s'] >= PARALLEL_IDLE_S]
    import coord_common
    talked = []
    for p in paths_of(child):
        if os.path.getmtime(p) < now_s - PARALLEL_WINDOW_S:
            continue
        try:
            tail = coord_common.tail_of_file(p)
        except OSError:
            continue
        if tail and tail[2] >= now_s - PARALLEL_WINDOW_S:
            talked.append((tail[2], f'会話記録 {os.path.basename(p)[:8]}'))
    talked.sort(reverse=True)
    return [(name, int((now_s - at) // 60), int(at)) for at, name in talked[1:] if now_s - at >= PARALLEL_IDLE_S]


def parallel_due(config, now_s, seen, paths_of=None, agents=None):
    """窓口へ上げる並行のセッション [(担当, 呼び名, 止まった分)]。同じセッションの同じ止まりは 1 度だけ"""
    if paths_of is None:
        import coord_common
        paths_of = coord_common.transcript_paths
    told = seen.setdefault('parallel', {})
    out = []
    for child in config.get('children') or {}:
        for sid, minutes, stopped_at in parallel_sessions(child, paths_of, now_s, agents):
            # 同じ止まりは 1 度だけ。止まった時刻で見る
            key = f'{child}:{sid}'
            if told.get(key) != stopped_at:
                out.append((child, sid, minutes))
            told[key] = stopped_at
    return out


# ---- 担当の worktree の形 ----
# マージ済みのブランチ・main・master のブランチのまま手が空く (製品の流れの崩れはレイヤーの登録 WORKSPACE_SHAPE_CHECKS)、孫の worktree を作る (別のリポジトリでも同じリポジトリでも)、セッションが 2 つある。3 つのどれかがあれば窓口へ 1 行で上げる。PR は手の空いた担当のブランチだけ 6 時間に 1 回読む (コードホストの利用上限に当たる)
# マージ済みのブランチのままの崩れは担当が自分で直せるので、残りの仕事のある担当へ直接送り、SHAPE_ESCALATE_S たっても直らないときだけ窓口へ上げる
PR_CACHE_S = 6 * 3600
SHAPE_ESCALATE_S = 2 * 3600
MERGED_HEAD = 'マージ済みのブランチ ('
MAIN_BRANCHES = ('main', 'master')  # git の既定のブランチの名前 (git はコアの前提)


def main_branches():
    """担当が worktree に残していてはいけない、みんなの既定のブランチの名前 (値 main_branches。使う時に読む。既定は git の main・master)"""
    return tuple(layers.value('main_branches') or MAIN_BRANCHES)


def layer_hooks(name):
    """どのレイヤーのアダプターにもある登録の並び name を、種類の順 (layers.KINDS) につないだ一覧 (coord_common._layer_hooks と違い、呼べない物は外す。フックが単体で読むので coord_common を読まない)"""
    out = []
    for kind in layers.KINDS:
        mod = layers.impl(kind)
        out += [fn for fn in (getattr(mod, name, None) or ()) if callable(fn)] if mod else []
    return out


def branch_prs(path, branch, run=subprocess.run):
    """worktree のブランチの PR [{'number', 'state', 'base'}] (インターフェース codehost.pr_list の一般の形)。読めなければ None"""
    return codehost.pr_list(run=run, cwd=path, head=branch, state='all', fields='number,state,base', limit=20)


def default_branch(path, run=subprocess.run):
    """worktree のリポジトリの、コードホストでの既定のブランチ。読めなければ None。
    ローカルの origin/HEAD は clone の時のまま古いことがある (コードホストで既定のブランチを替えても、ローカルでは main を指したままのことがある)"""
    return codehost.default_branch(path, run=run)


def shape_problems(child, ps, idle, prs_of, default_of=lambda path: None):
    """担当の worktree の崩れ。idle は担当の手が空いているか、prs_of(path, branch) はブランチの PR、default_of(path) はリポジトリの既定のブランチ"""
    rows = workspace_rows(ps)
    w = next((x for x in rows if x['name'] == child), None)
    if not w:
        return []
    problems = []
    branch = w.get('branch') or ''
    if idle and branch:
        if branch in main_branches():
            problems.append(f'worktree が {branch} のブランチのまま')
        else:
            prs = prs_of(w['path'], branch) or []
            merged = [p for p in prs if p.get('state') == 'merged']
            if merged and not any(p.get('state') == 'open' for p in prs):
                problems.append(f"{MERGED_HEAD}{branch}、{codehost.pr_mark()}{merged[0]['number']}) のまま手が空いている")
            # 製品の流れに固有の崩れ (PR の宛て先の決まりなど) は、レイヤーの登録 WORKSPACE_SHAPE_CHECKS が足す。
            # 関数は (worktree の行 (runtime.workspace_rows の形), ブランチの PR [{number, state, base}], default_of) → [崩れの文]。1 つが落ちてもほかを止めない
            for fn in layer_hooks('WORKSPACE_SHAPE_CHECKS'):
                try:
                    problems += [str(x) for x in (fn(w, prs, default_of) or ())]
                except Exception:  # noqa: BLE001
                    pass
    me = w.get('id')
    for g in rows:
        if me and g.get('parent_id') == me:
            other = '別のリポジトリ ' + str(g.get('repo')) if g.get('repo') != w.get('repo') else '同じリポジトリ'
            problems.append(f"孫の worktree {g.get('path')} ({other})")
    panes = w.get('agents') or []
    if len(panes) >= 2:
        problems.append(f'セッションが {len(panes)} つある')
    return problems


def merged_shape_step(child, problem, now_s, sent, has_work, told_before):
    """マージ済みのブランチのままの崩れ problem をどうするか: 'send' (担当へ直接送る)・'escalate' (直らないので窓口へ)・None (何もしない)。
    sent は {担当: {'what', 'at', 'up'}}。担当が動いている間は崩れを見ないので、送った記録は動いても消さない (消すと、手が空くたびに送る)"""
    if not has_work(child):
        return None  # 残りの仕事の無い担当は、閉じる候補 (CLOSE-DUE) に出る
    row = sent.get(child)
    if not row or row.get('what') != problem:
        sent[child] = {'what': problem, 'at': now_s, 'up': told_before}  # 前に窓口へ出した崩れは、窓口が担当へ渡している
        return None if told_before else 'send'
    if not row.get('up') and now_s - row['at'] >= SHAPE_ESCALATE_S:
        row['up'] = True
        return 'escalate'
    return None


def shape_text(problem, base):
    """マージ済みのブランチのままの担当へ直接送る文。base は切り直す元のブランチ (読めなければ None)"""
    return (f"あなたの worktree が、{problem.removesuffix(' のまま手が空いている')} のままです。次の作業の前に、{'origin/' + base if base else 'リポジトリの既定のブランチ'} から新しいブランチを切って移ってください。"
            '先に、コミットしていない変更と push していないコミットが無いことを確認し、あれば消さずに新しいブランチへ移してください。別の worktree やセッションは足しません。返信は要りません。')


def cached_prs(seen, path, branch, now_s, run=subprocess.run):
    """ブランチの PR (branch_prs)。読めたら PR_CACHE_S の間は使い回す"""
    cache = seen.setdefault('prs', {})
    hit = cache.get(f'{path}:{branch}')
    if hit and now_s - hit['t'] < PR_CACHE_S:
        return hit['rows']
    rows = branch_prs(path, branch, run)
    if rows is not None:
        cache[f'{path}:{branch}'] = {'t': now_s, 'rows': rows}
    return rows


def has_open_pr(child, ps, now_s, seen, queued=(), run=subprocess.run):
    """担当に、開いた PR か順番待ちの PR (queued: 順番の表の、まだ済んでいない PR の担当) があるか。PR を読めなければ、あるとみなす"""
    if child in queued:
        return True
    if ps is None:
        return True
    w = next((x for x in workspace_rows(ps) if x['name'] == child), None)
    if not w or not w.get('branch') or w['branch'] in main_branches():
        return False
    prs = cached_prs(seen, w['path'], w['branch'], now_s, run)
    return prs is None or any(p.get('state') == 'open' for p in prs)


def shape_due(config, ps, now_s, seen, idle_of, run=subprocess.run, closed=(), has_work=None, direct=None):
    """窓口へ上げる、 worktree の形の崩れ [(担当, [崩れ])]。同じ崩れの組は 1 度だけ。
    has_work(担当) (残りの仕事があるか) と direct (list) を渡すと、マージ済みのブランチのままの崩れは窓口へ上げず、
    担当へ直接送る (担当, 文) を direct に足す。直らないときだけ窓口へ上げる"""
    told = seen.setdefault('shape', {})
    sent = seen.setdefault('shape_sent', {})

    def prs_of(path, branch):
        return cached_prs(seen, path, branch, now_s, run)
    defaults = seen.setdefault('default_branch', {})

    def default_of(path):
        repo = next((str(w.get('repo')) for w in workspace_rows(ps) if w.get('path') == path), path)
        hit = defaults.get(repo)
        if hit and now_s - hit['t'] < 86400:
            return hit['name']
        name = default_branch(path, run)
        if name:
            defaults[repo] = {'t': now_s, 'name': name}
        return name
    out = []
    for child in config.get('children') or {}:
        if child == config.get('auditor') or child in closed:
            continue
        problems = shape_problems(child, ps, idle_of(child), prs_of, default_of)
        merged = next((p for p in problems if p.startswith(MERGED_HEAD)), None) if direct is not None else None
        if merged:
            before = (told.get(child) or '').split(' / ')
            step = merged_shape_step(child, merged, now_s, sent, has_work, merged in before)
            problems = [p for p in problems if p != merged]
            if merged in before:
                told[child] = ' / '.join(p for p in before if p != merged)
            if step == 'send':
                path = next(w['path'] for w in workspace_rows(ps) if w['name'] == child)
                direct.append((child, shape_text(merged, default_of(path))))
            elif step == 'escalate':
                out.append((child, [f'{merged} (担当へ直接送って {SHAPE_ESCALATE_S // 3600} 時間たっても直っていない)']))
        key = ' / '.join(sorted(problems))
        if not problems:
            told.pop(child, None)
            continue
        if told.get(child) == key:
            continue
        told[child] = key
        out.append((child, problems))
    return out


def wake_text(reason):
    return f'{reason}。続けられる作業を続けるか、答えが要るなら {ask_kind()} を出す'
