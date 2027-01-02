"""窓口の作業の記録のコマンド (coord.py ledger …)。窓口のコマンドの共通のエントリーポイント coord.py が読み込み、名前は coord.<名前> でも引ける"""
import sys as _sys
if 'coord' not in _sys.modules:  # 先にこちらが読まれたときは、エントリーポイント (coord) を読み、エントリーポイントが末尾で読み込むこのモジュールをこの名前に置く (読み込みが回らないように)
    _sys.modules.pop(__name__, None)
    import coord  # noqa: F401,E402
import os, re, subprocess, time
import coord_common
import layers
import runtime
import codehost
import coord_movers
import coord_no_drop
import coord_requests
import coord_decisions
import ledger_central
from coord_common import OWNER_WORK_SECTION, TODO_WAITING, ledger_due_rows

import coord as _coord  # 差し替えられる名前 (テストが patch する) は、ここから引く


def revisit_time(v):
    time.strptime(v, '%Y-%m-%d %H:%M')
    return v


LONG_WAIT_S = 24 * 3600


def long_wait_error(row_ids, revisit, mover, now_s=None):
    """本人の依頼に結ばれた開いたタスクを、24 時間を超えて先へ送る決定を窓口・担当が自分でしたら、その理由の文。
    待たせるかは本人が決める: 本人の一覧のチケット (理由・待つ長さ・今流す案と使う枠) にして、--to owner:<チケット> で持たせる"""
    if not revisit or (mover or {}).get('kind') == 'owner':
        return None
    now_s = time.time() if now_s is None else now_s
    try:
        left = time.mktime(time.strptime(str(revisit)[:16], '%Y-%m-%d %H:%M')) - now_s
    except ValueError:
        return None
    if left <= LONG_WAIT_S:
        return None
    tied = sorted(coord_requests.tied_rows(_coord.DASH) & set(row_ids))
    if not tied:
        return None
    return (f'本人の依頼に結ばれたタスク ({" ".join(tied)}) を {str(revisit)[:16]} まで ({left / 3600:.0f} 時間) 先へ送らない。'
            '24 時間を超えて待たせるかは本人が決める: 理由・待つ長さ・今流す案と使う枠を本人の一覧のチケットにし、--to owner:<チケットの id> で持たせる'
            + layers.note('long_wait_error'))


REASON_FREE_S = 4 * 3600  # ここまでの先の日時は、待つ理由を書かなくてよい


def wait_reason_error(revisit, mover, why, now_s=None):
    """先の見直しの日時に、待つ理由 (会議・リリースなど) が無いときの文。理由の無い翌朝や昼の日時は、早く返る作業をその時刻まで置かせる。
    本人のチケット・外の出来事・人を待つタスクは、待つ相手がタスクの欄に出ているので要らない"""
    if not revisit or (mover or {}).get('kind') in ('owner', 'event', 'person') or coord_common.wait_reason_given(why):
        return None
    left = time.mktime(time.strptime(str(revisit)[:16], '%Y-%m-%d %H:%M')) - (time.time() if now_s is None else now_s)
    if left <= REASON_FREE_S:
        return None
    return (f'見直しの日時 {str(revisit)[:16]} は {left / 3600:.0f} 時間先で、待つ理由が無い。--why "<待つ相手 (だれの何・会議・たまるデータなど)>" を書くか、'
            f'{REASON_FREE_S // 3600} 時間以内の日時にする (時刻の言葉だけは理由に数えない)。'
            'PR を待つなら日時でなく coord.py wait add --on <タスクの id> --what "<PR> が入る" --check pr:<PR> --wake <担当> にする')


def keep_reason(row, a):
    """見直しの日時の待つ理由をタスクに残す。日時を決め直したときは前の理由を消す"""
    why = str(getattr(a, 'why', None) or '').strip()
    if why:
        row['revisit_why'] = why
    else:
        row.pop('revisit_why', None)


def ledger_set(a):
    with _coord.StateEdit() as s:
        led = s.get('ledger', {})
        hits = [(sec, r) for sec in _coord.LEDGER_SECTIONS for r in led.get(sec, []) if str(r['id']) == a.row_id
                and (a.section is None or sec == a.section)]
        if not hits:
            _coord.die(f'作業の記録に {a.row_id} がない')
        if len(hits) > 1:
            _coord.die(f'{a.row_id} が複数の区分にある ({", ".join(h[0] for h in hits)})。--section で指定する')
        sec, r = hits[0]
        print(f'書き換えるタスク: [{sec}] {r["id"]}\n  何: {r.get("what")}\n  前の状態: {r.get("status")}')
        given = ' '.join(str(getattr(a, f) or '') for f in ('status', 'needs', 'what'))
        # 書いた文が当たったときだけ、タスクの出所 (from) と合わせて検め直す (出所に本人の原文があれば通すチェックがある)
        stop = coord_common.written_text_errors(str(r.get('from') or '') + ' ' + given) if given.strip() and coord_common.written_text_errors(given) else []
        if stop:
            coord_common.noted(stop, 'block')
            _coord.die('書き換えなかった:\n  ' + '\n  '.join(stop))
        for field in ('status', 'needs', 'what'):
            v = getattr(a, field)
            if v is not None:
                r[field] = v
        if getattr(a, 'minutes', None):
            r['from'] = with_minutes(r.get('from'), a.minutes)
        if getattr(a, 'pr', None):
            r['pr'] = pr_arg(a.pr)  # この PR が入ったら監視がタスクを閉じる (修正のタスクは確認待ちにする)
        if a.revisit:
            err = long_wait_error([r['id']], a.revisit, r.get('mover')) or wait_reason_error(a.revisit, r.get('mover'), getattr(a, 'why', None))
            if err:
                _coord.die(err)
            r['revisit_at'] = a.revisit
            keep_reason(r, a)
        if getattr(a, 'show_at', None):
            r['show_at'] = a.show_at
        parent = getattr(a, 'parent', None)
        if parent is not None:
            if parent.strip().lower() in ('none', ''):
                r.pop('parent', None)
                print('  親: なし')
            else:
                err = coord_common.ledger_parent_error(s, r['id'], parent.strip())
                if err:
                    _coord.die(f'{r["id"]} の親を {parent} にしなかった: {err}')
                r['parent'] = parent.strip()
                print(f'  親: {r["parent"]}')
        if a.to_section == OWNER_WORK_SECTION and not r.get('show_at'):
            _coord.die(f'本人の作業の区分 ({OWNER_WORK_SECTION}) へ移すタスクは --show-at "YYYY-MM-DD HH:MM" (一覧に出す約束の時刻) が要る')
        if a.to_section and a.to_section != sec:
            led[sec].remove(r)
            led.setdefault(a.to_section, []).append(r)
            print(f'  区分: {sec} → {a.to_section}')
        print(f'  後の状態: {r.get("status")}')


