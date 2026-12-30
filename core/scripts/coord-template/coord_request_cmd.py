"""本人の要求のコマンド (coord.py request …)。coord.py が読み込み、名前は coord.<名前> でも引ける"""
import sys as _sys
if 'coord' not in _sys.modules:  # 先にこちらが読まれたときは、元 (coord) を読み、元が末尾で読み込む本物をこの名前に置く (読み込みが回らないように)
    _sys.modules.pop(__name__, None)
    import coord  # noqa: F401,E402
import re, time

import coord_cut
import coord as _coord  # 差し替えられる名前 (テストが patch する) は、ここから引く


def request_word(text, rows):
    """--word の値 (w-… か answer:<番号>) を言葉の id に。無ければ止める"""
    import coord_owner_words as ow
    wid = ow.word_id(text) if re.fullmatch(r'answer:\d+', text) else text
    if not any(r['id'] == wid for r in rows):
        _coord.die(f'{text} が本人の言葉の記録に無い (coord.py words collect の後にもう一度)')
    return wid


def request_words(a):
    """--word と --said (原文の一部) から言葉の id。記録にまだ無ければ集め直す"""
    import coord_owner_words as ow
    if a.word or a.said:
        ow.collect()
    rows = ow.read_rows()
    ids = [request_word(w, rows) for w in a.word or []]
    if a.meeting:
        if not a.quote:
            _coord.die('--meeting には --quote "<本人の原文>" が要る')
        import coord_requests
        ids.append(coord_requests.add_meeting_word(a.quote, a.meeting, time.strftime('%Y-%m-%d %H:%M:%S')))
    for said in a.said or []:
        hit = next((r for r in sorted(rows, key=lambda r: str(r.get('at') or ''), reverse=True) if ''.join(said.split()) in ''.join(r['text'].split())), None)
        ids.append(hit['id'] if hit else _coord.die(f'本人の言葉の記録に「{said[:40]}」が無い'))
    return ids


def short_at(text):
    """'YYYY-MM-DD HH:MM:SS' を 'MM-DD HH:MM' に"""
    return str(text or '')[5:].rsplit(':', 1)[0] if str(text or '').count(':') == 2 else str(text or '')[5:]


def request_gaps_print(limit):
    """抜け 7 つの数と内容を出す (窓口の監視が通知する物と同じ)"""
    import coord_requests as cr
    rep = cr.gap_report()
    print(f"抜け ({rep['at']}): " + ' / '.join(f"{cr.GAP_TITLES[k]} {rep['counts'][k]}" for k in cr.GAP_KINDS))
    if cr.told_note(rep):
        print(f"{cr.GAP_TITLES['told']}: {cr.told_note(rep)} (config の told_since = {rep['told_since']})")
    for k in cr.GAP_KINDS:
        rows = rep['gaps'][k]
        if not rows:
            continue
        print(f"\n{cr.GAP_TITLES[k]} {len(rows)} 件 (直し方: {cr.GAP_HOW[k]})")
        for g in rows[:limit]:
            print(f"  {g['key']} {short_at(g.get('at'))} {g.get('what') or ''}")
        if len(rows) > limit:
            print(f'  ほか {len(rows) - limit} 件 (--limit で増やす)')


def request_thread_print(rid):
    """要求 1 件を、出典の言葉 → 要求 → タスク → 結果 の順にたどって出す"""
    import coord_owner_words as ow
    import coord_requests as cr
    row = cr.find(cr.load(), rid) or _coord.die(f'要求 {rid} が無い')
    t = cr.thread(row, _coord.read_json(_coord.STATE, {}), ow.read_rows())
    print(f"{t['id']} [{t['kind']}・{t['state']}] {t['what']}" + (f" (待っている理由: {t['wait']})" if t['wait'] else ''))
    whole = {w['id']: w for w in ow.read_rows() if w['id'] in row['words']}
    for w in t['words']:
        print(f"  出典 {w['id']} {short_at(w['at'])} " + '「' + (ow.full_text(whole[w['id']]) if w['id'] in whole else w['text']) + '」')
    for x in t['tasks']:
        mark = '開' if x['open'] else ('閉' if x['open'] is False else '-')
        print(f"  タスク [{mark}] {x['task']} ({x['kind']}) {x['what']} {x['closed']}".rstrip())
    for u in row.get('unlinked') or []:
        dest = u.get('to') or u.get('no_request') or u.get('none') or ''
        back = f" → {u['relinked']['at']} に付け直した" if isinstance(u.get('relinked'), dict) else ''
        print(f"  外した {u.get('ref')} {short_at(u.get('at'))} {u.get('by')}: {u.get('why')}" + (f' (送信先: {dest})' if dest else '') + back)
    import coord_waits
    for w in row.get('waits') or []:
        if isinstance(w, dict) and w.get('id'):
            print(f"  待つもの {coord_waits.describe(w)}")
    r = t['result']
    if r:
        print(f"  結果 {r.get('kind') or '(分からない)'} / 証拠 {' '.join(r.get('evidence') or []) or '無し'} / "
              f"伝わった {r.get('told_at') or 'まだ'}{' (' + r['told_in'] + ')' if r.get('told_in') else ''}"
              f"{' / 見た ' + r['seen_at'] if r.get('seen_at') else ''}" + (f"\n  結果の文: {r['text']}" if r.get('text') else ''))


