"""担当の画面が、人の入力 (選択肢・許可・エージェント本体の確認など) を待ったままになっているのに気づき、窓口へ通知する。
待っている間、担当は動けず、窓口の連絡も届かない。画面の種類は決め打ちせず、動いている・手が空いている以外の状態を全部「待っている」と数える。
監視の 1 周とは別に回す (1 周は担当の数と重さで数分かかることがある)。
通知: TELL_AFTER_S 続いたら 1 回、片付かなければ AGAIN_S ごと。状態を読めない回が UNREAD_LIMIT 回続いたら、それも通知する。
効いたかを数える材料を dashboard/human-waits.jsonl に残す (op: told は通知した、cleared は片付いた、unread は読めなかった)"""
import json
import os
import re
import time

import agent
import coord_common
import layers
import runtime

EVERY_S = 60
TELL_AFTER_S = 120
AGAIN_S = 30 * 60
UNREAD_LIMIT = 5
NOT_WAITING = ('working', 'done', 'idle', 'starting', 'closed', 'exited')
SUBJECT = 'HUMAN-WAIT'
STATE_FILE = 'human-waits.json'
LOG = 'human-waits.jsonl'


def waiting(state):
    """人の入力を待っている状態か。知らない名前の状態も待っていると数える (新しい種類の画面を見落とさない)"""
    return bool(state) and str(state) not in NOT_WAITING


def kind_of(tool, text):
    """(画面の種類, 片付け方)。種類は片付け方を書くためだけに使い、通知するかは決めない。
    エージェント本体の確認は、レイヤーの値 human_wait_kinds [{name, pattern, how}] で見分ける"""
    if tool and tool == agent.ask_ui_tool():
        return '選択肢', f"画面では答えず、{runtime.word('ask_kind')} で窓口へ送り直させる"
    for k in layers.value('human_wait_kinds') or []:
        if re.search(k['pattern'], str(text or '')):
            return k['name'], k['how']
    if tool:
        return f'ツール {tool} の許可', '窓口が操作の中身を見て、許すか断るかを返す'
    return '種類の分からない画面', '窓口が画面を開いて見る。本人の判断が要る物だけ、一覧のチケットで聞く'


def log(dash, now_s, **row):
    with open(os.path.join(dash, LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s)), **row}, ensure_ascii=False) + '\n')


def check(config, dash, now_s, notify, states=None, prompt=None):
    """1 回分。通知した担当の並びを返す。states() は {セッション: 状態}、prompt(セッション) は画面に出ている文。
    送れなかった通知は記録せず、次の回にもう一度送る"""
    path = os.path.join(dash, STATE_FILE)
    kept = coord_common.read_json(path, {}) or {}
    waits, unread = dict(kept.get('waits') or {}), dict(kept.get('unread') or {})
    children = config.get('children') or {}
    try:
        got = {coord_common.session_key(k): v for k, v in (states or (lambda: runtime.session_states(config)))().items()}
        lost = {n for n, sid in children.items() if (got.get(coord_common.session_key(sid)) or {'state': ''}).get('state') is None}
    except Exception as e:  # noqa: BLE001  全部読めない回
        print('human wait read error', repr(e)[:200], flush=True)
        got, lost = {}, set(children)
    told = []
    for name in children:
        n = int((unread.get(name) or {}).get('times') or 0) + 1 if name in lost else 0
        if n:
            unread[name] = {'times': n, 'told': bool((unread.get(name) or {}).get('told'))}
        else:
            unread.pop(name, None)
    late = sorted(n for n, u in unread.items() if n in children and u['times'] >= UNREAD_LIMIT and not u['told'])
    if late and notify(f'{SUBJECT} 状態を読めない担当 {len(late)} 人', f"{UNREAD_LIMIT} 回続けて状態を読めず、画面が人の入力を待っていても気づけない: {' '.join(late)}。"
                       '実行環境がその PC で動いているかを見る') is not False:
        log(dash, now_s, op='unread', children=late)
        for n in late:
            unread[n]['told'] = True
    for name, sid in children.items():
        st, old = got.get(coord_common.session_key(sid)) or {}, waits.get(name)
        if name in lost:
            continue  # 読めない回は、片付いたとも待っているとも数えない
        since = float(st.get('since_ms') or 0) / 1000 or (old or {}).get('since') or now_s
        if old and (not waiting(st.get('state')) or abs(since - old['since']) > 1):
            if old.get('told'):
                log(dash, now_s, op='cleared', child=name, since=_clock(old['since']), minutes=_minutes(now_s, old['since']), kind=old.get('kind'))
            waits.pop(name)
            old = None
        if not waiting(st.get('state')):
            continue
        row = waits[name] = old or {'since': since, 'told': 0}
        if now_s - since < TELL_AFTER_S or now_s - row['told'] < AGAIN_S:
            continue
        text = _text(sid, prompt or (lambda s: runtime.waiting_prompt(config, s))) or str(st.get('tool_input') or '')
        kind, how = kind_of(st.get('tool'), text)
        body = (f"{name} の画面が、{_clock(since)} から {_minutes(now_s, since)} 分、人の入力を待っている ({kind})。待っている間は動けず、窓口の連絡も届かない。\n"
                f"画面の文: {' '.join(text.split())[:300] or '読めなかった'}\n片付け方: {how}")
        if notify(f'{SUBJECT} {name}', body) is False:
            continue
        log(dash, now_s, op='told', child=name, since=_clock(since), minutes=_minutes(now_s, since), again=bool(row['told']), state=st.get('state'), kind=kind)
        row.update(told=now_s, kind=kind)
        told.append(name)
    after = {'waits': {n: w for n, w in waits.items() if n in children}, 'unread': {n: u for n, u in unread.items() if n in children}}
    if after != kept:
        coord_common.write_json_atomic(path, after)
    return told


def _text(sid, prompt):
    try:
        return coord_common.replace_owner_names(str(prompt(sid) or ''))
    except Exception as e:  # noqa: BLE001  文が読めなくても、待っていることは通知する
        print('human wait prompt error', repr(e)[:200], flush=True)
        return ''


def _clock(s):
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(s))


def _minutes(now_s, since):
    return int((now_s - since) / 60)


def loop(load_config, dash, notify):
    while True:
        try:
            check(load_config() or {}, dash, time.time(), notify)
        except Exception as e:  # noqa: BLE001  1 回落ちても見続ける
            print('human wait error', repr(e)[:200], flush=True)
        time.sleep(EVERY_S)