def with_minutes(fr, path):
    """出どころ (from) に議事録のコピーの場所を書いた文。from にファイルの場所が既にあればその場所だけを差し替え、無ければ末尾に足す。
    from のほかの文 (会議の名前・時刻・本人の言葉) は変えない (出どころの本人の原文を通す検査があるので、文は書き換えさせない)。
    書いた後の from で議事録の同じ時刻の前後が引けなければ書かない (引けない場所を書いても、カードの前後は出ない)。
    コピーの頭に元の議事録の URL が無くても書かない (本人がカードのラベルから元の議事録を開けるように)"""
    import coord_origin_context as oc
    fr, path = str(fr or ''), str(path).strip()
    if not re.fullmatch(r'/?[\w.-]+/[\w./-]+\.(?:md|txt)', path):
        _coord.die(f'--minutes {path} は「< worktree >/<道>.md|txt」か絶対パスで書く')
    old = re.search(r'(/?[\w.-]+/[\w./-]+\.(?:md|txt))', fr)
    new = fr.replace(old[1], path, 1) if old else f'{fr} (議事録のコピー: {path})'.strip()
    config = coord_common.load_config() or {}
    flow, _, miss = oc.meeting_excerpt(new, config)
    if not flow:
        _coord.die(f'出所を書き換えなかった: {miss}')
    if not oc.header_url(new, config):
        # 頭に元の URL が無いコピーは、カードのラベルから本人が元の議事録を開けない (題で探しても、同じ題が 2 つあれば出せない)
        _coord.die(f'出所を書き換えなかった: コピー {path} の頭 ({oc.TABLE_HEAD_LINES} 行) に元の議事録の URL が無い。'
                   'コピーの 1 行目に「- 出典: <議事録の URL>」を書いてから流し直す')
    print(f'  出どころ: {new}')
    return new


def pr_arg(value):
    """--pr の値。主のリポジトリは 123 か <記号>123、別のリポジトリは <別名><記号>40 (記号はコードホストのインターフェースの codehost.pr_mark、別名はレイヤーの値 repos)"""
    ref = coord_common.pr_ref(value)
    if not ref:
        mark = codehost.pr_mark()
        others = [k for k in coord_common.pr_repos() if k]
        _coord.die(f'--pr {value} が読めない。主のリポジトリは 123 か {mark}123'
                   + (f'、別のリポジトリは ' + '・'.join(f'{k}{mark}40' for k in others) if others else '') + ' と書く')
    return ref


def archive_open_prs(keys, cfg, run=subprocess.run):
    """閉じる担当ごとの、その担当のブランチから出た開いた PR {担当: [PR]}。コードホストから読めなければ None (止めずに通知する)"""
    prs = coord_common.open_prs(run=run)
    if prs is None:
        return None
    out = {}
    for k in keys:
        wt = coord_common.resolve_worktree(k, cfg)
        branches = set(coord_common.worktree_branches(wt, run=run) if wt else []) | {f'{layers.branch_prefix(cfg)}{k}'}
        hit = [p for p in prs if p['head'] in branches]
        if hit:
            out[k] = hit
    return out


def ledger_add(a):
    with _coord.StateEdit() as s:
        led = s.setdefault('ledger', {})
        rows = led.setdefault(a.section, [])
        if any(str(r['id']) == a.id for sec in _coord.LEDGER_SECTIONS for r in led.get(sec, [])):
            _coord.die(f'{a.id} は作業の記録に既にある')
        if a.section == OWNER_WORK_SECTION and not getattr(a, 'show_at', None):
            _coord.die(f'本人の作業のタスク ({OWNER_WORK_SECTION}) は --show-at "YYYY-MM-DD HH:MM" (一覧に出す約束の時刻) が要る。過ぎても一覧に無ければ OWNER-WORK-DUE が届く')
        stop = coord_common.written_text_errors(' '.join(str(x or '') for x in (a.from_, a.what, a.needs, a.status)))
        if stop:
            coord_common.noted(stop, 'block')
            _coord.die('作業の記録に足さなかった:\n  ' + '\n  '.join(stop))
        parent = (getattr(a, 'parent', None) or '').strip() or None
        if parent:
            err = coord_common.ledger_parent_error(s, a.id, parent)
            if err:
                _coord.die(f'作業の記録に足さなかった: 親 {parent} を付けられない ({err})')
        mover = mover_or_die(a, s)
        err = wait_reason_error(a.revisit, mover, getattr(a, 'why', None))
        if err:
            _coord.die(err)
        row = {'id': a.id, 'what': a.what, 'from': a.from_, 'needs': a.needs, 'status': a.status, **({'parent': parent} if parent else {}),
               **({'pr': pr_arg(a.pr)} if getattr(a, 'pr', None) else {}),
               'added_at': _coord.NOW(), 'revisit_at': a.revisit or coord_movers.default_revisit(mover, time.time()) or _coord.first_look(),
               **({'show_at': a.show_at} if getattr(a, 'show_at', None) else {})}
        keep_reason(row, a)
        if mover:
            row['mover'] = mover
        rows.append(row)
    print(f'作業の記録 [{a.section}] に {a.id} を足した (動かす人: {coord_movers.label(mover)})')
    _coord.tie_request(a, f'ledger:{a.id}')
    if mover and mover['kind'] == 'child':
        hand_rows_to_child([row], mover['name'])


