#!/usr/bin/env python3
"""窓口と担当のセッションの記録を読む (監査役が事実を確認するため)。

  coord-transcript <担当の名前|coordinator> [--since "YYYY-MM-DD HH:MM"] [--who owner] [--full] [--coord-dir <coord のフォルダ>]
  coord-transcript <自分の名前> --who owner --out <worktree>/.scratch/owner-words.md   (本人の言葉を書き出して読み返すとき)

本人の発言、窓口が担当へ送った文、本文、送信と一覧の操作を時刻順に出す。どの窓口かは実行環境のセッションの id と登録簿から引く。
--coord-dir を渡すとその窓口を読む (coord.py と sync_live.py は自分のフォルダを渡す。監査役が別の窓口の coord.py を流しても、その窓口のチャットを読む)。
"""
import argparse
import datetime
import json
import os
import re
import sys

from coord_report import find_child, runtime, agent, layers  # noqa: F401

# 窓口が担当を作るときの依頼 (child-protocol.md の取り決めの頭)。担当の最初の発言として残る
def child_dispatch():
    """担当を作る依頼の頭の形 (coord_owner_words と同じ形。窓口の呼び名は使う時に読む)"""
    return re.compile(r'あなたは.{0,80}の窓口 \(' + re.escape(layers.parent_word()) + r'\) の\S{1,6}です')


# 実行環境とエージェントの見分けは、インターフェースから使う時に読む (アダプターを差し替えた試験でも読み直さずに済む)
def sent_by_runtime(text):
    """実行環境が届けた連絡か (連絡の頭は実行環境の言葉 sent_marker。アダプターが無ければ何にも当たらない)"""
    mark = runtime.word('sent_marker')
    return bool(mark) and text.startswith(mark)


def actions():
    """送信と一覧の操作のコマンド (送る・返すの見分けは実行環境のインターフェース)"""
    return re.compile(runtime.pattern('send_or_reply') + r'|coord\.py\s+(send|relay|todo\s+(add|publish|close|edit))')


def skipped_user_text():
    """本人の発言ではない、窓口のスクリプト・実行環境・エージェントが会話の頭に入れる文 (inbox の通知・再起動の通知・
    実行環境がセッションに入れる依頼文・システムのラベル・圧縮の後の続きなど)。本人の発言として数えない"""
    # 'ダッシュボードからの自動通知です' は窓口のフォルダの coord_common.AUTO_HEADER の頭と同じ (このスクリプトは窓口のフォルダの外で動くのでコピーを持つ)
    return ('ダッシュボードからの自動通知です',) + agent.injected_prefixes() + runtime.injected_prefixes('transcript_injected')


def skipped_anywhere():
    """頭でなく途中に入った実行環境の依頼文。担当が自前で記録を抜くと、owner-words.md に実行環境の依頼文が本人の言葉として残る"""
    return runtime.injected_prefixes('transcript_injected_anywhere')


def transcript_paths(worktree_name):
    """worktree の名前のセッションの記録を全部、古い順に返す (エージェントのインターフェース)。
    窓口はセッションを起動し直すなどで別のセッション (別の記録) で続くことがある。いちばん新しい 1 つだけを読むと、前のセッションの発言が出ない"""
    return agent.transcript_paths(worktree_name)


def local_time(timestamp):
    """ISO 形式の時刻 (末尾 Z は UTC) を、この PC の時刻の 'YYYY-MM-DD HH:MM:SS' にする"""
    try:
        utc = timestamp.endswith('Z')
        dt = datetime.datetime.fromisoformat(timestamp[:-1] if utc else timestamp)
        if utc:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except ValueError:
        return timestamp


def incoming(text, sent_by_coordinator, suffix):
    """担当や窓口に届いた発言を、誰からかで分ける"""
    text = text.strip()
    if not text or text.startswith(skipped_user_text()) or any(x in text for x in skipped_anywhere()):
        return []
    if sent_by_runtime(text):
        return [('受信' + suffix, text)]
    if (text.startswith(('窓口から',) + layers.scripts_heads()) or ' '.join(text.split())[:200] in sent_by_coordinator
            or child_dispatch().match(text)):
        return [('窓口から' + suffix, text)]
    return [('本人' + suffix, text)]


def classify(kind, text, sent_by_coordinator):
    """記録の出来事 (エージェントのインターフェースが返す種類と本文) から (誰, 本文) を返す。
    作業の途中に届いた発言・連絡 (queued) も読む。読まないと、窓口が送った連絡を「届いていない」と取り違える"""
    if kind == 'user':
        return incoming(text, sent_by_coordinator, '')
    if kind == 'queued':
        return incoming(text, sent_by_coordinator, ' (作業の途中に届いた)')
    if kind == 'text':
        return [('本文', text)] if text.strip() else []
    if kind == 'command':
        return [('操作', text)] if actions().search(text or '') else []
    if kind == 'subagent':
        return [(agent.word('subagent', '下位のエージェント'), text)]
    return []


def read_events(path, since, sent_by_coordinator, owner_only=False, seen=None):
    """記録を頭から全部読む (末尾だけにしない)。seen に行の id を貯め、再開で同じ行が別の記録に写っていても 1 回だけ出す"""
    seen = set() if seen is None else seen
    last = None
    for at, uid, kind, text in agent.transcript_events(path, since, owner_only):
        if uid and uid != last:
            if uid in seen:
                continue
            seen.add(uid)
        last = uid
        for who, body in classify(kind, text, sent_by_coordinator):
            yield at, who, body


