"""実行環境へのインターフェース: 担当のセッション・worktree (ワークスペース)・窓口の inbox・本人の画面を持つ実行環境を呼ぶ。

コアは実行環境の CLI・コマンド・記録の形を直接書かず、ここを通す。やり方は実行環境のアダプター
(layers/runtime/impl.py) が同じ名前の関数・定数で持つ。アダプターが無ければ、どの関数も一般の既定を返す:
問い合わせは空か None、送る・開くは「できなかった」、案内の文は一般の言い方。

アダプターの形 (どれも省ける。省いたものは下の既定になる):
- 定数: NAME・SESSION_ENV・WORDS・WORKTREE_PATH・CHAT_PREFIXES・NOT_OWNER_PREFIXES・NOT_ANSWER_PREFIXES・VIEW_LOCAL_EXTS
- 関数: このファイルの関数と同じ名前・同じ引数
- 関数 remote_session_keys(cfg): 別の機械で動く担当 (窓口の設定 child_hosts) のうち開いているものの集合 (session_key の形)。
  read_open_session_keys が足す。別の機械の担当への送り・状態・会話の読みは、アダプターの send_to_session などが sid で見分けて振り分ける

inbox の形 (コアの一般の形。このインターフェースが決める):
- 送り手は `session:<セッションの id>` (session_handle)、窓口の inbox の宛先は `run:<窓口の run id>` (run_handle)
- 1 通は dict で、欄は id・type・subject・body・from_handle (送り手)・to_handle (宛先)・thread_id (返事なら元の id)・created_at
- answered は、質問に返事が届いたと実行環境が記録したとき真 (無い実行環境もある)。答えではない保留の文でも真になるので、質問を片付いたと数えるのには使わない
- type は送った種類: 答えを待つ質問は 'question'、通知は 'status'。担当に見せる文での呼び名は word('ask_kind')・word('status_kind')
実行環境のアダプターは、自分の inbox の書き方 (送り手・宛先の名前、欄の名前、種類の名前) を normalize_message でこの形に読み替え、
宛先・送り手の名前が違うなら session_handle・run_handle も替える。コアはこの形だけを読む
"""
import os
import subprocess
import sys

import layers

HERE = os.path.dirname(os.path.abspath(__file__))
NEVER = r'(?!x)x'  # 何にも当たらない正規表現


def _impl():
    return layers.impl('runtime')


def _fn(name):
    m = _impl()
    return getattr(m, name, None) if m else None


def _where(cfg):
    """呼ぶ側が渡した窓口の設定 (dict) を、アダプターが受ける実行環境の CLI の場所にする。場所の文字列・None はそのまま"""
    return cli(cfg) if isinstance(cfg, dict) else cfg


def _const(name, default):
    m = _impl()
    v = getattr(m, name, None) if m else None
    return default if v is None else v


def _absent(what):
    """アダプターが無いときに、実行環境のコマンドの代わりに渡す argv。流すと理由を出して 1 で終わる"""
    return [sys.executable, '-c', 'import sys; sys.exit(sys.argv[1])', f'実行環境のアダプターが無いので {what} はできない']


def _failed(what):
    return subprocess.CompletedProcess(_absent(what), 1, '', f'実行環境のアダプターが無いので {what} はできない')


# ---- 名前と言葉 ----

def name():
    """実行環境の名前 (本人に見せる文に使う)。既定は「実行環境」"""
    return _const('NAME', '') or '実行環境'


# word の鍵と、アダプターの WORDS に無いときの一般の既定 (既定を持つのはこの表だけ。呼ぶ側は既定を書かない)
WORD_DEFAULTS = {
    'owner_view': '本人の画面',  # 本人の画面の、実行環境での呼び方
    'owner_view_short': '本人の画面',  # 同じものを 2 度目に言う短い呼び方
    'handed_place': '本人に見せる画面',  # 本人に見せる画面を開いた先の呼び方
    'view': '本人の画面',  # 本人の画面で 1 つの開く先を表す単位の呼び方
    'handoff_ok': '引き渡しの合図',  # 引き渡しのスクリプトが出す合図
    'dashboard_pane': '本人の画面',  # 本人がダッシュボードを見る枠
    'sent_marker': '',  # 実行環境が届けた連絡の頭。無ければ届いた連絡を見分けない
    'opened_unseen': '',  # 担当の worktree に開いた画面が本人に届かない理由の文
    'ask_kind': '質問',  # 担当が窓口へ答えを待つ質問として送るメッセージの種類の呼び名 (本人と担当に見せる文に使う)
    'status_kind': '区切りの通知',  # 担当が窓口へ区切りを通知するメッセージの種類の呼び名
    'message_id': 'inbox のメッセージの id',  # inbox のメッセージの id の呼び方。形を文に書かずにこの語で指す
    'session_id': 'セッションの id',  # 担当のセッションの id の呼び方
    'worktree_small': 'worktree を小さく 1 つ作る',  # 担当の worktree を小さく 1 つ作るやり方の文
    'choice_answer': '実行環境の手順の「担当の選択肢に答える」',  # 担当の画面に出た選択肢へ答えるやり方
    'session_gone': 'セッションが無い',  # 担当のセッションがどこにも開いていない状態の呼び名
    'worktree_list_failed': 'worktree の一覧が読めず',  # worktree の一覧が読めないときの言い方
    'session_place': 'セッション',  # 担当のセッションが開く場所の呼び名
    'not_idle_log': '',  # 手が空くのを待って送るとき、空かずに諦めたことを経過の記録に書く語。無ければ案内に書かない
}