sections_without_mover = coord_movers.sections_without_mover  # 動かす人が無くてよい作業の記録の区分 (呼ぶ側は coord.<名前> でも引く)


def mover_or_die(a, s):
    """--to を読んで確認する。sections_without_mover() の区分は進める人なしでよい"""
    spec = getattr(a, 'to', None)
    section = getattr(a, 'section', None) or getattr(a, 'to_section', None)
    if not spec:
        if section in sections_without_mover():
            return None
        if section == OWNER_WORK_SECTION and getattr(a, 'show_at', None):
            return {'kind': 'person', 'name': '本人', 'at': _coord.NOW()}  # 本人の作業は一覧に出す約束の時刻 (show_at) が見直しの役をする
        _coord.die('タスクは動かす人を 1 つ持つ: --to child:<担当> / owner:<一覧のチケットの id> / coord / event:<出来事> / person:<人>。'
            f"担当を指すと{layers.scripts_word()}がその場で担当へ送る"
            + layers.note('mover_or_die_to', ' (渡した跡の無いタスク・閉じた担当のタスク・一覧に無い本人待ちは誰も動かさない)'))
    mover, err = coord_movers.parse(spec)
    if err:
        _coord.die(err)
    errs = coord_movers.errors(mover, s, _coord.load_config().get('children'), getattr(a, 'revisit', None), time.time())
    if errs:
        _coord.die(' / '.join(errs))
    if mover['kind'] == 'child' and not getattr(a, 'over_cap', None):
        same = {getattr(a, 'id', None), *(getattr(a, 'row_ids', None) or [])}  # 担当が既に持つタスクを戻すだけなら上限に数えない (済みと返したタスクの差し戻しを止めない)
        held = [h for h in coord_common.child_load(mover['name'], s) if h not in same]
        if len(held) >= coord_common.child_load_max():
            _coord.die(f"{mover['name']} はもう仕事を持っている ({', '.join(held[:8])})。別の仕事は新しい担当を立てて渡す ({runtime.word('worktree_small')}。手順は child-protocol.md の頭)。"
                '持っている仕事の続きなら --over-cap "<どの仕事の続きか>"。'
                + layers.note('mover_or_die_cap', '(要らなくなった仕事は消し、新しい仕事は小さく分けて増やす。元の仕事が終わらないまま詰まらせない)'))
    mover['at'] = _coord.NOW()
    return mover


def hand_rows_to_child(rows, child, reminded=False):
    """タスクを担当へ送り、送った時刻をタスクに書く。送れなければ止める (渡したつもりを残さない)"""
    code = _coord.deliver(child, None, coord_movers.hand_text(rows, child, reminded), False)
    if code != 0:
        _coord.die(f'{child} へ届かなかった。タスクの進める人は書いたが、渡せていない。送り直す: coord.py ledger hand {" ".join(r["id"] for r in rows)} --to child:{child}')
    ids = {r['id'] for r in rows}
    with _coord.StateEdit() as s:
        for _, r in coord_movers.open_rows(s):
            if r.get('id') in ids:
                r['mover']['handed_at'] = _coord.NOW()
                if reminded:
                    r['mover']['reminded'] = int(r['mover'].get('reminded') or 0) + 1
    print(f'{child} へ {len(rows)} 件のタスクを送った: {" ".join(sorted(ids))}')


def done_pr_gate(texts, checked, what):
    """担当へ回す前に、済んでいそうな PR・コミットがあれば止める。--checked に確認した結果があれば通して記録する。
    texts: [(見出し, 確認する文)]。what: 止めた文の頭に出す動き (「担当へ回す」など)"""
    if checked and len(checked.strip()) >= 6:
        print(f'済んでいそうな PR の確認: {checked.strip()}')
        return
    cfg = _coord.load_config() or {}
    repo_dir = cfg.get('coordinator_worktree')
    branch = coord_common.work_base_branch(repo_dir)
    prs = coord_common.recent_prs_all()
    commits = coord_common.base_commits(repo_dir, branch)
    hits = [(label, lines) for label, text in texts if (lines := coord_common.done_pr_stop_lines(text, prs, commits))]
    if hits:
        _coord.die(f"{what}前に止めた: 内容が、済んでいそうな PR・{branch or '作業の元のブランチ'} のコミットと重なる。開いて確認、済んでいればタスクを ledger done で閉じる。"
                   '違うなら --checked "<確認した結果 (どの PR を見て何が違ったか)>" を付けて回し直す' + layers.note('done_pr_gate') + '\n'
                   + '\n'.join(f'  {label}:\n    ' + '\n    '.join(lines) for label, lines in hits))


def ledger_hand(a):
    """タスクに動かす人を持たせる。担当なら窓口のスクリプトが送る。同じ担当へのタスクはまとめて 1 通"""
    if str(getattr(a, 'to', '') or '').startswith('child:') or (getattr(a, 'to', '') in ((_coord.load_config() or {}).get('children') or {})):
        pre = _coord.read_json(_coord.STATE, {})
        texts = []
        for row_id in a.row_ids:
            r = next((r for rows in (pre.get('ledger') or {}).values() if isinstance(rows, list) for r in rows if isinstance(r, dict) and r.get('id') == row_id), None)
            if r:
                texts.append((row_id, str(r.get('what') or '')))  # 確認するのは「何をするか」だけ (needs まで足すと重なりの割合が薄まる。重なりの割合の線も what だけで決めてある)
        done_pr_gate(texts, getattr(a, 'checked', None), '担当へ回す')
    with _coord.StateEdit() as s:
        mover = mover_or_die(a, s)
        err = long_wait_error(a.row_ids, a.revisit, mover) or wait_reason_error(a.revisit, mover, getattr(a, 'why', None))
        if err:
            _coord.die(err)
        hit = []
        for row_id in a.row_ids:
            r = ledger_row(s, row_id)
            r['mover'] = dict(mover)
            r['revisit_at'] = a.revisit or coord_movers.default_revisit(mover, time.time()) or r.get('revisit_at')
            keep_reason(r, a)
            if a.status:
                r['status'] = a.status
            hit.append(dict(r))
    print(f'{len(hit)} 件のタスクの動かす人を {coord_movers.label(mover)} にした')
    if mover['kind'] == 'child':
        hand_rows_to_child(hit, mover['name'])


