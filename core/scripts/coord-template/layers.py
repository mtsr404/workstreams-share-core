"""外側のレイヤーを読むインターフェース。

組み立てたフォルダ (tools/assemble.py) では、レイヤーごとに `layers/<種類>/` がこのファイルの隣にある。
種類: runtime (実行環境)・machine (PC)・codehost (コードホスト)・agent (エージェント)・project (プロジェクト)・personal (個人)。
どの種類も無くてよい。無ければ値は空、アダプターは None で、コアは一般の形で動く。

  layers/<種類>/layer.json      値
  layers/<種類>/values.d/*.json  モジュールごとに足した値 (同じキーは values.d の方が勝つ)
  layers/<種類>/values.d/<キー>.txt  長い文の値 (LLM へのプロンプトなど)。ファイルの名前がキー、内容がそのまま値
  layers/<種類>/impl.py          インターフェース (ports) の関数を実装するアダプター
  layers/<種類>/<名前>.py        そのほかのアダプターのモジュール
文書 (決まり・README・経緯) はスキルのフォルダの `layers/<種類>/` にある (doc_dir)。

外のコマンドの場所の順: 環境変数 COORD_TOOL_<名前> > 窓口の config.json の tools > 個人のレイヤーの tools > 名前そのまま (PATH から探す)。
"""
import copy
import functools
import glob
import importlib.util
import json
import os
import sys

if 'unittest' in sys.modules:  # テストの一時フォルダは、プロセスごとに 1 つにまとめて終わりに消す
    import own_tmp
    own_tmp.start()

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, 'config.json')
KINDS = ('runtime', 'machine', 'codehost', 'agent', 'project', 'personal')


def _read(path):
    """値のファイルの内容。JSON はキーと値の表、.txt は長い文 1 つ (キーはファイルの名前)"""
    try:
        if path.endswith('.txt'):
            with open(path, encoding='utf-8') as f:
                return {os.path.basename(path)[:-len('.txt')]: f.read().removesuffix('\n')}
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def root():
    """レイヤーのフォルダ (環境変数 COORD_LAYERS_DIR で替えられる。試験で試しのレイヤーを差すとき)"""
    return os.environ.get('COORD_LAYERS_DIR') or os.path.join(HERE, 'layers')


def path(kind, *parts):
    return os.path.join(root(), kind, *parts)


def present(kind):
    return os.path.isdir(path(kind))


def _value_files(kind):
    """その種類のレイヤーの値のファイル (layer.json と values.d の *.json・*.txt。読む順)"""
    return [path(kind, 'layer.json')] + sorted(p for p in glob.glob(path(kind, 'values.d', '*')) if p.endswith(('.json', '.txt')))


def _stamps(kind):
    """その種類の値のファイルの (道, 書き換えの時刻, 大きさ)。読む順。内容は開かない"""
    out = []
    try:
        st = os.stat(path(kind, 'layer.json'))
        out.append((st.st_mtime_ns, st.st_size, path(kind, 'layer.json')))
    except OSError:
        pass
    try:
        with os.scandir(path(kind, 'values.d')) as entries:
            files = sorted((e.name, e) for e in entries if e.name.endswith(('.json', '.txt')) and not e.name.startswith('.'))
            for _, e in files:
                st = e.stat()
                out.append((st.st_mtime_ns, st.st_size, e.path))
    except OSError:
        pass
    return tuple(out)


_kept = {}  # (レイヤーのフォルダ, 種類) → (_stamps, 値)
_held = False


def hold():
    """このプロセスの間、値のファイルが替わったかを確認しない (1 回のコマンドで終わるエントリーポイントが呼ぶ。常駐とテストは呼ばない)"""
    global _held
    _held = True


def _values(kind):
    """その種類のレイヤーの値。ファイルが替わったときだけ読み直す (1 回の書き込みで何千回も読むので、毎回開くと秒単位で遅くなる)。
    返りは使い回すので、書き換えない"""
    key = (root(), kind)
    if _held and key in _kept:
        return _kept[key][1]
    stamps = _stamps(kind)
    if key not in _kept or _kept[key][0] != stamps:
        out = {}
        for _, _, p in stamps:
            out.update(_read(p))
        _kept[key] = (stamps, out)
    return _kept[key][1]