def word(key, default=None):
    """実行環境に結び付いた言葉。アダプターの WORDS に無ければ WORD_DEFAULTS の一般の既定 (鍵と意味は WORD_DEFAULTS)。
    default は WORD_DEFAULTS に無い鍵を読むときだけ使う (表にある鍵は呼ぶ側が既定を書かない)"""
    got = (_const('WORDS', {}) or {}).get(key)
    if got:
        return got
    return WORD_DEFAULTS[key] if key in WORD_DEFAULTS else (default or '')


def cmd(key, **kw):
    """担当・窓口に案内するコマンドの書き方 (文)。key: ask・status・reply_to_coord (担当が窓口へ返す。{run})・send・reply・inbox_check・inbox_full・run_current・run_use・
    worktree_ps・worktree_create・worktree_activate・set_parent・handoff。kw は {run}・{sel}・{child}・{parent} などを埋める。
    アダプターに無ければ「<key のコマンド>」"""
    fn = _fn('cmd')
    text = fn(key, **kw) if fn else None
    return text or f'<{key} のコマンド>'


def pattern(key):
    """実行環境のコマンドや合図を見分ける正規表現 (文字列)。key: ask_sent (質問を送った)・send_or_reply (送った・返した)・
    handed_to_owner (本人の画面に開いた)・owner_view_checked (本人の画面で確認した)・mock_shown (画面を本人の画面に開いて見せる話)・notice_line (inbox の通知の行)・
    message_id (inbox のメッセージの id の形)・message_id_issued (inbox が付けた id の狭い形。担当の質問を片付けるときの id の突き合わせ)・
    message_id_written (担当が文に書いた inbox の id。文の中から探すので、ほかの語に当たらない inbox の付けた形そのもの)・
    command_failed (実行環境の CLI が失敗を出力の頭に書く形。エージェントのフックが、終わりの値の無いツールの結果を読むときに使う)・
    asker_gone (返事が、質問を送ったセッションが終わっていて届かなかったときの理由)。
    無ければ何にも当たらない形"""
    fn = _fn('pattern')
    if not fn:
        return NEVER
    return fn(key) or NEVER


def injected_prefixes(kind='injected_prefixes'):
    """実行環境が担当の会話に入れる文の頭 (本人の発言に数えない) の tuple。kind: injected_prefixes (会話の頭)・
    transcript_injected (会話の記録の頭)・transcript_injected_anywhere (記録の途中のどこか)。無ければ空。
    会話の頭 (injected_prefixes) には、レイヤーの値 injected_prefixes_extra (実行環境の外、例えば前のバージョンの窓口が担当へ送った文の頭) も足す"""
    fn = _fn('injected_prefixes')
    got = tuple(fn(kind) or ()) if fn else ()
    if kind == 'injected_prefixes':
        got += tuple(layers.value('injected_prefixes_extra') or ())
    return got


def image_window(user_agent):
    """ダッシュボードを user_agent で開いている画面に、実行環境のウィンドウいっぱいの画像を出せるか。アダプターに無ければ False (ページの中で広げる)"""
    fn = _fn('image_window')
    return bool(fn and fn(user_agent))


def start_images():
    """画像を出す用意をする (ダッシュボードのサーバーが起きた時に呼ぶ)。アダプターに無ければ何もしない"""
    fn = _fn('start_images')
    return bool(fn and fn())


def show_images(base, frames, at, item='', save_dir=''):
    """画像の並び frames [{src, caption}] (src はサーバー base からの道) の at 番目を、実行環境のウィンドウいっぱいに出す。出せたか。
    item はウィンドウで付けた注釈の送信先 (一覧のチケットの id。空なら注釈を受けない)、save_dir は注釈を書き込んだ画像を置く場所"""
    fn = _fn('show_images')
    return bool(fn and fn(base, frames, at, item, save_dir))


def image_notes():
    """ウィンドウを閉じたときに返った注釈を渡して消す: {open: ウィンドウが今出ているか, notes: [{item, text, …}]}。アダプターに無ければ注釈は無い"""
    fn = _fn('image_notes')
    return fn() if fn else {'open': False, 'notes': []}


def worktree_path_pattern():
    """文の中から担当の worktree の道を見つける正規表現 (文字列。1 つ目の組が worktree の根、2 つ目の組が worktree の名前。画面の JavaScript でも使う)。
    アダプターの WORKTREE_PATH に無ければ '' (worktree を道から見分けない)"""
    return _const('WORKTREE_PATH', '')