def unblock_after_answer(item_ids):
    """本人の答えが届いたチケットを待っていたタスクから待ちを外し、担当が持つタスクは担当へ送る (「答えは出ているのに答え待ち」のタスクを残さない)"""
    to_child = {}
    with _coord.StateEdit() as s:
        freed = [x for i in item_ids for x in coord_movers.unblock(s, i, time.time())]
        for r, child in freed:
            if child:
                to_child.setdefault(child, []).append(dict(r))
    for r, _ in freed:
        print(f"タスク {r['id']} の待ちを外した (待っていた本人の答えが届いた。進める人: {coord_movers.label(r.get('mover'))})")
    for child, rows in to_child.items():
        if child in (_coord.load_config().get('children') or {}):
            code = _coord.deliver(child, None, '待っていた本人の答えが届いたので、次のタスクを進める。\n' + coord_movers.hand_text(rows, child), False)
            print(f'{child} へ送った' if code == 0 else f'{child} へ届かなかった。coord.py ledger hand で送り直す')
    return freed


def ledger_remind(a):
    """見直しの時刻を過ぎた、担当が持つタスクを、窓口を通さず担当へ送り直す (監視が呼ぶ)"""
    s = _coord.read_json(_coord.STATE, {})
    by_child = {}
    due = [r for _, r in coord_movers.open_rows(s) if (r.get('mover') or {}).get('kind') == 'child' and coord_movers.overdue([r], time.time())
           and int(r['mover'].get('reminded') or 0) < coord_movers.REMIND_LIMIT]
    said = coord_movers.children_said({r['mover']['name'] for r in due}, _coord.DASH)
    for r in due:
        if not coord_movers.answered(r, said[r['mover']['name']]):
            by_child.setdefault(r['mover']['name'], []).append(r)
    for child, rows in by_child.items():
        if child not in (_coord.load_config().get('children') or {}):
            continue
        hand_rows_to_child(rows, child, reminded=True)
        with _coord.StateEdit() as st:
            for _, r in coord_movers.open_rows(st):
                if r.get('id') in {x['id'] for x in rows}:
                    r['revisit_at'] = coord_movers.default_revisit(r['mover'], time.time())
    print(f"送り直した担当 {len(by_child)} 人")


def ledger_row(s, row_id):
    hits = [(sec, r) for sec, rows in (s.get('ledger') or {}).items() for r in rows or [] if isinstance(r, dict) and str(r.get('id')) == row_id]
    if len(hits) != 1:
        _coord.die(f'作業の記録の開いているタスクに {row_id} が {len(hits)} 件ある')
    return hits[0][1]


def ledger_link(a):
    """タスクに「何が済めば始められるか」(blocked_by) を書く。相手はタスク・担当・出来事 (短い名詞)。依存の図はこれを線にする"""
    with _coord.StateEdit() as s:
        r = ledger_row(s, a.row_id)
        deps = r.setdefault('blocked_by', [])
        if a.sub == 'unlink':
            before = len(deps)
            r['blocked_by'] = [d for d in deps if d.get('on') != a.on]
            if len(r['blocked_by']) == before:
                _coord.die(f'{a.row_id} は {a.on} を待っていない')
            if not r['blocked_by']:
                del r['blocked_by']
            print(f'{a.row_id} の依存から {a.on} を外した')
            return
        if a.on == a.row_id:
            _coord.die('自分のタスクは待てない')
        if not (a.what or '').strip():
            _coord.die('--what に、何が済むと始められるかを書く')
        deps[:] = [d for d in deps if d.get('on') != a.on] + [{'on': a.on, 'what': a.what.strip(), 'at': _coord.NOW()}]
    print(f'{a.row_id} は {a.on} を待つ ({a.what.strip()})')


def ledger_uncandidate(a):
    """タスクの「閉じる候補」のフラグを外す (タスクは開いたまま)。1 つでも作業の記録に無ければ、どれも外さない"""
    with _coord.StateEdit() as s:
        for r in [ledger_row(s, i) for i in dict.fromkeys(a.row_ids)]:
            was = r.pop('close_candidate', None)
            r.pop('close_candidate_at', None)
            print(f"{r['id']}: 閉じる候補から外した ({was})" if was else f"{r['id']}: 閉じる候補でない")


def close_plan(a, verb):
    """閉じると開いたタスクが無くなる依頼の決め方 (coord_request_close.plan)。そろっていなければ止める。coord.py が操作の確認の前に 1 回見て、ここではその結果を使う"""
    import coord_request_close
    got = getattr(a, 'close_plan', None)
    if got is None:
        got, stop = coord_request_close.plan(a, verb)
        if stop:
            _coord.die(stop)
        a.close_plan = got
    return got


def next_rows(a, s, sec, r):
    """閉じるタスクの後を継ぐ「次のタスク」を足す"""
    import coord_request_close
    return coord_request_close.add_next_rows(s, r, sec, a.close_plan['next'], time.strftime('%Y-%m-%d %H:%M'), _coord.first_look())


def close_requests(a, linked):
    import coord_request_close
    coord_request_close.apply(a.close_plan, linked, str(a.row_id))


def row_item_ids(s, r):
    """タスクのチケットの id (task の欄で結ばれた物と、本人に聞いた drop-<id>)"""
    rid = str(r['id'])
    return {str(t.get('id')) for k in ('todo', TODO_WAITING, 'todo_drafts', 'questions') for t in s.get(k) or [] if isinstance(t, dict) and str(t.get('task') or '') == rid} | {f'drop-{rid}'}


