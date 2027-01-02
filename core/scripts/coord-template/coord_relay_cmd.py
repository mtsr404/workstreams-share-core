"""担当へ送る・本人の答えを渡すコマンド (coord.py send / relay …)。coord.py が読み込み、名前は coord.<名前> でも引ける"""
import sys as _sys
if 'coord' not in _sys.modules:  # 先にこちらが読まれたときは、元 (coord) を読み、元が末尾で読み込む本物をこの名前に置く (読み込みが回らないように)
    _sys.modules.pop(__name__, None)
    import coord  # noqa: F401,E402
import contextlib, io, json, os, re, sys, time
import coord_common
import layers
import runtime
import coord_ask_gates
import coord_checkpoints
import coord_decisions
import coord_events
import coord_flow
import coord_movers
import coord_wake
from coord_common import (AUTO_HEAD, COORD_HEAD, LIVE, TODO_WAITING, auto_relay_child, auto_relay_note, file_lock, owner_words_text, pending_rules_for, relay_text,
                          secret_errors, with_coord_header, with_pending_rules, write_json_atomic)

import coord as _coord  # 差し替えられる名前 (テストが patch する) は、ここから引く


EVENT_BODY_MAX = 500  # 送った記録 (coord_send) に残す文の長さ


def remember_sent(child, body):
    """窓口が送った文は担当の会話に「利用者の発言」として残る。sync_live.py が本人の直接の書き込み (DIRECT) と取り違えないよう記録する"""
    path = os.path.join(_coord.DASH, 'sent-by-coord.json')
    sent = _coord.read_json(path, {})
    sent[child] = (sent.get(child, []) + [' '.join(body.split())[:200]])[-50:]
    write_json_atomic(path, sent)


def chat_send(cfg, sid, body, queue=True):
    """担当のセッションの会話へ送る (実行環境のインターフェース send_to_session)。終わりの値を返す (0 なら届いた)。
    既定は待ち: 担当が作業中なら手が空いたときに届く。割り込み (queue=False) は担当の今の作業を途中で断ち切る
    (断ち切られた処理を、担当も窓口も本人が断ったと読み違えることがある。断ち切られ方はエージェントによる)。
    割り込むのは、安全・外部への書き込み・今起きている事故で今の作業を止めさせるときだけ (send --interrupt / broadcast --urgent)。
    時間切れも届かなかったとして数える (数えないと送り直しの上限が効かない)"""
    code, out = runtime.send_to_session(cfg, sid, body, queue=queue, tmp_dir=_coord.DASH)
    print(out)
    return code


def hold_if_gone(cfg, child, sid, raw):
    """担当のセッションがどこにも開いていなければ、送らずに預かって案内を出し True。開いているか、確認できなければ False。
    worktree やセッションを閉じた担当へも、実行環境の送りと返事は「送れた」と返すことがあるので、送る前に見る"""
    keys = coord_common.read_open_session_keys(cfg)
    if keys is None:
        # 言い方は実行環境の言葉: worktree_list_failed (worktree の一覧を読むコマンドが読めなかった言い方)・session_place (担当のセッションの居場所の呼び名)
        print(f"注意: {runtime.word('worktree_list_failed')}、{child} の{runtime.word('session_place')}が開いているかを確認せずに送る")
        return False
    if not coord_common.session_gone(sid, keys):
        return False
    coord_common.hold_for_busy_child(child, raw, {}, force=True)
    coord_events.add('coord_send_gone', child=child, body=str(raw)[:EVENT_BODY_MAX])
    print(f'{child} のセッションが {runtime.name()} の一覧に載っていない (起動し直しの直後か、worktree かセッションを閉じた)。送らずに送信キュー (dashboard/child-outbox/{child}.jsonl) に足した。\n'
          f'  起動し直しの直後なら、一覧に戻った次の回に監視が届けるので、することは無い。\n'
          f'  閉じた担当なら `coord.py child archive {child}` で登録から外し、送信キューの文を引き継ぐ担当へ送る。作り直すなら config.json のセッションを新しいものに替える (替えると監視が送信キューを届ける)')
    return True


def with_reply_hint(body, cfg):
    """頭書きの次の行に、担当が窓口へ返すコマンド (実行環境の reply_to_coord) を足す。
    担当のセッションに打ち込む文には返す宛先の id が無く、担当が返し方を探して迷った (閉じた担当の振り返り)。
    窓口の run が分からない・実行環境がコマンドを持たない・もう書いてある・頭書きで始まらないときは足さない"""
    run = str((cfg or {}).get('run_id') or '').strip()
    how = runtime.cmd('reply_to_coord', run=run) if run else ''
    if not how or how.startswith('<') or how in body:
        return body
    text = body.lstrip()
    if not text.startswith((COORD_HEAD, AUTO_HEAD)):
        return body
    head, _, rest = text.partition('\n')
    lead = body[:len(body) - len(text)]
    return f'{lead}{head}\n{reply_line(how)}' + (f'\n{rest}' if rest else '')


def reply_line(how):
    """担当への連絡の頭書きの次に足す 1 行。送り方の意味は取り決めの 2 だけに書き、ここはそれと同じことを短く言う"""
    report = layers.skill_path('scripts', 'coord-report')
    return (f'返事の送り方 (取り決めの 2): 窓口に頼むことがあるときだけ {how} で送り、本文に「窓口に頼むこと: <窓口にしてほしいこと>」の 1 行を書く。'
            f"{runtime.word('status_kind')} でも窓口は読む。答えが要るときは {runtime.word('ask_kind')}。"
            f'済み・進捗だけなら送らず {report} "<何をした・次に何をする>" で残す')