# ---- セッション ----

def session_env():
    """担当・窓口のセッションの id を入れる環境変数の名前。既定は COORD_SESSION_ID"""
    return _const('SESSION_ENV', '') or 'COORD_SESSION_ID'


AS_SESSION = 'COORD_AS_SESSION'  # 別の PC の担当の代わりにコマンドを流すとき、その担当のセッションの id。session_env() に入れると、登録の無い id としてこの PC の実行環境に断られる


def session_id():
    """このプロセスが動いている担当・窓口のセッションの id (環境変数 session_env()。代わりに流しているなら AS_SESSION)。無ければ None"""
    return os.environ.get(AS_SESSION) or os.environ.get(session_env()) or None


def for_other_machine():
    """別の PC の担当の代わりに流しているか。その担当の名前では、この PC から inbox へ送れない"""
    return bool(os.environ.get(AS_SESSION))


def session_key(sid):
    """セッションの id を比べられる形にする (実行環境が同じ id を別の書き方で出すとき、アダプターがそろえる)。既定は前後の空白を外した小文字"""
    fn = _fn('session_key')
    return fn(sid) if fn else str(sid or '').strip().lower()


def session_handle(sid):
    """inbox でセッションを送り手として表す名前。既定は一般の形 session:<id> (このファイルの docstring の「受信箱の形」)"""
    fn = _fn('session_handle')
    return fn(sid) if fn else 'session:' + sid


# ---- CLI と本体 ----

def cli(cfg=None):
    """実行環境の CLI の場所。窓口の config.json の runtime_cli が先。アダプターも config の値も無ければ空"""
    fn = _fn('cli')
    return fn(cfg) if fn else ((cfg or {}).get('runtime_cli') or '')


def call(cfg, *args, timeout=60, text=True):
    """CLI に args を渡して 1 回呼ぶ。CompletedProcess を返す。CLI が分からなければ終わりの値 1 の CompletedProcess"""
    path = cli(cfg)
    if not path:
        return _failed('CLI の呼び出し')
    return subprocess.run([path, *args], capture_output=True, text=text, timeout=timeout)


# ---- inbox と送る ----

def notify(run_id, subject, body, cfg=None, runner=None, timeout=60, kind='status'):
    """窓口 run_id の inbox へ、件名 subject・本文 body の区切りの通知を送る (kind が 'ask' なら、答えを待つ質問として送る)。(届いたか, 実行環境の答えか届かなかった理由の文)。
    runner は、アダプターがコマンドを流すときに使う runner(argv) → (終わりの値, 出力, エラー) (省けばアダプターが自分で流す)"""
    fn = _fn('notify')
    return fn(run_id, subject, body, cfg=cfg, runner=runner, timeout=timeout, **({'kind': kind} if kind != 'status' else {})) if fn else (False, '実行環境のアダプターが無いので inbox へ送れない')


def reply(cfg, msg_id, body, sender=None, timeout=60):
    """inbox のメッセージ msg_id へ body で返事をする (sender は送り手のセッションの名前)。(届いたか, 実行環境の答えか届かなかった理由の文)"""
    fn = _fn('reply')
    return fn(cfg, msg_id, body, sender=sender, timeout=timeout) if fn else (False, '実行環境のアダプターが無いので返事はできない')


def hold_question(cfg, message, body, sender=None, timeout=60, runner=None):
    """答えを待つ質問 message (normalize_message の形) へ、答えではない保留の文 body を返す。後から本当の答えを返せる送り方で送る。
    (届いたか, 実行環境の答えか届かなかった理由の文)。アダプターに無ければ (False, 理由)"""
    fn = _fn('hold_question')
    return tuple(fn(cfg, message, body, sender=sender, timeout=timeout, runner=runner)) if fn else (False, '実行環境のアダプターに保留の返事が無い')


def auto_answers(cfg, message):
    """この質問に、実行環境が窓口の名前で「自分で決めてよい」の文を出し、hold_question で止められるか。アダプターに無ければ偽 (保留の文は返さない)"""
    fn = _fn('auto_answers')
    return bool(fn(cfg, message)) if fn else False


def not_answer_prefixes():
    """実行環境が、窓口の名前で質問の返事として自動で出す文の頭の tuple (アダプターの NOT_ANSWER_PREFIXES)。窓口の答えとは数えない。無ければ空"""
    return tuple(_const('NOT_ANSWER_PREFIXES', ()) or ())


def inbox(cfg, limit, to=None, timeout=120, run=None):
    """inbox を新しい方から limit 件、本文まで読んだメッセージの list (normalize_message の形。宛先 to を渡すとその宛先の inbox)。読めなければ例外。
    run はアダプターがコマンドを流すときに使う subprocess.run の形の関数。アダプターが無ければ ValueError (inbox が無い)"""
    fn = _fn('inbox')
    if not fn:
        raise ValueError('実行環境のアダプターが無いので inbox を読めない')
    return fn(_where(cfg), limit, to=to, timeout=timeout, run=run)