def closing_way(a, s, r):
    """作らずに終えるときの閉じ方。(記録, 通らない理由の list)"""
    import coord_owner_words
    return coord_no_drop.ways(coord_no_drop.options(a), str(r['id']), s, _coord.read_json(_coord.ANSWERS, []) or [], coord_owner_words.read_rows(), coord_requests.pr_fact, None, row_item_ids(s, r))


def has_commit(sha):
    where = (_coord.load_config() or {}).get('coordinator_worktree')
    return bool(where) and subprocess.run(['git', '-C', where, 'cat-file', '-e', sha + '^{commit}'], capture_output=True).returncode == 0


def nothing_made(a, r):
    """済みの証拠と理由から、何も作らずに終えたと読めるか。(作らずに終えた, 証拠に実物が無い)。理由に「作らない」とあれば、本人の選択だけを証拠に数える"""
    answers = _coord.read_json(_coord.ANSWERS, []) or []
    text = f'{a.verified} {a.note or ""}'
    if coord_no_drop.NOT_BUILT.search(str(a.note or '')) and not coord_no_drop.decided_refs(text, answers):
        return True, False
    return False, not coord_no_drop.made(text, answers, coord_requests.pr_fact, has_commit)


def ledger_done(a):
    """タスクを閉じる。何で確認したか (--verified) が無いと閉じない。本人が外してよいと答えた直しのタスク (--owner-ok) は取り下げとして閉じる"""
    verified = (getattr(a, 'verified', None) or '').strip()
    close_plan(a, 'done')
    linked = []
    with _coord.StateEdit() as s:
        led = s.get('ledger', {})
        hits = [(sec, r) for sec in _coord.LEDGER_SECTIONS for r in led.get(sec, []) if str(r['id']) == a.row_id]
        if len(hits) != 1:
            _coord.die(f'{a.row_id} が作業の記録に {len(hits)} 件ある')
        sec, r = hits[0]
        if r.get('kind') == 'fix' and coord_common.DROP_NOTE.search(a.note or '') and not getattr(a, 'owner_ok', None):
            drop_to_owner(s, r, a.note)
            return
        if getattr(a, 'owner_ok', None):  # 本人が外してよいと答えたタスクは、その答えを出典にして取り下げる
            refuse_open_children(s, r)
            source = (getattr(a, 'source', None) or '').strip() or owner_ok_answer(r['id'])
            errs = drop_source_errors(source, s)
            if errs:
                _coord.die(f'{a.row_id} を閉じなかった: ' + ' / '.join(errs))
            close_row(led, s, sec, r, a.note, 'dropped', source)
            linked = next_rows(a, s, sec, r)
        elif not verified:
            if r.get('kind') == 'fix':
                # 直ったのを確認した結果が無いうちは閉じない。タスクは「確認待ち」で残す
                r['status'] = '確認待ち: ' + str(a.note or '')[:200]
                r['done_claimed_at'] = _coord.NOW()
                print(f"{a.row_id} は直しのタスクなので閉じずに「確認待ち」にした。{coord_common.fix_word('fix_check_done', '直ったかを確認した')}結果を ledger done {a.row_id} --note … --verified \"<{coord_common.fix_word('fix_evidence', '何で確認したかと結果')}>\" で書くと閉じる")
                return
            _coord.die(f'{a.row_id} を閉じなかった。閉じるには次のどれかが要る (一言で閉じると、済んでいないタスクが抜ける):\n'
                f'  済んだのを確認した → ledger done {a.row_id} --note "<何が済んだか>" --verified "<何で確認したか (PR・画面・ログ・本人の答えなど)>"\n'
                f'    {coord_no_drop.READABLE}\n'
                f'  PR が入れば済む → ledger set {a.row_id} --pr <番号> (入ったら監視が閉じる)\n'
                f'  やめる → ledger drop {a.row_id} --why "<理由>" --source "<本人の発言の出典: w-… / answers[n] / URL / 本人のチケットの id>"')
        else:
            refuse_open_children(s, r)
            closing, errors = closing_way(a, s, r)
            if errors:
                _coord.die(f'{a.row_id} を閉じなかった: ' + ' / '.join(errors))
            if not closing:
                dropped, empty = nothing_made(a, r)
                if dropped:
                    drop_to_owner(s, r, a.note)
                    return
                if empty:
                    coord_no_drop.log(_coord.DASH, id=str(r['id']), what=r.get('what'), child=(r.get('mover') or {}).get('name'), why=a.note, how='unclear', by=verified)
                    print('注意: 閉じるが、渡した物を証拠から読めないので、次の朝に窓口が分ける。' + coord_no_drop.READABLE)
            close_row(led, s, sec, r, a.note, 'dropped' if closing else 'verified', f"{closing['how']}: {closing['by']}" if closing else verified)
            if closing:
                coord_no_drop.log(_coord.DASH, id=str(r['id']), what=r.get('what'), child=(r.get('mover') or {}).get('name'), why=a.note, **closing)
            linked = next_rows(a, s, sec, r)
    print(f'作業の記録の {a.row_id} を取り下げた (出典 {source}): {a.note}' if getattr(a, 'owner_ok', None) else f'作業の記録の {a.row_id} を閉じた: {a.note}')
    close_requests(a, linked)


def refuse_open_children(s, r):
    """開いた子があるタスクは閉じない (中央も受け付けない)。理由と開いた子の id、子の扱い方を出して止める。
    担当が分けた作業 (step) が開いているタスクも閉じない (中央が断る。ここでは先に止めて案内を出す。中央に届かなければ中央に任せる)"""
    children = coord_common.ledger_children(s, r['id'])
    if children:
        _coord.die(f"{r['id']} を閉じなかった: " + coord_common.open_children_error(r['id'], children))
    try:
        steps = [x['id'] for x in ledger_central.steps_list(_coord.DASH, roots=[str(r['id'])], open_only=True)]
    except ledger_central.LedgerUnavailable:
        steps = []
    if steps:
        shown = ', '.join(steps[:8]) + (f' ほか {len(steps) - 8} 件' if len(steps) > 8 else '')
        _coord.die(f"{r['id']} を閉じなかった: 担当が分けた作業が開いている ({shown})。担当が coord-report step done <id> --evidence … で閉じるか "
                   f"step drop <id> --why … でやめてから閉じる (coord.py step list --root {r['id']} で木を見る)")