def working_now(cfg, child, sid):
    """担当が今作業中か。監視の記録 (live.json) は最大 1 分前のもので、始めたばかりの作業を手が空いていると読むので、実行環境に今の状態を聞く"""
    if (_coord.read_json(LIVE, {}).get('children', {}).get(child) or {}).get('working'):
        return True
    try:
        return (runtime.session_states(cfg).get(sid) or {}).get('state') in ('working', 'blocked', 'waiting')
    except Exception as e:  # noqa: BLE001  聞けなければ記録のとおりに送る (答えは落とさない)
        print(f'担当の今の状態を読めなかった: {e!r}'[:200])
        return False


def deliver_answer_now(cfg, child, sid, raw):
    """作業中の担当へ、本人の答えを送信キューに入れずに今送る (今のツールの呼び出しが終わった所で読まれる)。届けば True。
    送信キューに残っている前の連絡は、同じ 1 通に古い順で入れる (答えだけが先に届き、前の連絡が答えを言い直したように読まれないように)。
    担当の手が空いている・実行環境がこの送り方を持たない・届かなかったときは False (呼ぶ側がふつうの送りで届ける)"""
    if not working_now(cfg, child, sid):
        return False
    held = coord_movers.fresh_outbox(child, _coord.read_json(_coord.STATE, {}))
    text = coord_common.outbox_body(held + [{'at': _coord.NOW(), 'text': raw}]) if held else raw
    rules = pending_rules_for(_coord.read_json(_coord.STATE, {}), child)
    body = with_reply_hint(with_coord_header(with_pending_rules(rules, text)), cfg)
    subject = next((ln.strip() for ln in str(raw).splitlines() if ln.strip()), '')[:60]
    code, out = runtime.send_between_steps(cfg, sid, body, subject=subject, sender=coord_flow.coordinator_handle(cfg.get('run_id')), tmp_dir=_coord.DASH)
    if code != 0:
        print(f'作業の途中で読ませる送りができなかったので、ふつうの送りで届ける: {str(out)[:200]}')
        with open(os.path.join(_coord.DASH, 'answer-now-failed.jsonl'), 'a', encoding='utf-8') as f:  # 画面の出力は呼んだ側が捨てるので、理由を残す
            f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': child, 'code': code, 'why': str(out)[:500]}, ensure_ascii=False) + '\n')
        return False
    print(out)
    coord_common.mark_just_sent(child)
    coord_common.drop_outbox(child, held)  # 送れてから消す (送る途中で止まっても行は残る)
    if held:
        coord_common.record_outbox_wait(child, held, 'between_steps')
    coord_events.add('coord_send', child=child, body=str(raw)[:EVENT_BODY_MAX], auto=True if os.environ.get('COORD_AUTO_SEND') else None, between_steps=True)
    _coord.remember_sent(child, body)
    if rules:
        mark_rules_delivered(child, rules)
    return True


FROM_CHILD = 'COORD_FROM_CHILD'  # 担当がほかの担当へ送る文 (coord-report to) の、送った担当の名前


def from_child():
    """担当がほかの担当へ送る文なら、出来事に足す欄。窓口の返事に数えない (auto) で、誰が送ったかを残す"""
    name = os.environ.get(FROM_CHILD)
    return {'auto': True, 'via': f'担当 {name}'} if name else {}


FLUSHING = 'COORD_OUTBOX_FLUSH'  # 監視が送信キューの連絡を渡している送り。もう一度送信キューに入れない


REPEAT_WINDOW_S = 86400
_DAY_AND_MINUTE = slice(5, 16)  # 記録の時刻のうち、月と日から分まで
REPEAT_MIN_CHARS = 40  # これより短い文 (「続けてください」など) は、同じでも新しい連絡として送る


def repeat_note(child, text, rows=None, waiting=None, now_s=None):
    """同じ文を担当 child へ 1 日のうちに送ってあれば、2 回作業しないように添える文。無ければ空。
    まだ送信キューにある文は、まとめるときに 1 つになる (coord_common.without_repeats) ので数えない"""
    key, now_s = coord_common.same_text_key(text), time.time() if now_s is None else now_s
    waiting = coord_common.peek_outbox(child) if waiting is None else waiting
    if len(key) < REPEAT_MIN_CHARS or key in (coord_common.same_text_key(r.get('text')) for r in waiting):
        return ''
    for r in reversed(list(coord_events.load().values() if rows is None else rows)):
        if r.get('kind') != 'coord_send' or r.get('child') != child or now_s - (coord_common.item_time_s(r, 'at') or 0) > REPEAT_WINDOW_S:
            continue
        body = str(r.get('body') or '')
        sent = coord_common.same_text_key(body)
        if len(sent) >= REPEAT_MIN_CHARS and (key == sent or len(body) >= EVENT_BODY_MAX and key.startswith(sent)):
            return f"(この文は {str(r.get('at'))[_DAY_AND_MINUTE]} に送った物と同じです。前の文が届いていて、もう始めた作業があれば、やり直さずに続けてください)"
    return ''