def run_current(runner=None, timeout=60):
    """この窓口のセッションの inbox の id。読めない・アダプターが無ければ None (runner は notify と同じ)"""
    fn = _fn('run_current')
    return fn(runner=runner, timeout=timeout) if fn else None


# ---- worktree ----

def worktree_ps(cfg, timeout=60):
    """worktree と担当のセッションの一覧 (実行環境の答えをそのまま。形はアダプターが決め、読むのもアダプター:
    workspace_rows・worktree_name_of・open_agent_sessions・open_session_keys に渡す)。アダプターが無ければ None (読めない)"""
    fn = _fn('worktree_ps')
    return fn(cfg, timeout=timeout) if fn else None


def agent_conversation_id(cfg, sid):
    """実行環境のセッション sid が今使っているエージェントの会話の id (エージェントの会話の記録の名前)。
    1 つの worktree をほかのセッションと共有する担当の記録を絞るのに使う。読めない・アダプターが無ければ None"""
    fn = _fn('agent_conversation_id')
    return fn(cfg, sid) if fn else None


def worktrees(runner):
    """runner(argv) → (終わりの値, 出力, エラー) で worktree を読み、{パス: {main: 元のリポジトリか, busy: 担当が作業中か,
    last_active_s: 最後に動いた時刻 (秒) か None}} を返す。読めなければ例外。アダプターが無ければ空"""
    fn = _fn('worktrees')
    return fn(runner) if fn else {}


def browser_pages(runner):
    """runner で本人の画面のブラウザが開いているページを全部読み、[{url, loaded: いま読み込まれているか}] を返す。アダプターが無ければ空"""
    fn = _fn('browser_pages')
    return fn(runner) if fn else []


# ---- 本人の画面 ----

def open_file_view(cfg, wt, path, timeout=60):
    """文書を worktree wt のファイルとして本人の画面に開き、本人の画面をその worktree へ移す。(開けたか, エラーの文)。アダプターが無ければ (False, 理由)"""
    fn = _fn('open_file_view')
    return fn(cfg, wt, path, timeout=timeout) if fn else (False, '実行環境のアダプターが無いので本人の画面に開けない')


def open_url_view(cfg, wt, path, direct, handoff=None, url=None, login_from=None):
    """worktree wt のブラウザで path (URL かローカルのファイルの道) を開き、本人の画面をそこへ移して前に出す。
    direct: ログインの要らないページなら、ログインを済ませて開く仕組み (引き渡し) を通さない。
    handoff: 引き渡しのスクリプトの場所。省けばアダプターが決める。
    url: 開く URL (ローカルのファイルなら更新時刻を付けたもの)。新しく作る開く先はこの URL で開き、前から開いていたページ (how が switch) は
    前のバージョンのまま残らないよう、この URL で開き直してから前に出す。省けば path から作り、開き直さない。
    login_from: 引き渡しのスクリプトがログインの設定を読む worktree。省けば wt。
    返す: {ok, how, url, error, moved, sel, reload_error, timing, lost}。lost: 開いた後にタブが無くなった (本人が閉じた回も含む。省いてよい。error はボタンにそのまま出す文)。timing: 段階ごとの秒 {段階の名前: 秒, total: 全体} (省いてよい。ダッシュボードが開く記録に残す)。how: direct (作った)・handoff (引き渡しで作った)・switch (前から開いていたページ)・
    reload (前から開いていたページを開き直した)・switch-stale (開き直せず前のバージョンのまま前に出した。理由は reload_error)。アダプターが無ければ {ok: False, error}"""
    fn = _fn('open_url_view')
    return fn(cfg, wt, path, direct, handoff, url=url, **({'login_from': login_from} if login_from else {})) if fn else {'ok': False, 'error': '実行環境のアダプターが無いので本人の画面に開けない'}


# ---- アカウント ----

def accounts(run, agent_key):
    """実行環境が持つエージェントのアカウントの使用量。({'active': id, 'accounts': [{id, email, used_pct, resets_ms, error}]}, None)
    used_pct: 決まった期間ごとに戻る利用枠の使用率 (%。読めなければ None)。resets_ms: 枠が戻る時刻 (ミリ秒)。枠の期間の呼び名はエージェントの言葉 usage_window
    か (None, 読めなかった理由)。agent_key はエージェントのアダプターの accounts_key()。アダプターが無ければ (None, 理由)"""
    fn = _fn('accounts')
    return fn(run, agent_key) if fn else (None, '実行環境のアダプターが無いのでアカウントの使用量を読めない')


def agent_profiles(agent_key):
    """実行環境がエージェント agent_key (エージェントのアダプターの accounts_key) のアカウントごとに分けて置く設定の保存先。
    {'homes': [設定の保存先の glob (~ を含んでよい)], 'id_pattern': フォルダのパスからアカウントの id を 1 つ目の組で引く正規表現 (文字列)}。
    homes の glob の * をアカウントの id に置き換えると、そのアカウントの設定の保存先になる (アダプターはこの形で homes を書く)。
    エージェントのアダプターが、会話の記録の保存先の候補と、プロセスのアカウントの見分けに使う。分けない・アダプターが無ければ None"""
    fn = _fn('agent_profiles')
    return fn(agent_key) if fn else None


