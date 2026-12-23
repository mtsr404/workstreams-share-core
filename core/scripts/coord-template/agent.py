"""エージェントへのインターフェース: 担当と窓口を動かす AI のエージェントの、LLM の呼び方・モデルの名前・会話の記録・ツールの名前・プロセス。

コアはエージェントの CLI・ツール名・会話の記録の形を直接書かず、ここを通す。やり方はエージェントのアダプター
(layers/agent/impl.py) が同じ名前の関数・定数で持つ。アダプターが無ければ、どの関数も一般の既定を返す
(名前の一覧は空、会話の記録は無い、LLM は呼べない)。

アダプターの形 (どれも省ける):
- 定数: NAME・WORDS・TRANSCRIPT_ROOTS・ACCOUNTS_KEY・ASK_UI_TOOL・SUBAGENT_TOOLS・SUBAGENT_PROMPT_FIELD・SELF_WAKE_TOOLS・RECURRING_WAKE_TOOLS・OTHER_SESSION_PREFIXES・
  INJECTED_PREFIXES・CHAT_PREFIXES・NOT_OWNER_PREFIXES・HOOKS_DIR・RESTART_COMMAND・COMPACT_COMMAND・SUBAGENT_WORDS・TOOL_DENIAL_TEXT・USAGE_LIMITS
- 関数: ask・ask_usage・hook_names・model_of・processes・transcript_paths・transcript_files・transcript_events・transcript_row・first_user_text・
  last_tool_denial・usage_turns・subagent_first_prompt・subagent_transcript・side_work_files・chat_items・shell_command・
  session_start_kind・subprocess_env・model_counts・model_label・lite_models・context_size・session_transcripts・install_hooks
  (このファイルの同じ名前の関数の形。何を渡し何が返るかは各関数の docstring)
"""
import subprocess
import time

import layers



def _impl():
    return layers.impl('agent')


def _fn(name):
    m = _impl()
    return getattr(m, name, None) if m else None


def _const(name, default):
    m = _impl()
    v = getattr(m, name, None) if m else None
    return default if v is None else v


class Unavailable(RuntimeError):
    """エージェントのアダプターが無いので、LLM を呼べない"""


def name():
    """エージェントの名前 (本人に見せる文に使う)。既定は「エージェント」"""
    return _const('NAME', '') or 'エージェント'


# ---- LLM を 1 回呼ぶ ----

def ask(prompt, model, timeout, system='指示どおりに JSON だけを返す'):
    """材料 prompt だけを渡して 1 回答えさせ、返した文を返す。設定・ツール・worktree の指示は読ませない。
    model は強さ (strong: 読み落としが高くつく判断・standard: ふつうの読み・light: 速く安い判定) かモデルの名前。
    timeout は秒。アダプターが無ければ Unavailable を投げる。
    アダプターに ask_usage (文と使用量 {usage, cost} を返す) があればそれを使い、試しのチェックから呼ばれたときは使用量を記録に残す (coord_trials)"""
    with_usage = _fn('ask_usage')
    if with_usage:
        t0 = time.monotonic()
        text, used = with_usage(prompt, model_of(model), timeout, system)
        try:
            import coord_trials
            coord_trials.record_tokens((used or {}).get('usage'), (used or {}).get('cost'), round((time.monotonic() - t0) * 1000))
        except Exception:  # noqa: BLE001  記録が書けなくても答えは返す
            pass
        return text
    fn = _fn('ask')
    if not fn:
        raise Unavailable('エージェントのアダプターが無いので LLM を呼べない')
    return fn(prompt, model_of(model), timeout, system)


def ask_usage(prompt, model, timeout, system='指示どおりに JSON だけを返す'):
    """ask と同じ答えの文と、その 1 回の費用 (ドル。アダプターが使用量を返さなければ None)"""
    with_usage = _fn('ask_usage')
    if with_usage:
        text, used = with_usage(prompt, model_of(model), timeout, system)
        return text, (used or {}).get('cost')
    return ask(prompt, model, timeout, system), None


