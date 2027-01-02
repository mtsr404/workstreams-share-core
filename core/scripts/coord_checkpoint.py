#!/usr/bin/env python3
"""担当が、本人に聞くチケットの下書きをファイルに書き、窓口へ渡す。

  coord-checkpoint list <名前> --kind question|action --title "<題>" --decide "<決めること>" --why "<説明>"
                       [--how … --why-owner … --checked … --option "<案>|<説明>"... --image <パス>[|<説明>]... --work-stage <段階>
                        --priority <種類> --due <期限> --approval <承認の種類>... --pr <番号> --purpose … --evidence <物>...] [--item-file <欄を書いた JSON>]
                       レイヤーが下書きの欄を足していれば (登録 DRAFT_FIELDS)、その欄も --<欄> で書ける (何が要るかはレイヤーの決まり)
  coord-checkpoint check <名前>   (窓口が一覧に出すときと同じ検査。止めるものと注意を分けて出す)
  coord-checkpoint ask <名前>     (check を掛け、通ればその場で本人の一覧に出す。出せないときだけ、理由を付けて窓口へ質問を送る)
  coord-checkpoint order [--check <PR>]  (読むだけ。窓口が決めた、PR を入れる順番の表)
  coord-checkpoint crosscheck <名前>  (人に送る文: --item-file の sources_read・facts_table と acts の copy の文を、経緯を知らない読み手に突き合わせさせる)
  coord-checkpoint pull <チケットの id> [--field <欄>]...  (読むだけ。一覧の今のチケット (窓口が直した後の文・plan_summary の計画の要約など) を JSON で出す。
                       窓口の記録 (dashboard/state.json) を自分で開かない)

チケットは <worktree>/.scratch/coord-points/<名前>.json に残る。窓口は coord.py todo add --id <id> --task <担当> --from-child <ファイル> で取り込む。
欄が多いときは --item-file に JSON で書く (引数と両方あれば引数が勝つ)。どの窓口の担当かは実行環境のセッションの id と窓口の登録簿から引く。
引数の無い欄 (sources_read・facts_table・レイヤーの決まりが求める欄など) は --item-file の JSON の一番外の鍵に書く (例 {"facts_table": "<表のファイルの絶対パス>"})。
下書きの形 ({"item": {...}}) で渡すときは、欄を全部 item の中に書く (item とほかの欄が一番上に混ざると止める)。
crosscheck は、文か表を直して流し直す 2 回目の案から、why の 1 行目を「前の案の誤り: <どこを読み違えていたか>」にする (無いと止める)。
git を使う (worktree の根を git rev-parse で引く)。
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time

from coord_report import coord_closed, find_child, runtime, layers, words_help

FOLDER = os.path.join('.scratch', 'coord-points')  # .scratch は git に入れないフォルダ (担当が誤って commit しない)
CHILD_SIDE_SKIP = ('id の欄が無い', 'task の欄が無い')  # id と task は窓口が取り込むときに付ける


def load_common(coord_dir):
    sys.path.insert(0, coord_dir)
    try:
        import coord_common  # noqa: E402  窓口のフォルダにある同じ版を使う (チェックを窓口と揃える)
    except ImportError:
        return None
    return coord_common


def worktree_root(cwd=None):
    r = subprocess.run(['git', 'rev-parse', '--show-toplevel'], capture_output=True, text=True, cwd=cwd)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else os.getcwd()


def points_path(root, name):
    # 下書きのパス (.scratch/coord-points/<名前>.json・絶対パス) を渡されても名前として読む。名前とパスのどちらかで迷って呼び直していた
    if name and name.endswith('.json') and os.path.basename(os.path.dirname(name)) == os.path.basename(FOLDER):
        folder = os.path.dirname(name)
        if os.path.isabs(folder) and os.path.realpath(folder) != os.path.realpath(os.path.join(root, FOLDER)):
            raise SystemExit(f'{name} はこの worktree の下書きではない ({os.path.join(root, FOLDER)} の下の名前を書く)')
        name = os.path.basename(name)[:-len('.json')]
    if not name or '/' in name or name.startswith('.'):
        raise SystemExit(f'名前 {name!r} は英数字とハイフンで書く (ファイル名になる)')
    return os.path.join(root, FOLDER, f'{name}.json')


def read_file(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        raise SystemExit(f'{path} が無い。先に coord-checkpoint list で作る')


CORE_FIELDS = ('title', 'decide', 'why', 'why-owner', 'checked', 'how', 'work-stage', 'priority', 'due', 'pr', 'purpose', 'task', 'new-task', 'item-file', 'body')


def draft_fields():
    """レイヤーが下書きに足す欄 (登録 DRAFT_FIELDS。[(欄の名前, 説明)]) を種類の順に。コアの欄と重なるもの・形の崩れたものは飛ばす"""
    core = {f.replace('-', '_') for f in CORE_FIELDS} | {'kind'}
    found = []
    for kind in layers.KINDS:
        try:
            entries = list(getattr(layers.impl(kind), 'DRAFT_FIELDS', ()) or ())
        except Exception as e:  # noqa: BLE001  1 つのレイヤーが落ちても、ほかの欄とコアの流れは止めない
            print(f'下書きの欄の登録 ({kind}) を読めなかった: {e}', file=sys.stderr)
            continue
        for entry in entries:
            try:
                name, about = entry
            except (TypeError, ValueError):
                continue
            name = str(name)
            if name.isidentifier() and name not in core and name not in (f for f, _ in found):
                found.append((name, str(about)))
    return found


def item_of(a):
    """引数と --item-file からチケットの欄を構築する。引数が勝つ"""
    base = {}
    if a.item_file:
        with open(a.item_file, encoding='utf-8') as f:
            base = json.load(f)
        # 下書きのファイル ({"item": {...}}) をそのまま渡したときは中の欄を使う (包んだまま渡して欄が 1 つも読まれなかった。閉じた担当の振り返り)
        if isinstance(base, dict) and isinstance(base.get('item'), dict):
            # 一番上に item とほかの欄が混ざると、外の欄だけを読んで item の中を黙って捨てていた (閉じた担当の振り返り)
            rest = sorted(k for k in base if k != 'item')
            if rest:
                raise SystemExit(f'{a.item_file} の一番上に item とほかの欄 ({", ".join(rest)}) が混ざっている。下書きは作っていない。'
                                 '欄は item の中に書く (または item で包まずに、欄を一番上に並べる)')
            base = base['item']
        if not isinstance(base, dict):
            raise SystemExit(f'{a.item_file} は欄の名前をキーにした JSON のオブジェクトで書く')
    given = {k: getattr(a, k, None) for k in ('kind', 'title', 'decide', 'why', 'why_owner', 'checked', 'how', 'work_stage', 'priority', 'due', 'pr', 'purpose', 'task', 'new_task',
                                         *(f for f, _ in draft_fields()))}
    if a.why and a.body and a.why.strip() != a.body.strip():
        # --body は --why の別名。両方渡すと --body が黙って捨てられ、説明の本文が抜けたチケットが本人に出る
        raise SystemExit('--why と --body は同じ欄 (一覧の説明) なので、両方は渡せない。下書きは作っていない。説明を 1 つにまとめて --why だけで渡す')
    given['why'] = given['why'] or a.body
    if a.option:
        given['options'] = [dict(zip(('label', 'description'), (x.strip() for x in o.split('|', 1)))) for o in a.option]
    if a.image:
        given['images'] = [dict(zip(('path', 'caption'), (x.strip() for x in o.split('|', 1)))) for o in a.image]
    if a.approval:
        given['approval'] = a.approval[0] if len(a.approval) == 1 else list(dict.fromkeys(a.approval))
    if a.evidence:
        given['evidence'] = list(a.evidence)
    merged = {k: v for k, v in {**base, **{k: v for k, v in given.items() if v}}.items() if v not in (None, '', [])}
    return merged



# 窓口が todo publish で掛けるチェック (コアとレイヤーが登録したもの) を、担当の側でも同じに掛ける。
# 窓口の側にだけチェックを足すと、担当の下書きのほとんどが窓口で初めて止まる形になる。
# 一覧の今の内容 (答え・state など) が要るチェックは、その文脈を渡さないので流れない (窓口が出すときに掛ける)
def item_errors(common, item):
    """チケットの形と秘密の値 (item_errors)・登録した出す前のチェック (publish_errors)・担当の下書きだけに掛けるチェック (child_draft_errors)"""
    if common is None or not hasattr(common, 'item_errors'):
        return []
    import coord_item_checks  # noqa: E402  窓口のフォルダにある同じ版 (load_common がフォルダを sys.path に入れた)
    found = list(common.item_errors(item)) + list(coord_item_checks.publish_errors(item)) + list(coord_item_checks.child_draft_errors(item))
    errors = []
    for e in found:
        if e not in CHILD_SIDE_SKIP and e not in errors:
            errors.append(e)
    return errors


def cmd_list(a, common, dash, root):
    path = points_path(root, a.name)
    item = item_of(a)
    if common is not None:
        common.split_reader_reply(item)  # item_reader・チェックへの「当たらない」の返しを、本人の画面に出ない欄へ移す (窓口の取り込みと同じ関数)
    if not item.get('title') or not item.get('decide'):
        print('title と decide が要る (--title・--decide か --item-file に書く)', file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fill_models(item, path, root)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump({'item': item}, f, ensure_ascii=False, indent=1)
    fill_plan(common, path, {'item': item})
    errors = item_errors(common, {'child': a.child_key, 'id': a.name, **item})  # 担当の名前で、その担当の見た目の差し戻しを数える
    print(f'チケットの下書きを残した: {path}' + ('\n直すこと:\n  ' + '\n  '.join(errors) if errors else f'\ncoord-checkpoint ask {a.name} で一覧に出す'))
    return 0


def fill_models(item, path, root):
    """下書きに、今の会話で使ったモデル (coord_models.own_models) を書く。窓口の PC に会話の記録が無い担当 (別の機械で動く担当) でも、
    一覧のチケットのモデルが「不明」にならないように。範囲は同じフォルダの前の下書きの時刻から。数えられなければ書かない (窓口が拾う)"""
    try:
        import coord_models
        folder = os.path.dirname(path)
        prev = [os.path.getmtime(os.path.join(folder, n)) for n in os.listdir(folder)
                if n.endswith('.json') and os.path.join(folder, n) != path] if os.path.isdir(folder) else []
        got = coord_models.own_models(root, max(prev) if prev else None)
        if got:
            item['models'] = got
    except Exception as e:  # noqa: BLE001  数えられなくても下書きは残す
        print(f'注意: 使ったモデルを数えられなかった ({e})', file=sys.stderr)


def fill_plan(common, path, data):
    """レイヤーが登録した書き足し (DRAFT_FILLS。チケット → 書き足したなら通知の文、無ければ None) を流し、書き足したら下書きに残す
    (例: 製品の計画のチェックが、計画が通れば how に要約と指紋を書き込む)"""
    if common is None:
        return
    item = data.get('item') or {}
    notes = [n for kind in layers.KINDS for fill in getattr(layers.impl(kind), 'DRAFT_FILLS', ()) or () for n in [layers.guarded(fill, '下書きの書き足し')(item)] if n]
    if notes:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        for n in notes:
            print(n, file=sys.stderr)


def fill_at_ask(path, root, dash, child, name):
    """レイヤーが登録した、一覧に出す直前の書き足し (ASK_FILLS。(チケット, path・root・dash・child・name) → 担当へ伝える文か None) を流し、下書きに残す。
    時間と費用のかかる物を、下書きを直すたびに流さないために DRAFT_FILLS と分ける。落ちた登録は飛ばす"""
    fills = [fill for kind in layers.KINDS for fill in getattr(layers.impl(kind), 'ASK_FILLS', ()) or ()]
    if not fills:
        return
    data = read_file(path)
    item = data.get('item') or {}
    before = json.dumps(item, ensure_ascii=False, sort_keys=True)
    for fill in fills:
        note = layers.guarded(fill, '一覧に出す直前の書き足し')(item, path=path, root=root, dash=dash, child=child, name=name)
        if note:
            print(note, file=sys.stderr)
    if json.dumps(item, ensure_ascii=False, sort_keys=True) != before:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)


def shown_warnings(item):
    """知らせるだけの注意の中から、担当にも見せるもの (名前はレイヤーの値 child_warnings)。注意は一覧に出すときに窓口の側で流れ、通ったときの出力は
    担当へ返らないので、書いた担当が直せなかった。全部を見せると当たらない物も混ざるので、選んだ物だけにする"""
    try:
        import coord_item_checks  # noqa: E402  窓口のフォルダにある同じ版
        import layers  # noqa: E402
    except ImportError:
        return []
    names = layers.value('child_warnings') or []
    return coord_item_checks.item_warnings(item, only=names) if names else []


def cmd_check(a, common, dash, root):
    path = points_path(root, a.name)
    data = read_file(path)
    fill_plan(common, path, data)
    import coord_trials
    with coord_trials.quiet():  # 担当の下書きを先に見るだけ。試しの記録は窓口が出すときに数える
        errors = item_errors(common, {'child': a.child_key, 'id': a.name, **(data.get('item') or {})})
        warn = []
        if errors and hasattr(common, 'split_gate'):
            # 止めるものと注意だけのものは、窓口と同じ split_gate (チェックの名前) で分ける
            errors, warn = common.split_gate(errors)
        warn = list(warn) + shown_warnings({'child': a.child_key, 'id': a.name, **(data.get('item') or {})})
        if warn:
            print('注意 (止めない。直せるなら直す):\n  ' + '\n  '.join(warn), file=sys.stderr)
    errors = list(errors) + child_side_errors(data.get('item') or {})
    if not errors:
        # 出す前に止める 2 つの確認 (字数はモデル無し・呼び名は狭い質問)。今の読み手は記録だけ
        errors = small_check_errors(path, data.get('item') or {}, dash, a.child_key, a.name)
    if not errors:
        import concurrent.futures
        item = data.get('item') or {}
        with concurrent.futures.ThreadPoolExecutor(1) as pool:  # 読む AI どうしを並べ、待つ時間を足し合わせない
            reading = pool.submit(draft_readings, path, item, a.config, dash, a.child_key, a.name)
            found = reader_errors(path, item, dash, a.child_key, a.name)
            told = reading.result()
        if told:
            print('注意 (止めない。一覧に出す前に直せる):\n  ' + '\n  '.join(told), file=sys.stderr)
        if found:
            # item_reader は記録だけ (止めない)。item_reader のモデルの比較を本人が見るまで
            print('注意 (止めない。item_reader の指摘を記録した。直せるなら直す):\n  ' + '\n  '.join(found), file=sys.stderr)
    if errors:
        print('直すこと:\n  ' + '\n  '.join(errors), file=sys.stderr)
        return 1
    print('通る')
    return 0


ASK_SENT = '一覧に出せないので窓口へ質問を送った'  # coord_wake が、質問を送って待っている担当と見分ける文
READER_LOG = 'item-reader.jsonl'


def child_side_errors(item):
    """担当の側だけで止めるもの (本人が禁じた語・暗い図と暗く出るページ。coord_child_checks)。窓口の一覧に出すときのチェックには足さない"""
    try:
        import coord_child_checks  # noqa: E402  窓口のフォルダにある同じ版
    except ImportError:
        return []
    return coord_child_checks.errors(item)


def small_check_errors(path, item, dash=None, child=None, name=None):
    """出す前の 2 つの確認。字数は止め、呼び名は記録だけ。字数で止まれば呼び名は読ませない (費用を使わない)。
    結果は読み手と同じ dashboard/item-reader.jsonl に kind 付きで 1 行ずつ残す (止めた数を見直す材料)"""
    import item_reader  # noqa: E402  窓口のフォルダにある同じ版
    rows = item_reader.length_errors(item)
    result = {'kind': 'length', 'stop': bool(rows), 'chars': len(item_reader.owner_text(item))}
    if not rows:
        try:
            got = item_reader.read_names(item, path[:-5] + '.names.json')
        except Exception as e:  # noqa: BLE001  呼べない・答えが崩れた。止めずに通知する (item_reader が落ちても担当を止めない)
            print(f'呼び名の確認を呼べなかった ({type(e).__name__}: {str(e)[:120]})', file=sys.stderr)
            return []
        found = item_reader.name_errors(got)
        # 呼び名の確認は止めずに記録だけ (呼び名の確認は当たり外れが大きいので、担当を止める理由にしない)
        if found:
            print('注意 (止めない。呼び名の確認の指摘を記録した。直せるなら直す):\n  ' + '\n  '.join(found), file=sys.stderr)
        result = {'kind': 'names', 'stop': False, 'hit': bool(found), 'quote': got.get('quote') if found else '', 'cost': got.get('cost'), 'cached': got.get('cached'), 'overridden': got.get('overridden')}
    if dash and not result.get('cached'):
        try:
            with open(os.path.join(dash, READER_LOG), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': child, 'name': name, 'title': item.get('title'), **result}, ensure_ascii=False) + '\n')
        except OSError:
            pass
    return rows


def draft_readings(path, item, config, dash=None, child=None, name=None):
    """一覧に出すときのチェックのうち、文を AI に読ませるもの (名前は値 draft_readings) を、書いた側の下書きのチェックで流し、注意の文を返す (止めない)。
    一覧に出すときにだけ流すと、指摘が書いた側に届かず、文がそのまま残る。同じ下書きの 2 回目は読ませず、前の結果を返す。
    渡した指摘は dashboard/item-reader.jsonl に kind=draft で残す (最後の文に残ったかを数える材料)"""
    try:
        import coord_item_checks  # noqa: E402  窓口のフォルダにある同じ版
        import layers  # noqa: E402
        names = layers.value('draft_readings') or []
        checks = [(n, fn) for n, fn in coord_item_checks.registered('PUBLISH_ERRORS') if n in names]
        if not checks or not (config or {}).get('reading_check'):
            return []
        kept = path[:-5] + '.readings.json'
        texts = [read_text(x.get('path')) for x in item.get('acts') or [] if isinstance(x, dict) and x.get('kind') == 'copy']
        digest = hashlib.sha256(json.dumps([{k: v for k, v in item.items() if k not in ('models', 'title')}, texts], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        old = read_file(kept) if os.path.isfile(kept) else None
        if (old or {}).get('digest') == digest:
            set_title(path, item, old.get('title'))
            return old.get('found') or []
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(len(checks)) as pool:
            rows = list(zip([n for n, _ in checks], pool.map(lambda c: [str(e) for e in c[1](item, enabled=True) or []], checks)))
        found = [e for _, errors in rows for e in errors]
        with open(kept, 'w', encoding='utf-8') as f:
            json.dump({'digest': digest, 'found': found, 'title': item.get('title')}, f, ensure_ascii=False)
        set_title(path, item, item.get('title'))
        if dash:
            with open(os.path.join(dash, READER_LOG), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': child, 'name': name, 'title': item.get('title'), 'kind': 'draft',
                                    'found': {n: errors for n, errors in rows if errors}}, ensure_ascii=False) + '\n')
        return found
    except Exception as e:  # noqa: BLE001  読ませられなくても、下書きのチェックは止めない
        print(f'下書きを読ませられなかった ({type(e).__name__}: {str(e)[:120]})', file=sys.stderr)
        return []


def set_title(path, item, title):
    """本文を読んだ AI が書いた題を、下書きのファイルにも残す。同じ本文なら、前に書いた題のまま (流すたびに題が変わらない)"""
    data = read_file(path)
    if title and isinstance(data.get('item'), dict) and data['item'].get('title') != title:
        item['title'] = data['item']['title'] = title
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)


def read_text(path):
    try:
        with open(str(path), encoding='utf-8') as f:
            return f.read()
    except (OSError, ValueError):
        return ''


def reader_context(item, dash, child, name):
    """item_reader に渡すチケットの外の材料: 本人が禁じた言い方・見せ方と、同じ件への本人の前のコメント"""
    try:
        import coord_child_checks  # noqa: E402
    except ImportError:
        return None
    return {'banned': coord_child_checks.banned_styles(),
            'comments': coord_child_checks.past_comments(dash, child, name) if dash else []}


def reader_errors(path, item, dash=None, child=None, name=None):
    """経緯を知らない読み手 (軽いモデル) に本人の立場で読ませ、読み手の手間になる書き方を挙げる (item_reader)。
    形の検査が通ってから掛ける (先に形で止まる下書きに費用を使わない)。同じ内容の 2 回目は呼ばない。
    指摘は窓口のフォルダの dashboard/item-reader.jsonl に 1 行ずつ残す (読み手の当たり外れを比べる材料)"""
    import item_reader  # noqa: E402  窓口のフォルダにある同じ版
    try:
        context = reader_context(item, dash, child, name)
        result = item_reader.read(item, path[:-5] + '.reader.json', context)
    except Exception as e:  # noqa: BLE001  呼べない・答えが崩れた
        return [f'item_reader を呼べなかった ({type(e).__name__}: {str(e)[:120]})']
    if dash and not result.get('cached'):
        try:
            with open(os.path.join(dash, READER_LOG), 'a', encoding='utf-8') as f:
                f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': child, 'name': name, 'title': item.get('title'),
                                    'digest': item_reader.digest(item, context), 'comments': len((context or {}).get('comments') or []), 'problems': result.get('problems') or [], 'cost': result.get('cost'),
                                    'overridden': bool(result.get('overridden'))}, ensure_ascii=False) + '\n')
        except OSError:
            pass
    cost = result.get('cost')
    print('item_reader: ' + ('確認したことに「当たらない」の理由があるので読ませない' if result.get('overridden') else '前と同じ内容なので前の結果' if result.get('cached') else f"読ませた (費用 {cost:.4f} ドル)" if isinstance(cost, (int, float)) else '読ませた'),
          file=sys.stderr)
    return item_reader.errors(result)


def cmd_ask(a, common, dash, root):
    """check を掛け、通れば窓口のスクリプト (coord_route.submit) でその場で一覧に出す。窓口が見る理由があるときだけ、理由を付けて質問を送る。
    窓口の設定の route が live でなければ、送るコマンドを案内する (窓口が手で受ける)"""
    code = cmd_check(a, common, dash, root)
    if code:
        return code
    path = points_path(root, a.name)
    if (getattr(a, 'config', None) or {}).get('route') != 'live' or common is None:
        print(f'{runtime.cmd("ask")} で、本文に「チケット: {path}」の 1 行を書いて送る', file=sys.stderr)
        return 0
    os.environ['COORD_AUTO_SEND'] = '1'  # ここから呼ぶ coord.py は窓口の返事に数えない
    import coord_ask_gates
    import coord_route  # 窓口のフォルダの版 (load_common が道を通した)
    stop, seen = coord_ask_gates.answered_gate(a.child_key, a.name, coord_ask_gates.recent_answers(a.name, (read_file(path) or {}).get('item') or {}, a.child_key), a.undecided)
    if seen:
        print(seen)
    if stop:
        return 1
    fill_at_ask(path, root, dash, a.child_key, a.name)
    order = coord_ask_gates.order_note((read_file(path) or {}).get('item') or {})
    if order:
        print(order)
    row, told = coord_route.submit(a.child_key, path, note=a.undecided)
    if told:
        print('\n'.join(told))
    why = coord_route.left_to_coordinator(row)
    if not why:
        return 0 if coord_route.on_list(row) else 1
    item = (read_file(path) or {}).get('item') or {}
    searched = item.get('searched')
    body = (f'下書きを一覧に出せなかったので、窓口が見てください。\n出せなかった理由: {why}\nチケット: {path}\n'
            f"探した決定: {searched if isinstance(searched, str) and searched.strip() else '下書きの searched の欄'}")
    if runtime.for_other_machine():
        print(f'一覧に出せなかった。{runtime.cmd("ask")} で、次の本文を自分で窓口へ送る:\n{body}', file=sys.stderr)
        return 1
    ok, detail = runtime.notify(str(a.config.get('run_id') or ''), f"{a.child_key}: {str(item.get('title') or a.name)[:80]}", body, cfg=a.config, kind='ask')
    if not ok:
        print(f'一覧に出せず (理由: {why})、窓口へも送れなかった: {detail}', file=sys.stderr)
        return 1
    print(f'{ASK_SENT} (理由: {why})。{detail}')
    return 0


TURN_NOT_YET = 3  # order --check の、まだ入れてはいけないときの終わりの値 (別の PC のフックが読む)


def cmd_order(a, common, dash, root):
    """窓口が決めた順番の表を出す (読むだけ)。--check があれば、その PR を今入れてよいかだけを答える (よければ 0、まだなら理由を出して TURN_NOT_YET)"""
    import coord_ask_gates
    if a.check:
        why = coord_ask_gates.turn_refusal(a.check, dash, me=coord_ask_gates.session_names(a.config, a.child_key), children=a.config.get('children') or {})
        print(why or f'{coord_ask_gates.pr_word(a.check)} は自分の番')
        return TURN_NOT_YET if why else 0
    print(coord_ask_gates.order_text(coord_ask_gates.order_rows()))
    return 0


def cmd_crosscheck(a, common, dash, root):
    """人に送る文: 経緯を知らない読み手 (外のプログラムを使わない LLM の 1 回の呼び出し) に事実の表と文を突き合わせさせ、結果を下書きの隣に残して下書きの cross_check に書く"""
    if not hasattr(common, 'cross_check_outgoing'):
        print('窓口のフォルダの coord_common が古い (cross_check_outgoing が無い)', file=sys.stderr)
        return 1
    path = points_path(root, a.name)
    data = read_file(path)
    item = data.get('item') or {}
    absolute = lambda p: p if not p or os.path.isabs(p) else os.path.join(root, p)  # noqa: E731  窓口は担当の場所から相対パスを解けない
    item['facts_table'] = absolute(item.get('facts_table'))
    item['acts'] = [{**x, 'path': absolute(x.get('path'))} if isinstance(x, dict) and x.get('kind') == 'copy' else x for x in item.get('acts') or []]
    out = path[:-5] + '.crosscheck.json'
    try:
        result = common.cross_check_outgoing(item, out)
    except (ValueError, OSError) as e:
        print(f'突き合わせられなかった: {e}', file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001  item_reader の呼び出しが落ちた
        print(f'item_reader を呼べなかった ({type(e).__name__}: {str(e)[:120]})。もう一度流す', file=sys.stderr)
        return 1
    item['cross_check'] = out
    data['item'] = item
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    found = result.get('mismatches') or []
    print(f"突き合わせた ({len(result.get('versions') or [])} 回目の案): 食い違い {len(found)} 件 → {out}")
    for m in found:
        print(f"  [{m.get('kind')}] 「{m.get('quote')}」 {m.get('why') or ''}")
    if len(result.get('versions') or []) >= 2:
        print('前の案がある: 説明 (why) の 1 行目を「前の案の誤り: …」(言い回しだけなら「前の案からは言い回しだけ: …」) にする')
    return 1 if found else 0


def writing_limits():
    """書く前に分かるようにする、check が止める字数と図の幅の決まり (check と同じ関数から読む。値の正本は check の側)。
    読めない値の行は出さない"""
    lines = []
    try:
        import item_reader  # noqa: E402  scripts/coord-template (coord_report が道を入れた、窓口と同じ版)
        lines.append(f'- 本人が読む欄 (題・決めること・本文・灰色の欄・選択肢) の、区切りの無い平文の塊は {item_reader.block_max()} 字まで。'
                     '超えたら空行・見出し・箇条書き・太字の頭 (名前とコロンで始まる行) で区切る')
    except Exception:  # noqa: BLE001  決まりが読めなくても help は出す
        pass
    try:
        import coord_item_checks  # noqa: E402
        view = coord_item_checks.owner_view_px()
        if view.get('wide'):
            lines.append(f"- 図の幅: {view['wide']}px を超える図は、カードの中で縮んで字が読めなくなる。付けるなら checked に"
                         f"「{coord_item_checks.owner_check_width()} で開いて読めた」と書く")
        if layers.value('pc_screenshot_px'):
            lines.append(f"- モック・画面を見せるチケットの図は、パソコンの幅 ({layers.value('pc_screenshot_px')}px 以上) で撮った画面のスクショ")
    except Exception:  # noqa: BLE001
        pass
    return ('書く前の決まり (coord-checkpoint check が同じ値で止める):\n' + '\n'.join(lines)) if lines else None


ITEM_LISTS = ('todo', 'questions', 'todo_waiting', 'todo_drafts', 'held')  # 窓口の coord_decisions.ITEM_LISTS と同じ並び


def cmd_pull(a, common, dash, root):
    """読むだけ: 一覧の今のチケットを JSON で出す。担当が直す前に、窓口が直した後の文や計画の要約 (plan_summary) を読むための口。
    担当が窓口の記録を自分で開くと、本体の守りのフックに書き込みと読まれて止められていた (閉じた担当の振り返り)"""
    try:
        state = coord_closed.load(os.path.join(dash, 'state.json'))
    except (OSError, ValueError) as e:
        print(f'一覧の記録を読めなかった: {e}', file=sys.stderr)
        return 1
    for part in ITEM_LISTS:
        for t in state.get(part) or []:
            if isinstance(t, dict) and str(t.get('id')) == a.id:
                missing = [k for k in a.field or () if k not in t]
                print(f'一覧の {part} のチケット {a.id} (状態 {t.get("status") or "-"})' + (f'。無い欄: {", ".join(missing)}' if missing else ''), file=sys.stderr)
                shown = {k: t[k] for k in a.field if k in t} if a.field else t
                print(json.dumps(shown, ensure_ascii=False, indent=1))
                return 0
    print(f'チケット {a.id} は一覧に無い ({"・".join(ITEM_LISTS)} を探した)。下書きの名前ではなく、一覧のチケットの id を書く', file=sys.stderr)
    return 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    p = argparse.ArgumentParser(description=__doc__, epilog=words_help().replace('%', '%%') if argv[:1] in (['-h'], ['--help']) else None,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    # 書く前の決まりは list の help の時だけ構築する。構築すると coord-template のチェック (と coord_common) を読み込み、後の load_common が
    # 窓口のフォルダの版を読めなくなる (config.json が引けず、計画のチェックが担当の側で plan_summary を書かなかった)
    list_help = bool(argv) and argv[0] == 'list' and any(x in ('-h', '--help') for x in argv[1:])
    x = sub.add_parser('list', epilog=writing_limits() if list_help else None, formatter_class=argparse.RawDescriptionHelpFormatter); x.add_argument('name')
    x.add_argument('--kind', choices=('question', 'action'), help='書くと一覧のチケットの下書きになる')
    for f in CORE_FIELDS:
        x.add_argument(f'--{f}')
    for f, about in draft_fields():
        x.add_argument('--' + f.replace('_', '-'), dest=f, help=about)
    x.add_argument('--option', action='append', help='"<案>|<良くなること・悪くなること>"。くり返す')
    x.add_argument('--image', action='append', help='図のパス (「<パス>|<説明>」も可)。くり返す')
    approvals = ' '.join(layers.value('approvals') or ())
    x.add_argument('--approval', action='append', help='本人に何を承認してもらうか (' + (f'このプロジェクトの種類: {approvals}' if approvals else '種類はレイヤーの値 approvals') + ')')
    x.add_argument('--evidence', action='append', help='確認した物 (パス・URL・PR・commit)。くり返せる')
    for f in ('--moment', '--base', '--owner-load-now', '--owner-load-after', '--decides-on', '--area', '--approval-reason'):
        x.add_argument(f, action='append', help=argparse.SUPPRESS)  # 前のバージョンの窓口が案内した引数。受けて使わない (動いている窓口の案内のままでも止めない)
    x.set_defaults(fn=cmd_list)
    x = sub.add_parser('check'); x.add_argument('name'); x.add_argument('--prior-ok', help=argparse.SUPPRESS); x.set_defaults(fn=cmd_check)
    x = sub.add_parser('ask', help='check を掛け、通ればその場で一覧に出す。出せないときだけ窓口へ質問を送る'); x.add_argument('name')
    x.add_argument('--undecided', help='24 時間以内の本人の答えがあるとき: その答えで決まっていない点を 1 行で')
    x.add_argument('--prior-ok', help=argparse.SUPPRESS); x.set_defaults(fn=cmd_ask)
    x = sub.add_parser('order', help='読むだけ: 窓口が決めた、PR を入れる順番の表を出す'); x.add_argument('--check', metavar='PR', help='この PR を今入れてよいかだけを答える (まだなら終わりの値 3)'); x.set_defaults(fn=cmd_order)
    x = sub.add_parser('crosscheck', help='人に送る文: 経緯を知らない item_reader に事実の表 (facts_table) と文 (acts の copy) を突き合わせさせる'); x.add_argument('name')
    x.set_defaults(fn=cmd_crosscheck)
    x = sub.add_parser('pull', help='読むだけ: 一覧の今のチケット (窓口が直した後の文・計画の要約 plan_summary など) を JSON で出す'); x.add_argument('id')
    x.add_argument('--field', action='append', help='出す欄 (くり返せる。無ければ全部)'); x.set_defaults(fn=cmd_pull)
    a = p.parse_args(argv)
    found = find_child(runtime.session_id(), layers.registry_files())
    if not found:
        print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
        return 1
    coord_dir, config, a.child_key = found
    a.config = config
    root = worktree_root()
    if getattr(a, 'name', None):  # パスで渡されても短い名前にそろえる。チケットの id と合わず、前の答えの確認と item_reader の記録から漏れていた
        a.name = os.path.basename(points_path(root, a.name))[:-len('.json')]
    return a.fn(a, load_common(coord_dir), os.path.join(coord_dir, 'dashboard'), root)


def _scrub(text):
    """止める文から本人の原文の引用を外す (coord_common.scrub_owner_quotes。窓口のフォルダのバージョンを load_common が先に読む)"""
    try:
        import coord_common
        return coord_common.scrub_owner_quotes(text)
    except Exception:  # noqa: BLE001  外せなくても出す
        return text


class _Scrubbed:
    def __init__(self, inner):
        self.inner = inner

    def write(self, text):
        return self.inner.write(_scrub(text))

    def __getattr__(self, k):
        return getattr(self.inner, k)


if __name__ == '__main__':
    sys.stdout, sys.stderr = _Scrubbed(sys.stdout), _Scrubbed(sys.stderr)
    sys.exit(main())