# ---- 窓口のコマンド (coord.py) が使うもの ----

def available():
    """実行環境のアダプターがあるか。無ければ、セッションへの送り・worktree の突き合わせ・inbox の点検はできない"""
    return _impl() is not None


def send_to_session(cfg, sid, body, queue=True, tmp_dir=None):
    """担当のセッション sid の会話へ本文 body を送る。(終わりの値, 出力の文)。届けば終わりの値は 0。
    queue: 担当が作業中なら手が空いたときに届ける (False は今すぐ割り込む。担当が打とうとしていた操作が止まることがある)。
    tmp_dir: 本文を一時ファイルで渡すアダプターが、そのファイルを置く場所。アダプターが無ければ (1, 理由)"""
    fn = _fn('send_to_session')
    return fn(cfg, sid, body, queue=queue, tmp_dir=tmp_dir) if fn else (1, '実行環境のアダプターが無いので担当のセッションへ送れない')


def send_between_steps(cfg, sid, body, subject='', sender=None, tmp_dir=None):
    """作業中の担当のセッション sid へ本文 body を送り、今の操作 (ツールの呼び出し) が終わった所で読ませる (ターンの終わりを待たない。操作は断ち切らない)。
    subject は件名、sender は送り手のセッションの名前 (窓口)、tmp_dir は本文の一時ファイルの場所。(終わりの値, 出力の文)。届けば終わりの値は 0。
    アダプターがこの送り方を持たなければ (None, 理由)。呼ぶ側はふつうの送り (send_to_session) を使う"""
    fn = _fn('send_between_steps')
    return fn(cfg, sid, body, subject=subject, sender=sender, tmp_dir=tmp_dir) if fn else (None, '実行環境のアダプターに、作業の途中で読ませる送り方が無い')


def queue_turn(cfg, sid, body):
    """作業中の担当のセッション sid の次の番に、本文 body を積む (相手の側が預かり、今の番が終わると読まれる)。(終わりの値, 出力の文)。積めれば 0。
    アダプターがこの担当へこの送り方を持たなければ (None, 理由)。呼ぶ側はほかの送り方を使う"""
    fn = _fn('queue_turn')
    return fn(cfg, sid, body) if fn else (None, '実行環境のアダプターに、次の番に積む送り方が無い')


def hold_until_idle(cfg, sid):
    """作業中の担当のセッション sid への連絡を、手が空くまで窓口の側の送信キューに置くか。作業中に送ると、担当が今の依頼を閉じた後に
    内容の無い続きの依頼を作る相手で True。アダプターが持たなければ False (上限 queued_max までは実行環境の待ちに積む)"""
    fn = _fn('hold_until_idle')
    return bool(fn(cfg, sid)) if fn else False


def send_command_when_idle(cfg, sid, command, wait_s, log_file):
    """セッション sid の手が空くまで (wait_s 秒まで) 裏で待ち、エージェントのコマンド command (例: 会話を始め直す) を送る。
    待つのは裏のプロセスで、呼んだ側はすぐ戻る。結果は log_file (開いたファイル) に書く。(始めたか, 失敗の文)。アダプターが無ければ (False, 理由)"""
    fn = _fn('send_command_when_idle')
    return fn(cfg, sid, command, wait_s, log_file) if fn else (False, '実行環境のアダプターが無いのでセッションへコマンドを送れない')


def send_command_then_file_when_idle(cfg, sid, command, wait_s, body_file, log_file, label='coord'):
    """セッション sid の手が空くまで (wait_s 秒まで) 呼んだ側で待ってエージェントのコマンド command (例: 会話を空にする) を送り、
    届いたら続けてファイル body_file の文を最初の入力として送る。手が空かなければどちらも送らない。
    コマンドを送るまでは呼んだ側で待つ (経過は log_file (開いたファイル) に書く)。手が空かなかったときや、コマンドが断られたときは、
    本文を送らず (False, 理由) を返す。本文を送るのは裏のプロセス (名前 label)。(送れたか, 失敗の文)。アダプターが無ければ (False, 理由)"""
    fn = _fn('send_command_then_file_when_idle')
    return fn(cfg, sid, command, wait_s, body_file, log_file, label=label) if fn else (False, '実行環境のアダプターが無いのでセッションへコマンドを送れない')


def send_command(cfg, sid, command, timeout=30):
    """セッション sid のエージェントにコマンド command (例: 会話を要約する) を今すぐ送る。手が空いているのを確認してから呼ぶ
    (作業中ならアダプターは送らずに失敗で返してよい)。監視の 1 周を止めないよう、timeout 秒で諦める。
    (終わりの値, 出力の文)。届けば終わりの値は 0。アダプターが無ければ (1, 理由)"""
    fn = _fn('send_command')
    return fn(cfg, sid, command, timeout=timeout) if fn else (1, '実行環境のアダプターが無いのでセッションへコマンドを送れない')