def recent_context(path, **kw):
    """会話の記録の末尾の直前の発言 [(種類, 本文)] (アダプターの recent_context)。アダプターに無ければ []"""
    fn = _fn('recent_context')
    return fn(path, **kw) if fn else []


def model_counts(worktree_path, since_s, until_s, session=None, roots=None):
    """worktree worktree_path の会話の記録で、since_s〜until_s (秒) に応答したモデルを数える。
    返す: ({本体の会話のモデル: 応答の数}, {下請け (サブエージェント) のモデル: 本数})。session (エージェントの会話の id) を渡すと
    その会話と下請けだけを見る (worktree をほかのセッションと共有する担当)。roots は会話の記録の保存先 (試しに替える)。アダプターが無ければ ({}, {})"""
    fn = _fn('model_counts')
    return fn(worktree_path, since_s, until_s, session, roots=roots) if fn else ({}, {})


def model_label(model):
    """モデルの名前を、本人に見せる短い呼び名にする。アダプターに無ければそのまま"""
    fn = _fn('model_label')
    return (fn(model) if fn else None) or str(model or '')


def lite_models():
    """軽いモデルの呼び名 (model_label の返す形) に当たる正規表現の文字列。画面がチケットのモデルのラベルを目立たせる。アダプターに無ければ空 (目立たせない)"""
    fn = _fn('lite_models')
    return (fn() if fn else None) or ''


def hook_names():
    """エージェントのフックの名前 (スクリプトの名前、拡張子なし) の一覧。試しのチェックの一覧に載せる名前を集めるのに使う (coord_trials)。
    アダプターが無ければ空"""
    fn = _fn('hook_names')
    return sorted(fn() or ()) if fn else []


def model_of(tier):
    """強さ (strong・standard・light) をエージェントのモデルの名前にする。アダプターに無ければ tier をそのまま返す"""
    fn = _fn('model_of')
    return (fn(tier) if fn else None) or tier


# ---- ツールの名前 ----

def ask_ui_tool():
    """エージェントが担当の画面に選択肢のウィンドウを出すツールの名前。無ければ空"""
    return _const('ASK_UI_TOOL', '') or ''


def subagent_tools():
    """担当が下位のエージェントに作業を渡すツールの名前 (フックが、渡す作業を記録したかを確認する)。無ければ空"""
    return tuple(_const('SUBAGENT_TOOLS', ()) or ())


def subagent_prompt_field():
    """下位のエージェントに渡すツールの、依頼の文の欄の名前"""
    return _const('SUBAGENT_PROMPT_FIELD', '') or 'prompt'


def recurring_wake_tools():
    """自分を再開させる予約のうち、決まった間隔でくり返す予約のツールの名前 (点検の送信先に数える)。無ければ空"""
    return tuple(_const('RECURRING_WAKE_TOOLS', ()) or ())


def injected_prefixes():
    """エージェントが会話に入れる、本人の発言でない文の頭 (システムのラベル・割り込みの通知・圧縮の後の続きなど) の tuple。無ければ空"""
    return tuple(_const('INJECTED_PREFIXES', ()) or ())


def accounts_key():
    """実行環境がこのエージェントのアカウントを並べるキー (runtime.accounts に渡す)。無ければ None"""
    return _const('ACCOUNTS_KEY', None)


# ---- プロセス ----

def processes(run=subprocess.run, session_env='COORD_SESSION_ID'):
    """動いているエージェントの [{pid, profile: アカウントのフォルダ, session: セッションの id}]。
    run は subprocess.run の形、session_env はセッションの id が入る環境変数の名前。アダプターが無ければ空"""
    fn = _fn('processes')
    return fn(run, session_env) if fn else []


# ---- 会話の記録 ----

def transcript_roots():
    """担当と窓口の会話の記録の保存先の候補 (~ を含んでよい)。無ければ空"""
    return tuple(_const('TRANSCRIPT_ROOTS', ()) or ())