# ---- 担当がタスクを分けた作業 (coord.py step …。担当は coord-report step … で呼ぶ) ----

def step_parent(who, s):
    """--parent が無いときの上のタスク: その担当が動かす開いたタスクが 1 つならそれ。0 か 2 つ以上なら止める"""
    held = [str(r['id']) for _, r in coord_movers.open_rows(s) if (r.get('mover') or {}).get('kind') == 'child' and (r.get('mover') or {}).get('name') == who]
    if len(held) == 1:
        return held[0]
    if not held:
        _coord.die(f'{who} が動かす開いたタスクが無い。窓口にタスクを渡してもらうか、--parent <タスクか作業の id> で指す')
    _coord.die(f'{who} が動かすタスクが {len(held)} つある ({", ".join(held)})。どのタスクの作業かを --parent で指す')


def step_tree_lines(steps, roots):
    """作業を根のタスクごとに木の形の行にする。閉じたブランチは「済み N」に畳む"""
    kids = {}
    for x in steps:
        kids.setdefault(x['parent'], []).append(x)

    def count(x):
        sub = kids.get(x['id'], [])
        return 1 + sum(count(k) for k in sub)

    def walk(parent, depth):
        out, closed = [], 0
        for x in kids.get(parent, []):
            if x['state'] != 'open' and not any(k['state'] == 'open' for k in kids.get(x['id'], [])):
                closed += count(x)
                continue
            sub = kids.get(x['id'], [])
            mark = '開' if x['state'] == 'open' else ('済' if x['state'] == 'done' else '止')
            tally = f" (下 {sum(k['state'] != 'open' for k in sub)}/{len(sub)} 済み)" if sub else ''
            out.append(f"{'  ' * depth}[{mark}] {x['id']} {x['what']}{tally}")
            out += walk(x['id'], depth + 1)
        if closed:
            out.append(f"{'  ' * depth}済み {closed}")
        return out

    lines = []
    for root in roots:
        lines.append(f'タスク {root}')
        lines += walk(root, 1)
    return lines


def step_cmd(a):
    """担当がタスクを分けた作業。下位のエージェントに渡す作業ごとに 1 件、さらに分けるならその下に足す。
    add 足す / done 済んだ (証拠が要る) / drop やめた (理由が要る) / list 木を見る"""
    who = (getattr(a, 'child', None) or '').strip() or '窓口'
    dash = _coord.DASH
    try:
        if a.sub == 'add':
            what = ' '.join(str(a.what or '').split())
            if not what:
                _coord.die('step add --what "<何をするか>" [--parent <タスクか作業の id>]')
            parent = (a.parent or '').strip() or step_parent(who, _coord.read_json(_coord.STATE, {}))
            x = ledger_central.steps_add(dash, parent, who, what, _coord.NOW())
            print(f"{x['id']} を足した (上 {x['parent']}・タスク {x['root']}): {x['what']}")
            print(f"下位のエージェントに渡す依頼の文に「step: {x['id']}」の 1 行を書く。済んだら step done {x['id']} --evidence \"<何で確認したか>\"。"
                  f"さらに分けるなら step add --parent {x['id']} --what …")
            return
        if a.sub in ('done', 'drop'):
            text = a.evidence if a.sub == 'done' else a.why
            if not a.id or not (text or '').strip():
                _coord.die('step done <id> --evidence "<何で確認したか (コミット・テストの出力・画面・ログ)>"' if a.sub == 'done'
                           else 'step drop <id> --why "<やめた理由>"')
            x = ledger_central.steps_close(dash, a.id, 'done' if a.sub == 'done' else 'dropped', text, who, _coord.NOW())
            if a.sub == 'drop':
                coord_no_drop.log(dash, id=x['id'], what=x['what'], child=who, why=text, how='step', by=who)
            print(f"{x['id']} を{'閉じた' if a.sub == 'done' else 'やめた'}: {x['what']}")
            return
        roots = [a.root] if getattr(a, 'root', None) else None
        steps = ledger_central.steps_list(dash, roots=roots, by=None if roots or who == '窓口' else who)
        if not steps:
            print('分けた作業は無い')
            return
        print('\n'.join(step_tree_lines(steps, roots or list(dict.fromkeys(x['root'] for x in steps)))))
    except ledger_central.StepRefused as e:
        _coord.die(f'{a.sub} しなかった: {e}')
    except ledger_central.LedgerUnavailable as e:
        _coord.die(f'作業の記録の保存先の中央に届かない: {e}')


def close_row(led, s, sec, r, note, how, evidence):
    """開いたタスクを閉じたタスク (ledger_done) へ移す。閉じ方 (verified・pr_merged・dropped) と証拠を必ず残す"""
    led[sec].remove(r)
    s.setdefault('ledger_done', []).append({**r, 'section': sec, 'closed_at': _coord.NOW(), 'closed_note': note,
                                            **({'verified': evidence} if how == 'verified' else {}), 'closed_how': how, 'evidence': evidence})


def owner_ok_answer(row_id):
    """本人に聞いた「外してよいか」(drop-<タスクの id>) に「外してよい」と答えた答えの位置 answers[n]。無ければ空"""
    hit = [i for i, x in enumerate(_coord.read_json(_coord.ANSWERS, []) or []) if isinstance(x, dict) and x.get('question_id') == f'drop-{row_id}'
           and any(str(c).startswith('外してよい') for c in x.get('choices') or [])]
    return f'answers[{hit[-1]}]' if hit else ''


def drop_source_errors(source, s):
    """取り下げの出典が本人の発言を指しているか (w-…・answers[n]・URL・本人のチケットの id)。決まりは中央が持つ"""
    import coord_owner_words
    source = (source or '').strip()
    return ledger_central.close_errors('dropped', source, ledger_central.owner_items(s)) or \
        coord_no_drop.source_errors(source, _coord.read_json(_coord.ANSWERS, []) or [], coord_owner_words.read_rows())