def input_send(cfg, target, text):
    """実行環境の入力の先 target (窓口の会話を打ち込む先) に文 text を打ち込んで送る (Enter まで)。(終わりの値, 出力の文)。アダプターが無ければ (1, 理由)"""
    fn = _fn('input_send')
    return fn(cfg, target, text) if fn else (1, '実行環境のアダプターが無いので打ち込む先へ送れない')


def worktree_rows(cfg):
    """worktree の一覧 [{path, branch, has_session, child_paths}]。has_session: エージェントのセッションが開いている。
    child_paths: 担当として結び付いた worktree のパス。読めなければ例外を上げる。アダプターが無ければ None"""
    fn = _fn('worktree_rows')
    return fn(cfg) if fn else None


def inbox_unread(cfg):
    """窓口の inbox の未読 (既読にはしない)。([{type, from_handle, subject}], None) か (None, 読めなかった理由)。欄は一般の形 (normalize_message と同じ名前)。
    アダプターが無ければ ([], None) (inbox が無い)"""
    fn = _fn('inbox_unread')
    return fn(cfg) if fn else ([], None)


# ---- シェルのコマンドの見分け (窓口のフックが、担当・窓口の打つコマンドを確認するのに使う) ----

def message_command(command):
    """シェルのコマンド command が inbox へ文を送る・返すものなら、その内容の dict。送るコマンドでなければ None。
    キー: verb ('send' か 'reply')・type (送る種類 'status'・'question' など。無ければ None)・thread (ほかの文への返事か)・
    reply_id (返す先の文の id か None)・to (宛先の文字のまま。無ければ '')・subject・body・body_file (欄の文字のまま。
    $(cat …) などは解かない。無ければ None)・parsed (欄を読めたか)。アダプターが無ければ None (inbox が無い)"""
    fn = _fn('message_command')
    return fn(command) if fn else None


def run_handle(run_id):
    """窓口の inbox を宛先として表す名前。既定は一般の形 run:<id> (このファイルの docstring の「受信箱の形」)。run_id を '' にすると頭だけが返る"""
    fn = _fn('run_handle')
    return fn(run_id) if fn else f'run:{run_id}'


def inbox_message(message_id, deep=False):
    """inbox から 1 通を引く (既読にはしない)。引けない・アダプターが無ければ None。
    deep: 新しい分に無ければ古い分まで探す (遅い。担当が古いタスクの元の 1 通を読むときだけ)"""
    fn = _fn('inbox_message')
    if not fn:
        return None
    return fn(message_id, deep=True) if deep else fn(message_id)


def notice_from_self(message, own_session):
    """inbox の 1 通 message (inbox_message の返したもの) が、セッション own_session を送り手にして窓口の inbox へ送った自動の通知なら、
    その件名 (無ければ '')。ほかは None。アダプターが無ければ None"""
    fn = _fn('notice_from_self')
    return fn(message, own_session) if fn else None


def launch_target(command, cwd):
    """シェルのコマンド command がエージェントのセッションを起動するものなら、その worktree の選び方 (worktree_name_of に渡す文字)。
    ほかとアダプターが無いときは None"""
    fn = _fn('launch_target')
    return fn(command, cwd) if fn else None


def worktree_name_of(selector, ps):
    """worktree の選び方 selector を、 worktree の名前 (パスの最後) にする。ps は worktree_ps の返したもの。分からなければ None"""
    fn = _fn('worktree_name_of')
    return fn(selector, ps) if fn else None


def open_agent_sessions(ps, name):
    """worktree name に開いている、担当の下でないエージェントのセッションの [{'title': 会話の名前か id, 'state': 状態, 'started': 状態に入った時刻}]。
    ps は worktree_ps の返したもの。アダプターが無ければ空"""
    fn = _fn('open_agent_sessions')
    return list(fn(ps, name)) if fn else []


def creates_workspace(command):
    """シェルのコマンド command が、実行環境の CLI で worktree を作るものか。アダプターが無ければ False"""
    fn = _fn('creates_workspace')
    return bool(fn(command)) if fn else False


def new_workspace(command):
    """シェルのコマンド command が新しい worktree を作るなら {'name': 名前, 'repo': リポジトリの指し方, 'elsewhere': 別の機械に作るか}。
    作らない・アダプターが無ければ None。creates_workspace と違い、担当を立てるのと同時に作る形も数える"""
    fn = _fn('new_workspace')
    return fn(command) if fn else None


def raw_worktree_note():
    """git で直に worktree (git worktree add) を作ると実行環境の管理の外に残るなら、その理由と代わりのやり方の文。
    困らない実行環境・アダプターが無ければ None (そのときは担当でないセッションの git worktree add を止めない)"""
    fn = _fn('raw_worktree_note')
    return fn() if fn else None