def answers_waiting_child(re_ids, child, rows=None, find=None):
    """re_ids に、担当 child が窓口へ出した質問が入っているか。返事は送信キューに入れない (質問の後も作業を続ける担当は、
    返事が届くまで古い前提で進めるので、止まっているかは見ない)。
    受付の記録は質問が届いてから最大で数十秒遅れる。それより早い返事は、inbox の質問の送り手で見分ける"""
    if not re_ids:
        return False
    rows = coord_events.load().values() if rows is None else rows
    owners = {r.get('msg_id'): r.get('child') for r in rows if r.get('kind') == 'child_ask'}
    if child in (owners.get(i) for i in re_ids):
        return True
    mine = runtime.session_handle(str(_coord.load_config()['children'].get(child) or ''))
    for i in (i for i in re_ids if i not in owners):
        m = (find or runtime.inbox_message)(i) or {}
        if m.get('type') == 'question' and m.get('from_handle') == mine:
            return True
    return False


def deliver(child, file, text, interrupt=False, owner_answer=False, soon=False):
    """担当へ送る。owner_answer は本人の答え・コメントを渡す文: 担当が作業中でも、手が空くのを待たせずに送る (deliver_answer_now)。
    soon はほかの待たせない連絡 (担当の質問への返事・窓口が --now を付けた連絡・入れるのを止めた PR の連絡) で、同じ送り方をする"""
    cfg = _coord.load_config()
    sid = cfg['children'].get(child)
    if not sid:
        _coord.die(f'{layers.child_word()} {child} が config.json にない。いる{layers.child_word()}: {", ".join(cfg["children"])}')
    raw = open(file, encoding='utf-8').read() if file else text
    if not str(raw or '').strip():
        _coord.die(f'{child} へ送る本文が空なので送らなかった。--text か、内容のあるファイルを --file に書く')
    if _coord.hold_if_gone(cfg, child, sid, raw):
        return 4
    now = (owner_answer or soon) and not interrupt
    if now and deliver_answer_now(cfg, child, sid, raw):
        return 0
    live, until_idle = _coord.read_json(LIVE, {}).get('children', {}), runtime.hold_until_idle(cfg, sid)
    # 待たせない連絡がここへ来るのは、担当の手が空いているか、途中で読ませる送りが断られたとき。手が空いていれば、送った直後でも送る
    waits = not interrupt and not (until_idle and (os.environ.get(FLUSHING) or now and not (live.get(child) or {}).get('working')))
    if waits and coord_common.hold_for_busy_child(child, raw, live, until_idle=until_idle, soon=now):
        coord_events.add('coord_send', child=child, body=str(raw)[:EVENT_BODY_MAX], held=True, **from_child())
        why = '作業中か、今送った連絡を始めた所なので、' if until_idle else '作業中で、もう 1 通積んである。'
        print(f'{child} は{why}送信キュー (dashboard/child-outbox/) に足した。作業が終わったら届く (監視が 1 通にまとめる)')
        if until_idle and not os.environ.get('COORD_AUTO_SEND') and not os.environ.get(FROM_CHILD):
            print(f'  前の指示を変える連絡なら待たせない: coord.py send {child} --now --text "<1 行>" で、待っている連絡と一緒に今の操作の後に届く')
        return 0
    if os.environ.get(FROM_CHILD):  # ほかの担当からの連絡。窓口の頭書き・返し方・決まりを付けると、窓口の指示に見える
        rules, body = [], str(raw)
    else:
        rules = pending_rules_for(_coord.read_json(_coord.STATE, {}), child)
        body = with_reply_hint(with_coord_header(with_pending_rules(rules, raw)), cfg)
    # 監視・ダッシュボードが始めた送りには auto の記録を付ける (窓口の返事と見分ける。処理待ちの片付けは窓口の返事だけで数える)
    coord_events.add('coord_send', child=child, body=str(raw)[:EVENT_BODY_MAX], **{'auto': True if os.environ.get('COORD_AUTO_SEND') else None, **from_child()})
    code = _coord.chat_send(cfg, sid, body, queue=not interrupt)
    if code == 0 and not interrupt:
        coord_common.note_queued(child, _coord.read_json(LIVE, {}).get('children', {}))
    if code == 0:
        coord_common.mark_just_sent(child)
        _coord.remember_sent(child, body)
        if rules:
            mark_rules_delivered(child, rules)
    return code


def leave_note(child, text):
    """返事も作業も要らない連絡を、担当 child への次の連絡に添える (担当を起こさない。coord_common.set_note)"""
    if child not in ((_coord.load_config() or {}).get('children') or {}):
        _coord.die(f'{layers.child_word()} {child} が config.json にない')
    sender, now = os.environ.get(FROM_CHILD) or '窓口', _coord.NOW()
    with _coord.StateEdit() as s:
        coord_common.set_note(s, child, f'later:{sender}:{time.time_ns()}', text.strip(), now)
    coord_events.add('coord_send', child=child, body=text[:500], later=True, **{'auto': True, **from_child()})
    print(f'{child} への次の連絡に添える。今は起こさない (手が空いたままなら、次の連絡があるまで読まれない)')


ASKER_GONE = 5  # reply_to_child の、質問を送ったセッションが終わっていて返事の宛先が無いときの値