def drop_to_owner(s, r, why):
    """直しのタスクを削るときは閉じず、本人に聞くチケットの下書きを作る (窓口が自分の読みで削らない)"""
    child = (r.get('mover') or {}).get('name') or ''
    item_id = f"drop-{r['id']}"
    if not any(t.get('id') == item_id for k in ('todo', 'todo_drafts', TODO_WAITING) for t in s.get(k) or []):
        s.setdefault('todo_drafts', []).append({
            'id': item_id, 'kind': 'question', 'task': r['id'], 'child': child,
            'title': f"作らずに終えてよいか: {str(r.get('what') or '')[:60]}",
            'decide': f"{r.get('from')} の 1 件を、作らずに終えてよいか",
            'why': f"外したい理由 (窓口か担当の読み): {str(why or '')[:300]}\nやめると残る困りごと: <ここに書く>",
            'options': [{'label': '外してよい', 'description': 'この 1 件は作らない・直さない。タスクを閉じる'},
                        {'label': '続ける', 'description': '外さずに進める'}],
            'created_at': _coord.NOW(), 'from_ledger': r['id']})
    r['status'] = '外すかを本人に確認中: ' + str(why or '')[:150]
    r['mover'] = {'kind': 'owner', 'name': item_id, 'at': _coord.NOW()}
    print(f"{r['id']} は、本人がやめると決めていないので閉じず、本人に聞くチケットの下書き {item_id} を作った (todo publish {item_id} で出す)。"
          f"本人が「外してよい」を選んだら ledger done {r['id']} --note … --owner-ok で閉じる")


def requested_rows(s):
    """本人の要求に結ばれたタスク (そのタスクか先祖のタスクが要求のタスク)。取り下げに本人の出典が要るのは、このタスクだけ (決まりは中央も持つ)。
    本人の答えから作った直しのタスク (kind fix) も、本人の言葉が元なので含める"""
    import coord_requests
    linked = {t[7:] for r in coord_requests.load()['rows'] for t in r['tasks'] if t.startswith('ledger:')}
    rows = [r for sec, rs in (s.get('ledger') or {}).items() if isinstance(rs, list) for r in rs if isinstance(r, dict)]
    parent = {str(r.get('id')): str(r.get('parent') or '') for r in rows}
    out = set()
    for r in rows:
        at, seen = str(r.get('id')), set()
        while at and at not in seen:
            if at in linked:
                out.add(str(r.get('id')))
                break
            seen.add(at)
            at = parent.get(at, '')
        if r.get('kind') == 'fix':
            out.add(str(r.get('id')))
    return out


def ledger_drop(a):
    """タスクを取り下げる。本人の発言の出典 (--source) があれば取り下げとして閉じる。
    出典が無いとき: 本人の要求に結ばれていないタスクは、窓口の理由 (--why) で取り下げて閉じる。
    結ばれたタスクは閉じない (修正のタスクは本人に聞くチケットの下書きにする)"""
    source = (getattr(a, 'source', None) or '').strip()
    close_plan(a, 'drop')
    if not source:
        import coord_requests
        coord_requests.push_central()  # 中央も、どのタスクが要求に結ばれているかを今の requests.json で確認する
    with _coord.StateEdit() as s:
        linked = None
        r = ledger_row(s, a.row_id)
        below = coord_common.ledger_descendants(s, r['id'])
        if not source and not ({r['id'], *below} & requested_rows(s)):
            if below and not getattr(a, 'with_children', False):
                refuse_open_children(s, r)
            closing, errors = closing_way(a, s, r)
            if errors:
                _coord.die(f'{a.row_id} を取り下げなかった: ' + ' / '.join(errors))
            if not closing:
                drop_to_owner(s, r, a.why)
                return
            coord_no_drop.log(_coord.DASH, id=str(r['id']), what=r.get('what'), child=(r.get('mover') or {}).get('name'), why=a.why, **closing)
            reason = f"{closing['how']}: {closing['by']}"
            for cid in below:
                c = ledger_row(s, cid)
                csec = next(sec for sec, rows in s['ledger'].items() for x in rows or [] if x is c)
                close_row(s['ledger'], s, csec, c, f'親 {a.row_id} と一緒に取り下げた: {a.why}', 'dropped', reason)
            sec = next(sec for sec, rows in s['ledger'].items() for x in rows or [] if x is r)
            close_row(s['ledger'], s, sec, r, a.why, 'dropped', reason)
            print(f'作業の記録の {a.row_id} を取り下げた (本人の要求に結ばれていないタスクなので、窓口の理由で): {a.why}' + (f' (子もまとめて: {" ".join(below)})' if below else ''))
            return
        if source:
            errs = drop_source_errors(source, s)
            if errs:
                _coord.die(f'{a.row_id} を取り下げなかった: ' + ' / '.join(errs))
            if below and not getattr(a, 'with_children', False):
                refuse_open_children(s, r)
            for cid in below:  # 子・孫もまとめて、同じ出典で取り下げる
                c = ledger_row(s, cid)
                csec = next(sec for sec, rows in s['ledger'].items() for x in rows or [] if x is c)
                close_row(s['ledger'], s, csec, c, f'親 {a.row_id} と一緒に取り下げた: {a.why}', 'dropped', source)
            sec = next(sec for sec, rows in s['ledger'].items() for x in rows or [] if x is r)
            close_row(s['ledger'], s, sec, r, a.why, 'dropped', source)
            linked = next_rows(a, s, sec, r)
            print(f'作業の記録の {a.row_id} を取り下げた (出典 {source}): {a.why}' + (f' (子もまとめて: {" ".join(below)})' if below else ''))
        elif r.get('kind') != 'fix':
            _coord.die(f'{a.row_id} を取り下げなかった (本人の要求に結ばれたタスク): ' + ' / '.join(drop_source_errors('', s)))
        else:
            drop_to_owner(s, r, a.why)
    if linked is not None:
        close_requests(a, linked)