def body_options():
    """本文をファイルから入れられる、実行環境の CLI のコマンドと本文の欄: (((語, 語, …), '--欄'), …)。アダプターが無ければ空"""
    fn = _fn('body_options')
    return tuple(fn()) if fn else ()


# ---- 担当の会話と状態 (ダッシュボードの監視 sync_live が毎分読む) ----

def chat_view(cfg, sid, limit=120):
    """担当のセッション sid の会話の終わりの limit 件を、一般の形で返す。アダプターが無ければ None (呼ぶ側は「読めない」と扱う)。
    返す: {'working': 作業中か,
          'questions': [{'id': ウィンドウの id, 'headers': [質問の見出し, …]}]  担当のセッションに出て答えを待っている選択肢のウィンドウ (古い順),
          'messages': [{'role': 'user' か 'assistant', 'text': 文, 'at_ms': 時刻 (ミリ秒) か None, 'sender': user の文の送り手}]  (古い順)}
    sender: 'owner' (本人が打った文)・'other' (実行環境や窓口が入れた文)。アダプターが見分けられなければ付けない (呼ぶ側は本人の文に数えない)"""
    fn = _fn('chat_view')
    return fn(cfg, sid, limit) if fn else None


def session_states(cfg):
    """担当のセッションごとの今の状態 {セッションの id: {'state', 'since_ms', 'tool', 'tool_input'}}。
    state: working (作業中)・blocked (許可の確認かセッションの選択肢で止まっている)・done (手が空いている) など。
    tool・tool_input: 止まっているときのツールの名前と入力の頭 (文)。アダプターが無ければ {}"""
    fn = _fn('session_states')
    return dict(fn(cfg) or {}) if fn else {}


def waiting_prompt(cfg, sid):
    """担当のセッション sid の画面に出て、人の入力を待っている文 (選択肢の質問・許可の確認・エージェント本体の確認)。読めなければ空"""
    fn = _fn('waiting_prompt')
    return str(fn(cfg, sid) or '') if fn else ''


def cancel_question(cfg, sid):
    """担当のセッションに出た選択肢のウィンドウを取り消し、セッションで聞かずに窓口へ送るよう答える。(取り消せたか, 説明の文)。
    アダプターが無ければ (False, 理由)"""
    fn = _fn('cancel_question')
    return tuple(fn(cfg, sid)) if fn else (False, f'{name()} のアダプターが無いので、選択肢のウィンドウを取り消せない')


def chat_prefixes():
    """窓口とのやりとりを構築するときに、実行環境が会話に入れる文の見分け:
    {'ignored': 数えない文の頭, 'ignored_anywhere': どこかに含めば数えない文, 'other': 本人以外から届いた連絡の頭}。無ければどれも空"""
    out = {'ignored': (), 'ignored_anywhere': (), 'other': ()}
    out.update({k: tuple(v) for k, v in (_const('CHAT_PREFIXES', {}) or {}).items()})
    return out


# ---- 開いているセッションと worktree の親 (coord_common が使う) ----

def open_session_keys(ps):
    """worktree の一覧の答え ps から、開いている担当のセッションの集合 (session_key の形)。読めない・アダプターが無ければ None"""
    fn = _fn('open_session_keys')
    return fn(ps) if fn else None


def read_open_session_keys(cfg=None):
    """今開いている担当のセッションの集合 (session_key の形。cfg は窓口の設定か None)。実行環境が答えない・アダプターが無ければ None
    (届くかどうか分からないので、呼ぶ側は送る)。
    cfg が窓口の設定 (dict) なら、別の機械の担当 (config の child_hosts) のうち開いているもの (アダプターの remote_session_keys(cfg)) も足す"""
    fn = _fn('read_open_session_keys')
    keys = fn(_where(cfg)) if fn else None
    remote = _fn('remote_session_keys')
    if keys is not None and remote and isinstance(cfg, dict) and cfg.get('child_hosts'):
        keys = set(keys) | set(remote(cfg) or ())
    return keys


def remote_worktrees(cfg):
    """別の機械 (実行環境がつないだ別の機械) の worktree の一覧 [{'host': 機械の名前, 'path': その機械のパス, 'parent': 親の worktree のパスか '',
    'has_session': エージェントがいるか}]。読めない機械は飛ばす。アダプターが無ければ空"""
    fn = _fn('remote_worktrees')
    return list(fn(cfg) or []) if fn else []


def worktree_parent(cfg, run, wt):
    """worktree wt の親の worktree (cfg は窓口の設定か None)。{'found': 実行環境に wt があるか, 'parent': 親のパスか ''}。アダプターが無ければ None (確認できない)"""
    fn = _fn('worktree_parent')
    return fn(_where(cfg), run, wt) if fn else None


def set_worktree_parent(cfg, run, wt, parent):
    """worktree wt の親を parent にする (cfg は窓口の設定か None)。(できたか, 失敗の文)。アダプターが無ければ (False, 理由)"""
    fn = _fn('set_worktree_parent')
    return tuple(fn(_where(cfg), run, wt, parent)) if fn else (False, f'{name()} のアダプターが無いので、 worktree の親を付け直せない')



