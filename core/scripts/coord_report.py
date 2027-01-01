#!/usr/bin/env python3
"""担当の進捗を、窓口の受信箱に入れずに残す。

  coord-report "<何をした・次に何をする>"
  coord-report card stage|now|next|wait-until "<値>" [欄 "<値>" ...]   (自分のカードの欄を直す。1 回で並べてよい。窓口に「stage を直して」と頼まない)
  coord-report card   (引数なし。自分のカードの今の値を出す。読むだけ)
  coord-report card wait-until "<YYYY-MM-DD HH:MM> <何を待つか>"   (時刻まで待って止まる。止まる前の検査はその時刻まで止まってよいと読み、監視がその時刻に起こす。待つ物が無くなったら値を "" にして消す)
  coord-report step add "<何をするか>" [--parent <タスクか作業の id>]   (作業を分けて記録する。下位のエージェントに渡す作業ごとに 1 件)
  coord-report step done <id> --evidence "<何で確認したか>" / step drop <id> --why "<やめた理由>" / step list
  coord-report task <タスクの id>   (読むだけ。窓口が持たせたタスクの全文の欄・元の受信箱の 1 通の本文・その id を書いた commit を出す。
                                    手渡しの文は 1 行を 160 字で切るので、全文はここで読む)
  coord-report check [--fix] [--as <送る種類>] <送る文のファイル>   (送らずに見るだけ。窓口へ送る時と同じ文のチェックを全部流し、直すことを一度に出す。
                                    送る時は 1 つずつ止まるので、長い文は先にこれで見る。
                                    --as (status・question・reply) を書くと、その種類で送るときに直すことだけを出す。
                                    --fix は、置き換え先が 1 つに決まる言い換えをファイルの中で替えてから見る。
                                    報告・card・to は、送る前に同じ置き換えを自動でする。「」・` `・> の行は替えない)
  coord-report check-pr --title "<題>" [--reason "<別の PR にする理由>"] <本文のファイル>   (PR を作らずに見るだけ。
                                    作る時に 1 つずつ止まるチェックを、今の worktree で全部流し、直すことを一度に出す)
  coord-report to <担当の名前> "<伝えること>"   (ほかの担当へ直接送る。窓口の受信箱には入らない。相手の宛先が見えない別の機械の担当も同じに使う。
                                    結果の受け渡し・確認・同じ作業の調整に使い、仕事を増やす・持ち主を変える依頼は窓口に送る。
                                    相手がすることも返すことも無い連絡は --later を付ける。相手を起こさず、次に届く連絡の先頭に添える)

窓口に頼むことが要らない連絡 (実装の一区切り・手を入れた後・調査して分かったこと) に使う。窓口は coord.py reports で
まとめて読み、ダッシュボードの担当のカードにも最後の 1 件が出る。窓口か本人の手が要る連絡は実行環境の送るコマンド (runtime.cmd('send')) で送る。
窓口への依頼・止まっていることを書いた報告は残したうえで、窓口に答えを待つ質問として送り直すよう返す (終わりの値 3)。
どの窓口の担当かは実行環境のセッションの id と窓口の登録簿から引く。報告に対応していない窓口 (config.json に child_reports が
無い) の担当なら、受信箱へ通知として送る (runtime.notify)。
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'coord-template'))  # レイヤーのインターフェース (layers・runtime・agent) を読む
import agent  # noqa: E402
import coord_closed  # noqa: E402
import codehost  # noqa: E402
import coord_lang  # noqa: E402
import layers  # noqa: E402
import runtime  # noqa: E402


def __getattr__(name):
    """外から使われる名前 REGISTRY (登録簿の `*.json` の glob)。窓口の外のフックが glob.glob(coord_report.REGISTRY) で登録簿を読み、
    find_child に渡す。窓口の登録でないファイルも当たるが、find_child が飛ばす。値は使う時に構築する (レイヤーを替えても効くように)。
    このモジュールの中では layers.registry_files() を使う"""
    if name == 'REGISTRY':
        return os.path.join(layers.registry_dir(), '*.json')
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


MAX_CHARS = 2000
CHECK_PR_USAGE = '使い方: coord-report check-pr --title "<題>" [--reason "<別の PR にする理由>"] <本文のファイル>'


def parse_options(argv, flags=(), values=()):
    """引数の {書いたオプション: 値, 'file': ファイル 1 つ}。知らないオプション・値の無いオプション・ファイルが 1 つでないときは None"""
    out, files, rest = {}, [], list(argv)
    while rest:
        x = rest.pop(0)
        if x in flags:
            out[x] = True
        elif x in values and rest:
            out[x] = rest.pop(0)
        elif x.startswith('--'):
            return None
        else:
            files.append(x)
    return {**out, 'file': files[0]} if len(files) == 1 else None


def unreadable(path):
    """見る文のファイルを読めないときの文。直し方まで書く"""
    why = 'ファイルが無い' if not os.path.exists(os.path.expanduser(path)) else '文字コードが UTF-8 でないか、読む権限が無い'
    return (f'{path} を読めない ({why})。文は作業している worktree の中 (.scratch/ など) に書き、その絶対パスで流し直す '
            '(別の機械の担当が /tmp など worktree の外に置いたファイルは、チェックする機械に届かない)')


def check_pr(argv):
    """(終わりの値, 出す文)。何を見るかはレイヤーの PR_CREATE_ERRORS が決める (コアは PR の決まりを持たない)"""
    args = parse_options(argv, values=('--title', '--reason'))
    if args is None or not args.get('--title'):
        return 2, CHECK_PR_USAGE
    path = os.path.abspath(args['file'])
    if not os.path.isfile(path):
        return 2, unreadable(path)
    fn = layers.impl_value('PR_CREATE_ERRORS')
    if fn is None:
        return 2, 'PR を作る前のチェックが、どのレイヤーにも無い (PR_CREATE_ERRORS)'
    try:
        errors, unseen = fn(os.getcwd(), args['--title'], path, args.get('--reason') or '')
    except Exception as e:  # noqa: BLE001  レイヤーの不具合を「通る」にも「直すこと」にも見せない
        return 2, f'チェックを流せなかった ({type(e).__name__}: {e})。本文は見ていない'
    note = f'\n見られなかった物: {"・".join(unseen)}' if unseen else ''
    if not errors:
        return 0, '通る' + note
    return 1, f'直すこと {len(errors)} 件:\n' + '\n'.join(f'- [{name}] {text}' for name, text in errors) + note

# 窓口への依頼・止まっていること。coord_common.report_asks と同じ (このスクリプトは窓口のフォルダの外で動くのでコピーを持つ)
# 担当が「worktree を用意してほしい」を報告に書いて止まっても、窓口が報告を読むまで誰も気づかない
REPORT_ASKS = re.compile(r'して(ほ|欲)しい|頼(みたい|みます|んで(止|待))|用意して(ほ|欲|くだ)|(?:窓口に頼むこと|窓口の手)\s*[:：](?!\s*(なし|無し|不要|要らない|いらない))')  # 「窓口に頼むこと: なし」は依頼でない (依頼と取ると、窓口が読んでいない依頼として監査役への詰まりの通知 BUSY-DUE に数えられる)
REPORT_WAITS = re.compile(r'(止まって|待って)います')  # 担当が自分のことを言う形だけ (「待っている間」のような説明では鳴らさない)


def done_without_building(coord_dir, text):
    """「<タスクの id> 済み」の報告が、本人の答えも作った物も無しに、やらない理由だけで終えているなら、止める文"""
    import coord_no_drop
    from coord_common import read_json
    if not re.search(r'[A-Za-z][\w-]*-[\w.-]+\s{0,2}済み', text) or not coord_no_drop.NOT_BUILT.search(text):
        return ''
    if coord_no_drop.REF.search(text) or coord_no_drop.PATH.search(text) or re.search(r'https?://|(?<![\w-])[0-9a-f]{7,40}(?![\w-])', text) \
            or coord_no_drop.decided_refs(text, read_json(os.path.join(coord_dir, 'dashboard', 'answers.json'), []) or []):
        return ''
    return ('残さなかった: 何も作らずに終える報告は「済み」にできない。やめると決めるのは本人なので、やめたい理由と、やめると残る困りごとを書いて coord-checkpoint list → ask でチケットにする。'
            '本人がもう答えているなら、その答え (answers[<番号>]) を書く')


def report_asks(text):
    """報告に窓口への依頼か、窓口・本人を待って止まっていることが書いてあるか"""
    text = str(text or '')
    return bool(REPORT_ASKS.search(text)) or any(REPORT_WAITS.search(s) and re.search(r'窓口|本人', s) for s in re.split(r'[。\n]', text))


def resend_as_question():
    """依頼を書いた報告に返す案内 (質問の送り方は実行環境の言葉。使うときに読む)"""
    return ('この報告には、窓口への依頼か止まっていることが書いてある。報告は窓口がまとめて読むので、依頼は届くのが遅れる。'
            f'窓口に頼むことが要るなら {runtime.cmd("ask")} で送り直す (報告は残した)')


def session_key(sid):
    """セッションの id を比べられる形にする。実行環境が同じ id を別の書き方 (環境変数と一覧) で出すことがあるので、比べる前にそろえる
    (そろえないと、登録簿に一覧の書き方で載った担当を担当と見抜けない)。そろえ方は実行環境のインターフェース"""
    return runtime.session_key(sid)


def find_child(session_id, registry_paths):
    """セッションが担当である窓口の (coord のフォルダ, config, 担当の名前) を返す"""
    for path in registry_paths:
        try:
            with open(path, encoding='utf-8') as f:
                coord_dir = json.load(f).get('coord_dir')
            with open(os.path.join(coord_dir, 'config.json'), encoding='utf-8') as f:
                config = json.load(f)
        except (OSError, TypeError, ValueError):
            continue
        for name, sid in (config.get('children') or {}).items():
            if session_id and session_key(sid) == session_key(session_id):
                return coord_dir, config, name
    return None


# 窓口のフォルダの coord_common.CLAIM・basis_in_text() と同じ (このスクリプトは窓口のフォルダを読み込まずに動く)
CLAIM = re.compile(r'原因|済み|済んだ|入った|入りました|直った|直りました|通った|通りました|確かめた|確認した|分かった|わかった|再現した|起きていない')


# commit の id (「commit」の語が無くても、数字と a〜f を含む 7〜40 桁)・拡張子の付いたファイルの名前と相対の道・「81 行目」の行の指し方。
# 前は「commit」の語の無い id・ファイルの名前・相対の道と行だけを書いた報告を、根拠が無いと読んで推定にしていた
BASIS_MORE = r"|(?<![0-9A-Za-z_/.-])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}(?![0-9A-Za-z_/.-])|[0-9A-Za-z_][\w.-]*\.(?:jsonl?|md|py|sh|mjs|js|html|txt|log|ya?ml|toml)(?![0-9A-Za-z_])|\d+ ?行目"


def basis_in_text():
    """文の中の根拠 (PR の番号・URL・家の下のパス・ログ・コマンドの出力・コミット)。PR 番号の前の記号はコードホストのインターフェース codehost.pr_mark (使う時に読む)"""
    return re.compile(re.escape(codehost.pr_mark()) + r'\d{2,}|https?://|' + re.escape(os.path.dirname(os.path.expanduser('~')) + '/')
                      + r'|\.log\b|ログの|コマンドの出力|commit [0-9a-f]{7}' + BASIS_MORE)
UNVERIFIED_HEAD = '担当の推定 (確認していない): '


def unverified_claim(text):
    return bool(CLAIM.search(text)) and not basis_in_text().search(text)


def written_text_errors(coord_dir, text):
    """報告の文を、書いて残す文のチェック (窓口のフォルダの coord_common.written_text_errors。レイヤーが並べたもの) に通した止める理由。
    担当が窓口へ送る文 (coord_send_guard.written_text_refusal) と同じチェック。読めなければ止めない"""
    try:
        import coord_checkpoint
        common = coord_checkpoint.load_common(coord_dir)
        errors = list(common.written_text_errors(text)) if hasattr(common, 'written_text_errors') else []
        if errors and hasattr(common, 'noted'):
            common.noted(errors, 'block')
        return errors
    except Exception:  # noqa: BLE001  窓口のフォルダが古い・壊れている
        return []


def words_help():
    """help の最後に付ける、報告とチケットの文で止まる語と置き換え先の表 (レイヤーの値 WRITTEN_WORDS_HELP)。無ければ空。
    表を見ずに書くと、止められた語を 1 つずつ直して何度も送り直す"""
    fn = layers.guarded(layers.impl_value('WRITTEN_WORDS_HELP'), 'WRITTEN_WORDS_HELP')
    return str(fn() or '') if callable(fn) else ''


def reworded(text, out=None):
    """送る前に言い換えを替えた文。替えた語は 1 行で出す (黙って替えると、書いた担当が自分の文と違うことに気づけない)"""
    import coord_rewrite
    new, pairs = coord_rewrite.rewrite(text)
    if pairs:
        print(coord_rewrite.note(pairs), file=out or sys.stderr)
    return new


def fix_file(path):
    """送る本文のファイルの言い換えを、その場で替える"""
    with open(os.path.expanduser(path), encoding='utf-8') as f:
        text = f.read()
    new = reworded(text, sys.stdout)
    if new != text:
        with open(os.path.expanduser(path), 'w', encoding='utf-8') as f:
            f.write(new)


def append_report(coord_dir, child, text):
    folder = os.path.join(coord_dir, 'dashboard', 'reports')
    os.makedirs(folder, exist_ok=True)
    row = json.dumps({'at': time.strftime('%Y-%m-%d %H:%M'), 'text': text}, ensure_ascii=False)
    with open(os.path.join(folder, f'{child}.jsonl'), 'a', encoding='utf-8') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(row + '\n')


def unused_look_note(coord_dir, child, text):
    """自分のタスクの報告に書いた次に見る時刻が使われないときの 1 行。無ければ None (読めなければ何も出さない)"""
    try:
        import coord_movers
        state = coord_closed.load(os.path.join(coord_dir, 'dashboard', 'state.json'))
        held = {r['id']: r for r in coord_movers.rows_of_child(state, child)}
        return coord_movers.unused_look(text, time.time()) if coord_movers.report_rows(text, held) else None
    except Exception:  # noqa: BLE001  報告は残してある
        return None


def send_status(config, child, text):
    ok, _ = runtime.notify(config.get('run_id') or '', f'{child}: 進捗', text, cfg=config)
    return 0 if ok else 1


CARD_FIELDS = ('stage', 'now', 'next', 'wait-until')
# wait-until: 時刻を待って止まるときに書く「<YYYY-MM-DD HH:MM> <何を待つか>」。止まる前の検査はその時刻まで止まってよいと読み、監視がその時刻に起こす
WAIT_UNTIL_VALUE = re.compile(r'^\s*\d{4}-\d\d-\d\d \d\d:\d\d\s+\S')


DONE_STAGE = re.compile(r'^\s*(done|closed|finished|完了|済み|済|終了|終わり|終わった)(?=$|\s|[:：(（])\s*[:：]?\s*(.*)$', re.I | re.S)


def normalize_stage(value):
    """段階の「done」「完了」などを、止まる前の検査と見回りが終わったと読む「閉じた」に揃える (値, 揃えたか)。
    終わったと読むのは CLOSED_STAGES の「閉じた」「本人が消した」から始まる段階だけなので、担当が段階に done と書くと、
    終わっているのに「待ち先の無いまま止まろうとしている」と差し戻される"""
    m = DONE_STAGE.match(str(value))
    if not m:
        return value, False
    rest = m.group(2).strip()
    return ('閉じた: ' + rest) if rest else '閉じた', True


def edit_card(coord_dir, child, field, value, run=subprocess.run):
    """担当が自分のカードの段階・今・次を直す。直せないと担当が窓口へ「stage を直して」と頼む質問になる
    (止まる前の検査と再開は stage を読むので、担当が直せないと窓口が直すのを待って再開させられ続ける)。題・バッジは窓口が決める"""
    if field not in CARD_FIELDS:
        return f'直せる欄は {" / ".join(CARD_FIELDS)} だけ (題・バッジは窓口が決める)'
    if not str(value).strip() and field != 'wait-until':
        return '値が空'
    if field == 'wait-until' and not str(value).strip():
        field = 'wait_until'  # 空は、待つ物が無くなった印。消せないと、止まる前の検査が古い時刻まで止まってよいと読む
    elif field == 'wait-until':
        if not WAIT_UNTIL_VALUE.match(str(value)):
            return 'wait-until は "<YYYY-MM-DD HH:MM> <何を待つか>" の形 (例: "2015-03-28 09:00 本人の朝の確認")'
        import coord_item_checks
        left = time.mktime(time.strptime(' '.join(str(value).split()[:2]), '%Y-%m-%d %H:%M')) - time.time()
        if left > coord_item_checks.FAR_DEADLINE_S and not coord_item_checks.wait_reason_given(' '.join(str(value).split()[2:])):
            return (f'{left / 3600:.0f} 時間先まで待つなら、待つ相手 (だれの答え・会議・たまるデータなど) を書く。相手がいなければ、今から進めるか {coord_item_checks.FAR_DEADLINE_S // 3600} 時間以内にする。'
                    'PR を待つなら、その PR が入った時に再開させるよう窓口に頼む')
        field = 'wait_until'
    if field == 'stage':
        value, changed = normalize_stage(value)
        if changed:
            print(f'段階の書き方を「{value[:30]}」に揃えた (終わったと読まれるのは「閉じた」から始まる段階だけ)', file=sys.stderr)
    r = run([sys.executable, os.path.join(coord_dir, 'coord.py'), 'child', 'edit', child, '--field', field, '--value', str(value).strip()[:300]],
            capture_output=True, text=True, timeout=60, env={**os.environ, 'COORD_FROM_CHILD': child})  # 自分で直した時刻を残させる (child_edit)
    return None if r.returncode == 0 else (r.stderr or r.stdout or '直せなかった').strip()[-300:]


def card_text(coord_dir, child):
    """自分のカードの直せる欄の今の値。カードが無いか読めなければ None"""
    try:
        state = coord_closed.load(os.path.join(coord_dir, 'dashboard', 'state.json'))
    except (OSError, ValueError):
        return None
    card = next((c for c in state.get('children') or [] if isinstance(c, dict) and c.get('key') == child), None)
    if card is None:
        return None
    return '\n'.join(f"{f}: {str(card.get(f.replace('-', '_')) or '').strip() or '(空)'}" for f in CARD_FIELDS)


TO_USAGE = '使い方: coord-report to <担当の名前> [--later] "<伝えること>" (--later は返事も作業も要らない連絡。相手を起こさず、次の連絡に添える)'


def send_to_other(coord_dir, config, child, to, text, run=subprocess.run, *, later=False):
    """ほかの担当へ送る。窓口の coord.py send を通すので、作業中の担当への送信キュー・別の機械の担当への送り方・記録は窓口の送りと同じ。
    返す: (終わりの値, 出力)"""
    children = config.get('children') or {}
    if to == child:
        return 2, '宛先が自分'
    if to not in children:
        return 2, f'{to} は窓口の{layers.child_word()}にいない。いる{layers.child_word()}: {", ".join(n for n in children if n != child)}'
    errors = written_text_errors(coord_dir, text)
    if errors:
        return 2, errors[0] + '。書き直して送り直す'
    head = f'窓口の担当 {child} からです (窓口や本人の指示ではなく、承認の代わりにもなりません)。\n{text}'
    body = head if later else f'{head}\n\n返すとき: coord-report to {child} "<伝えること>"'
    r = run([sys.executable, os.path.join(coord_dir, 'coord.py'), 'send', to, '--text', body] + (['--later'] if later else []), capture_output=True, text=True, timeout=150,
            env={**os.environ, 'COORD_AUTO_SEND': '1', 'COORD_FROM_CHILD': child})
    out = ((r.stdout or '') + (r.stderr or '')).strip()
    if r.returncode == 0 and not later and coord_lang.pattern('no_reply_needed').search(text):
        out += f'\n次から: 相手がすることも無い連絡は、coord-report to {to} --later "<伝えること>" で送る (相手を起こさず、次の連絡に添える)'
    return r.returncode, out


CARD_USAGE = '使い方: coord-report card stage|now|next|wait-until "<値>" [欄 "<値>" ...] (wait-until の値は "<YYYY-MM-DD HH:MM> <何を待つか>"。"" で消す。引数なしなら今の値を出す)'


def card_pairs(argv):
    """coord-report card の引数を (欄, 値) の並びにする。組になっていない・知らない欄・同じ欄が 2 度なら None"""
    if not argv or len(argv) % 2:
        return None
    pairs = list(zip(argv[0::2], argv[1::2]))
    fields = [f for f, _ in pairs]
    if any(f not in CARD_FIELDS for f in fields) or len(set(fields)) != len(fields):
        return None
    return pairs


STEP_USAGE = ('使い方: coord-report step add "<何をするか>" [--parent <タスクか作業の id>] / step done <id> --evidence "<何で確認したか>" / '
              'step drop <id> --why "<やめた理由>" / step list')


def step_args(argv):
    """coord-report step の引数を、窓口の coord.py step の引数にする。読めなければ None"""
    if not argv or argv[0] not in ('add', 'done', 'drop', 'list'):
        return None
    sub, rest = argv[0], list(argv[1:])
    if sub == 'add':
        if not rest or rest[0].startswith('--'):
            return None
        return ['add', '--what', rest[0]] + rest[1:]
    if sub in ('done', 'drop'):
        if not rest or rest[0].startswith('--'):
            return None
        return [sub, rest[0]] + rest[1:]
    return ['list'] + rest


def run_step(coord_dir, child, args, run=subprocess.run):
    """担当が分けた作業を窓口の作業の記録 (中央) に書く。返す: (終わりの値, 出力)"""
    r = run([sys.executable, os.path.join(coord_dir, 'coord.py'), 'step'] + args + ['--child', child], capture_output=True, text=True, timeout=60)
    return r.returncode, ((r.stdout or '') + (r.stderr or '')).strip()


TASK_FIELDS = (('what', '内容'), ('from', '出所'), ('needs', '要るもの'), ('status', '今'), ('added_at', '足した'),
               ('revisit_at', '見直し'), ('parent', '上のタスク'), ('pr', '待つ PR'), ('request', '本人の要求'), ('done_at', '閉じた'), ('note', '閉じた理由'))


def find_task(state, row_id):
    """作業の記録 (開いた区分と閉じたもの) から (区分, 行) を引く。無ければ None"""
    for sec, rows in (state.get('ledger') or {}).items():
        for r in rows if isinstance(rows, list) else []:
            if isinstance(r, dict) and r.get('id') == row_id:
                return sec, r
    for r in state.get('ledger_done') or []:
        if isinstance(r, dict) and r.get('id') == row_id:
            return '閉じた', r
    return None


def task_commits(row_id, cwd=None, run=subprocess.run):
    """今の worktree のリポジトリで、全部のブランチからタスクの id を書いた commit (新しい順に 20 件)"""
    try:
        r = run(['git', '-C', cwd or os.getcwd(), 'log', '--all', '-F', f'--grep={row_id}', '-n', '20', '--format=%h %ad %s', '--date=format:%Y-%m-%d %H:%M'],
                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip().splitlines() if r.returncode == 0 else None


def task_text(coord_dir, row_id, message=None, commits=task_commits):
    """coord-report task の出力。行が無ければ None。message は inbox の 1 通を引く関数 (既定は実行環境の inbox_message)"""
    try:
        state = coord_closed.load(os.path.join(coord_dir, 'dashboard', 'state.json'))
    except (OSError, ValueError):
        return None
    found = find_task(state, row_id)
    if not found:
        return None
    sec, row = found
    mover = row.get('mover') or {}
    lines = [f'[タスク {row_id}] (区分 {sec}・動かす人 {mover.get("kind", "なし")}{":" + mover["name"] if mover.get("name") else ""})']
    lines += [f'{label}: {row[key]}' for key, label in TASK_FIELDS if row.get(key)]
    for b in row.get('blocked_by') or []:
        lines.append(f"待つもの: {b.get('on')} ({b.get('what')})")
    message = (lambda mid: runtime.inbox_message(mid, deep=True)) if message is None else message
    ids = []
    for key, _ in TASK_FIELDS:
        ids += [m for m in re.findall(runtime.pattern('message_id_written'), str(row.get(key) or '')) if m not in ids]
    for mid in ids:
        m = message(mid)
        if not m:
            lines.append(f'\n--- 元の 1 通 {mid}: inbox から引けなかった')
            continue
        lines.append(f"\n--- 元の 1 通 {mid} ({m.get('created_at') or m.get('at') or ''}) {m.get('subject') or ''}\n{m.get('body') or ''}")
    found_commits = commits(row_id)
    if found_commits is None:
        lines.append('\n--- この id を書いた commit: 今の場所は git のリポジトリでない')
    else:
        lines.append(f'\n--- この id を書いた commit (今の worktree のリポジトリの全部のブランチ): {len(found_commits)} 件')
        lines += [f'  {c}' for c in found_commits]
    return '\n'.join(lines)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == 'task':
        if len(sys.argv) != 3:
            print('使い方: coord-report task <タスクの id>', file=sys.stderr)
            return 2
        found = find_child(runtime.session_id(), layers.registry_files())
        if not found:
            print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
            return 1
        text = task_text(found[0], sys.argv[2])
        if text is None:
            print(f'{sys.argv[2]} は窓口の作業の記録 (開いたもの・閉じたもの) に無い', file=sys.stderr)
            return 1
        print(text)
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] == 'step':
        args = step_args(sys.argv[2:])
        if args is None:
            print(STEP_USAGE, file=sys.stderr)
            return 2
        found = find_child(runtime.session_id(), layers.registry_files())
        if not found:
            print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
            return 1
        code, out = run_step(found[0], found[2], args)
        print(out, file=sys.stdout if code == 0 else sys.stderr)
        return 0 if code == 0 else 2
    if len(sys.argv) >= 2 and sys.argv[1] == 'to':
        later, args = '--later' in sys.argv[2:], [a for a in sys.argv[2:] if a != '--later']
        if len(args) != 2 or not args[1].strip():
            print(TO_USAGE, file=sys.stderr)
            return 2
        found = find_child(runtime.session_id(), layers.registry_files())
        if not found:
            print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
            return 1
        code, out = send_to_other(*found, args[0], reworded(args[1].strip()), later=later)
        print(out, file=sys.stdout if code == 0 else sys.stderr)
        return code
    if len(sys.argv) >= 2 and sys.argv[1] == 'check':
        args = parse_options(sys.argv[2:], flags=('--fix',), values=('--as',))
        kinds = (runtime.word('status_kind'), runtime.word('ask_kind'), 'reply')
        if args is None or args.get('--as', 'reply') not in kinds:
            print(f'使い方: coord-report check [--fix] [--as {"|".join(kinds)}] <送る文のファイル>', file=sys.stderr)
            return 2
        fix, files = '--fix' in args, [args['file']]
        found = find_child(runtime.session_id(), layers.registry_files())
        if not found:
            print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
            return 1
        import coord_send_guard
        if coord_send_guard.read_text_file(files[0]) is None:
            print(unreadable(files[0]), file=sys.stderr)
            return 2
        if fix:
            fix_file(files[0])
        text = coord_send_guard.read_text_file(files[0])
        errors = coord_send_guard.text_errors(found, text, args.get('--as'))
        print(f'直すこと {len(errors)} 件:\n' + '\n'.join(f'- {e}' for e in errors) if errors else '通る')
        return 1 if errors else 0
    if len(sys.argv) >= 2 and sys.argv[1] == 'check-pr':
        code, out = check_pr(sys.argv[2:])
        print(out, file=sys.stderr if code == 2 else sys.stdout)
        return code
    if len(sys.argv) >= 2 and sys.argv[1] == 'card':
        pairs = card_pairs(sys.argv[2:]) if sys.argv[2:] else []
        if pairs is None:
            print(CARD_USAGE, file=sys.stderr)
            return 2
        found = find_child(runtime.session_id(), layers.registry_files())
        if not found:
            print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
            return 1
        if not pairs:
            text = card_text(found[0], found[2])
            print(text or f'{found[2]} のカードを読めない', file=sys.stdout if text else sys.stderr)
            return 0 if text else 1
        for field, value in pairs:
            err = edit_card(found[0], found[2], field, reworded(value))
            if err:
                print(f'{field}: {err}', file=sys.stderr)
                return 2
            print(f'{found[2]} のカードの {field} を直した')
        return 0
    if len(sys.argv) != 2 or sys.argv[1] in ('-h', '--help'):
        print('\n'.join(x for x in (__doc__, words_help()) if x))
        return 2
    text = sys.argv[1].strip()[:MAX_CHARS]
    if not text:
        print('本文が空', file=sys.stderr)
        return 2
    found = find_child(runtime.session_id(), layers.registry_files())
    if not found:
        print(f'このセッションは窓口の{layers.child_word()}として登録されていない。{runtime.cmd("send")} で送る', file=sys.stderr)
        return 1
    coord_dir, config, child = found
    text = reworded(text)
    errors = written_text_errors(coord_dir, text)
    if errors:
        print(errors[0] + '。書き直して残し直す', file=sys.stderr)
        return 2
    dropped = done_without_building(coord_dir, text)
    if dropped:
        print(dropped, file=sys.stderr)
        return 2
    if not config.get('child_reports'):
        return send_status(config, child, text)
    if unverified_claim(text):
        # 言い切り (原因・済んだ・入った) に根拠が無い報告は、窓口が本人へそのまま流さないよう頭に「担当の推定」を付けて残す (止めない)
        text = UNVERIFIED_HEAD + text
        print('根拠 (ログの行・コマンドの出力・URL・PR の番号・パス) が無いので「担当の推定 (確認していない)」として残す。根拠を書けば窓口がそのまま本人へ出せる', file=sys.stderr)
    append_report(coord_dir, child, text)
    print(f'{child} の報告を残した')
    note = unused_look_note(coord_dir, child, text)
    if note:
        print(note, file=sys.stderr)
    if report_asks(text):
        print(resend_as_question(), file=sys.stderr)
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