def transcript_paths(worktree_name):
    """worktree の名前 worktree_name のセッションの会話の記録を全部、古い順に返す (同じセッションのコピーは 1 つ)。無ければ空"""
    fn = _fn('transcript_paths')
    return list(fn(worktree_name)) if fn else []


def transcript_events(path, since='', owner_only=False):
    """記録 path の出来事を古い順に (時刻 'YYYY-MM-DD HH:MM:SS', 行の id か None, 種類, 本文) で出す。
    種類: user (利用者の発言)・queued (作業の途中に届いた発言)・text (エージェントの本文)・command (シェルのコマンド)・subagent (下位のエージェントへの依頼)。
    since より前の行は出さない。owner_only なら user と queued だけ。アダプターが無ければ何も出さない"""
    fn = _fn('transcript_events')
    return fn(path, since, owner_only) if fn else iter(())


def first_user_text(path):
    """記録 path の最初の利用者の発言 (時刻, 本文)。無ければ None"""
    fn = _fn('first_user_text')
    return fn(path) if fn else None


def restart_command():
    """エージェントの会話を始め直すコマンド (窓口の coord.py restart が送る)。アダプターの RESTART_COMMAND。無ければ空 (始め直せない)"""
    return _const('RESTART_COMMAND', '') or ''


def compact_command():
    """エージェントの会話を要約にして続けるコマンド (監視が本人の答え待ちに入った担当へ送る。coord_compact)。
    アダプターの COMPACT_COMMAND。無ければ空 (要約を送らない)"""
    return _const('COMPACT_COMMAND', '') or ''


def context_size(path):
    """記録 path の最後の本体の応答が読んだ文脈の大きさ (トークンの数)。会話を要約にした後にまだ応答が無い・読めない・アダプターが無ければ 0"""
    fn = _fn('context_size')
    return (fn(path) if fn else 0) or 0


def session_transcripts(worktree_path, session, roots=None):
    """worktree worktree_path の会話のうち、エージェントの会話の id が session のものの記録の道の並び
    (worktree をほかのセッションと共有する担当の記録を探す)。roots は会話の記録の保存先 (試しに替える)。無ければ空"""
    fn = _fn('session_transcripts')
    return list(fn(worktree_path, session, roots=roots) or []) if fn else []


def subagent_words():
    """経緯を知らない item_reader (新しい下位のエージェント) を立てる案内の言葉。キー:
    how: 立て方、id: 返ってくる id の呼び名、read_all: 渡したファイルを全部読ませる言い方 (coord_rejections)、
    record_how: 判定役の依頼の仕方と会話の id の残し方 (coord_checkpoints.judge_how_record。無ければコアの一般の言い方)。
    アダプターの SUBAGENT_WORDS。無ければ一般の言い方"""
    out = {'how': '経緯を知らない新しい下位のエージェント', 'id': '下位のエージェントの id', 'read_all': '開いて全部読む'}
    out.update(_const('SUBAGENT_WORDS', {}) or {})
    return out


def last_tool_denial(path):
    """会話の記録 path で、最後に取り消されたツールの呼び出し {'kind': 取り消しの種類, 'at': 時刻か None, 'interrupt': 割り込みで取り消されたか}。
    割り込み (別の連絡が実行の最中に届いた・利用者が中断した) は、利用者が断ったのとは違う。無い・アダプターが無ければ None"""
    fn = _fn('last_tool_denial')
    return fn(path) if fn else None


def tool_denial_text():
    """エージェントがツールの取り消しを伝える文を見分ける正規表現の文字列。無ければ ''"""
    return _const('TOOL_DENIAL_TEXT', '') or ''


def word(key, default=''):
    """エージェントに結び付いた言葉。アダプターの WORDS に無ければ default。key:
    stats_token_note (統計の画面のトークンの数え方の説明)・usage_window (アカウントの利用枠の期間の呼び名)・
    subagent (下位のエージェントの呼び名)・read_whole (ファイルの全文を読む言い方)・hook (エージェントのフックの呼び名。案内の文に並べる)"""
    return (_const('WORDS', {}) or {}).get(key) or default