def reply_to_child(reply_to, text):
    """担当が窓口へ送った質問への返事 (inbox の reply)。届けば 0、送り手がもういなければ ASKER_GONE、ほかの失敗は 1 (二重に届きうるので送り直さない)"""
    cfg = _coord.load_config()
    ok, detail = runtime.reply(cfg, reply_to, text)
    print(detail)
    return 0 if ok else ASKER_GONE if re.search(runtime.pattern('asker_gone'), str(detail)) else 1


def mark_rules_delivered(child, rules):
    with _coord.StateEdit() as s:
        coord_common.mark_rules(s, child, rules)


def broadcast_targets(state, live, config):
    # 動いている担当全部。監査役は決まりを書く側なので送らない
    return [c['key'] for c in state.get('children', []) if c.get('phase') != 'done' and c['key'] in config.get('children', {}) and c['key'] != config.get('auditor')], \
        {k for k, v in live.items() if v.get('working')}


def list_rules(state):
    """配り終えていない決まりの一覧の文 (id・配った時刻・まだ添えていない担当・頭の 1 行)"""
    out = []
    for r in state.get('pending_rules') or []:
        if r.get('note'):
            continue
        left = [c for c in r.get('targets') or [] if c not in (r.get('delivered') or [])]
        head = next((ln.strip() for ln in str(r.get('text') or '').splitlines() if ln.strip()), '')
        out.append(f"{r.get('id')}  {r.get('at')}  まだ {len(left)} 人 / {len(r.get('targets') or [])} 人{' (' + ', '.join(left) + ')' if left else ''}\n  {head[:100]}")
    return '\n'.join(out) or '配り終えていない決まりは無い'


def withdraw_rule(state, rule_id, why, now):
    """決まりを取り下げ、理由と時刻を付けて rules_done へ移す (宛先と届いた担当はそのまま残す)。返す: 移した決まり。無ければ None"""
    rules = state.get('pending_rules') or []
    hit = next((r for r in rules if r.get('id') == rule_id), None)
    if hit:
        state['pending_rules'] = [r for r in rules if r is not hit]
        state.setdefault('rules_done', []).append({**hit, 'closed_at': now, 'withdrawn': why})
    return hit


def withdraw(rule_id, why):
    if not why:
        _coord.die('--withdraw には、取り下げる理由を --why に書く')
    with _coord.StateEdit() as s:
        hit = withdraw_rule(s, rule_id, why, _coord.NOW())
        listed = list_rules(s)
    if not hit:
        _coord.die(f'{rule_id} は配り終えていない決まりに無い (全員に届いて片付いた物は取り下げられない)。今ある物:\n{listed}')
    got = hit.get('delivered') or []
    print(f"{rule_id} を取り下げた。まだ添えていなかった {len([c for c in hit.get('targets') or [] if c not in got])} 人には届かない")
    if got:
        print(f"もう届いた {len(got)} 人 ({', '.join(got)}) は、取り下げを知らない。守られると困る決まりなら、訂正を broadcast --to で配る")


def broadcast(a):
    if getattr(a, 'list', False):
        print(list_rules(_coord.read_json(_coord.STATE, {})))
        return
    if getattr(a, 'withdraw', None):
        withdraw(a.withdraw, (getattr(a, 'why', None) or '').strip())
        return
    text = a.text if a.text is not None else open(a.file, encoding='utf-8').read()
    errors = secret_errors(text)
    if errors:
        _coord.die('送らなかった: ' + ' / '.join(errors))
    cfg = _coord.load_config()
    targets, working = broadcast_targets(_coord.read_json(_coord.STATE, {}), _coord.read_json(LIVE, {}).get('children', {}), cfg)
    if getattr(a, 'area', None):
        areas = cfg.get('child_areas') or {}
        targets = [c for c in targets if set(coord_checkpoints.item_areas(areas.get(c))) & set(a.area)]
        if not targets:
            _coord.die(f"--area {' '.join(a.area)} に当たる{layers.child_word()}がいない (config の child_areas: {areas})")
    if getattr(a, 'to', None):
        unknown = [c for c in a.to if c not in targets]
        if unknown:
            _coord.die(f"--to の {', '.join(unknown)} は送り先にいない (閉じた{layers.child_word()}と監査役は除く)。いる{layers.child_word()}: {', '.join(targets)}")
        targets = list(a.to)
    urgent = (getattr(a, 'urgent', None) or '').strip()
    with _coord.StateEdit() as s:
        rules = s.setdefault('pending_rules', [])
        rules.append({'id': f'rule-{time.strftime("%m%d-%H%M%S")}-{len(rules)}', 'text': text, 'at': _coord.NOW(), 'targets': targets, 'delivered': [],
                      **({'urgent': urgent} if urgent else {})})
    if not urgent:
        # 決まりは窓口が次にその担当へ送る文 (send・relay・自動で渡す答え) の先頭に添える。2 時間添えられなければ sync_live がまとめて送る
        print(f"次の連絡に添える: {len(targets)} 人 ({', '.join(targets)})。急ぎ (安全・公開中のサービスや外部への書き込み・今起きている事故) だけ --urgent で今すぐ送る")
        return
    sent, failed = [], []
    for child in (c for c in targets if c in working):
        (sent if _coord.deliver(child, None, '決まりが増えました。', interrupt=True) == 0 else failed).append(child)
    waiting = [c for c in targets if c not in working]
    print(f"すぐ届けた: {len(sent)} 人 ({', '.join(sent)})\n次の連絡に添える (待機中): {len(waiting)} 人 ({', '.join(waiting)})" + (f"\n届かなかった (次の連絡に添える): {', '.join(failed)}" if failed else ''))