NEXT_USAGE = 'request next r-… --turn owner|worker|other|none --next "<次の手 (誰が何をすれば進むか)>" [--by <担当>]'


def request_cmd(a):
    """本人の言葉を要求として残す。start 始める / new 新しい要求 / add 続き / none 応える物が無い / done・hold・stop 閉じる / list・todo 見る /
    gaps 抜け / thread 要求 1 件の糸 / unlink 誤ったつながりを外す / reason 要求が元でないタスクの理由 / wait 開いたタスクが無いまま待つ理由 / result 結果の文 /
    next 誰の番か (owner あなた・worker 担当・other ほか・none 誰も) と次の手"""
    import coord_owner_words as ow
    import coord_requests as cr
    if a.sub == 'gaps':
        request_gaps_print(a.limit)
        return
    if a.sub == 'thread':
        request_thread_print(a.id or _coord.die('request thread r-…'))
        return
    if a.sub == 'reason':
        tasks = list(a.task or [])
        if not tasks or not a.why:
            _coord.die('request reason --task <タスク> --why "<本人の言葉が元でない理由>"')
        bad = [e for e in map(cr.task_error, tasks) if e]
        if bad:
            _coord.die(' / '.join(bad))
        with cr.Edit() as data:
            data['no_request'].update({t: a.why for t in tasks})
        print(f"{' '.join(tasks)} を、要求が元でないタスクにした: {a.why}")
        return
    if a.sub == 'unlink':
        import coord_unlink
        refs = list(a.task or []) + list(a.word or [])
        if not a.id or len(refs) != 1:
            _coord.die('request unlink r-… (--task <タスク> か --word w-… を 1 つ) --why "<理由>" (--to r-… / --no-request "<理由>" / --none "<理由>") [--by <外した人>]')
        with cr.Edit() as data:
            row = cr.find(data, a.id) or _coord.die(f'要求 {a.id} が無い')
            try:
                print(coord_unlink.unlink(data, row, refs[0], a.why, a.by or '窓口', a.to, a.no_request, a.none))
            except ValueError as e:
                _coord.die(str(e))
        return
    if a.sub == 'next':
        if not a.id or not a.turn or not a.next:
            _coord.die(NEXT_USAGE)
        with cr.Edit() as data:
            row = cr.find(data, a.id) or _coord.die(f'要求 {a.id} が無い')
            if row['state'] != 'open':
                _coord.die(f'{a.id} は閉じている ({row["state"]})。誰の番かは開いた要求だけに書く')
            cr.set_turn(row, a.turn, a.next, a.by or '')
        print(f"{a.id} は{cr.TURN_TITLES[a.turn]}: {a.next}")
        return
    if a.sub in ('wait', 'result'):
        text = a.why if a.sub == 'wait' else a.text
        if not a.id or not text:
            _coord.die('request wait r-… --why "<開いたタスクが無いまま待っている理由>"' if a.sub == 'wait' else 'request result r-… --text "<何が出来たかの 1〜2 文>"')
        with cr.Edit() as data:
            row = cr.find(data, a.id) or _coord.die(f'要求 {a.id} が無い')
            if a.sub == 'wait':
                row['wait'], row['touched_at'] = text, time.strftime('%Y-%m-%d %H:%M:%S')
            elif row['state'] not in cr.CLOSED_STATES:
                _coord.die(f'{a.id} はまだ開いている。結果の文は閉じてから書く')
            else:
                # 種類・証拠・伝わった時刻はプログラムが埋める。ここで書くのは文だけ
                row['result'] = {**(row.get('result') or {}), 'text': ' '.join(text.split())[:400]}
        print(f'{a.id} の{"待っている理由" if a.sub == "wait" else "結果の文"}を書いた')
        return
    if a.sub == 'start':
        with cr.Edit() as data:
            data['since'] = data['since'] or time.strftime('%Y-%m-%d %H:%M:%S')
        print(f"{data['since']} からの本人の言葉を、要求として残す")
        return
    if a.sub == 'stalled':
        d = _coord.read_json(cr.STALLED_FILE, {})
        print(f"最後の通知 ({d.get('at', 'まだ無い')})\n" + '\n'.join(cr.still_open(d.get('lines') or [], cr.load())))
        return
    if a.sub in ('list', 'todo'):
        data = cr.load()
        if a.sub == 'todo':
            left = cr.unsorted(data, ow.read_rows(), _coord.read_json(ow.TRACE, {}), time.time())
            print(f'要求に付いていない本人の言葉 {len(left)} 件')
            for w in left[:a.limit]:
                said, when = coord_cut.cut(w['text'], 100, coord_cut.word_how(w['id'])), w['at'][slice(5, 16)]
                print(f"  {w['id']} {when} [{w.get('place') or ''}] 「{said}」")
            if left:
                print('付ける: request new --what "<一言>" --kind 依頼|質問 --word w-… [--task …] / request add r-… --word w-… / request none --word w-… --why "<理由>"')
            return
        rows = [r for r in data['rows'] if r['state'] in ('open', 'hold')]
        print(f"開いた要求 {sum(r['state'] == 'open' for r in rows)} 件・本人が保留 {sum(r['state'] == 'hold' for r in rows)} 件 (済み・止めた {len(data['rows']) - len(rows)} 件)")
        for r in rows[:a.limit]:
            print(f"  {r['id']} [{r['kind']}{'・保留' if r['state'] == 'hold' else ''}] {r['what']}  / {' '.join(r['tasks']) or 'タスク無し'}")
        return
    ids, tasks = request_words(a), list(a.task or [])
    bad = [e for e in map(cr.task_error, tasks) if e]
    if bad:
        _coord.die(' / '.join(bad))
    with cr.Edit() as data:
        if a.sub == 'new':
            if not a.what or not a.kind or not ids or not a.turn or not a.next:
                _coord.die('request new --what "<一言>" --kind 依頼|質問 --word w-… (か --said "<原文の一部>") '
                           '--turn owner|worker|other|none --next "<次の手 (誰が何をすれば進むか)>" [--by <担当>] [--task …]')
            row = cr.new(data, a.what, a.kind, ids, tasks)
            cr.set_turn(row, a.turn, a.next, a.by or '')
            print(f"要求 {row['id']} を足した: {a.what} ({cr.TURN_TITLES[a.turn]}: {a.next})")
            return
        if a.sub == 'none':
            if not ids or not a.why:
                _coord.die('request none --word w-… --why "<応える物が無い理由>"')
            data['none'].update({i: a.why for i in ids})
            print(f'{len(ids)} 件を「応える物が無い」にした')
            return
        row = cr.find(data, a.id) or _coord.die(f'要求 {a.id} が無い')
        if a.sub == 'add':
            if not ids and not tasks:
                _coord.die('request add r-… に --word か --said か --task を付ける')
            cr.link(data, row, ids, tasks, relink_by=a.by or '窓口')
            if a.turn and a.next and row['state'] == 'open':
                cr.set_turn(row, a.turn, a.next, a.by or '')
            elif row['state'] == 'open':
                print(f"{row['id']} に言葉かタスクを足したので、誰の番かと次の手を見直す: {NEXT_USAGE.replace('r-…', row['id'])}")
        elif a.sub == 'done':
            error = cr.finish_error(row, a.evidence, _coord.read_json(_coord.STATE, {}), cr.pr_fact, ow.read_rows())
            if error:
                _coord.die(f'済みにしなかった: {error}')
            import coord_op_guard
            note = coord_op_guard.quiet_note(row['id'])  # 直した後の様子で通した回だけ
            row['state'], row['closed'] = 'done', {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'by': a.evidence + (f' / {note}' if note else '')}
        else:
            if not cr.owner_said(a.owner_said):
                _coord.die('--owner-said に、本人が保留・止めると言った原文をそのまま書く (発言の記録に無い文では変えない)')
            row['state'] = 'hold' if a.sub == 'hold' else 'stopped'
            row['closed'] = {'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'by': '本人' + f'「{a.owner_said}」'}
        if a.sub in ('done', 'hold', 'stop'):
            fill_closed(row)
        print(f"{row['id']} {row['what']}: {row['state']}")
        res = row.get('result') or {}
        if row['state'] in cr.CLOSED_STATES and not res.get('evidence'):
            print(f"{row['id']} の結果に証拠が無い (抜けに数える。request thread {row['id']} で見る)")


def fill_closed(row):
    """閉じた要求の結果の種類・証拠・伝わった時刻を、記録からすぐ埋める (埋まらなくても閉じるのは止めない。抜けとして数える)"""
    import coord_owner_words as ow
    import coord_requests as cr
    try:
        pairs = cr.chat_pairs()
    except Exception:  # noqa: BLE001
        pairs = []
    cr.fill_results({'rows': [row]}, _coord.read_json(_coord.STATE, {}), _coord.read_json(_coord.ANSWERS, []), ow.read_rows(), cr.pr_fact, pairs)


def tie_request(a, task):
    """ledger add・todo add・child add の --request / --no-request を要求に書く。どちらも無ければ 1 行出す (止めない)"""
    import coord_requests as cr
    rid, why = getattr(a, 'request', None), getattr(a, 'no_request', None)
    if not rid and not why:
        if cr.load()['since'] and not cr.by_task(cr.load(), task):
            print(f'{task} に本人の要求が付いていない。元の言葉があれば coord.py request add r-… --task {task}')
        return
    with cr.Edit() as data:
        if why:
            data['no_request'][task] = why
            return
        row = cr.find(data, rid)
        if row:
            cr.link(data, row, (), [task])
    print(f'{task} を要求 {rid} に付けた' if row else f'要求 {rid} が無いので {task} を付けなかった (coord.py request list で見る)')