# ---- 使用量・窓口とのやりとり・下位のエージェントの会話 (coord_tokens・coord_chat・coord_checkpoints が使う) ----

def usage_turns(worktree_name, since_s):
    """worktree の名前 worktree_name のセッションの、since_s (epoch 秒) より後の応答を 1 つずつ出す。同じ応答は 1 回。
    1 つは {'sub': 下位のエージェントの応答か, 'source': 記録の名前 (下位のエージェントごとに別),
    'at': 時刻 (UTC の 'YYYY-MM-DDTHH:MM:SS…') か None, 'read': 文脈のうちキャッシュから読み直したトークン, 'context': その応答の文脈の全トークン}。
    アダプターが無ければ何も出さない"""
    fn = _fn('usage_turns')
    return fn(worktree_name, since_s) if fn else iter(())


def subagent_first_prompt(source, limit=60):
    """usage_turns の source が下位のエージェントの記録なら、その最初の依頼文の頭 (空白を詰めて limit 字)。無ければ空"""
    fn = _fn('subagent_first_prompt')
    return (fn(source, limit) if fn else '') or ''


def chat_items(line):
    """会話の記録の 1 行 (bytes) を (時刻 'YYYY-MM-DD HH:MM:SS' (ローカルの時刻。読めなければ空), [(種類, 本文)]) にする。
    種類: user (セッションに届いた文)・queued (作業の途中に届いた文)・reply (セッションの本文。1 行につき最後の本文だけ)。
    関わらない行 (下位のエージェント・メタの行・ツールの結果・エージェントが自分で入れた応答) は None。アダプターが無ければ None"""
    fn = _fn('chat_items')
    return fn(line) if fn else None


def chat_prefixes():
    """窓口とのやりとりを構築するときに、エージェントが会話に入れる文の見分け:
    {'ignored': 数えない文の頭, 'ignored_anywhere': どこかに含めば数えない文, 'other': 本人以外から届いた連絡の頭}。無ければどれも空"""
    out = {'ignored': (), 'ignored_anywhere': (), 'other': ()}
    out.update({k: tuple(v) for k, v in (_const('CHAT_PREFIXES', {}) or {}).items()})
    return out


def subagent_transcript(agent_id):
    """下位のエージェント agent_id の会話: {'path': 記録, 'first': 最初の依頼, 'last': 最後の本文, 'started': 始めた時刻 (epoch 秒) か None,
    'agent_type': 種類か None}。見つからない・アダプターが無ければ None"""
    fn = _fn('subagent_transcript')
    return fn(agent_id) if fn else None


# ---- 会話の記録の 1 行・記録のファイル・バックグラウンドの作業 (coord_wake・coord_child_msgs・coord_owner_words が使う) ----

def transcript_row(line):
    """会話の記録の 1 行 line (文字列) を一般の形の dict にする。記録の行でない (読めず、拾うものも無い) なら None。
      id: 行の id か None
      at: 時刻 (epoch 秒、UTC)。読めなければ 0
      role: 'user' (エージェントへ届いた文・ツールの結果)・'assistant' (エージェントの応答)・None (会話でない行。時刻と finished だけを持つ)
      side: 下位のエージェントの行か / meta: エージェントが自分で入れた付帯の行か (エージェントが応答しないコマンドとその出力の行も) / summary: 会話を縮めた要約の行か
      blocks: 内容を順に。{'type': 'text', 'text'}・
              {'type': 'call', 'id', 'name': ツールの名前, 'input': 入力の dict, 'command': 入力のコマンドの文 (無ければ ''), 'self_wake': 自分を後で再開させる予約か}・
              {'type': 'result', 'call_id': 呼び出しの id, 'content': 結果の文, 'background': 呼び出しが裏に回ったと告げる結果か}・
              {'type': 'other'}。内容が 1 つの文だけの行は [{'type': 'text', 'text': その文}]
      finished: この行が「終わった」と告げる、裏に回った呼び出しの id の list
      queued: 作業中に届き、ツールの合間に会話へ入った文 (role が None の行に付く。無ければ '' か欄が無い)
    アダプターが無ければ None (記録は読めない)"""
    fn = _fn('transcript_row')
    return fn(line) if fn else None