def values(kind):
    """その種類のレイヤーの値 (layer.json と values.d/*.json) のコピー。無ければ空"""
    return copy.deepcopy(_values(kind))


def signature():
    """全部の種類の値のファイルの道と書き換えの時刻。値が替われば変わる (値から作ったものを使い回すときのキャッシュのキー)"""
    out = []
    for kind in KINDS:
        for p in _value_files(kind):
            try:
                out.append((p, os.stat(p).st_mtime_ns))
            except OSError:
                pass
    return tuple(out)


def module(kind, name='impl'):
    """その種類のレイヤーのアダプターのモジュール (layers/<種類>/<名前>.py)。無ければ None"""
    key = f'coord_layer_{kind}_{name}'
    p = path(kind, name + '.py')
    mod = sys.modules.get(key)
    if mod is not None and getattr(mod, '__file__', None) == p:
        return mod
    if not os.path.isfile(p):
        return None
    spec = importlib.util.spec_from_file_location(key, p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def impl(kind):
    return module(kind, 'impl')


def personal():
    return values('personal')


def project():
    """プロジェクトのレイヤーの値。無ければ空。プロジェクトと個人のレイヤーが自分の値を読むためのもの (コアは layers.value で読み、これを呼ばない)"""
    return values('project')


def tool(name, config=None):
    """外のコマンド name の場所 (~ は展開する)"""
    env = os.environ.get('COORD_TOOL_' + name.upper().replace('-', '_'))
    if env:
        return os.path.expanduser(env)
    cfg = config if isinstance(config, dict) else _read(CONFIG)
    p = (cfg.get('tools') or {}).get(name) or (personal().get('tools') or {}).get(name) or name
    return os.path.expanduser(p)


def branch_prefix(config=None):
    """担当のブランチの頭 (例: <名前>/)。無ければ空"""
    cfg = config if isinstance(config, dict) else _read(CONFIG)
    return cfg.get('branch_prefix') or personal().get('branch_prefix') or ''


def registry_dir():
    """窓口の登録簿のフォルダ (環境変数 COORD_REGISTRY_DIR > 個人のレイヤーの registry_dir)"""
    return os.path.expanduser(os.environ.get('COORD_REGISTRY_DIR') or personal().get('registry_dir') or '~/.workstreams-registry')


def registry_path(run_id):
    """窓口 run_id の登録簿のファイル (<登録簿のフォルダ>/<run_id>.json)。run_id の形は実行環境のアダプターが決める (アダプターが無ければ local-<時刻>)"""
    return os.path.join(registry_dir(), f'{run_id}.json')


def registry_files():
    """登録簿にある全部の窓口のファイル (名前の順)。<run_id>.json の run_id の頭を仮定せず *.json を全部見て、
    窓口の登録でないもの (同じフォルダの使用量のコピーなど。coord_dir の無いもの) を外す"""
    out = []
    for p in sorted(glob.glob(os.path.join(registry_dir(), '*.json'))):
        entry = _read(p)
        if isinstance(entry, dict) and entry.get('coord_dir'):
            out.append(p)
    return out


def skill_dir():
    """スキルのフォルダ。テンプレートの中から動くときはその上、窓口のフォルダにコピーしたときは環境変数 WORKSTREAMS_SKILL >
    config.json の skill_dir (窓口を作る new-coord.sh が書く) > 個人のレイヤーの skill_dir (前のバージョンで作った窓口のため)"""
    here = os.path.dirname(HERE)  # scripts/
    if os.path.basename(here) == 'scripts' and os.path.isfile(os.path.join(os.path.dirname(here), 'SKILL.md')):
        return os.path.dirname(here)
    return os.path.expanduser(os.environ.get('WORKSTREAMS_SKILL') or _read(CONFIG).get('skill_dir') or personal().get('skill_dir') or here)


def skill_path(*parts):
    return os.path.join(skill_dir(), *parts)


def doc_dir(kind):
    """その種類のレイヤーの文書の保存先 (スキルのフォルダの layers/<種類>/)"""
    return skill_path('layers', kind)


def rule_files(name):
    """どのレイヤーにもある決まりの文書 layers/<種類>/rules/<name> の一覧 (あるものだけ)"""
    return [p for k in KINDS for p in [os.path.join(doc_dir(k), 'rules', name)] if os.path.isfile(p)]


def pc_state(name):
    """PC 全体で窓口どうしが共有する小さな記録の保存先 (個人のレイヤーの pc_state_dir)。
    テストの中では、本物の家のフォルダの記録に書かないよう、一時のフォルダ (環境変数 COORD_TEST_STATE_DIR) に替える"""
    root = os.path.expanduser(personal().get('pc_state_dir') or '~/.workstreams-state')
    return os.path.join(_test_state_dir(root) or root, name)


def _test_state_dir(root):
    """テストの中で root が本物の家のフォルダの下なら、替わりの一時のフォルダ。テストが自分で一時のフォルダを差したときと、テストでなければ None。
    テストが起動する子プロセスには、環境変数で同じフォルダが渡る"""
    made = os.environ.get('COORD_TEST_STATE_DIR')
    if not made and 'unittest' not in sys.modules:
        return None
    import pwd
    home = os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    if not (os.path.realpath(root) + os.sep).startswith(home + os.sep):
        return None
    if not made:
        import atexit
        import shutil
        import tempfile
        made = os.environ['COORD_TEST_STATE_DIR'] = tempfile.mkdtemp(prefix='coord-test-state-')
        atexit.register(shutil.rmtree, made, True)
    return made


def tool_roots():
    """持ち主のスキル・フックのフォルダ。決定がどこに入ったかを数えるときに使う"""
    return tuple(os.path.expanduser(p) for p in (personal().get('tool_roots') or ()))


def note(name, default=''):
    """チェック・通知の文に足す注 (レイヤーの値 `<name>_note`)。name は文を出す関数の名前 (名前が一般的なら `<モジュール>_<関数>`、1 つの関数が文を 2 つ以上出すなら
    `<関数>_<文の名前>`)。注は文の中の決まった所 (多くは末尾。文が続くなら次の「。」の前) にそのまま入るので、頭の空白も注に含める。
    例: 個人のレイヤーが、その決まりの元になった持ち主の言葉と日付を置く。後のレイヤー (KINDS の順で後ろ) が勝つ。
    どのレイヤーにも無ければ default (コアの一般の理由。無ければ空)"""
    for kind in reversed(KINDS):
        v = values(kind).get(f'{name}_note') if present(kind) else None
        if v is not None:
            return str(v)
    return default


def guarded(fn, what, fallback=None):
    """登録の並び (README の「登録できる名前」) に置いた関数 fn を、例外を出しても呼び手を止めない形にしたもの。
    落ちたら標準エラーに「注意: <what> <関数の名前> が失敗した」を 1 行出し、fallback(同じ引数) (無ければ None) を返す。
    名前・属性 (after・receiver など)・引数の形は fn のまま。関数でないものはそのまま返す"""
    if not callable(fn):
        return fn

    @functools.wraps(fn)
    def run(*args, **kw):
        try:
            return fn(*args, **kw)
        except Exception as e:  # noqa: BLE001  1 つのレイヤーの関数が落ちても、ほかの登録と呼び手は続ける
            print(f'注意: {what} {getattr(fn, "__name__", fn)} が失敗した ({e!r})'[:300], file=sys.stderr, flush=True)
            return fallback(*args, **kw) if fallback else None
    return run


def impl_value(name, default=None):
    """レイヤーのアダプター (impl.py) が置いた値 name。後のレイヤー (KINDS の順で後ろ) が勝つ。どのレイヤーにも無ければ default。
    アダプターが値を置ける名前は、README の「登録できる名前」の後の値の一覧に書く"""
    for kind in reversed(KINDS):
        mod = impl(kind)
        if mod is not None and getattr(mod, name, None) is not None:
            return getattr(mod, name)
    return default


def value(key, default=None):
    """どの種類のレイヤーに置いてもよい値 key (layer.json・values.d)。後のレイヤー (KINDS の順で後ろ) が勝つ。どのレイヤーにも無ければ default。
    コアがレイヤーの値を読むときはこれを使い、種類を決め打ちしない (使う時に読む。モジュールの読み込みの時に定数に取らない)"""
    for kind in reversed(KINDS):
        v = _values(kind).get(key)
        if v is not None:
            return copy.deepcopy(v) if isinstance(v, (dict, list)) else v
    return default


def value_lists(key):
    """どの種類のレイヤーにも置ける一覧の値 key を、KINDS の順につないだもの。value と違い後のレイヤーが前を消さない
    (同じ語の一覧を、個人のレイヤーとプロジェクトのレイヤーの両方に置くため)。一覧でない値は飛ばす"""
    out = []
    for kind in KINDS:
        v = _values(kind).get(key)
        if isinstance(v, list):
            out.extend(copy.deepcopy(v))
    return out


def value_texts(key):
    """どの種類のレイヤーにも置ける文の値 key を、KINDS の順に改行でつないだもの。value_lists の文のバージョン
    (本人がふだん使う語は個人のレイヤーに、プロジェクトの技術と連携先はプロジェクトのレイヤーに置き、両方を読みのチェックに渡すため)。文でない値は飛ばす"""
    parts = []
    for kind in KINDS:
        v = _values(kind).get(key)
        if isinstance(v, str) and v.strip():
            parts.append(v.rstrip('\n'))
    return '\n'.join(parts) + ('\n' if parts else '')


def scripts_word():
    """窓口のスクリプトの呼び名 (値 scripts_word。既定「スクリプト」)。担当へ出す文と、届いた文の頭の見分け (「窓口の<呼び名>から」) で同じ語を使う"""
    return str(value('scripts_word') or 'スクリプト')


def scripts_words_read():
    """届いた文の頭を見分けるときに読む呼び名: 今の呼び名と、前のバージョンが記録に書いた呼び名 (値 old_scripts_words)"""
    return tuple(dict.fromkeys([scripts_word()] + [str(w) for w in value('old_scripts_words', []) or [] if w]))


def scripts_heads():
    """窓口のスクリプトが書いた通知の頭 (「窓口の<呼び名>から」)。前のバージョンの呼び名の頭も含む"""
    return tuple(f'窓口の{w}から' for w in scripts_words_read())


ROLE_WORD_DEFAULTS = {'child': '担当', 'parent': '窓口'}


def role_word(key):
    """担当・窓口・本人に出す文の中の、担当 (key 'child') と窓口 (key 'parent') の呼び名。値 role_words ({'child': …, 'parent': …}) で替える。
    既定は「担当」「窓口」。フックや監視が文を見分ける正規表現も、この語から使う時に構築する"""
    got = (value('role_words') or {}).get(key)
    return str(got) if got else ROLE_WORD_DEFAULTS[key]


def child_word():
    """担当の呼び名 (role_word('child'))。文の中に {layers.child_word()} で書く"""
    return role_word('child')


def parent_word():
    """窓口の呼び名 (role_word('parent'))"""
    return role_word('parent')


def heading_mark():
    """コアが読む・書く見出しの文字列 (値 heading_mark。既定「##」)。行の頭のこの文字列のあとに見出しの文が続く"""
    return str(value('heading_mark') or '##')


def renamed_fields(kind, record):
    """前のバージョンが記録に書いた古い欄の名前を、今の名前に読み替えた record (dict のコピー。dict でなければそのまま)。
    表は値 old_field_names ({記録の種類: {古い名前: 今の名前}})。記録の種類: item (一覧のチケット・担当の下書き)・live (live.json の担当ごとの状態)・
    owner_words (本人の言葉の記録の行)。今の名前が既にあれば古い名前の値で上書きしない"""
    table = (value('old_field_names') or {}).get(kind) or {}
    if not table or not isinstance(record, dict) or not any(k in record for k in table):
        return record
    out = {}
    for k, v in record.items():
        new = table.get(k, k)
        if new != k and new in record:
            continue
        out[new] = v
    return out