def ledger_history(a):
    rows = ledger_central.history(os.path.dirname(os.path.abspath(_coord.STATE)), a.row_id)
    print(f'{a.row_id} の出来事: {len(rows)} 件')
    for e in rows:
        print(f"  {e['at']} {e['kind']} ({e['actor']}) {e['detail'] or ''}")


def ledger_due(a):
    import sync_notices
    state = _coord.read_json(_coord.STATE, {})
    rows = ledger_due_rows(state, _coord.NOW())
    done = [r for _, r in coord_movers.open_rows(state) if coord_movers.status_says_done(r)]  # 見直しの時刻の前でも、済んだと返した物は全部出す
    rows = [(sec, r) for sec, r in rows if not coord_movers.status_says_done(r)]
    print(f'見直しの時刻が来た作業の記録: {len(rows)} 件' + (f' (ほかに{layers.child_word()}が済んだと返した {len(done)} 件は下)' if done else ''))
    for sec, r in rows:
        held = sync_notices.child_row_waits_on_open_item(state, r, prs=sync_notices.row_pr_states(state, r))  # 答え待ちで担当へ送らないタスク。残りの作業がチケットと別の話なら、窓口が担当へ進めさせる
        print(f"  [{sec}] {r['id']} ({r.get('status')}): {r.get('what')} / 要るもの: {r.get('needs')}"
              + (f" / {layers.child_word()}へは送っていない: 本人のチケット {held} が開いている (残りの作業が別の話なら{layers.child_word()}に進めさせる)" if held else ''))
    close, ask = coord_movers.close_candidate_lines([(r, None) for r in done], state, _coord.read_json(_coord.ANSWERS, []) if done else [])
    for head, lines, how in (('閉じる候補', close, coord_movers.CLOSE_HOW), ('質問への返事を確認する', ask, coord_movers.ASK_HOW)):
        if lines:
            print(f'{head}: {len(lines)} 件。{how}')
            print('\n'.join('  ' + x for x in lines))
    later = coord_decisions.due_later(coord_decisions.read_rows(_coord.DASH), _coord.NOW())
    if later:
        print(f'見直しの時刻が来た「後にする」本人の決定: {len(later)} 件 ({layers.child_word()}へ作る手順を聞くか、本人に時期を聞く)')
        for r in later:
            print(f"  [{r['child']}] {coord_decisions.row_line(r, coord_decisions.coord_how)} / 待つもの: {r['mark'].get('wait')}")


FIX_SECTION_FALLBACK = 'unassigned'


def fix_section():
    cfg = _coord.load_config() or {}
    return cfg.get('fix_section') or (FIX_SECTION_FALLBACK if FIX_SECTION_FALLBACK in _coord.LEDGER_SECTIONS else _coord.LEDGER_SECTIONS[0])


def add_fix_rows(idx, children, item=None):
    """全部を選んだ答えなら、チケットに並んだ直しを 1 件ずつ担当のタスクにして送る。足したタスクの id"""
    answer, found = _coord.answer_and_item(idx)
    item = item or found
    rows = coord_common.fix_rows_for_answer(item, answer, idx, _coord.NOW())
    if not rows:
        if any(coord_common.ALL_CHOICE.search(c) for c in answer.get('choices') or []):
            print(f"全部を選んだ答えだが、チケット {item.get('id')} に直しの箇条書きが無くタスクにできなかった。並びを書いたファイルを coord.py ledger fixes {idx} --file <1 行 1 件> でタスクにする")
        return []
    child = (children or [item.get('child') or item.get('task')])[0]
    with _coord.StateEdit() as s:
        known = {str(r.get('id')) for _, r in coord_movers.open_rows(s)} | {str(r.get('id')) for r in s.get('ledger_done') or []}
        rows = [r for r in rows if r['id'] not in known]
        sec = fix_section()
        for r in rows:
            r['mover'] = {'kind': 'child', 'name': child, 'at': _coord.NOW()}
            r['revisit_at'] = coord_movers.default_revisit(r['mover'], time.time()) or _coord.first_look()
        s.setdefault('ledger', {}).setdefault(sec, []).extend(rows)
    if not rows:
        return []
    print(f"直しを {len(rows)} 件のタスクにして {child} に持たせた ([{sec}] {rows[0]['id']} 〜 {rows[-1]['id']})。削るなら ledger drop、閉じるのは{coord_common.fix_word('fix_check_short', '直ったかを確認')}てから ledger done --verified")
    text = coord_movers.hand_text(rows, child) + (f"\n直しのタスクは 1 件ずつ PR に入れ、{coord_common.fix_word('fix_check', '直ったかを確認')}てから「<タスクの id> 済み: PR {codehost.pr_mark()}<番号> / 確認: <{coord_common.fix_word('fix_evidence', '何で確認したかと結果')}>」で返す。"
                                                  f"入れないタスクは、理由を書いて {runtime.word('ask_kind')} で窓口へ返す (窓口が本人に聞く。黙って落とさない)")
    if child in (_coord.load_config().get('children') or {}) and _coord.deliver(child, None, text, False) == 0:
        ids = {r['id'] for r in rows}
        with _coord.StateEdit() as s:  # 送った時刻を書く (hand_rows_to_child と同じ)。無いと渡した跡の無いタスクに見える
            for _, r in coord_movers.open_rows(s):
                if r.get('id') in ids:
                    r['mover']['handed_at'] = _coord.NOW()
    else:
        print(f"{child} へ届かなかった。ledger hand {' '.join(r['id'] for r in rows)} --to child:{child} で送り直す")
    return [r['id'] for r in rows]


def ledger_fixes(a):
    """答えの修正を手でタスクにする (箇条書きがチケットに無かったとき)。--file は 1 行 1 件"""
    answer, item = _coord.answer_and_item(a.idx)
    if a.file:
        with open(a.file, encoding='utf-8') as f:
            item = {**item, 'fixes': [x.strip() for x in f if x.strip()]}
        answer = {**answer, 'choices': ['全部']}
    child = a.to or item.get('child') or item.get('task')
    if not add_fix_rows(a.idx, [child], item):
        _coord.die('タスクにする直しが無かった')