def transcript_files(worktree_name, roots=None):
    """worktree の名前 worktree_name のセッションの会話の記録のファイルを、フォルダの候補 roots (既定は transcript_roots()) の順に全部返す。
    transcript_paths と違い、同じ記録のコピーを 1 つにしない (呼ぶ側が実体のパスでまとめる)。アダプターが無ければ空"""
    fn = _fn('transcript_files')
    return list(fn(worktree_name, roots)) if fn else []


def side_work_files(transcript_path):
    """記録 transcript_path のセッションが裏で動かしている作業 (下位のエージェント・裏の処理) が書き出すファイル [(何が動いているかの文, [パス])]。
    呼ぶ側はパスの書き換えの時刻で、まだ動いているかを見る。アダプターが無ければ空"""
    fn = _fn('side_work_files')
    return list(fn(transcript_path)) if fn else []


def not_owner_prefixes():
    """会話の記録の利用者の行に入るが、本人の言葉でない文 (エージェントのラベル・割り込みの通知・要約の後の続き・スキルの読み込みなど) の頭の tuple。
    本人の発言を集めるときに外す。無ければ空"""
    return tuple(_const('NOT_OWNER_PREFIXES', ()) or ())


def shell_command(tool, inp):
    """ツール tool を入力 inp (dict) で呼んだのがシェルのコマンドの実行なら、そのコマンドの文 (無ければ '')。ほかのツールとアダプターが無いときは None"""
    fn = _fn('shell_command')
    return fn(tool, inp) if fn else None


def usage_limits():
    """使用量の閾値の既定 {read_per_hour, avg_context, subagent_read} (どれもトークンの数)。モデルの文脈の大きさで決まるのでアダプターの
    USAGE_LIMITS。アダプターに無ければ {} (閾値を置かない。統計の画面は超えたことを示さない)"""
    return dict(_const('USAGE_LIMITS', {}) or {})


def session_start_kind(source):
    """エージェントが会話の始まりの処理に渡す起点 source を、一般の種類にする:
    'summarized' (会話を圧縮した後)・'cleared' (会話を空にして始め直した後)・'started' (新しく始めた)。
    アダプターが無い・アダプターが知らない起点は source をそのまま返す"""
    fn = _fn('session_start_kind')
    return fn(source) if fn else source


def subprocess_env(env=None, active=None):
    """エージェントの CLI を別のプロセスで呼ぶときの環境変数 (dict)。env は元の環境 (既定は今のプロセスの環境)、active は使うアカウントの id
    (既定は実行環境が今使っているアカウント)。常駐の仕組み (監視) から呼ぶと、エージェントのログインのフォルダを指す環境変数が無いことがあるので、
    アダプターが実行環境の今のアカウントの設定の保存先を入れる (アカウントは切り替えない。読むだけ)。アダプターが無ければ env のコピーをそのまま返す"""
    fn = _fn('subprocess_env')
    if fn:
        return fn(env, active)
    import os
    return dict(os.environ if env is None else env)


# ---- スキルを入れる (tools/install.py が使う) ----

def install_hooks(hooks_dir, apply=True):
    """組み立てたスキルのフックのフォルダ hooks_dir にある登録を、エージェントの設定に足す。足すのは、同じフックのファイルの名前が
    まだ設定に無いものだけ (前からある登録と、持ち主が自分で足した登録は変えない)。apply が偽なら足すものを並べるだけで書かない。
    返り値は設定のファイルごとの [{'settings': 設定のファイル, 'added': [足した (apply が偽なら足す) フックの説明], 'backup': 書く前の控え (書かなければ None)}]。
    アダプターが無い・アダプターがフックを持たなければ None"""
    fn = _fn('install_hooks')
    return fn(hooks_dir, apply=apply) if fn else None
