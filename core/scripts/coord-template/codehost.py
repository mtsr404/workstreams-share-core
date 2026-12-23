"""コードホストへのインターフェース: PR の一覧・PR の状態・PR のチェック・ワークフローの回・リポジトリの既定のブランチ・PR の URL。

コアはコードホストの CLI・URL の形を直接呼ばず、ここを通す。
やり方はコードホストのアダプター (layers/codehost/impl.py) が持つ。アダプターが無ければ
PR の機能は無いものとして扱う (問い合わせは None、URL は作らない、PR を作る・マージするコマンドは見分けない)。

答えの形 (一般の欄の名前。fields にもこの名前を渡す):
- PR: number・state ('open'・'merged'・'closed')・merged_at (ISO の時刻か None)・base (入る先のブランチ)・head (PR のブランチ)・
  head_sha (ブランチの先頭のコミット)・title・body (本文)・author (作った人の名前)・created_at・updated_at・draft (下書きか)・conflict (入る先のブランチと衝突しているか)・files (変えたファイルの道の並び)
- ワークフローの回: workflow (名前)・status ('completed' ほか)・conclusion ('success'・'failure' ほか)・created_at・url・head_sha・head_branch
- PR のチェック: name・result ('pass'・'fail'・'pending'・'skipping'・'cancel')

アダプターの形:
- pr_list・pr_view・pr_checks・run_list・run_view・default_branch → 上の一般の形の答えか None (引数はこのモジュールの同じ名前の関数と同じ)。
  コードホストの CLI・API の呼び方と、答えの欄の名前・値の読み替えはアダプターの中だけで持つ
- branch_commits(path, branch, limit=, run=, timeout=) → worktree のリポジトリの、コードホストのブランチの最近のコミット (マージを除く) [{sha, day, subject}] か None
- repo_of_remote(url) → 「持ち主/リポジトリ」か None、pr_url(repo, n) → PR の URL、PR_URL → PR の URL の正規表現
- ci_cost(owner, year, month) → 組織 owner の、CI のその月の日ごとの額 {'YYYY-MM-DD': 割引の後の額} か None、ci_budget(owner) → 組織の CI の月の上限の額か None (coord_ci_cost が読む)
- ready_gate(number, run=, sleep=, now=) → PR を ready にした後の CI の回が立っていれば (確認できなければも) None、立たなければ止める理由の文 (coord-ci-watch が監視の前に呼ぶ。draft のときの回を失敗と読まないため)
- pr_command(command) → コマンドの文が PR を作る・下書きを外す・マージするものなら (動き, 番号か None)、ほかは None
- TEXT_COMMAND → コードホストへ文を書くコマンドの正規表現、RUN_ID → ワークフローの回の番号の正規表現、PR_REF → 文の中の PR の番号の書き方、
  PR_MARK → 文の中で PR の番号の前に付ける記号 (無ければ「#」。pr_mark)
- WORDS → 画面と文に出す呼び名 (キーは word の docstring)
- posts_text・run_id_pattern・pr_ref_pattern・pr_url_pattern・pr_mark は、上のアダプターを使うこのモジュールの関数 (アダプターには要らない)
"""
import subprocess

import layers

# 画面と文に出す呼び名。アダプターの WORDS でコードホストの名前に変わる
WORDS = {'code_host': 'コードホスト', 'read_failed': 'コードホストから読めなかった',
         'pr_merged': 'マージ済み', 'pr_open': '開いている', 'pr_closed': 'マージせずに閉じた'}


def _host():
    return layers.impl('codehost')


def _ask(name, *args, **kw):
    """アダプターの関数 name の答え。アダプターに無ければ None"""
    h = _host()
    fn = getattr(h, name, None) if h else None
    return fn(*args, **kw) if fn else None


def word(key):
    """画面と文に出す呼び名 (key: code_host・read_failed (PR の一覧を読めなかったときの括弧の中)・pr_merged・pr_open・pr_closed (PR の状態))。
    アダプターの WORDS に無ければ一般の呼び名"""
    h = _host()
    return (getattr(h, 'WORDS', {}) or {}).get(key) or WORDS.get(key, key)


# 問い合わせ。run は、アダプターがコマンドを流すときに使う subprocess.run の形の関数

def pr_list(run=subprocess.run, timeout=60, cwd=None, **opts):
    """PR の一覧 (opts: repo・head・base・state・limit・fields)。読めなければ None"""
    return _ask('pr_list', run=run, timeout=timeout, cwd=cwd, **opts)


def pr_view(number, run=subprocess.run, timeout=30, **opts):
    """PR 1 本の欄 (opts: repo・fields)。読めなければ None"""
    return _ask('pr_view', str(number), run=run, timeout=timeout, **opts)