def read_all_events(paths, since, sent_by_coordinator, owner_only=False):
    """全部の記録の出来事を時刻順にする。since より前に書き終わった記録は開かない"""
    seen, events = set(), []
    since_s = datetime.datetime.strptime(since[:16], '%Y-%m-%d %H:%M').timestamp() if len(since) >= 16 else 0
    for path in paths:
        if os.path.getmtime(path) < since_s:
            continue
        events += read_events(path, since, sent_by_coordinator, owner_only, seen)
    return sorted(events, key=lambda e: e[0])


SHORT_CHARS = 400


def shorten(text):
    """1 行に縮める。切ったときは切ったと分かる文を末尾に付ける (切られた担当の報告を全文と思い込んで誤って指摘しないため)"""
    flat = ' '.join(text.split())
    if len(flat) <= SHORT_CHARS:
        return flat
    return f'{flat[:SHORT_CHARS]}… (全 {len(flat)} 字のうち {SHORT_CHARS} 字。全文は --full)'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('name')
    parser.add_argument('--since', default='')
    parser.add_argument('--who', choices=('owner',))
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--coord-dir')
    parser.add_argument('--out', help='本人の発言を Markdown に書き出す (--who owner と一緒に)')
    a = parser.parse_args()
    if a.out and a.who != 'owner':
        print('--out は --who owner と一緒に使う (本人の言葉の書き出し)', file=sys.stderr)
        return 1
    if a.coord_dir:
        try:
            with open(os.path.join(a.coord_dir, 'config.json'), encoding='utf-8') as f:
                coord_dir, config = a.coord_dir, json.load(f)
        except (OSError, ValueError) as e:
            print(f'{a.coord_dir}/config.json を読めない ({e})', file=sys.stderr)
            return 1
    else:
        found = find_child(runtime.session_id(), layers.registry_files())
        if not found:
            print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
            return 1
        coord_dir, config, _ = found
    name = os.path.basename(config['coordinator_worktree'].rstrip('/')) if a.name == 'coordinator' else a.name
    paths = transcript_paths(name)
    if not paths:
        print(f'{name} の記録が見つからない', file=sys.stderr)
        return 1
    try:
        with open(os.path.join(coord_dir, 'dashboard', 'sent-by-coord.json'), encoding='utf-8') as f:
            sent = set(json.load(f).get(a.name, []))
    except (OSError, ValueError):
        sent = set()
    # 窓口が作った担当の最初の記録の最初の発言は、窓口が担当を作ったときの依頼 (worktree を作るときの依頼)。頭書きの無い依頼もあるので、場所で外す。
    # 依頼より前に実行環境やエージェントが入れた文の記録があることがあるので、外す文でない最初の発言を探す。窓口の担当でない worktree (本人が直接始めた) では外さない
    # 依頼は、再開で分かれた記録それぞれの頭にも写る。外すのは記録の頭にある依頼の文だけ (同じ文を本人が途中で打っても外さない)
    firsts = [first_user_entry(p) for p in paths] if a.name in known_children(coord_dir, config) else []
    dispatch = next((t for _, t in filter(None, firsts) if incoming(t, set(), '')), None)
    heads = {(at, t) for at, t in filter(None, firsts) if t == dispatch}
    rows = [(at, f'窓口から ({layers.child_word()}を作った依頼)' if (at, text.strip()) in heads else who, text)
            for at, who, text in read_all_events(paths, a.since, sent, owner_only=a.who == 'owner')]
    rows = [(at, who, text) for at, who, text in rows
            # 作業の途中に届いた本人の発言 (「本人 (作業の途中に届いた)」) も本人の発言。落とさない
            if a.who != 'owner' or who.startswith('本人')]
    if a.out:
        write_owner_words(a.out, name, rows)
        print(f'本人の発言 {len(rows)} 件を {a.out} に書き出した')
        return 0
    print(f"== {len(paths)} 件の記録 (最新 {paths[-1]})")
    for at, who, text in rows:
        print(f'[{at}] {who}: {text if a.full else shorten(text)}')
    return 0


def known_children(coord_dir, config):
    """窓口が作った担当の名前: config の children と、一覧のカード (外した担当の children_archived も)"""
    names = set(config.get('children') or {})
    try:
        with open(os.path.join(coord_dir, 'dashboard', 'state.json'), encoding='utf-8') as f:
            state = json.load(f)
        if isinstance(state, dict):
            names |= {c.get('key') for k in ('children', 'children_archived') for c in state.get(k) or [] if isinstance(c, dict)}
    except (OSError, ValueError):
        pass
    return names


def first_user_entry(path):
    """記録の最初の利用者の発言 (時刻, 本文)。無ければ None"""
    return agent.first_user_text(path)


MD_HM = slice(5, 16)  # 'YYYY-MM-DD 時:分:秒' の 月-日 時:分


def write_owner_words(path, name, rows):
    """本人の発言を時刻の見出しつきで書き出す。担当が自前で記録を抜くと、実行環境の依頼文や窓口の送り文が本人の言葉に混ざる"""
    out = [f'# 本人の言葉 ({name} の{runtime.word("session_place")}、原文・時刻つき)', '',
           '会話記録から本人の発言だけを coord-transcript で抜いた。実行環境の依頼文・窓口の送り文・自動通知は外してある。解釈は入れていない。', '']
    for at, _, text in rows:
        out += [f'## {at[MD_HM].replace("-", "/")}', '', text.strip(), '']
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write('\n'.join(out))
    os.replace(tmp, path)


if __name__ == '__main__':
    sys.exit(main())