def remove_worktree(cfg, path, force=False):
    """worktree path を実行環境から消す (cfg は窓口の設定か None)。片付けのフック (実行環境にあれば) を流し、ブランチは入り済みの時だけ消す。
    force: 生成物だけが残っている時に、それごと消す (判定は coord_worktree_gc.check)。(できたか, 失敗の文)。アダプターが無ければ (False, 理由)"""
    fn = _fn('remove_worktree')
    return tuple(fn(_where(cfg), path, force)) if fn else (False, f'{name()} のアダプターが無いので、 worktree を消せない')

# ---- 届いた連絡・inbox のメッセージ・worktree の一覧の形 (coord_wake・coord_child_msgs・coord_busy・coord_owner_words が使う) ----

def delivered_message(text):
    """実行環境が担当の会話に届けた連絡の文 text を分ける: {'subject': 件名か None, 'body': 件名の後から返事の案内の前までの本文,
    'text': 件名の行を除いた全体, 'is_reply': 前の連絡への返事か (アダプターが件名などの形で決める。無ければ False)}。
    件名の無い文とアダプターが無いときは {'subject': None, 'body': text, 'text': text, 'is_reply': False}"""
    fn = _fn('delivered_message')
    text = str(text or '')
    d = fn(text) if fn else None
    d = dict(d) if isinstance(d, dict) else {'subject': None, 'body': text, 'text': text}
    d['is_reply'] = bool(d.get('is_reply'))
    return d


def normalize_message(message):
    """inbox のメッセージ message (dict) を一般の形にそろえた dict を返す。キー: id・type (送った種類。'question' は答えを待つ質問、'status' は通知)・
    subject・body・from_handle (送り手。session_handle の形)・to_handle (宛先。窓口なら run_handle の形)・thread_id (返事なら元のメッセージの id)・
    created_at (送った時刻。UTC の 'YYYY-MM-DDTHH:MM:SS…')・answered (返事が届いた質問だけ真)。この形がコアの一般の inbox の形 (このファイルの docstring)。
    アダプターは自分の inbox の書き方をここで読み替える。アダプターが無ければ message のまま (すでに一般の形とみなす)"""
    fn = _fn('normalize_message')
    return fn(message) if fn else message


def not_owner_prefixes():
    """担当の会話の利用者の行に実行環境が入れる文のうち、injected_prefixes() の外で、本人の発言を集めるときに外す頭の tuple。無ければ空"""
    return tuple(_const('NOT_OWNER_PREFIXES', ()) or ())


def workspace_rows(ps):
    """worktree の一覧の答え ps (worktree_ps の返したもの) を一般の形の list にする:
    [{'name': パスの最後, 'path', 'branch': ブランチ (refs/heads/ を外したもの。無ければ ''), 'repo': リポジトリの名前か None,
      'id': worktree の id か None, 'parent_id': 親の worktree の id か None,
      'agents': [{'sid': セッションの id, 'state': 状態 (working・blocked・done など), 'since_s': その状態に入った時刻 (秒), 'title': 会話の名前か ''}]}]。
    agents は worktree に開いている、ほかのセッションの下 (下位のエージェント) でないエージェントのセッション。アダプターが無ければ空"""
    fn = _fn('workspace_rows')
    return list(fn(ps)) if fn else []


def view_opens_local(path):
    """実行環境のブラウザが、ローカルのファイル path を file:// でそのまま描けるか。
    描けない種類 (動画など) は、ダッシュボードのビューアを開いて見せる。
    アダプターの VIEW_LOCAL_EXTS (拡張子の tuple) が無ければ、HTML だけ描けるとする"""
    exts = _const('VIEW_LOCAL_EXTS', ('.html', '.htm'))
    return str(path or '').lower().endswith(tuple(exts))


def delivered_text(sender, kind, subject, body, reply=None):
    """実行環境が担当の会話に届ける連絡の文 (delivered_message が分ける形)。sender: 送り手の呼び名、kind: 送りの種類 (status・question など)、
    subject: 件名か None、reply: 返事のやり方の案内か None。エージェントのアダプターのテストが、届いた連絡の入った会話の記録を作るのに使う。
    アダプターが無ければ件名と本文を改行でつないだ文 (どの見分けにも当たらない)"""
    fn = _fn('delivered_text')
    if fn:
        return fn(sender, kind, subject, body, reply)
    return '\n'.join(x for x in (subject, body) if x)


def send_line(kind, to=None, subject=None, body=None):
    """担当・窓口が受信箱へ送るコマンドの 1 行 (シェルの文)。kind は cmd の鍵 (ask・status・send)、to は送り先 (run_handle など)。
    省いた引数は書かない。エージェントのアダプターのテストが、送った跡のある会話の記録を作るのに使う。アダプターが無ければ None"""
    fn = _fn('send_line')
    return fn(kind, to, subject, body) if fn else None