def pr_checks(number, run=subprocess.run, timeout=60, **opts):
    """PR のチェックの一覧 [{name, result}] (opts: fields)。読めなければ None"""
    return _ask('pr_checks', str(number), run=run, timeout=timeout, **opts)


def run_list(run=subprocess.run, timeout=60, **opts):
    """ワークフローの回の一覧 (新しい順。opts: repo・branch・limit・fields)。読めなければ None"""
    return _ask('run_list', run=run, timeout=timeout, **opts)


def run_view(run_id, run=subprocess.run, timeout=30, **opts):
    """ワークフローの回 1 つの欄 (opts: repo・fields)。読めなければ None"""
    return _ask('run_view', str(run_id), run=run, timeout=timeout, **opts)


def branch_commits(path, branch, limit=300, run=subprocess.run, timeout=30):
    """worktree path のリポジトリで、コードホストのブランチ branch の最近のコミット (マージを除く、新しい順)
    [{sha (コミットの短い番号), day ('YYYY-MM-DD'), subject (題)}]。読めなければ None"""
    return _ask('branch_commits', path, branch, limit=limit, run=run, timeout=timeout) if path and branch else None


def default_branch(path, run=subprocess.run, timeout=60):
    """worktree のリポジトリの、コードホストでの既定のブランチ。読めなければ None"""
    return _ask('default_branch', path, run=run, timeout=timeout)


def repo_of_remote(url):
    """リモートの URL から「持ち主/リポジトリ」。アダプターが無い・当たらなければ None"""
    h = _host()
    fn = getattr(h, 'repo_of_remote', None) if h else None
    return fn(url) if fn else None


def pr_url(repo, number):
    """PR を開く URL。アダプターが無い・リポジトリが無ければ None"""
    h = _host()
    fn = getattr(h, 'pr_url', None) if h else None
    return fn(repo, number) if fn and repo else None


def pr_url_pattern():
    """PR の URL の正規表現。アダプターが無ければ None"""
    h = _host()
    return getattr(h, 'PR_URL', None) if h else None


def ci_cost(owner, year, month, run=subprocess.run, timeout=30):
    """組織 owner の、CI のその月の日ごとの額 {'YYYY-MM-DD': 額}。読めなければ None"""
    return _ask('ci_cost', owner, year, month, run=run, timeout=timeout)


def ci_budget(owner, run=subprocess.run, timeout=30):
    """組織 owner の CI の月の上限の額。読めない・上限が無ければ None"""
    return _ask('ci_budget', owner, run=run, timeout=timeout)


def ready_gate(number, **kw):
    """PR number を ready にした後の CI の回が立っていなければ、止める理由の文。立っている・確認できない・アダプターに無ければ None"""
    return _ask('ready_gate', number, **kw)


def pr_command(command):
    """コマンドの文が PR を作る・下書きを外す・マージするものなら (動き, 番号か None)。ほかとアダプターが無いときは None"""
    h = _host()
    fn = getattr(h, 'pr_command', None) if h else None
    return fn(command) if fn else None


def posts_text(command):
    """シェルのコマンド command が、コードホストへ文を書くもの (PR・課題を作る・直す・コメントする) か。アダプターが無ければ False"""
    h = _host()
    pat = getattr(h, 'TEXT_COMMAND', None) if h else None
    return bool(pat and pat.search(command or ''))


def run_id_pattern():
    """文の中のワークフローの回の番号を拾う正規表現 (group(1) が番号)。アダプターの RUN_ID が無ければ None (回の番号を見ない)"""
    h = _host()
    return getattr(h, 'RUN_ID', None) if h else None


def pr_ref_pattern():
    """文の中の PR の番号の書き方の正規表現 (group(1) が番号)。アダプターの PR_REF (例 「#123」も PR と読むコードホスト)。
    無ければ一般の「PR 123」「PR #123」だけ"""
    h = _host()
    return getattr(h, 'PR_REF', None) or r'PR\s*#?(\d{1,6})'


def pr_mark():
    """文の中で PR の番号の前に付ける記号 (アダプターの PR_MARK)。無ければ一般に多い「#」。
    コアが本人・担当の文から「<記号><番号>」の PR を拾うときと、担当に書かせる・本人に見せる PR の書き方に使う。
    作業の記録の中の PR の形 (タスクの pr の欄・PR のタスクの id の元) はコアの内部の形「#<番号>」(別のリポジトリは「<別名>#<番号>」) に決めてあり、記号によらない"""
    h = _host()
    return (getattr(h, 'PR_MARK', None) if h else None) or '#'