# 差し込む文の「ここから」「ここまで」の組で、間が空の行だけのもの
EMPTY_SECTION = re.compile(r'^[^\n]*ここから[^\n]*\n(?:[ \t　]*\n)*[-=*#>\s「『(（【]*ここまで[-=*\s」』)）】。]*$', re.M)


def send(a):
    text = a.text if a.text is not None else open(a.file, encoding='utf-8').read()
    # 読むのは 1 回だけ。--file /dev/stdin は 2 回目に空になる。この後は読んだ文を使う
    text = coord_common.sendable(text)
    a.file, a.text = None, text
    if not text.strip():
        _coord.die('送る本文が空なので送らなかった。--text か、内容のあるファイルを --file に書く (標準入力から渡すなら、本文が届いているかを確認する)')
    if EMPTY_SECTION.search(text):
        _coord.die('本文の「ここから…」と「ここまで」の間が空なので送らなかった。間に入れるはずの文 (変数・ファイル) が空になっていないかを確認する')
    coord_note = text  # 窓口の補足 (本人の言葉と組み立てる前)
    added = getattr(a, 'added', None) or ''
    if added and not a.owner_words:
        _coord.die('--added (窓口が足した作業とその理由) は --owner-words と一緒に使う。本人の言葉を渡さない文なら本文に書く')
    if a.owner_words:
        text = owner_words_text(a.owner_words, text, added)
        a.text = text
    errors = secret_errors(text)
    if errors:
        _coord.die('送らなかった: ' + ' / '.join(errors))
    # 本人の答えを send で渡すとき (relay と同じく、渡した時刻 relayed_at を付ける)
    indexes = list(dict.fromkeys(getattr(a, 'answer', None) or []))
    titles = answer_titles(indexes) if indexes else {}
    if indexes:
        a.text += ''.join(coord_decisions.relay_footer(i, a.child) for i in indexes)
    area_errors = coord_common.send_area_errors(coord_note, a.child, (_coord.load_config() or {}).get('child_areas'),
                                                getattr(a, 'area', None), (getattr(a, 'off_area', None) or '').strip())
    # 本人の答えを渡す文と、監視の自動の送り (送信キューの中継・期限の通知) は確認しない。自動の送りは新しい振りでなく、
    # 届いた連絡の受け渡し。確認すると止まって送信キューへ戻るのを毎回くり返し、担当へ届かなくなる
    if area_errors and not indexes and not os.environ.get('COORD_AUTO_SEND'):
        _coord.die('送らなかった:\n  ' + '\n  '.join(area_errors))
    permit_errors = coord_common.relay_text_errors(coord_note, bool(indexes) or bool(a.owner_words))
    if permit_errors:
        coord_common.noted(permit_errors, 'block')
        _coord.die('送らなかった:\n  ' + '\n  '.join(permit_errors))
    if a.owner_words:
        _coord.check_note_or_die(a.owner_words + answered_item_context(indexes), coord_note, added, a.child, 'send', getattr(a, 'note_checked', None))
    re_ids = re_ids_of(a)
    if re_ids and not indexes:  # 本人の答えを渡す文は止めない
        import coord_route
        early = coord_route.early_touch(ids=re_ids)
        if early:
            _coord.die('送らなかった: ' + early)
    interrupt = (getattr(a, 'interrupt', None) or '').strip()
    if getattr(a, 'later', False):
        if interrupt or indexes or a.owner_words or re_ids or getattr(a, 'now', False):
            _coord.die('--later は、相手に返事も作業も求めない連絡だけに使う。本人の言葉・答え・質問への返事・急ぐ連絡は、付けずに送る')
        leave_note(a.child, coord_note)
        sys.exit(0)
    if interrupt:
        coord_events.add('coord_interrupt', child=a.child, reason=interrupt[:200])
    # 送り先の決まり: 新しい依頼 (本人の答えの受け渡しと監視の自動の送りを除く) を作業中の担当に積むときに注意する。止めない
    if not indexes and not os.environ.get('COORD_AUTO_SEND'):
        try:
            import coord_route_rule
            st = _coord.read_json(_coord.STATE, {})
            hit = coord_route_rule.check(a.child, st, _coord.read_json(_coord.ANSWERS, []), coord_decisions.read_rows(_coord.DASH),
                                         (_coord.read_json(LIVE, {}) or {}).get('children', {}), coord_common.peek_outbox(a.child),
                                         coord_common.marks_by_item(_coord.read_json(coord_common.PRIORITY, {}), st))
            if hit:
                print(coord_route_rule.warning_text(a.child, hit))
                coord_route_rule.record(_coord.DASH, a.child, hit)
        except Exception as e:  # noqa: BLE001  決まりの注意が出せなくても送りは止めない
            print(f'送り先の決まりを見られなかった ({type(e).__name__}: {str(e)[:80]})')
    # ほかの担当からの連絡は、待たせてよい (頭書きも窓口のものではない)
    soon = not os.environ.get(FROM_CHILD) and (getattr(a, 'now', False) or answers_waiting_child(re_ids, a.child) or coord_ask_gates.about_held_pr(coord_note, a.child))
    again = '' if os.environ.get('COORD_AUTO_SEND') or os.environ.get(FROM_CHILD) else repeat_note(a.child, a.text)
    if again:
        a.text = a.text + '\n\n' + again
    if re_ids:
        a.text += '\n\n' + coord_wake.reply_line(re_ids)  # 担当の止まる前のフックが、質問への返事だと見分ける
    facts = current_facts(a.text, [a.child])
    if facts:
        a.text = a.text + '\n\n' + facts  # 受けた担当が食い違いに気づける (止めない)
    if re_ids and not os.environ.get('COORD_ROUTE_SEND'):
        coord_common.mark_replying(re_ids, 'send')
    code = _coord.deliver(a.child, None, a.text, interrupt=bool(interrupt), owner_answer=bool(indexes or a.owner_words), soon=soon)
    if facts:
        print(facts.replace('\n', ' / '))  # 結果の最後の行にも出す (tail -1 で切っても残る)
    if code == 0 and (getattr(a, 'off_area', None) or '').strip():
        row = {'id': 'off-' + time.strftime('%m%d-%H%M%S'), 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': a.child,
               'reason': a.off_area.strip(), 'head': coord_note.strip()[:120], 'status': 'open'}
        with open(os.path.join(_coord.DASH, 'off-area.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
        print(f"範囲の外の件として {row['id']} に残した。調査より先に進んだら担当の{layers.child_word()}か新しい{layers.child_word()}へ移す (coord.py off-area)")
    if code == 0 and a.owner_words:
        coord_common.record_note_length('send', a.child, a.owner_words, coord_note)
    if code == 0 and re_ids:
        coord_common.mark_child_asks(re_ids, 'route' if os.environ.get('COORD_ROUTE_SEND') else 'send', child=a.child)  # スクリプト (coord_route) の返事は、窓口の差し戻しと分けて残す
    if code == 0 and indexes:
        mark_relayed(indexes, [a.child], titles)
    sys.exit(code)


def current_facts(text, children=()):
    """文に出る id の今の記録 (coord_common.facts_for_text) を添える文。作れなければ空"""
    try:
        return coord_common.facts_block(coord_common.facts_for_text(text, _coord.read_json(_coord.STATE, {}), _coord.read_json(_coord.ANSWERS, []),
                                                                    _coord.read_json(LIVE, {}).get('children', {}), children))
    except Exception as e:  # noqa: BLE001  記録が引けなくても送る
        return f'【今の記録】引けなかった: {e!r}'[:200]


def mark_relayed(indexes, children, titles):
    """本人の答えを担当へ渡したことを記録する: 担当の決定の記録にタスクを積み、answers.json に relayed_at を付ける (relay と send --answer の両方から)"""
    answers = _coord.read_json(_coord.ANSWERS, [])
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    for idx in indexes:
        added = coord_decisions.add_relayed(_coord.DASH, idx, answers[idx], titles.get(idx), children, now)
        if added:
            print(f'{layers.child_word()}の決定の記録に {len(added)} 件足した ({", ".join(added)})。{layers.child_word()}は coord-decision で入れた場所を記録する')
    with file_lock(_coord.ANSWERS):
        rows = _coord.read_json(_coord.ANSWERS, [])
        for idx in indexes:
            rows[idx]['relayed_at'] = now
            rows[idx]['relayed_to'] = sorted(set(rows[idx].get('relayed_to') or []) | set(children))
        write_json_atomic(_coord.ANSWERS, rows)
    answers = _coord.read_json(_coord.ANSWERS, [])
    with _coord.StateEdit() as st:
        for idx in indexes:
            hit = coord_common.mark_close_candidates(st, answers[idx].get('question_id'), idx, answers[idx], _coord.NOW())
            if hit:
                print(f"本人の答え answers[{idx}] に結びつくタスクを閉じる候補として記録した: {' '.join(hit)} (済んでいれば ledger done)")
    for idx in indexes:
        try:
            _coord.add_fix_rows(idx, [c for c in children if c])
        except Exception as e:  # noqa: BLE001  タスクにできなくても渡した答えは落とさない
            print(f'直しをタスクにできなかった (answers[{idx}]): {e!r}。coord.py ledger fixes {idx} でタスクにする')


def answer_titles(indexes):
    """send --answer の番号を確認、番号ごとのチケットの題を返す"""
    answers = _coord.read_json(_coord.ANSWERS, [])
    bad = [i for i in indexes if not 0 <= i < len(answers)]
    if bad:
        _coord.die(f'--answer の answers[{", ".join(map(str, bad))}] がない (0〜{len(answers) - 1})')
    s = _coord.read_json(_coord.STATE, {})
    items = {t.get('id'): t for k in ('todo', 'questions', 'todo_drafts', TODO_WAITING) for t in s.get(k, [])}
    return {i: (items.get(answers[i].get('question_id')) or {}).get('title') for i in indexes}


def answered_item_context(indexes):
    """本人が答えたチケットに書いてあったこと (決めること・選んだ選択肢の説明)。補足の確認の材料に足す。
    チケットの内容を渡さないと、選んだ選択肢の説明に書いてあった作業を判定役が「足し」と見て外す"""
    answers = _coord.read_json(_coord.ANSWERS, [])
    s = _coord.read_json(_coord.STATE, {})
    items = {t.get('id'): t for k in ('todo', 'questions', 'todo_drafts', TODO_WAITING) for t in s.get(k, [])}
    lines = []
    for i in indexes:
        if not 0 <= i < len(answers):
            continue
        a = answers[i]
        item = items.get(a.get('question_id')) or {}
        if not item:
            continue
        lines.append(f"チケット: {item.get('title') or ''} / 決めること: {' '.join(str(item.get('decide') or '').split())[:300]}")
        for o in item.get('options') or []:
            if isinstance(o, dict) and o.get('label') in (a.get('choices') or []):
                lines.append(f"選んだ選択肢「{o.get('label')}」の説明: {' '.join(str(o.get('description') or '').split())[:500]}")
    return ('\n\n【本人が答えたチケットに書いてあったこと (本人が選んだので、本人の意図に含まれる)】\n' + '\n'.join(lines)) if lines else ''


def is_question_id(value):
    """担当が窓口へ送った質問のメッセージの id か。実行環境のアダプターが inbox の付けた id の狭い形 (pattern('message_id_issued')) を持てばそれで、
    無ければチケットの reply_to と同じ形 (coord_common.is_message_id) で見る。打ち間違えた id で片付けたと記録しないため"""
    p = runtime.pattern('message_id_issued')
    if p == runtime.NEVER:
        return coord_common.is_message_id(value)
    return bool(re.fullmatch(p, str(value or '').strip()))


def re_ids_of(a):
    """send・relay の --re (この連絡で片付ける担当の質問のメッセージの id)。形が違えば止める"""
    ids = list(dict.fromkeys(getattr(a, 're', None) or []))
    bad = [i for i in ids if not is_question_id(i)]
    if bad:
        _coord.die(f"--re は{layers.child_word()}の {runtime.word('ask_kind')} の id ({runtime.word('message_id')}) を書く: {' '.join(bad)}")
    return ids


def child_asks(a):
    """30 分を過ぎて片付いていない担当の質問の一覧。done で、もう片付いた質問を理由つきで片付けたと記録する"""
    if a.sub == 'done':
        if not a.ids:
            _coord.die('coord.py child-asks done <メッセージの id>... --note "<どう片付けたか 15 字以上>"')
        bad = [i for i in a.ids if not is_question_id(i)]
        if bad:
            _coord.die(f"id は {runtime.word('message_id')} の形: {' '.join(bad)}")
        if len(str(a.note or '').strip()) < coord_common.CHILD_ASK_NOTE_MIN:
            _coord.die(f'--note に、どう片付けたか (一覧のチケット・{layers.child_word()}への連絡・答えた内容など) を {coord_common.CHILD_ASK_NOTE_MIN} 字以上書く')
        import coord_route
        early = coord_route.early_touch(ids=a.ids)
        if early:
            _coord.die('記録しなかった: ' + early)
        coord_common.mark_child_asks(a.ids, 'done', note=a.note)
        print(f'{len(a.ids)} 件の質問を片付けたと記録した: {a.note}')
        return
    cfg = _coord.load_config() or {}
    messages, reason = coord_common.inbox_messages(cfg)
    if messages is None:
        _coord.die(f'inbox が読めない: {reason}')
    rows = coord_common.open_child_asks(messages, cfg.get('run_id'), _coord.read_json(_coord.STATE, {}), coord_common.read_child_asks(), time.time(), coord_common.child_handles(cfg))
    print(f"30 分を過ぎて片付いていない{layers.child_word()}の {runtime.word('ask_kind')}: {len(rows)} 件")
    for line in coord_common.child_ask_lines(rows, limit=a.limit):
        print(f'  {line}')
    return rows


def answer_and_item(idx, kinds=('todo', 'questions', coord_common.TODO_WAITING)):
    # 待ち (todo_waiting) も探す。本人がコメントすると server.py が先にチケットを待ちへ移すので、todo と questions だけでは見つからない
    answers = _coord.read_json(_coord.ANSWERS, [])
    if not 0 <= idx < len(answers):
        _coord.die(f'answers[{idx}] がない')
    s = _coord.read_json(_coord.STATE, {})
    return answers[idx], next((t for k in kinds for t in s.get(k, []) if t.get('id') == answers[idx].get('question_id')), {})


def carry(item, text, idx, child):
    """本人の答えの文を担当へ届ける。担当の質問への答えなら返事 (reply)、ほかは送る。どちらにも、決定の id とどこに入れたかの記録の仕方を添える
    (返事の道に添えていなかったので、担当は 24 時間後の催促まで記録を付けず、決定がたまった)"""
    text = text + coord_decisions.relay_footer(idx, child)
    if coord_common.is_message_id(item.get('reply_to')):
        cfg = _coord.load_config()
        sid = (cfg.get('children') or {}).get(child)
        # 担当の質問への返事も、閉じたセッションへは「送れた」と返る。送る前に見る
        if sid and _coord.hold_if_gone(cfg, child, sid, text):
            return 4
        rules = pending_rules_for(_coord.read_json(_coord.STATE, {}), child)
        code = _coord.reply_to_child(item['reply_to'], with_pending_rules(rules, text))
        if code == 0 and rules:
            mark_rules_delivered(child, rules)
        if code != ASKER_GONE or not sid:
            return code
        # 別の PC の担当は、答えを待つ間に終わる。担当へふつうに送れば、続きとして起きる
        print('質問を送ったセッションが終わっていたので、担当へ送り直す')
    # reply_to に担当の名前などが入った前からのチケットは、reply でなく担当へ送る
    return _coord.deliver(child, None, text, False, owner_answer=True)


def relay(a):
    answer, item = answer_and_item(a.idx)
    if layers.renamed_fields('item', item).get('reply_choice'):
        _coord.die(f"担当の画面に出た選択肢への答えは {runtime.word('choice_answer')} で返す")
    text = relay_text(item.get('title'), answer, a.note, getattr(a, 'added', None) or '')
    if re_ids_of(a):
        text += '\n\n' + coord_wake.reply_line(re_ids_of(a))
    # 同じ答えが複数の担当の成果物に効くときは --child を重ねる。担当の質問への答えは返事 (reply) で 1 回だけ返す
    targets = ([a.child] if isinstance(a.child, str) else a.child) or [item.get('child') or item.get('task')]
    if coord_common.is_message_id(item.get('reply_to')):
        # 返事は質問を送った担当に届く。担当の欄が無いチケットは、送り主を引いて記録する (タスクの id で記録すると、その担当が決定に印を付けられない)
        targets = [item.get('child') or coord_decisions.asker_of(item, _coord.DASH) or item.get('task')]
    else:
        unknown = [c for c in targets if c not in _coord.load_config()['children']]
        if unknown:
            _coord.die(f'送り先の{layers.child_word()}が分からない ({", ".join(map(str, unknown))})。--child で指す')
    owner_text = '\n'.join(x for x in (f"チケット: {item.get('title') or ''}", '選択: ' + ' / '.join(answer.get('choices') or []), coord_common.picked_late(answer), str(answer.get('note') or '')) if x.strip())
    _coord.check_note_or_die(owner_text + answered_item_context([a.idx]), a.note or '', getattr(a, 'added', None) or '', ','.join(map(str, targets)), 'relay', getattr(a, 'note_checked', None))
    if re_ids_of(a):
        coord_common.mark_replying(re_ids_of(a), 'send')
    code = max(carry(item, text, a.idx, child) for child in targets)
    if code == 0:
        sent_to = [c for c in targets if c]
        mark_relayed([a.idx], sent_to, {a.idx: item.get('title')})
        after_answers_processed([a.idx])
        coord_common.record_note_length('relay', ','.join(sent_to), ' '.join(answer.get('choices') or []) + ' ' + str(answer.get('note') or ''), a.note)
        if re_ids_of(a):
            coord_common.mark_child_asks(re_ids_of(a), 'relay', child=','.join(sent_to))
    sys.exit(code)


def relay_auto(a):
    """本人の答えを窓口のスクリプトが担当へ渡す (server.py が答えを受けたときに呼ぶ)。条件は auto_relay_child。渡せたら relayed_at と processed_at を付ける。
    渡せなければ何もしない (窓口が ANSWER と ANSWER-PENDING-DUE で今どおり処理する)"""
    import coord_ask_gates
    answer, item = answer_and_item(a.idx)
    child = auto_relay_child(item, answer, _coord.load_config().get('children'), coord_ask_gates.coordinator_moments(item) if item else [])
    if not child:
        print(json.dumps({'relayed': False}))
        return 0
    text = (coord_common.auto_relay_comment_text(item, answer) if coord_common.is_comment_answer(answer)
            else relay_text(item.get('title'), answer, auto_relay_note(item)))
    if carry(item, text, a.idx, child) != 0:
        print(json.dumps({'relayed': False, 'child': child, 'error': 'delivery'}))
        sys.exit(1)
    mark_relayed([a.idx], [child], {a.idx: item.get('title')})
    with contextlib.redirect_stdout(io.StringIO()):
        after_answers_processed([a.idx])  # 出力は JSON だけにする
    with file_lock(_coord.ANSWERS):
        rows = _coord.read_json(_coord.ANSWERS, [])
        rows[a.idx].update(processed_at=time.strftime('%Y-%m-%d %H:%M:%S'), auto_relayed=True,
                           **({'auto_relayed_comment': True} if coord_common.is_comment_answer(answer) else {}))
        write_json_atomic(_coord.ANSWERS, rows)
    # 選択肢で答えたチケットは、渡した時点で一覧から閉じる (答え済みのまま一覧に残さない)
    with _coord.StateEdit() as s:
        closed = _coord.close_answered_items(s, rows, {answer.get('question_id')})
    freed = []
    if [c for c in answer.get('choices') or [] if c != 'コメント']:  # 文だけのコメントはチケットが開いたまま本人の答えを待つので、タスクも待ちのまま
        with contextlib.redirect_stdout(io.StringIO()):
            freed = _coord.unblock_after_answer([answer.get('question_id')])
    print(json.dumps({'relayed': True, 'child': child, 'closed': closed, 'unblocked': [r['id'] for r, _ in freed]}))
    return 0


def after_answers_processed(indexes):
    """本人の答えを処理した・渡した後に、レイヤーのアダプターの ON_ANSWERS_PROCESSED を順に流す (製品の流れが答えに続けてすること)。
    止めない処理なので、1 つが失敗しても答えの処理は続ける"""
    for fn in _coord.layer_hooks('ON_ANSWERS_PROCESSED'):
        try:
            fn(list(indexes))
        except Exception as e:  # noqa: BLE001
            print(f'注意: 答えの後の処理 {getattr(fn, "__name__", fn)} が失敗した ({e!r})'[:300])
