#!/usr/bin/env python3
"""窓口 (coordinator) の運用 CLI。state.json・answers.json を手書きの python で書き換える代わりに使う。

  coord.py todo add --id ID --kind question|action --task T --title T --decide D --why W [--how H] [--option "案|説明" ...] [--from-child F]
  coord.py todo publish ID [--at N] [--closes ID...] [--keeps ID... --keep-reason R]  (下書きを一覧に出す。同じ担当の開いたチケットは全部どちらかに振り分ける)
  coord.py todo edit ID --field F --value V [--json] / todo move ID --at N / todo close ID --note N / todo priority 種類 ID...
  coord.py child add|edit|retro|archive / ledger add|set|done|due|link|unlink / asks / night run|record|report
  coord.py send CHILD (--file F | --text T) [--owner-words "<原文>"] [--answer IDX] [--interrupt "<理由>"]
  coord.py relay IDX [--child C ...] [--note N]              (本人の答えを原文のまま担当へ渡す)
  coord.py answers pending | answers done IDX ... / reports [--peek] / audit / audit-items [--peek] / audit-log ...
  coord.py decisions list|mark|add / resume / restart / queue

一覧のチケットを書き換えるコマンドは、チケットの検査 (coord_item_checks) を流す。止める (エラー) か注意するかは検査ごとに決まる:
コアの検査 (秘密の値・ダッシュボードが表示に要る欄・図のファイルの存在など) と、レイヤーのアダプターが登録した検査
(impl.py の ITEM_ERRORS・ITEM_WARNINGS など) の両方が流れる。
--at N と todo の並びは画面の番号 (1 始まり) と同じ。
レイヤーのアダプター (layers/<種類>/impl.py) は、COORD_COMMANDS に並べた関数 (sub を受けてコマンドを足す) でこの CLI にコマンドを足せる。
足したコマンドや既にあるコマンドの既定は subcommand_parser(sub, '<コマンド>', '<下のコマンド>') で引いて set_defaults で替えられる。

コアが読むレイヤーの値の鍵 (どのレイヤーの layer.json・values.d に置いてもよい。layers.value で使う時に読み、後のレイヤーが勝つ) と、
窓口ごとの設定 (config.json) の鍵は、README の「コアの設定のキー」に全部書いてある (鍵の一覧はそこの 1 か所だけに持つ)。
night_tidy_at・intake_times・priority_order のように同じ名前のレイヤーの値もあるものは、config の方を先に読む。
git を使う (閉じる前の worktree の確認 worktree_facts が git status・git log を読む。git はコアの前提)。
"""
import argparse, json, os, re, subprocess, sys, time
if __name__ == '__main__':  # 分けたモジュールが import coord で、動いているこのモジュールを読むように
    sys.modules.setdefault('coord', sys.modules['__main__'])
import agent
import codehost
import coord_closed
import coord_common
import coord_cut
import layers
import machine
import runtime
import coord_brief
import coord_intake
import coord_busy
import coord_movers
import coord_chat
import coord_checkpoints
import coord_decisions
import coord_events
import coord_night
import coord_no_drop
import coord_press
import coord_worktree_gc
import coord_topics
import coord_rejections
import coord_threads
import ledger_central
from coord_common import (ANSWERS, AUDIT_LOG, AUDIT_READ, CONFIG, DASH, HERE, LIVE, LOWERED, LOWERED_LONG_HOURS, NOTIFY_LOG, OWNER_ASKS,
                          OWNER_WORK_SECTION, REPORTS_READ, STATE, TODO_WAITING, answer_stats,
                          audit_findings, close_blockers, close_candidates, coord_resources_cli, file_lock,
                          replace_owner_names, item_errors, ledger_due_rows, load_config, lowered_rows,
                          new_audit_rows, owner_ask_row, read_audit_log, read_json, unread_reports, write_json_atomic)

LEDGER_SECTIONS = tuple((read_json(CONFIG, {}).get('ledger_sections') or {'unassigned': '担当がいないもの'}).keys()) + (OWNER_ASKS,)
NOW = lambda: time.strftime('%Y-%m-%d %H:%M')  # noqa: E731
# 担当のカードの段階。coord_resources.PHASES と同じ一覧 (スキルの tests が一致を確認する)。stoppable なのは working 以外
CHILD_PHASES = ('working', 'pr_waiting', 'human_waiting', 'done')
_MD_HM = slice(5, 16)  # 'YYYY-MM-DD HH:MM' の月日と時分
_HM = slice(11, 16)  # 'YYYY-MM-DD HH:MM' の時分


def subcommand_parser(sub, *names):
    """コマンドの部品 sub (add_subparsers の返したもの) から、names の順にたどった下のコマンドの parser。無ければ None。
    レイヤーの COORD_COMMANDS が、コアのコマンドの既定を set_defaults で替えるのに使う"""
    parser = None
    for name in names:
        if sub is None or name not in sub.choices:
            return None
        parser = sub.choices[name]
        sub = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    return parser


def layer_hooks(name):
    """どのレイヤーのアダプター (layers/<種類>/impl.py) にもある登録の並び name を、種類の順につないだ一覧。無ければ空。
    登録の並び: COORD_COMMANDS (CLI にコマンドを足す)・ON_ANSWERS_PROCESSED (答えを処理した後)・ITEM_PINNED (一覧の先頭に置くチケット)・
    REMOTE_WORKTREE_RM (外した別の機械の担当の worktree を消す)・
    PATROL_FINDINGS (定期チェックに足す見出しと行。関数の属性 after に見出しの頭を書くと、その見出しの後ろに置く)"""
    return coord_common._layer_hooks(name)


def with_layer_findings(found, state):
    """定期チェックの [(見出し, [行])] に、レイヤーが足す定期チェック (PATROL_FINDINGS) を入れた新しい一覧。1 つが読めなくても続ける。
    関数に after (見出しの頭) があれば、その見出しのすぐ後ろに置く (無ければ・見つからなければ末尾)。
    patrol はコアの見出しを全部並べてから呼ぶので、after にはコアのどの見出しの頭も書ける"""
    found = list(found)
    for fn in layer_hooks('PATROL_FINDINGS'):
        try:
            rows = list(fn(state) or [])
        except Exception as e:  # noqa: BLE001
            rows = [(f'定期チェック {getattr(fn, "__name__", fn)} が読めなかった ({e!r})'[:200], [])]
        after = getattr(fn, 'after', None)
        at = next((i + 1 for i, (head, _) in enumerate(found) if after and str(head).startswith(after)), len(found))
        found[at:at] = rows
    return found


def die(msg):
    print(f'エラー: {msg}', file=sys.stderr)
    sys.exit(1)


class StateEdit:
    """state.json をロックして読み、ブロックを抜けるときに本人の名前を置き換え、updated_at を更新して書く"""

    def __enter__(self):
        self._lock = file_lock(STATE)
        self._lock.__enter__()
        self.state = read_json(STATE, None)
        if self.state is None:
            die('state.json がない')
        self.state.setdefault('scheduled_checks', [])
        return self.state

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                # 表示用の文字列の本人の名前は「あなた」に置き換えて書く (止めない)
                self.state = coord_closed.mapped(self.state, replace_owner_names)
                # 本人に見えるチケットの本文を、レイヤーの OWNER_TEXT_FIXES で直す (「(タスク ◯◯)」を外すなど。止めない)
                changes, warns = coord_common.plain_owner_items(self.state)
                # PR の番号があるチケットに PR を開くリンクを足す (止めない)
                links = coord_common.add_pr_links(self.state, coord_common.repo_of_worktree(str((read_json(CONFIG, {}) or {}).get('coordinator_worktree') or '')))
                if links:
                    print('PR を開くリンクを足した:\n  ' + '\n  '.join(links), file=sys.stderr)
                # PR の番号があるチケットにタスクが無ければ担当のタスクとして足す (止めない)
                rows = coord_common.add_pr_rows(self.state, NOW())
                if rows:
                    print('PR のタスクを足した:\n  ' + '\n  '.join(rows), file=sys.stderr)
                if changes:
                    print('本人に見える文を直した:\n  ' + '\n  '.join(changes), file=sys.stderr)
                if warns:
                    print('注意 (止めない):\n  ' + '\n  '.join(dict.fromkeys(warns)), file=sys.stderr)
                self.state['updated_at'] = NOW()
                # 作業の記録は中央の記録 (core/central) が正本。書き換えを中央に渡し、ledger と ledger_done を中央から作り直して書く。
                # 中央が使えないとき、作業の記録のコマンドは止め、ほかのコマンドは作業の記録を今のままにして書く
                try:
                    refused = ledger_central.write_state(STATE, self.state, 'coord.py ' + ' '.join(sys.argv[1:3]), write_json_atomic, read_json,
                                                         need_ledger=sys.argv[1:2] == ['ledger'])
                except ledger_central.LedgerUnavailable as e:
                    die(f'state.json を書かなかった (作業の記録の保存先の中央に渡せなかった): {e}')
                if refused:
                    print('作業の記録の保存先 (中央) が受け付けなかった書き換えと通知:\n  ' + '\n  '.join(refused), file=sys.stderr)
        finally:
            self._lock.__exit__(None, None, None)
        return False


# ---- todo ----


STAGE_PHASES = (('待ち', 'human_waiting'), ('一時停止', 'human_waiting'), ('完了', 'done'), ('着手', 'working'))


def off_area_rows():
    """範囲の外の件の記録 (件ごとに最新の状態)"""
    rows = {}
    for r in coord_common.read_jsonl(os.path.join(DASH, 'off-area.jsonl')):
        rows[r['id']] = {**rows.get(r['id'], {}), **r}
    return list(rows.values())


def off_area_cmd(a):
    """範囲の外の件の一覧と閉じ方"""
    if a.sub == 'add':
        if not (a.child and a.note and a.what):
            die('off-area add は --child と --what (件) と --note (理由) を書く')
        if coord_common.IDLE_ASSIGN.search(a.note):
            die('理由に手が空いている言い方がある。手が空いていることは理由にしない')
        row = {'id': 'off-' + time.strftime('%m%d-%H%M%S') + f'-{a.child}', 'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'child': a.child,
               'reason': a.note, 'head': a.what, 'status': 'open'}
        with open(os.path.join(DASH, 'off-area.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
        print(f"{row['id']} に残した")
        return
    if a.sub == 'keep':
        if a.id not in {r['id'] for r in off_area_rows()} or not a.note:
            die('off-area keep <id> --note "<続けさせる理由>"')
        with open(os.path.join(DASH, 'off-area.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'id': a.id, 'keep': a.note, 'keep_at': time.strftime('%Y-%m-%d %H:%M:%S')}, ensure_ascii=False) + '\n')
        print(f'{a.id} は続けさせる: {a.note}')
        return
    if a.sub == 'done':
        known = {r['id'] for r in off_area_rows()}
        if a.id not in known:
            die(f'{a.id} が off-area の記録に無い')
        with open(os.path.join(DASH, 'off-area.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'id': a.id, 'status': 'done', 'done_at': time.strftime('%Y-%m-%d %H:%M:%S'), 'note': a.note}, ensure_ascii=False) + '\n')
        print(f'{a.id} を閉じた: {a.note}')
        return
    rows = off_area_rows()
    for r in rows:
        print(f"{r['id']} [{r.get('status')}{' 続ける' if r.get('keep') else ''}] {r.get('child')} 理由: {r.get('reason')} / {r.get('head', '')[:60]}"
              + (f" (続ける理由: {r['keep']})" if r.get('keep') else '') + (f" → {r.get('note')}" if r.get('note') else ''))
    print(f"範囲の外の件 {len(rows)} 件 (開いている {sum(r.get('status') == 'open' for r in rows)} 件)")


def threads_cmd(a):
    """スレッド (一覧のチケット・議事録のトピック・窓口とのやり取り・作業の記録を話ごとに 1 本にしたもの) の一覧と付け替え"""
    cfg = load_config() or {}
    if a.sub == 'migrate':
        doc, backups, u = coord_threads.migrate(cfg, dry_run=a.dry_run)
        tids = set(doc['members'].values()) | set(doc['chat'].values())
        print(f"スレッド {len(tids)} 本 (チケット {sum(k.startswith('item:') for k in doc['members'])}・トピック {sum(k.startswith('topic:') for k in doc['members'])}"
              f"・作業の記録 {sum(k.startswith('ledger:') for k in doc['members'])}・発言の組 {len(doc['chat'])})" + (' (試しだけ。書いていない)' if a.dry_run else ''))
        for b in backups:
            print(f'記録: {b}')
        return
    if a.sub == 'move':
        if not (a.key and a.to):
            die('threads move <キー (item:<id> / topic:<id> / ledger:<id>)> --to <スレッド>')
        if not re.match(r'^(item|topic|ledger):', a.key):
            die('キーは item: / topic: / ledger: で始める (threads show で出る。窓口とのやり取りは付け替えない)')
        coord_threads.move(a.key, a.to)
        print(f'{a.key} を {a.to} へ移した')
        return
    if a.sub == 'merge':
        if not (a.key and a.to) or a.key == a.to:
            die('threads merge <まとめる元のスレッド> --to <まとめる先のスレッド>')
        n = coord_threads.merge(a.key, a.to, cfg)
        print(f'{a.key} の {n} 行を {a.to} にまとめた')
        return
    if a.sub in ('title', 'important', 'due'):
        if not (a.key and a.value is not None):
            die(f'threads {a.sub} <スレッド> --value "<値>" (空にするなら --value "")')
        if a.sub == 'important' and a.value and coord_common.important_errors(a.value):
            die('\n'.join(coord_common.important_errors(a.value)))
        coord_threads.set_thread_field(a.key, a.sub, a.value)
        print(f'{a.key} の {a.sub} を {a.value!r} にした')
        return
    if a.sub == 'close':
        if not (a.key and a.value):
            die('threads close <スレッド> --value "<閉じた理由: 済んだ / 見送った / <スレッド> にまとめた>"')
        coord_threads.set_thread_field(a.key, 'closed', {'reason': a.value, 'at': time.strftime('%Y-%m-%d %H:%M:%S')})
        print(f'{a.key} を閉じた: {a.value}')
        return
    if a.sub == 'reopen':
        coord_threads.set_thread_field(a.key, 'closed', None)
        print(f'{a.key} を開き直した')
        return
    threads = coord_threads.build(cfg)
    if a.sub == 'show':
        th = threads.get(a.key) or die(f'スレッド {a.key} が無い')
        print(f"{th['id']} [{th['status']}・{th['quadrant_label']}] {th['title']}  担当 {th['child'] or '—'}")
        for d in th['decided']:
            print(f"  決まった {d['at'][:16]} {d['about']}: {d['text'][:120]}")
        for t in th['current']:
            print(f"  今の質問 {t['id']}: {t.get('title')}")
        for t in th['queued']:
            print(f"  この後 {t['id']} ({t['where']}): {t.get('title')}")
        for e in th['flow'][-25:]:
            print(f"  {str(e['at'])[:16]} {e['kind']:6} {e.get('who') or ''}: {str(e['text'])[:100]}  ({e.get('ref') or ''})")
        u = coord_threads.gather(cfg)
        keys = [k for k, v in coord_threads.assign(u, coord_threads.load_doc()).items() if v == a.key]
        print('  キー: ' + ' '.join(keys[:40]))
        return
    rows = coord_threads.summaries(threads)
    for r in rows:
        if r['status'] in ('済んだ', '眠る') and not a.all:
            continue
        print(f"{r['id']} [{r['status']}・{r['quadrant_label']}] {r['title'][:60]}  担当 {r['child'] or '—'}" + (f"  質問: {r['question_id']}" if r['question_id'] else '')
              + (f" (この後 {r['queued']})" if r['queued'] else ''))
    from collections import Counter
    print('  '.join(f'{k} {v}' for k, v in Counter(r['status'] for r in rows).items()) + ' (眠る・済んだは --all で出す)')


# ---- children (参考のカード) ----


def child_edit(a):
    with StateEdit() as s:
        c = next((c for c in s.get('children', []) if c.get('key') == a.key), None)
        if not c:
            die(f'children に {a.key} がない。いるもの: {", ".join(c["key"] for c in s.get("children", []))}')
        if a.field == 'phase' and a.value not in CHILD_PHASES:
            die(f'phase は {" / ".join(CHILD_PHASES)} のどれか')
        if a.field in ('stage', 'now', 'next', 'note', 'wait_until'):
            stop = coord_common.written_text_errors(a.value)
            if stop:
                coord_common.noted(stop, 'block')
                die('書き換えなかった:\n  ' + '\n  '.join(stop))
        before = c.get(a.field)
        c[a.field] = a.value
        if a.field == 'now' and os.environ.get('COORD_FROM_CHILD') == a.key:
            c['now_set_at'] = time.strftime('%Y-%m-%d %H:%M:%S')  # これより前に送った連絡で、監視が書き換えない (sync_watches.remote_card_now)
        # stage だけ直して phase が古いまま残ると、メモリの回収の判定を誤る
        if a.field == 'stage':
            phase = next((p for prefix, p in STAGE_PHASES if a.value.startswith(prefix)), None)
            if phase:
                c['phase'] = phase
    print(f'{a.key}.{a.field}\n  前: {before}\n  後: {a.value}')


def register_coordinator():
    """窓口の登録簿を書き直す (coord-resources register)。(書けたか, 1 行)。書けなくても止めない"""
    try:
        r = subprocess.run([coord_resources_cli(), 'register', '--coord-dir', HERE], capture_output=True, text=True, timeout=60)
        return r.returncode == 0, f"登録簿: {(r.stdout or r.stderr).strip()[-200:]}"
    except Exception as e:  # noqa: BLE001
        return False, f'登録簿: 書けなかった {e!r}'[:200]


def child_add(a):
    host = (getattr(a, 'host', None) or '').strip()
    if host and not (getattr(a, 'session', None) and getattr(a, 'remote_path', None) and getattr(a, 'dispatch', None)):
        die(f'別の機械 ({host}) の{layers.child_word()}は --session (その機械の担当の端末・セッションの名前。担当の連絡の送り手と同じ)・'
            '--dispatch (立てたときの受け取りの担当の id。窓口はこの id 宛てに送る)・--remote-path (その機械の worktree のパス) も書く')
    done_pr_gate([(a.key, ' '.join(str(getattr(a, k, '') or '') for k in ('title', 'note', 'now', 'next')).strip())], getattr(a, 'checked', None), '担当を立てる')
    with StateEdit() as s:
        kids = s.setdefault('children', [])
        if any(c.get('key') == a.key for c in kids):
            die(f'children に {a.key} は既にある。直すのは child edit')
        kids.append({'key': a.key, 'title': a.title, 'repo': a.repo, 'tickets': a.tickets or '',
                     'stage': a.stage, 'phase': a.phase, 'badge': a.badge, 'now': a.now, 'next': a.next, 'note': a.note or ''})
    if getattr(a, 'session', None):
        cfg = load_config()
        new_cfg = {**cfg, 'children': {**(cfg.get('children') or {}), a.key: a.session}}
        if host:
            # 別の機械の担当: 送り・状態・会話の読みは、実行環境のアダプターがこの欄で見分けて、その機械へ振り分ける
            new_cfg['child_hosts'] = {**(cfg.get('child_hosts') or {}),
                                      a.key: {'host': host, 'dispatch': a.dispatch, 'session': a.session, 'path': a.remote_path.rstrip('/')}}
        coord_common.write_json_atomic(CONFIG, new_cfg)
        print(f'config の children に {a.key} ({a.session}) を足した' + (f'。別の機械 {host} の {a.remote_path} で動く (config の child_hosts)' if host else ''))
        # 登録簿もここで書き直す。resume まで待つと、立てたばかりの担当が coord-report・coord-checkpoint で窓口を見つけられない
        print(register_coordinator()[1])
    print(f'{layers.child_word()}のカード {a.key} を足した')
    tie_request(a, f'child:{a.key}')
    # 担当の範囲 (config の child_areas) を同時に書く。無いと送りの範囲の確認が毎回「範囲の外」になる
    # (範囲が空だと、担当の仕事の件を送っても範囲の外と言われる)。--area が無ければ題を範囲にする
    cfg = load_config()
    if a.key not in (cfg.get('child_areas') or {}):
        areas = list(getattr(a, 'area', None) or []) or [a.title]
        coord_common.write_json_atomic(CONFIG, {**cfg, 'child_areas': {**(cfg.get('child_areas') or {}), a.key: areas}})
        print(f"config の child_areas に {a.key}: {' / '.join(areas)} を足した" + ('' if getattr(a, 'area', None) else ' (--area が無いので題を範囲にした)'))
    # worktree の親が窓口か (作るときに worktree の親を付け忘れたもの)。違えばその場で付け直して 1 行出す。止めない
    # 別の機械の担当の worktree はこの機械の一覧に無いので見ない
    if host:
        return
    cfg = load_config()
    note = coord_common.ensure_parent(coord_common.resolve_worktree(a.key, cfg), str(cfg.get('coordinator_worktree') or ''), cfg)
    if note:
        print(note)


RESET_WAIT_S = 1800  # 担当の手が空くのを待つ上限 (秒)


def child_protocol_path():
    """担当の取り決めの文書 (スキルの references/child-protocol.md)"""
    return layers.skill_path('references', 'child-protocol.md')


def child_reset_text(child, handoff):
    """会話を空にした担当への最初の入力"""
    return (f'窓口からです。{child} の会話を空にした{layers.note("child_reset_text")}。続きは引き継ぎの文書から始める。\n'
            f'1. 引き継ぎの文書 {handoff} を全部読む\n'
            f'2. 担当の取り決め {child_protocol_path()} を読む\n'
            f'3. 読んだら、今の作業・次の一手・待っているもの (本人の答え・PR・ほかの担当) を {runtime.cmd("status")} で窓口へ 1 回返す。'
            '引き継ぎの文書と今の worktree (git status・開いた PR) が食い違えば、その所も書く\n'
            'そのあと、引き継ぎの文書の続きから進める')


def child_reset(a):
    """担当の会話を空にし (エージェントの restart_command)、最初の入力で引き継ぎの文書と取り決めを読ませて区切りの通知を 1 回返させる。
    会話が長くなった担当を、同じセッションのまま立て直す (同じ worktree に 2 つ目のセッションを立てない)。
    作業中に会話を空にするコマンドは待ちに積めないので、手が空くのを呼んだ側のコマンドが RESET_WAIT_S 秒まで待ち (待つ間は返らない)、空いてから送り、届いたときだけ続けて入力を送る。
    手が空かなかったとき・コマンドが断られたときは、引き継ぎの文を送らず、終了コードを 0 以外にして「空にできなかった」と出す"""
    cfg = load_config()
    sid = (cfg.get('children') or {}).get(a.child)
    if not sid:
        die(f'{a.child} は config の children に無い')
    if a.child in (cfg.get('child_hosts') or {}):
        die(f"{a.child} は別の機械 ({cfg['child_hosts'][a.child].get('host')}) の{layers.child_word()}。会話を空にするコマンドはその機械の担当へ送れない"
            f'。会話を続けたまま引き継ぎの文書を読ませるか、閉じて立て直す')
    wt = coord_common.resolve_worktree(a.child, cfg)
    handoff = os.path.join(wt or '', coord_common.HANDOFF_DOC)
    if not wt or not os.path.isfile(handoff):
        die(f'引き継ぎの文書が無い: {handoff}。担当に {coord_common.HANDOFF_DOC} を書かせてから流す (会話を空にすると、文書に無いことは戻らない)')
    keys = coord_common.read_open_session_keys(cfg)
    if keys is not None and coord_common.session_gone(sid, keys):
        die(f'{a.child} の{runtime.word("session_place")}がどこにも開いていない。会話を空にする相手が無い (作り直すなら config のセッションを替える)')
    command = agent.restart_command()
    if not command:
        die(f'{agent.name()} に会話を空にするコマンドが無い (エージェントのアダプターの RESTART_COMMAND)')
    d = os.path.join(DASH, 'child-reset')
    os.makedirs(d, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    body = os.path.join(d, f'{a.child}-{stamp}.txt')
    with open(body, 'w', encoding='utf-8') as f:
        f.write(child_reset_text(a.child, handoff))
    log = os.path.join(d, f'{a.child}-{stamp}.log')
    if getattr(a, 'dry_run', False):
        print(f'流さなかった (--dry-run)。送る文: {body}')
        return
    with open(log, 'w', encoding='utf-8') as f:
        started, err = runtime.send_command_then_file_when_idle(cfg, sid, command, RESET_WAIT_S, body, f, label='child-reset')
    if not started:
        die(f'{a.child} の会話を空にできなかった (空にした引き継ぎの文は送っていない): {err}。経過は {log}')
    coord_events.add('coord_send', child=a.child, body=f'[会話を空にする] {command} の後に送る文: {body}')
    print(f'{a.child} の会話を空にした ({command} を送った)。5 秒後に引き継ぎの文書 {handoff} と取り決めを読ませて'
          f' {runtime.word("status_kind")} を 1 回返させる。経過は {log}')


def retro_done(child):
    """担当に振り返りを流した記録 (coord_send に retro_command()) か、振り返りの文書 (retro_files() の形) があるか。
    振り返りのコマンドが決まっていなければ (retro_command() が空)、振り返りは求めないので True"""
    import glob
    command = retro_command()
    if not command:
        return True
    dash = coord_common.DASH  # 呼ぶたびに引く (テストがフォルダを差し替える)
    if any(e.get('kind') == 'coord_send' and e.get('child') == child and str(e.get('body') or '').strip() == command
           for e in coord_events.load(os.path.join(dash, 'events.jsonl')).values()):
        return True
    above = os.path.dirname(os.path.dirname(dash))
    return any(glob.glob(pat.format(above=above, dash=dash, child=child)) for pat in retro_files())


def retro_files():
    """振り返りの文書の保存先の形 (glob)。{dash} は dashboard/、{child} は担当の名前、{above} は窓口のフォルダの 2 つ上のフォルダ。
    レイヤーの値 retro_files (並び) で替える。既定は dashboard/retro-<担当>*.md だけ"""
    return tuple(layers.value('retro_files') or ('{dash}/retro-{child}*.md',))


HAND_AFTER_ARCHIVE = []  # 外した後に送る (state の書き込みの中で送らない)


def child_archive(a):
    """消した担当と閉じた担当のカードを一覧から外し、children_archived に移す (消さない)。消した担当は config の children からも外す。"""
    keys = list(a.keys or [])
    if not keys and not a.done:
        die(f'外す{layers.child_word()}の名前を並べるか、閉じた{layers.child_word()} (phase が done) を全部外すなら --done を付ける')
    cfg = load_config()
    sessions = dict(cfg.get('children') or {})
    # 閉じる担当のブランチの開いた PR (コードホストへの問い合わせは遅いので state のキーの外で先に読む)。渡さないと、閉じた担当の PR が進める人なしで止まる
    pre = read_json(STATE, {})
    pre_targets = set(keys) | ({c.get('key') for c in pre.get('children', []) if c.get('phase') == 'done'} if a.done else set())
    child_prs = archive_open_prs(sorted(pre_targets), cfg)
    pr_notes = []
    with StateEdit() as s:
        kids = s.get('children', [])
        targets = set(keys) | ({c.get('key') for c in kids if c.get('phase') == 'done'} if a.done else set())
        unknown = [k for k in keys if k not in {c.get('key') for c in kids} and k not in sessions]
        if unknown:
            die(f'カードにも config にも無い{layers.child_word()}: {" ".join(unknown)}')
        # チケットの担当は child の欄 (task は「今日の本番」のような見出しのことがある)
        busy = sorted({str(i.get('child') or i.get('task')) for part in ('todo', 'todo_waiting', 'todo_drafts')
                       for i in s.get(part) or [] if str(i.get('child') or i.get('task')) in targets})
        if busy:
            die(f'まだ一覧・待ち・下書き・合図待ちにチケットがある{layers.child_word()}は外さない: {" ".join(busy)} (先にチケットを閉じるか、ほかの{layers.child_word()}に移す)')
        # タスクを持ったまま閉じると、タスクは待っても来ない相手を待ち続ける
        held = [(c, r['id']) for c in sorted(targets) for r in coord_movers.rows_of_child(s, c)]
        rows_to = (getattr(a, 'hand_rows_to', None) or '').strip()
        if held and rows_to:
            # 閉じる担当のタスクを次の担当へ渡す (計画の外の直しにも送信先を付ける)
            mover, err = coord_movers.parse(rows_to if ':' in rows_to or rows_to == 'coord' else f'child:{rows_to}')
            if err:
                die(err)
            mover['at'] = NOW()
            handed = []
            for c in sorted(targets):
                for r in coord_movers.rows_of_child(s, c):
                    r['mover'] = dict(mover, handed_from=c)
                    r['revisit_at'] = coord_movers.default_revisit(mover, time.time()) or r.get('revisit_at')
                    handed.append(dict(r))
            no_pr = coord_common.fix_rows_without_pr(handed)
            print(f"閉じる担当のタスク {len(handed)} 件を {coord_movers.label(mover)} へ移した" + (f"。うち PR の番号が無い直し {len(no_pr)} 件: {' '.join(r['id'] for r in no_pr)}" if no_pr else ''))
            if mover['kind'] == 'child':
                HAND_AFTER_ARCHIVE.append((handed, mover['name']))
        elif held:
            no_pr = coord_common.fix_rows_without_pr([r for c in targets for r in coord_movers.rows_of_child(s, c)])
            die('タスクを持っている担当は外さない: ' + ' '.join(f'{c}:{i}' for c, i in held)
                + (f"\nうち PR の番号が無い直し {len(no_pr)} 件: {' '.join(r['id'] for r in no_pr)}" if no_pr else '')
                + '\n--hand-rows-to <次の担当 / coord> でタスクを移して外す (担当なら自動で送る)。済んだタスクは ledger done で閉じる')
        # 開いた PR を担当なしで残さない。--pr のタスクが無ければ足し、担当が持つタスクは移す (止めない。移す先は --hand-rows-to、無ければ窓口)
        if child_prs is None:
            pr_notes.append(f"開いた PR を {codehost.word('code_host')} から読めなかったので、閉じる担当の PR のタスクを確認していない (coord.py patrol の「--pr のタスクが無い開いた PR」で後から見る)")
        elif child_prs:
            pr_mover, err = coord_movers.parse(rows_to if rows_to and (':' in rows_to or rows_to == 'coord') else (f'child:{rows_to}' if rows_to else 'coord'))
            if err:
                die(err)
            pr_mover['at'] = NOW()
            for c in sorted(targets):
                pr_notes += coord_common.hand_child_prs(s, c, child_prs.get(c, []), pr_mover, NOW())
        # 渡した本人の言葉を持ったまま閉じない。閉じた後は送り直す相手が無く、言葉が止まったまま残る
        # (閉じた担当に残った言葉は、定期的に数え直さないと途中で放置される)
        import coord_owner_words
        hand_to = (getattr(a, 'hand_words_to', None) or '').strip()
        with file_lock(coord_owner_words.TRACE):
            trace = read_json(coord_owner_words.TRACE, {})
            words = sorted(w for w, r in trace.items() if isinstance(r, dict) and r.get('state') in ('routed', 'stuck') and r.get('ref') in targets)
            if words and not hand_to:
                die(f'渡した本人の言葉が片付いていない{layers.child_word()}は外さない: {len(words)} 件 ({" ".join(words[:6])})'
                    '\n片付いていれば words mark <id> --state handled --note "<何で>"、続きがあれば --hand-words-to <今の担当 / coord> で付け替えて外す')
            if words:
                if hand_to != 'coord' and hand_to not in sessions and hand_to not in {c.get('key') for c in kids}:
                    die(f'--hand-words-to の相手 {hand_to} が今の担当にいない (coord なら窓口)')
                for w in words:
                    r = trace[w]
                    trace[w] = {**r, 'state': 'routed', 'ref': hand_to, 'handed_from': r.get('ref'), 'handed_at': time.strftime('%Y-%m-%d %H:%M')}
                    trace[w].pop('resent_s', None)
                write_json_atomic(coord_owner_words.TRACE, trace)
        # 振り返り (retro) を流さずに閉じない。担当する作業がなくなった担当は、振り返りを流してから閉じる
        # (閉じる処理が見ていないと、振り返りが残らない)
        skipped = (getattr(a, 'no_retro', None) or '').strip()
        no_retro = [c for c in sorted(targets) if not retro_done(c)]
        if no_retro and len(skipped) < 10:
            die(f'振り返り (retro) を流していない{layers.child_word()}は外さない: ' + ' '.join(no_retro)
                + f'\n先に coord.py child retro <{layers.child_word()}> で流し、{layers.child_word()}が書き終えてから外す。本人が外すと決めた・{layers.child_word()}のセッションが無いなどで流せないときは '
                  '--no-retro "<理由 (本人の原文と日付など)>" を付ける')
        # 渡した本人の決定に、成果物のどこに入れたかの記録が無いまま閉じない。閉じた後は担当が記録できず、決定が入らないまま消えても分からない
        unmarked = [d for d in coord_decisions.read_rows(DASH) if d.get('child') in targets and not d.get('mark')]
        checked = getattr(a, 'decisions_checked', None)
        if unmarked and not checked:
            die(f'記録の無い本人の決定が {len(unmarked)} 件ある{layers.child_word()}は外さない: ' + ' '.join(sorted({d["child"] for d in unmarked}))
                + '\n  ' + '\n  '.join(f"{d['id']} {str(d.get('title') or '')[:50]}" for d in unmarked[:8])
                + f'\n先に{layers.child_word()}に {layers.skill_path("scripts", "coord-decision")} mark で付けさせるか、窓口が coord.py decisions mark <id> --by-coord "<理由>" で付ける。'
                  '確認した上で閉じるなら --decisions-checked "<どう確認したか>" を付ける')
        # 計画に入れただけ (plan) の決定は、担当の worktree の計画にしか無い。閉じると作られないまま消える。--decisions-checked でも通さない
        plans = coord_decisions.plans_left(coord_decisions.read_rows(DASH), targets, s)
        if plans:
            die(f'計画に入れただけの本人の決定が {len(plans)} 件ある{layers.child_word()}は外さない:\n  '
                + '\n  '.join(f"{d['id']} {str(d.get('title') or '')[:50]}" for d in plans[:8])
                + f'\n作って in で記録し直すか、決定の id を書いたタスクにして (coord.py ledger add … --what "<決定の id> …") '
                  f'ほかの{layers.child_word()}か窓口に持たせてから外す' + layers.note('child_archive_plan'))
        now = time.strftime('%Y-%m-%d %H:%M')
        hosts = dict(cfg.get('child_hosts') or {})
        moved = [dict(c, archived_at=now, archived_note=a.note or '', session=sessions.get(c.get('key')), **({'no_retro': skipped} if c.get('key') in no_retro else {}),
                      **({'host': hosts[c.get('key')]} if c.get('key') in hosts else {}),
                      **({'decisions_checked': checked, 'unmarked_decisions': [d['id'] for d in unmarked if d.get('child') == c.get('key')]} if unmarked else {}))
                 for c in kids if c.get('key') in targets]
        # カードが無く config にだけいた別の機械の担当も、host を記録に残す (残さないと、後でその機械の worktree を名前で引けない)
        carded = {c.get('key') for c in moved}
        moved += [{'key': k, 'archived_at': now, 'archived_note': a.note or '', 'session': sessions.get(k), 'host': hosts[k]}
                  for k in sorted(targets) if k in hosts and k not in carded]
        s['children'] = [c for c in kids if c.get('key') not in targets]
        s.setdefault('children_archived', []).extend(moved)
    gone = [k for k in targets if k in sessions]
    remote = {k: hosts.pop(k) for k in sorted(targets) if k in hosts}
    if gone or remote:
        for k in gone:
            sessions.pop(k)
        coord_common.write_json_atomic(CONFIG, {**cfg, 'children': sessions, **({'child_hosts': hosts} if 'child_hosts' in cfg else {})})
    # 閉じる担当のチケットが開くファイルを記録にコピーする。 worktree を後で消しても、チケットの資料・動画が開けなくなったまま戻せない状態を作らない
    import coord_keep
    after = read_json(STATE, {})
    for k in sorted(targets):
        dirs, files = coord_keep.keep_child_files(after, k, HERE)
        if files:
            print(f'{k} のチケットが開くファイル {files} 件 (フォルダ {dirs} 個) を {coord_keep.KEPT_DIR}/ に記録した')
    for line in pr_notes:
        print(line)
    print(f'{layers.child_word()}のカードを {len(moved)} 枚外した (children_archived に記録)。config の children から {len(gone)} 人外した: {" ".join(sorted(targets))}')
    if not getattr(a, 'keep_worktree', False):
        remove_child_worktrees(sorted(k for k in targets if k not in remote), cfg)
    remove_remote_worktrees(remote, keep=getattr(a, 'keep_worktree', False))
    while HAND_AFTER_ARCHIVE:
        rows, child = HAND_AFTER_ARCHIVE.pop(0)
        hand_rows_to_child(rows, child)


def remove_remote_worktrees(remote, keep=False):
    """外した別の機械の担当の worktree を、レイヤーの登録 REMOTE_WORKTREE_RM ((担当, {host, dispatch, session, path}) → (消したか, 文)) で消す。
    登録を並びの順に呼び、例外を出したものは飛ばして次を呼ぶ (最初に答えた登録の結果を使う)。
    別の機械の worktree は、その機械での片付け (動かしたコンテナを止める・ファイルの持ち主を直す) が要るので、この機械の片付けでは消さない。
    登録が無い・keep (--keep-worktree) なら消さずに 1 行出す。記録のカードの host に残してあるので、後から名前で消せる"""
    fns = [] if keep else layer_hooks('REMOTE_WORKTREE_RM')
    for k, h in remote.items():
        if not fns:
            print(f"{k} は別の機械 ({h.get('host')}) の{layers.child_word()}。その機械の worktree {h.get('path')} は消していない" + layers.note('child_archive_remote'))
            continue
        ok, note = False, '消すのに失敗した'
        for fn in fns:
            try:
                ok, note = fn(k, h)
                break
            except (Exception, SystemExit) as e:  # noqa: BLE001  消せなくても外す流れは止めない
                ok, note = False, f'消すのに失敗した: {e!r}'[:300]
        print(f"{k} の {h.get('host')} の worktree: {note}" + ('' if ok else layers.note('child_archive_remote')))


def remove_child_worktrees(keys, cfg):
    """外した担当の worktree を消す (coord_worktree_gc)。書き換えが残っている物は消さずに理由を出す。(消した名前, [(残した名前, 理由)])。
    消さないと、カードを外しても worktree が実行環境に積もる"""
    try:
        rows = runtime_worktrees(cfg)
    except Exception as e:  # noqa: BLE001  一覧が読めなくても外す流れは止めない
        print(f'worktree の一覧が読めず、外した{layers.child_word()}の worktree を消していない ({repr(e)[:120]})。coord.py worktree gc --apply で後から消す')
        return [], []
    # 窓口の下に結び付いた worktree だけを見る (同じ名前のほかのリポジトリの worktree を消さない)
    mine = coord_worktree_gc.child_paths(rows, cfg.get('coordinator_worktree'))
    removed, kept = [], []
    for k in keys:
        path = mine.get(k)
        if not path:
            continue
        ok, note = coord_worktree_gc.remove(cfg, path)
        if ok:
            removed.append(k)
        else:
            kept.append((k, note))
        print(f'{k} の worktree: {note}')
    for k, why in kept:
        print(f'{k} の worktree を残した: {why}\n  内容を見て、要らなければ、その理由が無くなってから coord.py worktree gc --apply {k}')
    return removed, kept


def worktree_gc(a=None, apply=None, names=None):
    """窓口の下の worktree のうち、カードもセッションも無い物を数え、--apply で消す (書き換えが残る物・どのブランチにも無い commit の物・使っている所がある物は消さない)。
    夜の整理も呼ぶ。{'removed': [名前], 'kept': [[名前, 理由]], 'found': [名前]}"""
    apply = getattr(a, 'apply', False) if apply is None else apply
    names = set(getattr(a, 'names', None) or names or [])
    cfg = load_config()
    rows = runtime_worktrees(cfg)
    cards = {c.get('key') for c in read_json(STATE, {}).get('children') or []}
    found = coord_worktree_gc.candidates(rows, cfg.get('coordinator_worktree'), cards, {str(t) for t in cfg.get('tool_worktrees') or []})
    if names:
        found = [(n, p) for n, p in found if n in names]
    out = {'removed': [], 'kept': [], 'found': [n for n, _ in found]}
    print(f'カードもセッションも無い worktree: {len(found)} 件' + (f' ({" ".join(out["found"][:20])})' if found else ''))
    for n, p in found:
        if apply:
            ok, note = coord_worktree_gc.remove(cfg, p)
        else:
            c = coord_worktree_gc.check(p)
            ok, note = c['ok'], ('消せる' + (' (生成物ごと)' if c['force'] else '') if c['ok'] else c['reason'])
        if not ok:
            out['kept'].append([n, note])
        elif apply:
            out['removed'].append(n)
        print(f'  {n}: {note}')
    if found and not apply:
        print('消すなら coord.py worktree gc --apply' + (' ' + ' '.join(sorted(names)) if names else ''))
    return out


def intake(a):
    """毎日のエントリーポイント (議事録・チャット) を読み直した記録。INTAKE-DUE はこれで止まる"""
    if a.sub == 'list':
        for r in coord_common.intake_rows()[-(a.limit or 10):]:
            print(f"{r['at']} 拾った {r['picked']} 件 / 読んだ: {' / '.join(r['read'])} / 地図: {r.get('map') or '-'} {r.get('note') or ''}")
        return
    reads = [r.strip() for r in (a.read or []) if r and r.strip()]
    if not reads:
        die('--read に、読んだものを 1 つずつ書く (議事録の題か URL・チャットのチャンネルと期間)')
    # 議事録を読んだ回は、会議ごとの突き合わせの表を自動で確認する (coord_intake.py)
    pairs = []
    for m in a.minutes or []:
        ref, sep, table = m.partition('=')
        if not sep or not os.path.isfile(os.path.expanduser(table)):
            die(f'--minutes は <議事録の URL か ID>=<突き合わせの表のファイル> の形: {m}')
        with open(os.path.expanduser(table), encoding='utf-8') as f:
            pairs.append((ref, f.read()))
    if coord_intake.needs_minutes(reads) and not pairs:
        die('議事録を読んだ回は、会議ごとに --minutes "<議事録の URL>=<突き合わせの表 .md>" を付ける。表は、やると言ったこと・決めたことを '
            '1 行ずつ並べ、最後の列にタスクの id か「タスクは不要: <理由>」を書く。ファイルの 1 行目は「文字起こしの最後: <時刻>」' + (f' (形は {x})' if (x := minutes_table_example()) else '') + '。'
            '新しい議事録が無かった回は --read に「新規なし」と書く')
    if pairs:
        st = read_json(STATE, {})
        # 閉じたタスク (ledger_done) も作業の記録にあるタスクとして数える (拾ってすぐ済んだ件)
        ledger_ids = {r.get('id') for rows in list((st.get('ledger') or {}).values()) + [st.get('ledger_done') or []] if isinstance(rows, list)
                      for r in rows if isinstance(r, dict) and r.get('id')}
        errs = coord_intake.check_minutes(pairs, ledger_ids)
        if errs:
            die('議事録の突き合わせが済んでいない (記録しなかった):\n  ' + '\n  '.join(errs[:20]) + (f'\n  ほか {len(errs) - 20} 件' if len(errs) > 20 else ''))
    row = {'at': time.strftime('%Y-%m-%d %H:%M'), 'read': reads, 'picked': a.picked or 0, 'map': a.map, 'note': a.note or '',
           **({'minutes': [m for m in a.minutes]} if pairs else {})}
    with open(os.path.join(DASH, coord_common.INTAKE_LOG), 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    print(f"材料の読み直しを記録した: 読んだ {len(reads)} 件・拾った {row['picked']} 件")


# ---- ledger ----


def first_look():
    """タスクの見直しの既定の時刻 (coord_movers.FIRST_LOOK_S 後)"""
    return coord_movers.first_look(time.time())


def night(a):
    """夜の整理 (coord_night.py)。run: 片付けとコンテナの整理 (machine.word('container_tidy')) を流して作業の記録の担当へ頼む / record: 担当の結果を残す / report: 朝のチケットのファイルを書く"""
    day = a.day or coord_night.night_day(time.localtime())
    report = coord_night.read_report(day)
    if a.sub == 'record':
        report['steward'] = {**(report.get('steward') or {}), 'done_at': NOW(), 'picked': a.picked or 0, 'closed_rows': a.closed_rows or 0,
                             'linked': a.linked or 0, 'note': a.note or '', 'items': [os.path.abspath(i) for i in a.item or []]}
        missing = [i for i in report['steward']['items'] if not os.path.isfile(i)]
        if missing:
            die(f'チケットの下書きが無い: {" ".join(missing)}')
        coord_night.write_report(day, report)
        print(f"夜の整理 ({day}) の担当の結果を残した。朝 {(load_config() or {}).get('night_report_at') or coord_night.report_at()} に窓口へ渡る")
        return
    if a.sub == 'report':
        item = coord_night.summary_item(day, report)
        if item is None:
            print('NO-ITEM')  # 本人が決める件が無い朝はチケットを作らない (窓口への報告だけ)
            return
        path = os.path.join(coord_night.NIGHT_DIR, f'{day}.item.json')
        write_json_atomic(path, {'item': item})
        print(path)
        return
    if report.get('tidy') and not a.force:
        die(f'{day} の夜の整理はもう流した ({coord_night.report_path(day)})。流し直すなら --force')
    now_s = time.time()
    backup = coord_night.backup_state(STATE, day)
    before_kb = os.path.getsize(STATE) // 1024
    state = read_json(STATE, {})
    cfg = load_config() or {}
    archive, busy = coord_night.closed_children(state, read_json(LIVE, {}).get('children') or {}, now_s,
                                                {cfg.get(k) for k in ('ledger_steward', 'intake_steward', 'auditor')} - {None})
    # 振り返りを流していない担当は、セッションが残っていれば今夜は振り返りを流すだけにして、外すのは次の夜に回す。
    # セッションが無い担当 (本人が消した) は流せないので、理由を書いて外す
    retro_sent, no_session = [], []
    for k in [k for k in archive if not retro_done(k)]:
        if (cfg.get('children') or {}).get(k):
            try:
                child_retro(argparse.Namespace(key=k))
                retro_sent.append(k)
            except (SystemExit, Exception):  # noqa: BLE001  送れなければ流せない担当として外す (夜の整理は止めない)
                no_session.append(k)
        else:
            no_session.append(k)
    archive = [k for k in archive if k not in retro_sent]
    if archive:
        child_archive(argparse.Namespace(keys=archive, done=False, note='夜の整理で外した',
                                         no_retro=('夜の整理: セッションが無く振り返りを流せない (' + ' '.join(no_session) + ')') if no_session else None))
    # カードもセッションも無い worktree を消す (閉じた担当の worktree が積もらないように。書き換えが残る物は残して朝の報告に出す)
    try:
        gc = worktree_gc(apply=True)
    except Exception as e:  # noqa: BLE001  夜の整理は止めない
        gc = {'error': repr(e)[:200]}
    with StateEdit() as s:
        cfg = load_config() or {}
        active = {c.get('key') for c in s.get('children') or [] if c.get('phase') != 'done'} & set(cfg.get('children') or {})
        dropped, closed = coord_night.drop_unreachable_rules(s, active)
        moved = coord_night.slim_questions(s, now_s)
        stale = coord_night.stale_rows(s, now_s)
        linked, open_rows = coord_night.linked_rows(s)
        overdue = coord_night.overdue_checks(s, NOW())
    with file_lock(STATE):
        coord_closed.compact(STATE)  # 書き直しで残った古い行を片付ける
    plans = [r['id'] for r in coord_decisions.due_plans(coord_decisions.read_rows(DASH), NOW())]
    if moved:
        with open(os.path.join(coord_night.NIGHT_DIR, coord_night.DETAIL_FILE), 'a', encoding='utf-8') as f:
            for m in moved:
                f.write(json.dumps({**m, 'moved_at': NOW()}, ensure_ascii=False) + '\n')
    report['tidy'] = {'at': NOW(), 'backup': backup, 'archived_children': archive, 'kept_children': busy, 'retro_sent': retro_sent, 'rules_dropped': dropped, 'rules_closed': closed,
                      'slimmed_questions': len(moved), 'state_kb_before': before_kb, 'state_kb_after': os.path.getsize(STATE) // 1024,
                      'stale_rows': [f'{sec}/{i}' for sec, i in stale], 'overdue_checks': overdue, 'linked_rows': linked, 'open_rows': open_rows, 'due_plans': plans, 'worktrees': gc}
    # 送り先の決まり: 前の日に、注意が出たのに作業中の担当へ積んだ依頼を数える (朝の報告に出す)
    import coord_route_rule
    import datetime
    prev = (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
    n_warned, by_child = coord_route_rule.day_count(DASH, prev)
    report['tidy']['route_warned'] = {'day': prev, 'count': n_warned, 'by': by_child}
    # 本人がボタンで差し戻した窓口の返事 (前の日の種類ごとの数。同じ種類が 1 日 3 回を超えたら朝の報告に出る)
    import coord_chat_flags
    report['tidy']['chat_flags'] = {'day': prev, 'counts': coord_chat_flags.day_counts(prev)}
    report['containers'] = night_containers(a.no_containers)
    coord_night.write_report(day, report)
    print(json.dumps(report, ensure_ascii=False, indent=1)[:3000])
    steward = (load_config() or {}).get('ledger_steward')
    if a.no_steward:
        return
    if not steward or steward not in ((load_config() or {}).get('children') or {}):
        report['steward'] = {'error': f'作業の記録の担当 (config の ledger_steward: {steward or "なし"}) が動いている担当にいない'}
    elif deliver(steward, None, coord_night.steward_text(day, os.path.join(HERE, 'coord.py'), report), False) != 0:
        report['steward'] = {'error': f'{steward} へ送れなかった'}
    else:
        report['steward'] = {'sent_at': NOW(), 'to': steward}
    coord_night.write_report(day, report)
    print(f"作業の記録の担当: {report['steward']}")


def topics_cmd(a):
    if a.sub == 'check':
        cfg = load_config() or {}
        days = coord_topics.read_days(coord_topics.topics_dir(cfg))
        day = next((d for d in days if d['date'] == a.date), None) if a.date else (days[0] if days else None)
        if not day:
            die(f'トピックのファイル {a.date or "(新しい日)"} が無い')
        bad = coord_topics.check_rows(day)
        for name, parts in bad:
            print(f"{name}: 文脈の行が欠けている ({' / '.join(parts)})")
        if bad:
            die(f"{day['date']} の {len(bad)} 行に文脈の行が無い。行の下に字下げで「文脈: {coord_topics.CONTEXT_HELP}」を書いてから出す")
        print(f"{day['date']}: 全部の行に文脈の行がある")
        return
    if a.sub == 'pushbacks':
        for r in coord_topics.pushback_stats(load_config() or {}):
            print(f"{r['date']}: 行 {r['rows']} (文脈あり {r['with_context']})・差し戻し {r['pushbacks']} 件 / {r['pushed_rows']} 行 (文脈ありの行に {r['pushbacks_with_context']} 件)")
        return
    if a.sub == 'routed':
        try:
            coord_topics.routed([coord_topics.canonical_id(i) for i in a.ids], a.to, bundle=a.bundle)
        except KeyError as e:
            die(str(e))
        print(f"{' / '.join(coord_topics.label(i) for i in a.ids)}{f' (まとめ「{a.bundle}」)' if a.bundle else ''} を {a.to} に振ったと残した")
        return
    if a.sub == 'result':
        try:
            coord_topics.research_result(coord_topics.canonical_id(a.id), a.text, a.by)
        except (KeyError, ValueError) as e:
            die(str(e))
        print(f'{coord_topics.label(a.id)} に詳細調査の結果を戻した。行は押していない行に戻り、本人が読んで選ぶ')
        return
    if a.sub == 'reply':
        try:
            coord_topics.reply(load_config() or {}, coord_topics.canonical_id(a.id), a.text, a.by)
        except (KeyError, ValueError) as e:
            die(str(e))
        print(f'{coord_topics.label(a.id)} に返事を残した。本人の画面の行に出る')
        return
    v = coord_topics.view(load_config() or {})
    for day in v['days']:
        for g in day['groups']:
            for r in g['rows']:
                d = r['decision'] or {}
                if not d or (d.get('choice') in coord_topics.NOTIFY and not d.get('routed')) or r['waiting'] == '返事待ち':
                    state = '返事待ち: 本人のコメントに topics reply で返す' if r['waiting'] == '返事待ち' else coord_topics.choices().get(d.get('choice'), '未')
                    print(f"{coord_topics.cli_id(r['id'])} ({r['label']}) [{state}] {g['name']} {r['source']} {r['who']}: {r['text']}")
    print(f"押していない行: {v['undecided']}")


def night_containers(skip):
    """2 時間以上動いておらず、待ちか済みの担当のコンテナのまとまりを止める (coord-resources reclaim。止めるだけで消さない)。
    この PC がコンテナを使わなければ流さない"""
    if skip or not machine.has_containers():
        return {'skipped': True}
    try:
        stacks = coord_common.stoppable_stacks()
    except Exception as e:  # noqa: BLE001  コンテナの状態が読めなくても片付けの結果は残す
        return {'stopped': [], 'error': f'状態を読めない: {str(e)[:200]}'}
    if not stacks:
        return {'stopped': [], 'note': f"止めてよい{machine.word('container')}の{machine.word('container_group')}が無い"}
    need = sum(x.get('mem_bytes') or 0 for x in stacks) / 2 ** 30 * 0.99
    r = subprocess.run([coord_resources_cli(), 'reclaim', '--need', f'{need:.2f}', '--apply'], capture_output=True, text=True, timeout=600)
    out = {'stopped': [x.get('child') or x.get('project') for x in stacks] if r.returncode == 0 else [], 'freed_gib': round(need, 1) if r.returncode == 0 else 0}
    if r.returncode != 0:
        out['error'] = (r.stderr or r.stdout).strip()[-300:]
    return out


def add_owner_ask(what, source, chat_at=None):
    with StateEdit() as s:
        rows = s.setdefault('ledger', {}).setdefault(OWNER_ASKS, [])
        joined = coord_common.add_to_open_ask(rows, what, source, time.time())
        row = joined or owner_ask_row(what, source, time.time())
        if chat_at:
            row['chat_at'] = chat_at
        if not joined:
            row.setdefault('mover', {'kind': 'coord', 'at': NOW()})
            if any(r['id'] == row['id'] for r in rows):
                row['id'] += f'-{len(rows)}'
            rows.append(row)
    print(f"同じチケットの指摘の追跡 {row['id']} が開いているので、そこへ書き足した (coord.py asks)" if joined else
          f"本人の指摘の追跡に {row['id']} を足した (coord.py asks)")


def asks_edit(a):
    """閉じた本人の指摘の答え (closed_note) を直す。前の文と時刻を履歴に残す"""
    if not a.id or not a.answer:
        die('coord.py asks edit <指摘の id> --answer "<直した答え>"')
    with StateEdit() as s:
        rows = [r for r in s.get('ledger_done', []) if r.get('section') == OWNER_ASKS and r.get('id') == a.id]
        if len(rows) != 1:
            die(f'閉じた本人の指摘に {a.id} が {len(rows)} 件ある (まだ開いている指摘は ledger done で閉じる)')
        r = rows[0]
        before = r.get('closed_note')
        r.setdefault('closed_note_history', []).append({'at': NOW(), 'before': before})
        r['closed_note'] = a.answer
    print(f'{a.id} の答えを直した\n  前: {before}\n  後: {a.answer}')


def asks(a):
    if getattr(a, 'sub', None) == 'edit':
        return asks_edit(a)
    s = read_json(STATE, {})
    rows = s.get('ledger', {}).get(OWNER_ASKS, [])
    print(f'答えも作業もまだの本人の指摘: {len(rows)} 件')
    for r in rows:
        print(f"  {r['id']} [{r.get('status')}] {r.get('what')} (元: {r.get('from')}。次に見る {r.get('revisit_at')})")
    closed = [r for r in s.get('ledger_done', []) if r.get('section') == OWNER_ASKS][-a.limit:]
    print(f'閉じた本人の指摘 (直近 {len(closed)} 件)')
    for r in closed:
        print(f"  {r['id']} {r.get('what')} → {r.get('closed_note')}")


# ---- decisions (担当ごとの本人の決定の記録と、定期の確認し直し) ----


def decisions_list(a):
    rows = coord_decisions.read_rows(DASH)
    print('\n'.join(coord_decisions.list_lines(rows, [a.child] if a.child else sorted({r['child'] for r in rows}), a.all, how=coord_decisions.coord_how)))


def decisions_show(a):
    """本人の答えの全文。決定の id・答えの番号 (d<番号>)・チケットの id で引く。担当へ渡していない答えも引く"""
    rows = coord_decisions.read_rows(DASH)
    rows = rows + coord_decisions.answer_rows(DASH, rows)
    for key in a.ids:
        found = coord_decisions.find_rows(rows, key) or die(f'{key} への本人の答えが無い')
        print('\n'.join(coord_decisions.full_text(r) for r in found))


def decisions_mark(a):
    """窓口が担当の代わりに決定の扱いを記録する。担当が記録できないとき (スクリプトの不具合・担当が閉じた) に使い、理由を記録に残す"""
    rows = coord_decisions.read_rows(DASH)
    row = next((r for r in rows if r['id'] == a.row_id), None)
    if row is None:
        die(f'{a.row_id} が作業の記録に無い')
    # 窓口の worktree で、入れた場所が git に残るかと引用がそのファイルにあるかを確認する
    mark, errors = coord_decisions.mark_from_args(a, cwd=load_config().get('coordinator_worktree'), by='coordinator', by_reason=a.by_coord)
    if errors:
        die('記録しなかった:\n  ' + '\n  '.join(errors))
    whole = coord_decisions.text_before_mark(row, mark)
    if whole:
        print(whole)
    coord_decisions.set_mark(DASH, a.row_id, None, mark, time.strftime('%Y-%m-%d %H:%M:%S'))
    print(f"{a.row_id} に窓口が記録した ({mark['kind']})")


def decisions_add(a):
    """窓口のチャットの本人の発言を、担当の決定の記録か本人の指摘の追跡に書き写す。書き写さない発言は skip-chat で理由を残す"""
    if not coord_decisions.CHAT_AT.fullmatch(a.chat_at):
        die('--chat-at は発言の時刻 "YYYY-MM-DD HH:MM" (coord-transcript coordinator --who owner の時刻)')
    if a.ask:
        add_owner_ask(f'窓口のチャット {a.chat_at[:16]}「{coord_cut.cut(a.quote, 80, coord_cut.chat_how(a.chat_at))}」', f'chat {a.chat_at[:16]}', chat_at=a.chat_at)
        return
    unknown = [c for c in a.child if c not in load_config()['children']]
    if unknown:
        die(f'{layers.child_word()}が config.json に無い: {", ".join(unknown)}')
    added = coord_decisions.add_chat_rows(DASH, a.chat_at, a.quote, a.child, NOW())
    print(f'{layers.child_word()}の決定の記録に {len(added)} 件足した ({", ".join(added) or "もうある"})。{layers.child_word()}へは send --owner-words で原文を送り、'
          f'末尾に「{layers.skill_path("scripts", "coord-decision")} mark <決定の id>」で記録するよう書く')


def minutes_table_example():
    """議事録の突き合わせの表のサンプルの場所 (レイヤーの値 minutes_table_example)。無ければ空 (サンプルを出さない)"""
    return layers.value('minutes_table_example') or ''


def improvement_means():
    """同じ差し戻しを減らす改善の種類の並び (案内の文に出す)。止めるチェックを足すかは窓口のチェックの決まりに従う"""
    return '注意・自動化・作業の流れ・決まり'


def retro_command():
    """担当を閉じる前に流す振り返りのコマンド (担当のエージェントに打つ文)。レイヤーの値 retro_command。空なら振り返りを求めない"""
    return layers.value('retro_command') or ''


def child_retro(a):
    """消す前の振り返り (retro_command()) を担当のセッションに流す。コマンドは頭書きを付けずにそのまま送り
    (なぜ頭書きを付けないかはエージェントのアダプターの決まり)、本人の書き込みと取り違えないよう先に記録する"""
    command = retro_command()
    if not command:
        die('振り返りのコマンドが決まっていない (レイヤーの値 retro_command)。振り返りを流さずに child archive で外す')
    cfg = load_config()
    sid = (cfg.get('children') or {}).get(a.key)
    if not sid:
        # 窓口が先にカードを外した担当 は、外したカードに残るセッションへ流す。別の機械の担当なら、カードの host で振り分け直す
        card = next((c for c in reversed(read_json(STATE, {}).get('children_archived', [])) if c.get('key') == a.key and c.get('session')), None)
        sid = card.get('session') if card else None
        if card and isinstance(card.get('host'), dict):
            cfg = {**cfg, 'children': {**(cfg.get('children') or {}), a.key: sid}, 'child_hosts': {**(cfg.get('child_hosts') or {}), a.key: card['host']}}
    if not sid:
        die(f'{layers.child_word()} {a.key} が config.json にも外したカードにもない。いる{layers.child_word()}: {", ".join(cfg.get("children") or {})}')
    keys = coord_common.read_open_session_keys(cfg)
    if keys is not None and coord_common.session_gone(sid, keys):
        die(f'{a.key} のセッションがどこにも開いていないので振り返りを流せない (worktree を閉じた後)。振り返りを飛ばして child archive {a.key} で外す')
    remember_sent(a.key, command)
    code = chat_send(cfg, sid, command)
    coord_events.add('coord_send', child=a.key, body=command)
    if code != 0:
        die(f'{a.key} に retro を送れなかった')
    print(f'{a.key} に retro を流した')


def chat_flag_cmd(a):
    """本人が返事の差し戻しのボタンで押した件 (coord_chat_flags)。list で開いている件 (--all で全部)、done <id> で答え直したと閉じる"""
    import coord_chat_flags
    import coord_todo_cmd
    if a.sub == 'done':
        if not a.id:
            die('閉じる差し戻しの id が要る (coord.py chat-flag list で見る)')
        answer_at = a.answer_at
        if not answer_at:  # 引いて答え直した返事は同じ組に入る。組の返事が押した後なら、その時刻を飛ぶ先にする
            f0 = coord_chat_flags.merged(coord_chat_flags.read_rows()).get(a.id) or {}
            if f0.get('where') == 'chat':
                import coord_chat
                p = next((x for x in coord_chat.view()['pairs'] if x.get('at') == f0.get('pair_at')), {})
                answer_at = p.get('reply_at') if str(p.get('reply_at') or '') > str(f0.get('at')) else None
        item, back, others = None, False, []
        rows = coord_chat_flags.merged(coord_chat_flags.read_rows())
        if a.id in rows and not rows[a.id]['done'] and coord_chat_flags.flagged_item(read_json(STATE, {}), a.id):
            # 差し戻しで一覧から下げたチケット。返事が書き直してあれば元の場所へ戻す。戻してから閉じる (先に閉じると、戻せなかった時にチケットが待ちに残る)
            with StateEdit() as s:
                item = coord_chat_flags.flagged_item(s, a.id)
                stay = coord_chat_flags.not_answered_again(item) if item else ''
                if stay:
                    die(f"{a.id} を閉じず、{item['id']} も一覧へ戻さなかった: {stay}。todo edit {item['id']} --field reply で答えを書き直してから流す "
                        f"(要らなくなったチケットなら todo close {item['id']})")
                others = [x for x in item['flag_wait']['ids'] if x != a.id and x in rows and not rows[x]['done']] if item else []
                if item and not others:
                    back = coord_chat_flags.restore_item(s, item, time.strftime('%Y-%m-%d %H:%M:%S'), read_json(ANSWERS, []))
                    if back:
                        s['todo'] = coord_todo_cmd.sort_todo(s['todo'])
        try:
            f = coord_chat_flags.close(a.id, answer_at=answer_at, note=a.note or '')
        except (KeyError, ValueError) as e:
            die(str(e))
        if item:
            print(f"{item['id']} を待ちから一覧へ戻した" if back else f"{item['id']} は待ちのまま: 開いている差し戻しがまだある ({' '.join(others)})" if others
                  else f"{item['id']} は一覧へ戻していない: {item['waiting_reason']}")
        print(f"{a.id} ({coord_chat_flags.KINDS.get(f['kind'], f['kind'])}) を閉じた。本人の画面のラベルは「答え直した {str(f['done']['answer_at'])[slice(11, 16)]}」に変わる")
        return
    flags = coord_chat_flags.merged(coord_chat_flags.read_rows()).values()
    shown = [f for f in flags if a.all or not f['done']]
    if not shown:
        print('開いている差し戻しは無い' if not a.all else '差し戻しは無い')
        return
    for f in shown:
        where = f"チケット {f.get('item_id')}" if f['where'] == 'item' else f"組 {str(f.get('pair_at'))[slice(5, 16)]}"
        state = f"閉じた {str(f['done']['at'])[slice(5, 16)]}" if f['done'] else f"開いている (通知し直し {len(f['told'])} 回)"
        notes = [x for x in [f.get('note')] + [n['note'] for n in f['notes']] if x]
        print(f"{f['id']} {str(f['at'])[slice(5, 16)]} {coord_chat_flags.KINDS.get(f['kind'], f['kind'])} {where} {state}: {coord_cut.cut(f.get('said') or f.get('title'), 80, coord_cut.item_how(f.get('item_id')) if f['where'] == 'item' else coord_cut.chat_how(f.get('pair_at')))}"
              + (f" / 一言: {' / '.join(notes)}" if notes else ''))


def rejections_request(a):
    """本人のコメントを分け役 (経緯を知らない別の判定役) に分けさせる依頼文を 1 まとまり出す"""
    text = coord_rejections.make_request(a.limit)
    if not text:
        print('まだ分けていないコメントは無い')
        return
    w = agent.subagent_words()
    print(f"次の線から下の文だけを、{w['how']} の prompt にそのまま入れる (前置きを足さない)。"
          f"返ってきた {w['id']} を coord.py rejections record --agent-id <id> で残す\n----- ここから分け役に渡す文 -----\n" + text)


def rejections_record(a):
    n, errors = coord_rejections.record(a.agent_id)
    if errors:
        die('残さなかった: ' + ' / '.join(errors))
    left = coord_rejections.summary()['unclassified']
    print(f'{n} 件を分けて残した。まだ分けていないコメント {left} 件' + ('。続けて rejections request で次のまとまりを頼む' if left else ''))


# ---- reports (担当の進捗。inbox に入れず、窓口が空いたときに読む) ----


def reports_done(a):
    """報告に書いた依頼が、窓口のほかの道 (送り・一覧の取り込み) で片付いたら、処理待ち (BUSY-DUE) に数えないようにする。報告は未読のまま残す。
    片付いた依頼で処理待ち (BUSY-DUE) が鳴り続けないようにする"""
    import coord_busy  # noqa: E402  報告のキーは処理待ちの数え方と同じものを使う
    if not (a.child and a.at and a.note.strip()):
        die('coord.py reports done <担当> "<報告の時刻の頭>" --note "<何で片付いたか>"')
    rows = unread_reports().get(a.child) or []
    hit = [r for r in rows if str(r.get('at') or '').startswith(a.at)]
    if not hit:
        die(f"{a.child} の未読の報告に {a.at} で始まる時刻のものが無い。coord.py reports --peek で時刻を見る")
    with file_lock(coord_common.REPORTS_ANSWERED):
        done = read_json(coord_common.REPORTS_ANSWERED, {})
        for r in hit:
            done[coord_busy.report_key(a.child, r)] = {'note': a.note, 'at': NOW()}
        write_json_atomic(coord_common.REPORTS_ANSWERED, done)
    print(f"{a.child} の報告 {len(hit)} 件の依頼を片付いたとした (処理待ちに数えない。報告は未読のまま): {a.note}")


def reports(a):
    if getattr(a, 'sub', None) == 'done':
        return reports_done(a)
    start = read_json(REPORTS_READ, {})
    unread = unread_reports()
    if not unread:
        print('未読の報告はない')
    for name, rows in unread.items():
        print(f'== {name} ({len(rows)} 件)')
        for r in rows:
            print(f"  [{r.get('at')}] {r.get('text')}")
    if unread and not a.peek:
        # 既読にする前に、タスクの報告を state.json に書き写す (監視は既読の位置より後だけを見るので、先に既読にするとタスクの今の文が古いまま残る)
        try:
            coord_movers.take_row_reports(STATE, 'coord.py reports')
        except ledger_central.LedgerUnavailable as e:
            die(f'報告を既読にしなかった (タスクの記録の保存先の中央が使えず、タスクに書き写せない。中央が戻ったら読み直す): {e}')
        # 読んだ分だけ進める (表示の後に担当が足した行を既読にしない)
        with file_lock(STATE):
            seen = read_json(REPORTS_READ, {})
            write_json_atomic(REPORTS_READ, {**seen, **{name: max(seen.get(name, 0), start.get(name, 0) + len(rows)) for name, rows in unread.items()}})


def unread_reports_report():
    unread = unread_reports()
    count = sum(len(r) for r in unread.values())
    print(f'未読の進捗の報告: {count} 件 (coord.py reports で読む)')
    return [f'未読の報告 {count} 件'] if count else []


# ---- answers ----


def pending_answers():
    return [(i, x) for i, x in enumerate(read_json(ANSWERS, [])) if not x.get('processed_at')]


def answer_note(idx, answer, state):
    """答えに添えて窓口に見せる注意 (替わる前の内容への答え・コミットの記録が無かった答え)。無ければ空"""
    return (coord_press.late_note(idx, answer, state) or coord_press.no_commit_note(answer)).replace('\n', '\n    ')


def answers_pending(a):
    rows = pending_answers()
    if not rows:
        print('未処理の回答はない')
    state = read_json(STATE, {})
    titles = {t['id']: t['title'] for t in state.get('todo', []) + state.get('questions', [])}
    for i, x in rows:
        note = answer_note(i, x, state)
        title = titles.get(x['question_id']) or (f"依存の図のカード「{x['about'].get('card')}」への指摘" if isinstance(x.get('about'), dict) else '?')
        print(f"[{i}] {x['at']} {x['question_id']} ({title})\n    選択: {' / '.join(x.get('choices', [])) or '-'}\n    記述: {x.get('note') or '-'}" + (f'\n    {note}' if note else ''))


def answers_latest(a):
    """チケットの最新の答え。本人や担当へ「答えた・答えていない」と言う前に引く"""
    answers, state = read_json(ANSWERS, []), read_json(STATE, {})
    ids = list(a.ids or [])
    if a.text:
        ids += [i for i in coord_common.mentioned_items(a.text, answers, state) if i not in ids]
    if not ids:
        rows = list(enumerate(answers))[-a.n:]
        print(f'最新の答え {len(rows)} 件 (全 {len(answers)} 件):')
        for i, x in reversed(rows):
            print(f"  {x.get('question_id')}: {coord_common.answer_line(i, x)}")
        return
    print('\n'.join(coord_common.latest_answer_lines(ids, answers, state, per_item=a.n)))


def answers_show(a):
    answers = read_json(ANSWERS, [])
    for idx in a.idx:
        if not 0 <= idx < len(answers):
            die(f'answers[{idx}] がない (0〜{len(answers) - 1})')
        x = answers[idx]
        note = answer_note(idx, x, read_json(STATE, {}))
        print(f"[{idx}] {x.get('at')} {x.get('question_id')}\n    選択: {' / '.join(x.get('choices') or []) or '-'}\n    記述: {x.get('note') or '-'}"
              f"\n    処理: {x.get('processed_at') or '未処理'} / 渡し: {x.get('relayed_at') or '-'} {x.get('relayed_to') or ''}" + (f'\n    {note}' if note else ''))


def answers_adopt(a):
    """替わる前の内容を見て選んだ物を、窓口が今の内容と比べて、本人の答えにする"""
    with file_lock(ANSWERS):
        ans, state = read_json(ANSWERS, []), read_json(STATE, {})
        if not 0 <= a.idx < len(ans):
            die(f'answers[{a.idx}] がない (0〜{len(ans) - 1})')
        errors = coord_press.adopt_errors(ans[a.idx], coord_press.any_item(state, ans[a.idx].get('question_id')), ans, a.compared)
        if errors:
            die(f'answers[{a.idx}] を今の内容への答えにしなかった: ' + ' / '.join(errors) + '。何が替わったかを書いて、窓口が合わせる')
        coord_press.adopt(ans[a.idx], a.compared)
        write_json_atomic(ANSWERS, ans)
    print(f"answers[{a.idx}] を今の内容への答えにした: {' / '.join(ans[a.idx]['choices'])}")


def answers_done(a):
    with file_lock(ANSWERS):
        ans = read_json(ANSWERS, [])
        for idx in a.idx:
            if not 0 <= idx < len(ans):
                die(f'answers[{idx}] がない (0〜{len(ans) - 1})')
        if getattr(a, 'track', False):
            for idx in a.idx:
                if not ans[idx].get('choices') or ans[idx]['choices'][0] == 'コメント':
                    add_owner_ask(coord_cut.cut(ans[idx].get('note'), 200, coord_cut.answer_how(idx)), f"answers[{idx}] {ans[idx]['question_id']}")
        no_relay = (getattr(a, 'no_relay', None) or '').strip()
        for idx in a.idx:
            ans[idx]['processed_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
            if no_relay and not ans[idx].get('relayed_at'):
                ans[idx]['no_relay'] = no_relay
            print(f"answers[{idx}] {ans[idx]['question_id']} を処理済みにした")
        write_json_atomic(ANSWERS, ans)
    after_answers_processed(a.idx)
    # 選択肢の答えを処理したら、そのチケットを一覧から閉じる
    unblock_after_answer(sorted({ans[i]['question_id'] for i in a.idx if ans[i].get('question_id')}))
    decided_ids = {ans[i]['question_id'] for i in a.idx if ans[i].get('choices') and ans[i]['choices'][0] != 'コメント'}
    if decided_ids:
        with StateEdit() as s:
            closed = close_answered_items(s, read_json(ANSWERS, []), decided_ids)
        for i in closed:
            print(f'{i} は答え済みなので一覧から閉じた')
        for i in sorted(decided_ids - set(closed)):
            if any(t.get('id') == i for t in read_json(STATE, {}).get(coord_common.TODO_WAITING) or []):
                print(f'{i} は選択に文が添えてあったので、閉じずに本人に見えない待ちへ移した。文に応えた結果で出し直す (todo edit {i} --field reply) か、'
                      f'応えた先を書いて閉じる (todo close {i} --note "<文への返し>")')
    # コメントだけの回答を処理済みにしても、チケットは一覧に出し直さない。出し直すのは窓口が todo edit で内容を書き直したときだけ
    # (処理済みにした時刻で revised_at を上げると、同じ内容のチケットがコメントの数秒後に一覧へ戻る)


# ---- scheduled_checks ----


def check_list(a):
    rows = read_json(STATE, {}).get('scheduled_checks', [])
    if not rows:
        print('予定の点検はない')
    if getattr(a, 'open', False):
        rows = [c for c in rows if not c.get('done')]
    for c in rows:
        mark = '済' if c.get('done') else (f"着手中 ({c['started_until']} まで)" if str(c.get('started_until') or '') > NOW() else '期限切れ' if c['due'] <= NOW() else '予定')
        print(f"[{mark}] {c['id']} {c['due']} 担当 {c['owner']}: {c['what']}" + (f" — {c['note']}" if c.get('note') else ''))


def check_add(a):
    with StateEdit() as s:
        if any(c['id'] == a.id for c in s['scheduled_checks']):
            die(f'{a.id} は既にある')
        s['scheduled_checks'].append({'id': a.id, 'due': a.due, 'owner': a.owner, 'what': a.what, 'done': False})
    print(f'点検 {a.id} ({a.due}) を足した')


CHECK_START_MAX_S = 3 * 3600


def check_start(a):
    """点検を任せた先 (別の判定役・担当) の結果を待つ間、until まで期限の点検に数えない。
    任せた先が動いている間に、止まる前の検査が同じ点検を「手が空いている」と差し戻し続けないようにする。
    着手中のまま黙って置かないよう、until は 3 時間先まで。過ぎればまた期限の点検に戻る"""
    try:
        until = time.mktime(time.strptime(a.until, '%Y-%m-%d %H:%M'))
    except ValueError:
        die('--until は "YYYY-MM-DD HH:MM"')
    if not 0 < until - time.time() <= CHECK_START_MAX_S:
        die('--until は今から 3 時間先までの時刻にする (長く待つなら点検を足し直す)')
    if not (a.note or '').strip():
        die('--note に、何を待っているか (任せた先と結果の届き方) を書く')
    with StateEdit() as s:
        c = next((c for c in s['scheduled_checks'] if c['id'] == a.id), None)
        if not c or c.get('done'):
            die(f'開いた点検 {a.id} がない')
        c['started_until'] = a.until
        c['started_note'] = a.note
    print(f'点検 {a.id} を {a.until} まで着手中にした: {a.note}')


def check_done(a):
    with StateEdit() as s:
        c = next((c for c in s['scheduled_checks'] if c['id'] == a.id), None)
        if not c:
            die(f'点検 {a.id} がない')
        c['done'] = True
        c['done_at'] = NOW()
        if a.note:
            c['note'] = a.note
        # 閉じた点検の id を「次」に書いたままの担当カード
        stale = [ch.get('key') for ch in s.get('children', []) if a.id in str(ch.get('next') or '')]
    print(f'点検 {a.id} を済みにした')
    for key in stale:
        print(f'注意 (止めない): 担当カード {key} の「次」がこの点検を指したまま。'
              f'coord.py child edit {key} --field next --value "<次にやること>" で書き換える', file=sys.stderr)


# ---- resume ----


def audit_report():
    # 突き合わせの結果を出し、要対応の文を返す
    s = read_json(STATE, {})
    found = audit_findings(s, read_json(LIVE, {}).get('children', {}), time.time())
    print(f'突き合わせ (カード・{layers.child_word()}の最後の発言・一覧・点検): {len(found)} 件')
    for key, what in found:
        print(f'  {key}: {what}')
    return [f'{key} が突き合わせに残っている' for key, _ in found]


def print_owner_chat(since):
    # 窓口のチャットの本人の発言。一覧のコメントに載らないので、ここで監査役に見せる
    tool = layers.skill_path('scripts', 'coord-transcript')
    try:
        r = subprocess.run([tool, 'coordinator', '--coord-dir', HERE, '--since', since[:16], '--who', 'owner', '--full'], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f'== 窓口のチャットの本人の発言: 読めなかった ({e})')
        return
    lines = [x for x in r.stdout.splitlines() if not x.startswith('== ')]
    print(f"== 窓口のチャットの本人の発言 (答えか作業が要るものは audit-log --track で追跡に足す)\n" + ('\n'.join(lines) if lines else (r.stderr.strip()[-200:] or 'なし')))
    # 本人の発言のすぐ後の窓口の返事も並べる (返事の有無を見ずに未回答と記録しない)
    for p in reversed(coord_chat.view(os.path.join(DASH, 'chat.json'))['pairs']):
        if p['at'] >= since:
            answered = f"{p['reply_at'][_HM]} {p['reply'][:60]}" if p['reply'] else '返事なし'
            print(f"  [{p['at'][_HM]}] {coord_cut.cut(p['said'], 40, '上の本人の発言')} → 窓口の返事: {answered}".replace('\n', ' '))


def item_now(state, item_id):
    """チケットが今ある一覧。閉じた・取り下げたチケットのコメントに、もう直しを頼まない"""
    for key, label in (('todo', '今: 一覧に開いている'), (coord_common.TODO_WAITING, '今: 待ち'), ('todo_drafts', '今: 下書き')):
        if any(isinstance(t, dict) and t.get('id') == item_id for t in state.get(key) or []):
            return f'【{label}】'
    closed = next((t for t in state.get('questions') or [] if isinstance(t, dict) and t.get('id') == item_id), None)
    if closed:
        who = coord_common.item_child(closed)
        later = [t.get('id') for key in ('todo', coord_common.TODO_WAITING, 'todo_drafts') for t in state.get(key) or []
                 if isinstance(t, dict) and who and coord_common.item_child(t) == who]
        return f"【今: 閉じた ({closed.get('status') or '-'})。同じ担当の開いたチケット: {', '.join(later) or 'なし'}。直しを頼む前に今の案を見る】"
    return '【今: どこにも無い】'


def audit_items(a):
    read_at = time.strftime('%Y-%m-%d %H:%M:%S')  # 読み始めの時刻を既読にする (読んでいる間に出たチケットを落とさない)
    state, answers = read_json(STATE, {}), read_json(ANSWERS, [])
    since = read_json(AUDIT_READ, {}).get('at', '')
    items, comments = new_audit_rows(state, answers, since)
    titles = {t['id']: t.get('title') for k in ('todo', coord_common.TODO_WAITING, 'todo_drafts', 'questions')
              for t in state.get(k) or [] if isinstance(t, dict) and t.get('id')}
    print(f'== 一覧に出たチケット {len(items)} 件 (前回 {since or "なし"} の後)')
    for t in items:
        print(f"[{t.get('published_at') or (t.get('coldread') or {}).get('at')}] {t['id']} / {t.get('title')} {item_now(state, t['id'])}\n  本人に聞く理由: {t.get('why_owner')}\n  確認したこと: {t.get('checked')}\n  説明: {t.get('why')}")
        # 開く先の動画も数える (図の数だけを見て、動画のあるチケットを動画なしと取り違えない)
        media = [str(x.get('path') or x.get('url') or '') for x in t.get('open') or [] if isinstance(x, dict)] + [str(o.get('video') or '') for o in t.get('options') or [] if isinstance(o, dict)]
        videos = sum(1 for m in media if coord_common.VIDEO_PATH.search(m))
        print('  選択肢: ' + ' / '.join(str(o.get('label')) for o in t.get('options') or []) + f"  図 {len(t.get('images') or [])} 枚・動画 {videos} 本・手順の図 {len(t.get('flows') or [])} 枚")
    print(f'== 本人のコメント {len(comments)} 件')
    for x in comments:
        print(f"[{x.get('at')}] {x['question_id']} ({titles.get(x['question_id'])}) {item_now(state, x['question_id'])}\n  {x.get('note')}")
    print_owner_chat(since)
    stale = coord_common.unanswered_comment_items(state.get('todo', []), answers, time.time())
    print(f'== 本人のコメントの後、返事も閉じも無いまま {coord_common.UNANSWERED_COMMENT_HOURS} 時間を過ぎた開いたチケット {len(stale)} 件 (窓口へ返すか閉じさせる)')
    for t, c in stale:
        print(f"[{c.get('at')}] {t['id']} ({t.get('child') or t.get('task')}) {t.get('title')}\n  {coord_cut.cut(c.get('note'), 120, coord_cut.item_how(t['id']))}")
    if not a.peek:
        write_json_atomic(AUDIT_READ, {'at': read_at})


IMPROVEMENTS = 'improvements.jsonl'


def improvement_rows():
    return coord_common.read_jsonl(os.path.join(DASH, IMPROVEMENTS))


def improvement_inputs():
    state = read_json(STATE, {})
    owner_rej = coord_rejections.owner_rejection_rows(coord_common.read_audit_log(path=os.path.join(DASH, 'audit-log.jsonl')))
    published = [t.get('published_at') for k in ('todo', 'questions') for t in state.get(k, []) if t.get('published_at')]
    return owner_rej, published


def improve(a):
    """続けて良くする輪: 入れた改善の記録と、その効き目 (同じ種類の差し戻しの率の前後)"""
    if a.sub == 'record':
        if not (a.kind and a.what):
            die(f'improve record --kind <差し戻しの種類> --what "<入れた改善 ({improvement_means()})>"')
        audit = coord_common.audit_kinds()
        kinds = audit + tuple(k for k in coord_rejections.reasons() if k not in audit and k not in coord_rejections.same_audit_kind())  # 次に直す候補は分けた結果の理由でも出る
        if a.kind not in kinds:
            die(f'--kind は {" / ".join(kinds)} のどれか')
        row = {'at': a.at or NOW(), 'kind': a.kind, 'what': a.what, 'where': a.where}
        with open(os.path.join(DASH, IMPROVEMENTS), 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
        print(f"改善を記録した: {row['at']} {a.kind} / {a.what}。効き目は coord.py improve で、入れる前後 24 時間の差し戻しの率で見る")
        return
    owner_rej, published = improvement_inputs()
    for e in coord_common.improvement_effects(improvement_rows(), owner_rej, published, time.time()):
        b, af = e['before'], e['after']
        print(f"{e['at']} [{e['kind']}] {e['what']}\n    前 24h: {b[0]} 件 / 出した {b[1]} 件 ({b[2]})  後 {e['after_hours']}h: {af[0]} 件 / {af[1]} 件 ({af[2]})")


def improvement_candidate_count(now_s=None):
    """patrol の「次に直す候補」(直近 24 時間の本人の差し戻しの種類) の数。監査役の止まる前の処理 (エージェントのアダプター) が、候補が無いのに改善を求めないよう読む"""
    now_s = now_s or time.time()
    owner_rej, published = improvement_inputs()
    rows = improvement_rows()
    effects = coord_common.improvement_effects(rows, owner_rej, published, now_s)
    return len(coord_common.next_improvement_candidates(owner_rej, rows, effects, now_s))


def patrol(a):
    """監査役の定期チェック: 目的は続けて良くすること。通知が無い間に見るものと、次に直す候補を 1 回で出す"""
    state, answers = read_json(STATE, {}), read_json(ANSWERS, [])
    decisions = read_json(os.path.join(DASH, 'decisions.json'), [])
    found = coord_common.patrol_findings(state, answers, decisions, off_area_rows(), time.time(), (load_config() or {}).get('auditor'))
    # 議事録のトピックの新しい日で、文脈の行 (中心・相手・あなた・前の決定) が欠けた行と、文脈を書いた行への本人の差し戻し
    try:
        cfg = load_config() or {}
        days = coord_topics.read_days(coord_topics.topics_dir(cfg))
        if days:
            bad = coord_topics.check_rows(days[0])
            push = coord_topics.pushback_stats(cfg, days=1)
            rows = [f"{n}: 欠け {' / '.join(p)}" for n, p in bad]
            if push and push[0]['pushbacks_with_context']:
                rows.append(f"文脈を書いた行にも本人の差し戻し {push[0]['pushbacks_with_context']} 件 (文脈の書き方そのものを見直す)")
            if rows:
                found = list(found) + [(f"議事録のトピック {days[0]['date']} の文脈の行", rows)]
    except (OSError, ValueError, KeyError):
        pass
    # 24 時間を過ぎて記録の無い決定を持つ担当へ、1 日 1 回まで通知する (止めない)
    nudge_path = os.path.join(DASH, 'decision-nudges.json')
    nudged = read_json(nudge_path, {})
    events = []
    try:
        with open(os.path.join(DASH, 'events.jsonl'), encoding='utf-8') as fh:
            events = [json.loads(x) for x in fh.readlines()[-3000:] if x.strip()]
    except (OSError, ValueError):
        pass
    for c, ids in coord_common.decision_nudges(decisions, state.get('children'), events, nudged, time.time()).items():
        text = (f"[定期チェック] 本人の決定のうち、24 時間を過ぎても記録の無いもの: {' '.join(ids)}。1 件ずつ、入れた場所 "
                '(coord.py decisions mark <id> --in <ファイル>:<行> --quote "<その行の文>")、形に効かない (--none)、質問に答えた・後にする、'
                'のどれかで記録する。今の作業の区切りでよい。記録するだけで、本人へのチケットは要らない')
        if deliver(c, None, text) == 0:
            nudged[c] = time.time()
            print(f'記録の無い決定 {len(ids)} 件を {c} へ通知した', file=sys.stderr)
    write_json_atomic(nudge_path, nudged)
    # 開いた PR で --pr のタスクが作業の記録に無いもの (監視は 1 日 1 回 PR-NO-ROW で窓口へ)
    prs = coord_common.open_prs()
    if prs is None:
        found = list(found) + [(f"開いた PR で --pr のタスクが無いもの ({codehost.word('read_failed')})", [])]
    else:
        missing = coord_common.prs_without_rows(state, prs)
        # ブランチを持つ担当が分かる PR は、その担当のタスクとしてここで足す (止めない)
        owned = [(p, coord_common.child_for_branch(p.get('head'), load_config())) for p in missing]
        owned = [(p, c) for p, c in owned if c]
        if owned:
            import coord_waits
            with StateEdit() as s2:
                led = s2.setdefault('ledger', {})
                ids = {str(r.get('id')) for rows in led.values() if isinstance(rows, list) for r in rows if isinstance(r, dict)}
                for p, c in owned:
                    alias, _, n = str(p['ref']).rpartition('#')  # 主のリポジトリは「#<番号>」、別のリポジトリは「<別名>#<番号>」
                    rid = f'P-{alias}{n}' if alias else f'P-pr{n}'
                    if rid in ids:
                        continue
                    led.setdefault('unassigned', []).append({
                        'id': rid, 'what': f"{p['ref']} {str(p.get('title') or '')[:80]}", 'from': f"開いた PR ({p.get('head')})",
                        'needs': f'{c} が本人の答えの範囲でマージまで渡す', 'status': f'{NOW()} タスクの無い開いた PR を定期チェックが {c} のタスクとして足した (自動)',
                        'pr': p['ref'], 'added_at': NOW(), **coord_waits.until_pr(p['ref'], c, time.time()), 'mover': {'kind': 'child', 'name': c, 'at': NOW(), 'auto_from_branch': p.get('head')}})
                    print(f"タスクの無い PR {p['ref']} を {c} のタスク {rid} として足した", file=sys.stderr)
            missing = [p for p in missing if p not in [q for q, _ in owned]]
        found = list(found) + [(f'開いた PR {len(prs)} 本のうち --pr のタスクが無いもの', [f"{p['ref']} {p['head']} {str(p['title'])[:40]} → {coord_common.pr_row_add_hint(p)}" for p in missing])]
        base = coord_common.layer_value('BASE_BRANCH', None) or '作業の元のブランチ'
        found.append((f'ready なのに衝突して入らない PR (担当に {base} を取り込ませる)', [f"{p['ref']} {p['head']}" for p in coord_common.stuck_prs(state, prs)]))
    # 担当のカードの「待ち」に書いた PR がもうマージ済み
    found = list(found) + [('担当のカードがマージ済みの PR を待ったまま (担当にカードを書き換えさせる)',
                            [f'{k}: {n} は {b} に入っている' for k, n, b in coord_common.card_waits_on_merged_pr(state)])]
    # 本人の答え待ちと書いたのに、開いたチケットが結び付いていないタスク (本人待ちは必ず一覧に出す。チャットの質問や閉じたチケットを待たない)
    found = list(found) + [('本人の答え待ちと書いたのに一覧のチケットが開いていないタスク (チケットにするか、待ちの文を今のチケットの id に直す)',
                            [f'{sec} {rid}: {st}' for sec, rid, st in coord_common.owner_wait_rows_without_item(state)])]
    # チケットが開くファイルが消えていて記録があれば、元の場所へ戻す (worktree を消した後も、チケットの資料を開けるようにする)
    import coord_keep
    found = list(found) + [('チケットが開くファイルが消えていたので記録から戻したもの (worktree を消す前に担当を閉じていれば記録がある)',
                            coord_keep.restore_missing(state, HERE))]
    found = with_layer_findings(found, state)  # コアの見出しを全部並べてから、レイヤーの定期チェックを after の見出しの後ろへ差し込む
    total = 0
    for head, rows in found:
        print(f'== {head} {len(rows)} 件')
        for r in rows[:15]:
            print(f'  {r}')
        total += len(rows)
    owner_rej, published = improvement_inputs()
    effects = coord_common.improvement_effects(improvement_rows(), owner_rej, published, time.time())
    cands = coord_common.next_improvement_candidates(owner_rej, improvement_rows(), effects, time.time())
    print(f'== 次に直す候補 (直近 24 時間の本人の差し戻しの種類) {len(cands)} 件')
    for kind, n, why in cands:
        print(f'  {kind} {n} 件: {why}')
    print(f'== やること: 候補の上から 1 つ、同じ差し戻しを減らす改善 ({improvement_means()}) を決めて入れ、'
          'coord.py improve record --kind <種類> --what "<改善>" で残す。窓口の判断が要るものは' + coord_common.spaced(runtime.word('ask_kind')) + 'で出す。効き目は coord.py improve')
    print(f'定期チェックで出たもの 合わせて {total} 件、次に直す候補 {len(cands)} 件')


def audit_log(a):
    if getattr(a, 'withdraw', False):
        # 誤った記録を取り消す。元の行は消さず、取り消しの行を書き足す
        reason = (a.reason or '').strip()
        if not a.at or not reason:
            die('取り消しは --item・--at (取り消す記録の時刻)・--reason を書く')
        targets = [r for r in read_audit_log() if r.get('item') == a.item and str(r.get('at'))[:16] == a.at[:16] and (not a.kind or r.get('kind') == a.kind)]
        if not targets:
            die(f"{a.at} の {a.item} の{' ' + a.kind if a.kind else ''}記録が audit-log に無い (取り消し済みか、時刻・種類が違う)")
        if len(targets) > 1 and not a.kind:
            die(f"{a.at[:16]} の {a.item} には記録が {len(targets)} 行ある ({' / '.join(str(r.get('kind')) for r in targets)})。--kind で取り消す 1 つを指す")
        # by は取り消した人 (既定は監査役)。取り消される記録の by は target_by に残す
        row = {'at': NOW(), 'withdraw': True, 'item': a.item, 'target_at': a.at[:16], 'target_kind': a.kind, 'target_by': sorted({str(r.get('by')) for r in targets}),
               'reason': reason, 'by': a.by or 'auditor'}
        with open(AUDIT_LOG, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
        print(f"{a.at[:16]} の {a.item} の記録 {len(targets)} 行を取り消した ({', '.join(str(r.get('kind')) for r in targets)})。元の行は残り、数えと監査からは外れる")
        return
    if not a.kind or not a.quote:
        die('--kind と --quote を書く (取り消しなら --withdraw)')
    row = {'at': a.at or NOW(), 'item': a.item, 'kind': a.kind, 'quote': a.quote, 'by': a.by or 'owner'}
    with open(AUDIT_LOG, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')
    print('記録した')
    if a.track:
        add_owner_ask(a.track, f'audit {a.item}')


def runtime_worktrees(cfg):
    """worktree の一覧 [{path, branch, has_session, child_paths}] (実行環境のインターフェース worktree_rows)。アダプターが無ければ空"""
    return runtime.worktree_rows(cfg) or []


def child_worktrees(cfg):
    """担当の名前 (worktree のフォルダの名前) → worktree {path, branch, …}"""
    return {w.get('path', '').rstrip('/').split('/')[-1]: w for w in runtime_worktrees(cfg)}


def worktree_facts(path, branch):
    """閉じてよいかの材料。確認できなかった値は None。
    git を使う: 書き換えの残り (git status --porcelain) と、どのリモートにも無いコミット (git log HEAD --not --remotes) を見る"""
    def out(cmd):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=path)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout if r.returncode == 0 else None
    dirty, unpushed = out(['git', 'status', '--porcelain']), out(['git', 'log', '--oneline', 'HEAD', '--not', '--remotes'])
    prs = codehost.pr_list(cwd=path, timeout=30, head=(branch or '').removeprefix('refs/heads/'), state='all', fields='state')
    scratch = os.path.join(path, '.scratch')
    return {'dirty': None if dirty is None else bool(dirty.strip()), 'unpushed': None if unpushed is None else bool(unpushed.strip()),
            'prs': None if prs is None else [p.get('state') for p in prs],
            'scratch': scratch if os.path.isdir(scratch) and os.listdir(scratch) else None}


def close_report():
    import coord_idle_children
    s = read_json(STATE, {})
    try:
        worktrees = child_worktrees(load_config())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        worktrees = {}
    # 判定は窓口のフック (coord-idle-children) が毎回出す「仕事の無い担当」と同じ。開いた PR はここで読み直す
    heads = coord_idle_children.open_pr_heads()
    names = close_candidates(s, read_json(LIVE, {}).get('children', {}), time.time(), open_heads=heads,
                             branches={k: w.get('branch') for k, w in worktrees.items()})
    print(f'閉じる候補 (仕事の無い{layers.child_word()}: 開いたタスク 0・本人の答え待ちのチケット 0・開いた PR 0) の{layers.child_word()}: {len(names)} 件'
          + ('' if heads is not None else ' (開いた PR は読めなかったので見ていない)'))
    line = coord_idle_children.summary(coord_idle_children.read_rows())
    if line:
        print('  ' + line)
    if not names:
        return []
    phases = {c.get('key'): c.get('phase') for c in s.get('children', [])}
    closable = []
    unread = unread_reports()
    for name in names:
        w = worktrees.get(name)
        facts = worktree_facts(w['path'], w.get('branch')) if w else {}
        blockers = close_blockers(phases.get(name), {**facts, 'unread_reports': name in unread})
        # .scratch は git の外なので worktree と一緒に消える
        keep = f" 先に {facts['scratch']} を窓口のフォルダへコピーする" if facts.get('scratch') else ''
        print(f"  {name}: " + (f'閉じてよい (閉じて本人に通知する){keep}' if not blockers else '閉じない: ' + ' / '.join(blockers)))
        if not blockers:
            closable.append(name)
    return [f'閉じてよい{layers.child_word()} {", ".join(closable)}'] if closable else []


def words(a):
    """本人の発言の記録。collect で集め、trace で片付いた証拠の無いものを古い順に確認、list で残りを出す。
    発言を記録して手の空いたときに遡れば、起きている抜けを防げる"""
    import coord_owner_words as ow
    if a.sub == 'show':
        rows = {w['id']: w for w in ow.read_rows()}
        for i in a.ids or die('coord.py words show <w-…>...'):
            w = rows.get(i) or die(f'本人の発言の記録に {i} が無い')
            print(f"{w['id']} {w.get('at')} [{w.get('place') or ''}]\n{ow.full_text(w)}")
        return
    if a.sub == 'collect':
        print(f'本人の発言を {ow.collect()} 件足した (合わせて {len(ow.read_rows())} 件)')
        return
    if a.sub == 'trace':
        ow.collect()
        rows = ow.trace(limit=a.limit)
        from collections import Counter
        c = Counter(r['state'] for _, r in rows)
        print(f"確認した {len(rows)} 件: 片付いた {c['handled']} / 残っている {c['open']} / 答えの要らない {c['no_action']}")
    if a.sub == 'mark':
        if not a.ids or not a.note:
            die('coord.py words mark <w-…>... --state handled|no_action|open --note "<何で片付いたか>"')
        if a.state == 'handled':
            texts = {w['id']: w.get('text') for w in ow.read_rows()}
            for i in a.ids:
                why = ow.close_errors(texts.get(i), a.note)
                if why:
                    die(f'{i}: {why[0]}')
        ow.mark(a.ids, a.state, a.note)
        print(f'{len(a.ids)} 件に {a.state} と記録した')
        return
    left = ow.left_words()
    pending = ow.open_words(ow.read_rows(), read_json(ow.TRACE, {}), time.time(), recheck=False)
    print(f'本人の発言 {len(ow.read_rows())} 件のうち、確認して残っている {len(left)} 件 / まだ確認していない {len([w for w in pending if w["id"] not in read_json(ow.TRACE, {})])} 件')
    for w, r in left[:a.limit]:
        print(f"  {w['id']} {w['at'][_MD_HM]} [{w['place']}] 「{coord_cut.cut(w['text'], 70, coord_cut.word_how(w['id']))}」 残り: {r.get('left')} → {r.get('to')}")
    if left:
        print('残りは、担当へ渡す (ledger add … --to child:<担当>)・本人に聞くチケットにする・窓口へ' + coord_common.spaced(runtime.word('ask_kind')) + 'で出す。片付いたら words mark <id> --state handled --note "<何で>"')


def route_cmd(a):
    """窓口の受け方 (届いた答え・質問をどこへ回すか) の振り分け。config の route が shadow のときは振り分けを記録だけして動かさず
    (出力の「記録だけの振り分け」)、live のときは振り分けどおりに自動で動かす。compare で記録した振り分けと今の流れを比べる"""
    import coord_route
    rows = []
    try:
        with open(coord_route.SHADOW, encoding='utf-8') as f:
            rows = [json.loads(x) for x in f if x.strip()]
    except OSError:
        pass
    if a.sub in ('hold', 'release', 'holds'):
        holds = read_json(coord_route.HOLDS, {}) or {}
        if a.sub == 'hold':
            if not a.child or not (a.reason or '').strip():
                die('route hold <担当> --reason "<止める理由>"')
            holds[a.child] = {'reason': a.reason.strip(), 'at': time.strftime('%Y-%m-%d %H:%M')}
        elif a.sub == 'release':
            holds.pop(a.child or '', None)
        if a.sub != 'holds':
            write_json_atomic(coord_route.HOLDS, holds)
        for k, v in holds.items():
            print(f"{k}: {v.get('at')} から止めている ({v.get('reason')})")
        if not holds:
            print('止めている担当は無い')
        return
    rows = [r for r in rows if str(r.get('at') or '') >= (a.since or '')]
    if a.sub == 'list':
        for r in rows[-a.limit:]:
            print(f"{str(r.get('at'))[_MD_HM]} {r['kind']:<16} {str(r.get('child') or '')[:18]:<18} → {r['route']:<7} {r['why'][:90]}")
        return
    c = coord_route.compare(rows, read_json(ANSWERS, []), read_json(STATE, {}))
    print(f"記録だけの振り分け {c['total']} 件 ({a.since or '初めから'} 以降): " + ' / '.join(f'{k} {v}' for k, v in sorted(c['by_route'].items())))
    d, l = c['deliver'], c['list']
    print(f"本人の答え {d['n']} 件: 振り分けではその場で担当へ。今の流れでは渡された {d['carried']} 件の中央値 {d['median_min']} 分・5 分超 {d['over_5min']} 件・最大 {d['max_min']} 分、渡されていない {d['not_carried']} 件")
    print(f"担当の質問 (チェックを通る) {l['n']} 件: 振り分けではその場で一覧へ。今の流れでは一覧に出た {l['published']} 件の中央値 {l['median_min']} 分・30 分超 {l['over_30min']} 件、窓口が言い直した {l['edited_by_coord']} 件")
    print(f"窓口の作業列に積む割合: {c['coord_share']}")
    x = c['acted']
    print(f"自動で動かした (route が live のとき): 一覧に出した {x['published']} 件・差し替えた {x.get('replaced', 0)} 件・差し替え済みだった {x.get('same', 0)} 件・担当へ返した {x['back']} 件・動かせなかった {x['error']} 件・担当へ返事が届かなかった {x['not_replied']} 件")


OUTGOING_DIR = os.path.join(DASH, 'outgoing')


def outgoing_crosscheck(a):
    """窓口が持つ人に送る文のチケットを、経緯を知らない item_reader に突き合わせさせ、cross_check に結果のパスを書く。
    item_reader の呼び出しは数分かかるので、state のキーは結果を書くときだけ取る"""
    s = read_json(STATE, {})
    t = next((x for k in ('todo', 'todo_drafts', TODO_WAITING) for x in s.get(k, []) if x.get('id') == a.id), None)
    if t is None:
        die(f'{a.id} は todo・下書き・待ちに無い')
    out = os.path.join(OUTGOING_DIR, f'{a.id}.crosscheck.json')
    try:
        result = coord_common.cross_check_outgoing(t, out)
    except (ValueError, OSError) as e:
        die(f'突き合わせられなかった: {e}')
    with StateEdit() as s:
        _, _, t = find_todo_or_draft(s, a.id)
        t['cross_check'] = out
    found = result.get('mismatches') or []
    print(f"突き合わせた ({len(result.get('versions') or [])} 回目の案): 食い違い {len(found)} 件 → {out}")
    for m in found:
        print(f"  [{m.get('kind')}] 「{m.get('quote')}」 {m.get('why') or ''}")


def outgoing_stats(a):
    """人に送る文のチケットへの本人の差し戻しを日ごとに数え、チェックを入れる前と後で比べる (差し戻しの分け方は rejections.json の classified)"""
    s = read_json(STATE, {})
    items = {t.get('id'): t for k in ('todo', 'todo_drafts', TODO_WAITING, 'questions') for t in s.get(k, []) if isinstance(t, dict)}
    answers = read_json(ANSWERS, [])
    classified = (read_json(os.path.join(DASH, 'rejections.json'), {}) or {}).get('classified') or {}
    rows = coord_common.outgoing_rejection_counts(items, answers, classified, a.gate)
    for day, n_items, n_rej in rows['days']:
        print(f'{day}  人に送る文のチケット {n_items} 件・差し戻し {n_rej} 件')
    b, f = rows['before'], rows['after']
    if not a.gate:
        print(f"前後の境 (--gate) が無いので全部を数えた: チケット {f['items']} 件・差し戻し {f['rejections']} 件 ({f['rate']})")
        return
    print(f"チェックの前 (〜{a.gate}): チケット {b['items']} 件・差し戻し {b['rejections']} 件 ({b['rate']}) / 後: チケット {f['items']} 件・差し戻し {f['rejections']} 件 ({f['rate']})")


def stalled_run(a):
    """止まっているタスクの洗い出しを今すぐ流す (監視は coord_stalled.sweep_slots() の時刻に自分で流す)"""
    import coord_stalled
    r = coord_stalled.run_sweep()
    print(f"洗い出した ({r['at']}): 開いているタスク {r['open_rows']} 件のうち止まっている {len(r['rows'])} 件 (待っているだけなので外した {len(r['waiting'])} 件)")
    for line in coord_stalled.lines(r['rows']):
        print('  ' + line)
    print(coord_stalled.HANDLE)


def stalled_report():
    """最後の洗い出しで止まっていたタスクのうち、まだ手を打っていないもの"""
    import coord_events
    import coord_stalled
    sweep = read_json(coord_stalled.SWEEP, {})
    left = coord_stalled.unresolved(sweep, read_json(STATE, {}), coord_events.load().values())
    print(f"止まっているタスク (洗い出し {str(sweep.get('at') or 'まだ無し')[_MD_HM]}): 手を打っていない {len(left)} 件 (coord.py stalled)")
    for line in coord_stalled.lines(left, 15):
        print('  ' + line)
    return [f'止まっているタスク {len(left)} 件 (coord.py stalled で一覧・手を打つ)'] if left else []


def stalled_table(a):
    """拾えた件・見落とし・使った枠を、感度と特異度の表にして出す (本人に見せて、流し方が見合うかを決める)"""
    import coord_stalled
    for line in coord_stalled.effectiveness_lines(coord_stalled.effectiveness()):
        print(line)


def stalled_miss(a):
    import coord_stalled
    coord_stalled.record_miss(a.id, a.note)
    print(f'{a.id} を、本人が指摘した見落としとして残した')


def stalled_verdict(a):
    import coord_stalled
    coord_stalled.record_verdict(a.id, not a.not_stalled, a.note)
    print(f"{a.id} を、{'止まっていなかった' if a.not_stalled else '本当に止まっていた'}件として残した")


def stalled_list(a):
    stalled_report()
    import coord_stalled
    print(coord_stalled.HANDLE)


def movers_report():
    """動かす人の無いタスクと、担当へ送り直しても動かないタスク"""
    s = read_json(STATE, {})
    miss = coord_movers.missing(s)
    stuck = [r for _, r in coord_movers.open_rows(s) if (r.get('mover') or {}).get('kind') == 'child'
             and int(r['mover'].get('reminded') or 0) >= coord_movers.REMIND_LIMIT and coord_movers.overdue([r], time.time())]
    held = [r for _, r in coord_movers.open_rows(s) if (r.get('mover') or {}).get('kind') == 'child']
    said = coord_movers.children_said({r['mover']['name'] for r in held}, DASH)
    done = [r for r in held if coord_movers.said_done(r, said[r['mover']['name']])]
    print(f'タスクの動かす人: 無い {len(miss)} 件 / 担当へ {coord_movers.REMIND_LIMIT} 回送り直しても動かない {len(stuck)} 件 / 担当が済んだと返した {len(done)} 件')
    for r in done:
        print(f"  済んだと返した: {r['id']} ({r['mover'].get('name')}) → 確認して coord.py ledger done {r['id']} --note \"<何で済んだか>\" --verified \"<何で確認したか>\"")
    if miss:
        print('  動かす人の無いタスク: ' + ' '.join(r['id'] for _, r in miss[:30]) + (' …' if len(miss) > 30 else '')
              + '\n  持たせる: coord.py ledger hand <タスクの id>... --to child:<担当> / owner:<一覧のチケット> / coord / event:<出来事> --revisit / person:<人> --revisit')
    for r in stuck:
        print(f"  動かない: {r['id']} ({r['mover'].get('name')}) {str(r.get('what'))[:50]}")
    return ([f'動かす人の無いタスク {len(miss)} 件'] if miss else []) + ([f'担当が動かないタスク {len(stuck)} 件'] if stuck else []) + ([f'担当が済んだと返したタスク {len(done)} 件'] if done else [])


def drafts_report():
    drafts = read_json(STATE, {}).get('todo_drafts', [])
    print(f'一覧の下書き: {len(drafts)} 件' + (' (' + ', '.join(t['id'] for t in drafts) + ')' if drafts else ''))
    return [f'下書き {len(drafts)} 件'] if drafts else []


def print_answer_stats():
    st = answer_stats(read_json(ANSWERS, []))
    for label, (noted, total) in (('全部', st['all']), ('直近 50 件', st['recent'])):
        print(f'コメント率 ({label}): {noted}/{total}' + (f' = {noted * 100 // total}%' if total else ''))


def lowered_report(now_s=None):
    state = read_json(STATE, {})
    titles = {t.get('id'): t.get('title') for t in state.get('todo', [])}
    lowered = coord_common.marks_by_item(read_json(LOWERED, {}), state)  # 下げた状態はタスクに付く。今のチケットに広げる
    rows = lowered_rows({k: v for k, v in lowered.items() if k in titles}, titles, time.time() if now_s is None else now_s)
    print(f'本人が優先度を下げたチケット: {len(rows)} 件 (一覧の下に出る。窓口は上へ戻さない。戻すのは本人)')
    for at, k, title, hours, until in rows:
        when = f'{until[_MD_HM]} に上へ戻る' if until else ('下げたまま 1 日以上。戻さずに本人に通知する' if hours >= LOWERED_LONG_HOURS else '本人が戻すまで下')
        print(f"  {at} {k}: {title} (下げて {int(hours)} 時間・{when})")
    # 本人の答え待ちなのに畳まれて 6 時間を超えたチケットと、それで止まっている担当の作業
    folded = coord_common.folded_waiting_items(state, lowered, time.time() if now_s is None else now_s)
    for t, h in folded:
        work = coord_common.work_waiting_on_item(state, t['id'])
        print(f"  ! {t['id']} は本人の答え待ちなのに畳まれて {int(h)} 時間。本人には見えていない" + ''.join(f'\n      止まっている作業: {w}' for w in work))
    return [f"畳まれた本人の答え待ち {len(folded)} 件 ({' '.join(t['id'] for t, _ in folded[:6])})"] if folded else []


def waiting_report():
    rows = read_json(STATE, {}).get(TODO_WAITING, [])
    print(f'本人に見えない待ちのチケット ({layers.child_word()}の結果待ち): {len(rows)} 件')
    for t in rows:
        print(f"  {t['id']} ({t.get('waiting_since')} から・担当 {t.get('child') or t.get('task') or '無し'}) {t.get('title')} / 待つもの: {str(t.get('waiting_reason'))[:80]}")
    return [f'待ちのチケット {len(rows)} 件 (結果が来ていれば本文を直して一覧へ戻す)'] if rows else []


def backlog_report(detail=False):
    """未処理の回答・時刻が来た作業の記録・期限切れの点検。detail なら内容も出す"""
    rows = pending_answers()
    due_rows = ledger_due_rows(read_json(STATE, {}), NOW())
    overdue = [c for c in read_json(STATE, {}).get('scheduled_checks', []) if not c.get('done') and c['due'] <= NOW()]
    print(f'未処理の回答: {len(rows)} / 時刻が来た作業の記録: {len(due_rows)} (coord.py ledger due で一覧) / 期限切れの点検: {len(overdue)}')
    if detail:
        answers_pending(None)
        for c in overdue:
            print(f"  点検 {c['id']} {c['due']} 担当 {c['owner']}: {c['what']}")
    return ([f'未処理の回答 {len(rows)} 件'] if rows else []) + ([f'作業の記録 {len(due_rows)} 件'] if due_rows else []) + [f"点検 {c['id']}" for c in overdue]


def audit(a):
    problems = audit_report() + drafts_report() + waiting_report() + unread_reports_report() + close_report()
    problems += lowered_report()
    problems += backlog_report()
    print_answer_stats()
    print('== 要対応: ' + ('; '.join(problems) or 'なし') + ' ==')


def child_worktree_match(cfg, me, byname, archived):
    """resume の 2b: 窓口の下の worktree と config.json の children を突き合わせる。
    返す物: (担当の worktree の名前, config に無い名前, 閉じた担当の worktree, セッションの無い名前, 担当でない worktree)。
    閉じた担当 (children_archived) の worktree が残っているのは要対応にしない (閉じた担当が毎回多く並び、本物の要対応が埋もれる)。
    担当でない worktree (config.json の tool_worktrees。例: 順番の確保専用の worktree) も外す"""
    tool_names = {str(t) for t in cfg.get('tool_worktrees') or []}
    # 別の機械の担当 (child_hosts) は、この機械の worktree の一覧に無いので、ここでは数えない (resume が別に見る)
    remote = set(cfg.get('child_hosts') or {})
    names = [n for n in (c.rstrip('/').split('/')[-1] for c in (me or {}).get('child_paths', [])) if n not in remote]
    tools = [k for k in names if k in tool_names and k not in cfg['children']]
    kids = [k for k in names if k not in tools]
    missing = [k for k in kids if k not in cfg['children'] and k not in archived]
    left = [k for k in kids if k not in cfg['children'] and k in archived]
    idle = [k for k in kids if k not in archived and not (byname.get(k) or {}).get('has_session')]
    return kids, missing, left, idle, tools


def remote_children_report(cfg):
    """resume の 2b の続き: 別の機械の担当。窓口の担当に数えるのは、config の child_hosts にいるものと、
    別の機械の worktree のうち、parent (worktree の上下の付け方) が窓口の worktree のもの (この機械の worktree の一覧には入らない)。
    返すのは要対応の行: config に無い担当の worktree・エージェントのいない担当"""
    hosts = dict(cfg.get('child_hosts') or {})
    front = str(cfg.get('coordinator_worktree') or '').rstrip('/')
    try:
        far = runtime.remote_worktrees(cfg)
    except Exception:  # noqa: BLE001  読めなくても resume は止めない
        far = []
    archived = {str(c.get('key')) for c in read_json(STATE, {}).get('children_archived') or [] if isinstance(c, dict)}
    known = {str((h or {}).get('path') or '').rstrip('/') for h in hosts.values()}
    under = [w for w in far if front and w.get('parent') == front]
    out = []
    for w in under:
        name = w['path'].split('/')[-1]
        if w['path'] not in known and name not in hosts:
            print(f"  config.json に無い{layers.child_word()} ({w['host']}): {name}")
            if name in archived:
                out.append(f"閉じた{layers.child_word()} {name} の worktree が {w['host']} に残っている ({w['path']})" + layers.note('child_archive_remote'))
            else:
                out.append(f"{layers.child_word()} {name} ({w['host']} の {w['path']}) が config.json に無い (child add --host で載せる)")
    if not hosts:
        return out
    keys = coord_common.read_open_session_keys(cfg)
    by_host = {}
    for k, h in sorted(hosts.items()):
        by_host.setdefault(str((h or {}).get('host')), []).append(k)
    print(f'別の機械の{layers.child_word()}: ' + ' / '.join(f'{host} {len(ks)} 人 ({" ".join(ks)})' for host, ks in by_host.items()))
    if keys is None:
        print(f'  {runtime.word("worktree_list_failed")}、別の機械の{layers.child_word()}が開いているかを確認していない')
        return out
    for k, h in sorted(hosts.items()):
        sid = (cfg.get('children') or {}).get(k) or (h or {}).get('session')
        if sid and coord_common.session_gone(sid, keys):
            print(f"  セッションの無い{layers.child_word()} ({(h or {}).get('host')}): {k}")
            out.append(f"{layers.child_word()} {k} ({(h or {}).get('host')} の {(h or {}).get('path')}) にエージェントがいない (止まっていないか確認する)")
    return out


def resume(a):
    cfg = load_config()
    problems = []
    print(f'== 再開時の点検 {time.strftime("%Y-%m-%d %H:%M:%S")} ==')

    # 1. server.py
    server_ok, code = coord_common.probe_server(cfg['port'])
    lpid = machine.listen_pids(cfg['port'])
    print(f"server.py: /api/state={code} pid(待ち受け)={','.join(lpid) or '-'} pid(file)={coord_common.pid_alive('server.pid') or '-'}")

    # 2. sync_live.py (pid と live.json の新しさ)
    spid = coord_common.pid_alive('sync_live.pid')
    age = time.time() - os.path.getmtime(LIVE) if os.path.exists(LIVE) else 1e9
    # 動いているかは live.json の新しさで見る。pid の書き置きは常駐の仕組みの再起動の間に古くなる
    sync_ok = age < 180
    print(f'sync_live.py: live.json は {int(age)} 秒前 pid(file)={spid or "-"} {machine.word("service_manager")}={coord_common.service_pid(cfg, "sync") or "-"}')

    if not (server_ok and sync_ok):
        which = 'all' if not server_ok and not sync_ok else ('server' if not server_ok else 'sync')
        if a.no_restart:
            problems.append(f'{which} が止まっている (restart.sh {which})')
        else:
            print(f'→ restart.sh {which} で再起動する')
            r = subprocess.run([os.path.join(HERE, 'restart.sh'), which], capture_output=True, text=True, timeout=180)
            print('  ' + (r.stdout + r.stderr).strip().replace('\n', '\n  '))
            if r.returncode != 0:
                problems.append('restart.sh が失敗した')

    # 2b. 担当の正本 (実行環境で窓口の担当として結び付いた worktree) と config.json の children の突き合わせ
    wt = cfg.get('coordinator_worktree')
    if wt and runtime.available():
        try:
            ws = runtime_worktrees(cfg)
            me = next((w for w in ws if w.get('path') == wt), None)
            byname = {w.get('path', '').rstrip('/').split('/')[-1]: w for w in ws}
            archived = {str(c.get('key')) for c in read_json(STATE, {}).get('children_archived') or [] if isinstance(c, dict)}
            kids, missing, left, idle, tools = child_worktree_match(cfg, me, byname, archived)
            print(f'{layers.child_word()} worktree ({runtime.name()}): {len(kids)} / config.json: {len(cfg["children"])}')
            if left:
                print(f'  閉じた{layers.child_word()}の worktree が {len(left)} 件残っている: {" ".join(left[:10])}')
                problems.append(f'閉じた{layers.child_word()}の worktree が {len(left)} 件残っている (coord.py worktree gc --apply {" ".join(left[:10])} で消す。書き換えが残る物は消さずに理由が出る)')
            if tools:
                print(f'  {layers.child_word()}でない worktree (config.json の tool_worktrees。要対応にしない): {" ".join(tools)}')
            for k in missing:
                print(f'  config.json に無い{layers.child_word()}: {k}'); problems.append(f'{layers.child_word()} {k} が config.json に無い (セッションと {runtime.word("session_id")} を確認して足す)')
            # 窓口の下から外れた担当の worktree (作ったときは窓口の下に置いたのに外れていた) を付け直す。外れたのに気づいた時刻を残す
            for k in [k for k in cfg['children'] if k not in kids and k in byname]:
                note = coord_common.ensure_parent(byname[k].get('path'), wt, cfg)
                if note:
                    print(f'  {NOW()} {note}'); problems.append(note)
            for k in idle:
                print(f'  セッションの無い{layers.child_word()}: {k}'); problems.append(f'{layers.child_word()} {k} にセッションが無い (止まっていないか確認する)')
            problems += remote_children_report(cfg)
        except Exception:  # noqa: BLE001
            print(f'{layers.child_word()} worktree の突き合わせ: worktree の一覧が読めなかった'); problems.append(f'{layers.child_word()} worktree を突き合わせられない')

    # 2c. 窓口の登録簿 (<登録簿のフォルダ>/<run_id>.json)。担当のコマンド (coord-report・coord-checkpoint など) が窓口を見つけ、
    # ほかの窓口の coord-resources がどのコンテナのまとまりがどの担当かを引く (コンテナを使わない PC でも窓口を見つけるのに要るので毎回書く)
    ok, line = register_coordinator()
    print(line)
    if not ok:
        problems.append('登録簿を書けない (coord-resources register)')

    problems += backlog_report(detail=True)

    # 4. 担当の画面に出たままの選択肢と、許可の確認で止まった担当。live.json は監視 (sync_live) が実行環境とエージェントのインターフェースから作る一般の形:
    #    pending_in_session = 担当のセッションに出たまま答えの無い選択肢の並び (前の版の欄の名前は値 old_field_names で読み替える)、blocked = 操作の許可の確認で止まっている ({since, tool: 確認を求めた操作の名前, tool_input: その内容})
    live = {k: layers.renamed_fields('live', v) for k, v in read_json(LIVE, {}).get('children', {}).items()}
    stuck = {k: v['pending_in_session'] for k, v in live.items() if v.get('pending_in_session')}
    errs = {k: v['error'] for k, v in live.items() if v.get('error')}
    blocked = {k: v['blocked'] for k, v in live.items() if v.get('blocked') and k not in stuck}
    for k, b in blocked.items():
        print(f"  {k}: {b.get('since')} から、画面が人の入力を待っている ({b.get('tool') or '画面の確認'}: {b.get('tool_input') or ''})")
        problems.append(f'{k} の画面が人の入力を待っている ({layers.parent_word()}の連絡が届かない。通知 HUMAN-WAIT の片付け方のとおりにする)')
    print(f'画面で止まっている{layers.child_word()}: {len(stuck) + len(blocked)}')
    for k, v in stuck.items():
        print(f'  {k} ({cfg["children"].get(k)}): {" / ".join(v)}')
        problems.append(f'{k} の画面に選択肢')
    for k, v in errs.items():
        print(f'  {k}: 取得失敗 {v}')
    # 端末の取れない担当も、会話記録の最後から数える。数えられない担当は 0 にしない
    states = coord_common.child_states(cfg, live, time.time(), state=read_json(STATE, {}))
    for kind in ('手が空いて待っている', '窓口の返事待ち', '状態が分からない'):
        kids = [k for k, v in states.items() if v['state'] == kind]
        print(f"{kind}の{layers.child_word()}: {len(kids)}" + (f" ({', '.join(kids)})" if kids else ''))
        if kids and kind != '手が空いて待っている':
            problems.append(f"{kind}の{layers.child_word()} {len(kids)} 人")
    print(f"{layers.child_word()}の{coord_common.spaced(runtime.word('ask_kind'))}で 30 分を過ぎて片付いていないもの: coord.py child-asks で見る")

    # 6. 窓口の inbox (担当の連絡・ANSWER/DIRECT の通知) の未読
    try:
        msgs, err = runtime.inbox_unread(cfg)
    except Exception as e:  # noqa: BLE001
        msgs, err = None, repr(e)[-200:]
    if msgs is None:
        print('inbox: 読めなかった ' + str(err or ''))
        problems.append('inbox が読めない')
    else:
        print(f'inbox の未読: {len(msgs)} (読むのは {runtime.cmd("inbox_check", run=cfg.get("run_id") or "")})')
        for m in msgs[:20]:
            print(f"  {m.get('type')} {m.get('from_handle')}: {m.get('subject')}")
        if msgs:
            problems.append(f'inbox の未読 {len(msgs)}')

    # 7. 通知の失敗 (直近 20 行の NG)
    if os.path.exists(NOTIFY_LOG):
        ng = [l.strip() for l in open(NOTIFY_LOG, encoding='utf-8').readlines()[-20:] if ' NG ' in l]
        if ng:
            print('通知の失敗 (notify.log):')
            for l in ng:
                print('  ' + l[:200])
            problems.append(f'通知の失敗 {len(ng)} 件')

    # 本人に見えない待ちも出す。resume だけを見て答えると、待ちのチケットを落とす
    problems += audit_report() + drafts_report() + waiting_report() + stalled_report() + movers_report() + unread_reports_report() + close_report()
    print_answer_stats()
    # 圧縮の後に、出しかけのチケットがどの一覧にあるかを忘れて todo add/publish を打ち直さない
    for line in coord_brief.resume_lines():
        print(line)
    q = read_json(coord_busy.QUEUE, {}).get('rows') or []
    print(f'キュー: {len(q)} 件' + (f' (先頭: {q[0].get("title")})' if q else ''))
    print(f'要約の正本: {coord_brief.write_brief()} (再起動するなら coord.py restart)')
    rules = [layers.skill_path('references', 'coordinator-rules.md')] + layers.rule_files('coordinator-rules.md')
    print(f'決まりの全文: {" ".join(rules)} (圧縮の後なら読み直す)')
    print('== 要対応: ' + ('; '.join(problems) if problems else 'なし') + ' ==')


def brief(a):
    """窓口の要約の正本 (dashboard/brief.md) を書く。再起動した後はこれを読んで続ける"""
    print(f'要約の正本を書いた: {coord_brief.write_brief()}')


def restart(a):
    """窓口の会話を始め直す (エージェントの restart_command)。要約の正本を書いてから。会話の始めのフックが要約を読ませる"""
    path = coord_brief.write_brief()
    drafts = [d.get('id') for d in read_json(STATE, {}).get('todo_drafts') or [] if isinstance(d, dict)]
    print(f'要約の正本を書いた: {path}')
    if drafts:
        print(f'出しかけの下書き {len(drafts)} 件 ({", ".join(drafts[:6])}) は要約の「進行中の操作」に載せた')
    target = f'--to {a.target}' if a.target else '(窓口のチャットのセッション)'
    if not a.confirm:
        print(f'始め直す準備ができた。本人との話に答え終えた区切りで、coord.py restart {target if a.target else ""} --confirm'.replace('  ', ' '))
        return
    cfg = load_config()
    command = agent.restart_command()
    if not command:
        die(f'{agent.name()} に会話を始め直すコマンドが無い (エージェントのアダプターの RESTART_COMMAND)')
    if a.target:
        code, out = runtime.input_send(cfg, a.target, command)
        print(out)
        return
    # 端末の無いチャットの窓口: 窓口がこの応答を終えて手が空くまで裏で待ち、始め直すコマンドを送る
    import coord_flow
    me = coord_flow.coordinator_handle(cfg.get('run_id'))
    sid = (me or '').split(':', 1)[-1] or runtime.session_id()
    if not sid:
        die(f'窓口のセッションが分からない (登録簿の coordinator_session も {runtime.session_env()} も無い)。--to を渡す')
    log = os.path.join(DASH, 'restart.log')
    with open(log, 'a', encoding='utf-8') as f:
        f.write(f"\n== {time.strftime('%Y-%m-%d %H:%M:%S')} restart {sid}\n")
        f.flush()
        started, err = runtime.send_command_when_idle(cfg, sid, command, 1800, f)
    if not started:
        die(f'始め直すコマンドを送れなかった: {err}')
    print(f'この応答を終えて手が空いたら (30 分まで待つ)、窓口のチャットに {command} が届く。{"始めの " + agent.word("hook") + " が" if agent.word("hook") else "会話の始めの処理が"}要約 {path} を戻す。結果は {log}')


def queue(a):
    """キュー (監視が毎分書く dashboard/coord-queue.json)。窓口が応答を終えるたびに、止まる前の処理 (エージェントのアダプター) が先頭を渡す"""
    q = read_json(coord_busy.QUEUE, {})
    rows = q.get('rows') or []
    at = time.strftime('%H:%M', time.localtime(q['at'])) if q.get('at') else '-'
    print(f'キュー ({at} 時点): {len(rows)} 件 (渡すのは config の coord_queue が live のとき: 今 {load_config().get("coord_queue") or "off"})')
    for line in coord_busy.queue_lines(rows, limit=a.limit):
        print(f'  {line}')
    if rows:
        print(f"  先頭の片付け方: {rows[0].get('how')}")


def ignored(x, *flags, store_true=()):
    """前のバージョンの窓口が打つ引数 (前のバージョンとの互換)。受けて何もしない"""
    for f in flags:
        x.add_argument(f, help=argparse.SUPPRESS)
    for f in store_true:
        x.add_argument(f, action='store_true', help=argparse.SUPPRESS)


def full_sha(text):
    if not re.fullmatch(r'[0-9a-f]{40}', text):
        raise argparse.ArgumentTypeError('コミットは 40 桁で書く')
    return text


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)

    todo = sub.add_parser('todo').add_subparsers(dest='sub', required=True)
    todo.add_parser('list').set_defaults(fn=todo_list)
    x = todo.add_parser('add')
    x.add_argument('--pass-check', action='append', help='試しの間のチェックの止めを理由を書いて通す "<チェックの名前>=<理由>" (通した回数は試しの記録に残り、期限のチケットに出る)')
    x.add_argument('--id', required=True); x.add_argument('--kind', choices=('question', 'action'))
    # 担当のチケット (--from-child) から取り込むときは、ファイルにある欄を書かなくてよい
    for f in ('task', 'title', 'decide', 'why-owner', 'checked', 'why', 'how', 'owner-basis', 'reply-to', 'ledger-row', 'pr', 'purpose', 'due', 'important', 'thread'):
        x.add_argument(f'--{f}')
    # 担当のセッションに出た選択肢への答えにする指定 "<セッションの id>:<質問の id>"
    x.add_argument('--reply-choice', dest='reply_choice')
    x.add_argument('--work-stage', choices=coord_common.work_stages(), help='作業の段階。一覧のチケットの上にタグで出る')
    x.add_argument('--option', action='append', help='"<案>|<説明>" か "<案>|<説明>|<その案の動画のパス>" (動画はチケットの中で案の横に流れる)')
    x.add_argument('--step', action='append', help='"<題>|<内容>"')
    x.add_argument('--exclude', action='store_true', help='外すものを選ぶ質問 (押した案が薄くなり、残りが目立つ)')
    x.add_argument('--criterion', action='append', help='外す基準 "<基準>|<内容>" (チケットの頭に畳んで出る)')
    x.add_argument('--multi', action='store_true'); x.add_argument('--at', type=int)
    x.add_argument('--answers', action='append', help=f'このチケットが答える、決定の記録の本人の質問の id (d<番号>-<{layers.child_word()}>)')
    x.add_argument('--approval', action='append', choices=coord_checkpoints.approvals(), help=f'本人に何を承認してもらうか (承認の答えは自動で{layers.child_word()}へ渡さない)')
    x.add_argument('--evidence', action='append', help='確認した物 (パス・URL・PR・commit)')
    x.add_argument('--priority', help=f"優先の種類: {' / '.join(priority_order())}。チケットの分類で、並びには使わない")
    x.add_argument('--new-task', help='結ぶ開いたタスクが無いとき: やること 1 行。一覧に出すときにタスクを作って結ぶ')
    x.add_argument('--from-child', help=f'{layers.child_word()}が coord-checkpoint list --kind … で作ったチケットのファイル。引数で書いた欄が勝つ')
    x.add_argument('--request', help='元の本人の要求 (r-…)'); x.add_argument('--no-request', help='本人の言葉が元でない理由'); ignored(x, '--base'); x.set_defaults(fn=todo_add)
    x = todo.add_parser('publish'); x.add_argument('id'); x.add_argument('--at', type=int)
    x.add_argument('--pass-check', action='append', help='試しの間のチェックの止めを理由を書いて通す "<チェックの名前>=<理由>" (通した回数は試しの記録に残り、期限のチケットに出る)')
    x.add_argument('--closes', nargs='+', help='同じ担当の開いたチケットのうち、このチケットで置き換わるので閉じるもの')
    x.add_argument('--keeps', nargs='+', help='同じ担当の開いたチケットのうち、このチケットと矛盾せず残すもの (--keep-reason が要る)')
    x.add_argument('--keep-reason', help='--keeps のチケットを残す理由 (このチケットと両方に答えが要るわけ)')
    ignored(x, '--answer', '--after-reread', '--urgent'); x.set_defaults(fn=todo_publish)
    todo.add_parser('publish-blocks', help='同じ担当の開いたチケットを振り分けずに止められた回数').set_defaults(fn=todo_publish_blocks)
    x = todo.add_parser('edit'); x.add_argument('id'); x.add_argument('--field')
    x.add_argument('--pass-check', action='append', help='試しの間のチェックの止めを理由を書いて通す "<チェックの名前>=<理由>" (通した回数は試しの記録に残り、期限のチケットに出る)')
    x.add_argument('--set-file', help='複数の欄をまとめて差し替える {"欄": 値, ...} の JSON。チェックは差し替えた後のチケットに 1 回掛ける')
    x.add_argument('--value'); x.add_argument('--json', action='store_true')
    x.add_argument('--show', action='store_true', help='返事が作業中の通知の形でも、答えなので一覧に出し直す')
    x.add_argument('--unfold', action='store_true', help='本人が下げたチケットの畳みを外して、一覧の上に見せ直す (付けなければ、下げた後に本人が答え・コメントしたときだけ外れる)')
    x.add_argument('--keep-reason', help='待ちから戻すとき、同じ担当の開いた質問と別の話なら「別の話: <何が別か>」'); x.set_defaults(fn=todo_edit_with_facts)
    x = todo.add_parser('priority', help='優先の種類と期限をまとめて書き、一覧を並べ直す'); x.add_argument('value', nargs='?')
    x.add_argument('ids', nargs='*'); x.add_argument('--due'); x.add_argument('--missing', action='store_true')
    x.set_defaults(fn=todo_priority)
    x = todo.add_parser('move'); x.add_argument('id'); x.add_argument('--at', type=int, required=True); x.set_defaults(fn=todo_move)
    x = todo.add_parser('fill-tasks', help='task に担当の名前が入ったチケットを、その担当の開いたタスクの id に替える (開いたタスクが 1 つの担当だけ。--apply が無ければ数えるだけ)')
    x.add_argument('--apply', action='store_true'); x.set_defaults(fn=todo_fill_tasks)
    x = todo.add_parser('close-answered', help='本人が選択肢で答えて処理済みのチケットを、一覧から questions へ移す (answers done も同じことをする)')
    x.add_argument('--dry-run', action='store_true'); x.set_defaults(fn=todo_close_answered)
    x = todo.add_parser('hold', help='本人が保留にしたチケットを保留の画面へ'); x.add_argument('id'); x.add_argument('--quote', required=True, help='本人の原文')
    x.add_argument('--at'); x.add_argument('--answer', type=int); x.add_argument('--row', action='append', help='同じ件の保留の行 (二重に出さない)')
    x.add_argument('--open', action='append', help='開くボタンを足す (表示名=ファイル)'); x.add_argument('--drop-open', action='append', help='もう開かないボタンを外す (道に含む字)'); x.set_defaults(fn=todo_hold)
    x = todo.add_parser('unhold', help='保留の画面から一覧へ戻す'); x.add_argument('id'); x.set_defaults(fn=todo_unhold)
    x = todo.add_parser('close'); x.add_argument('id'); x.add_argument('--note', required=True)
    x.add_argument('--answered-in', help='本人の最後のコメントの質問への答えを、返事の欄でなく別の所で返したとき、その場所 (窓口のチャットの時刻・別のチケットの id)')
    coord_no_drop.add_flags(x)
    x.add_argument('--unasked', metavar='<理由>', help='本人がまだ何も書いていない、おすすめが「今のまま」のチケットを、聞かずに決めた理由')
    x.add_argument('--returned', metavar='<返事の先>', help='一覧に出す前に、窓口が担当へ返事をした下書き')
    x.set_defaults(fn=todo_close)

    x = sub.add_parser('not-built', help='作らずに終えた物を見る (見るだけ。下書きは --draft を付けたときだけ作る)')
    x.add_argument('--day', help='YYYY-MM-DD までの分。無ければ前の日まで')
    x.add_argument('--draft', action='store_true', help='本人が見る 1 枚の下書きを作る')
    x.add_argument('--mark', metavar='<id>', help='済んだかを記録から読めない 1 件を分ける (--as と --evidence が要る)')
    x.add_argument('--as', dest='verdict', choices=list(coord_no_drop.VERDICTS), help='done: 済んでいる / continues: 続きを持つ開いたタスクがある / dropped: 作らずに終えた')
    x.add_argument('--evidence', help='根拠 (PR・続きのタスクの id・確認した出力)。dropped は残る困りごと'); x.set_defaults(fn=not_built)

    child = sub.add_parser('child').add_subparsers(dest='sub', required=True)
    x = child.add_parser('add'); x.add_argument('key'); x.add_argument('--title', required=True)
    x.add_argument('--area', nargs='+', help='この担当の範囲 (config の child_areas)。無ければ題を範囲にする')
    x.add_argument('--repo', default=layers.value('child_repo') or ''); x.add_argument('--tickets'); x.add_argument('--stage', default='着手')
    x.add_argument('--phase', default='working', choices=CHILD_PHASES)
    x.add_argument('--badge', default=''); x.add_argument('--now', default=''); x.add_argument('--next', default='')
    x.add_argument('--note'); x.add_argument('--session', help=f'{layers.child_word()}のセッション (実行環境のセッションの id)。config の children にも足す')
    x.add_argument('--host', help=f'別の機械で動く{layers.child_word()}の、その機械の名前 (実行環境で機械を選ぶ名前)。--session に担当の端末・セッションの名前、--dispatch に立てたときの担当の id、--remote-path にその機械の worktree のパスを書く')
    x.add_argument('--dispatch', help='--host の担当を立てたときの受け取りの担当の id (窓口はこの id 宛てに送る)')
    x.add_argument('--remote-path', help='--host の機械の上の worktree のパス')
    x.add_argument('--checked', help='済んでいそうな PR・コミットを確認した結果 (止められたとき)')
    x.add_argument('--request', help='元の本人の要求 (r-…)'); x.add_argument('--no-request', help='本人の言葉が元でない理由'); x.set_defaults(fn=child_add)
    x = child.add_parser('reset', help=f'担当の会話を空にし ({agent.restart_command() or "会話を始め直すコマンド"})、引き継ぎの文書 {coord_common.HANDOFF_DOC} と取り決めを読ませて'
                         f' {runtime.word("status_kind")} を 1 回返させる。このコマンドが担当の手が空くのを最大 {RESET_WAIT_S // 60} 分待つ (待つ間は返らない。空かなければ終了コード 1)')
    x.add_argument('child'); x.add_argument('--dry-run', action='store_true'); x.set_defaults(fn=child_reset)
    x = child.add_parser('edit')
    x.add_argument('key'); x.add_argument('--field', required=True, choices=('title', 'stage', 'phase', 'badge', 'now', 'next', 'note', 'tickets', 'wait_until'))
    x.add_argument('--value', required=True); x.set_defaults(fn=child_edit)
    x = child.add_parser('retro', help=f'振り返りのコマンド (レイヤーの値 retro_command) を{layers.child_word()}のセッションに流す。本人の書き込みと取り違えないよう窓口の文として記録する')
    x.add_argument('key'); x.set_defaults(fn=child_retro)
    x = child.add_parser('archive', help=f'消した{layers.child_word()}・閉じた{layers.child_word()}のカードを一覧から外して記録に移す。消した{layers.child_word()}は config の children からも外す')
    x.add_argument('keys', nargs='*'); x.add_argument('--done', action='store_true', help=f'phase が done の{layers.child_word()}を全部'); x.add_argument('--note')
    x.add_argument('--decisions-checked', help='記録の無い本人の決定が残ったまま閉じるときの、どう確認したか (記録に残す)')
    x.add_argument('--no-retro', help='振り返り (retro) を流せない・流さない理由 (本人の原文と日付など、10 字以上)')
    x.add_argument('--hand-words-to', help=f'閉じる{layers.child_word()}に渡したまま片付いていない本人の言葉を付け替える先 (今の担当の名前か coord)')
    x.add_argument('--hand-rows-to', help=f'閉じる{layers.child_word()}が持つタスクを移す先 (次の担当の名前か coord)。担当なら自動で送る')
    x.add_argument('--keep-worktree', action='store_true', help=f'外した{layers.child_word()}の worktree を消さない (既定は、書き換えが残っていなければ消す)'); x.set_defaults(fn=child_archive)
    wtp = sub.add_parser('worktree', help='worktree の片付け').add_subparsers(dest='sub', required=True)
    x = wtp.add_parser('gc', help=f'窓口の下の worktree のうち、カードもセッションも無い物を数える。--apply で消す (書き換えが残る物は消さずに理由を出す。夜の整理も流す)')
    x.add_argument('names', nargs='*'); x.add_argument('--apply', action='store_true'); x.set_defaults(fn=worktree_gc)

    x = sub.add_parser('words', help='本人の発言の記録と、さかのぼりの確認'); x.add_argument('sub', nargs='?', choices=['list', 'show', 'collect', 'trace', 'mark'], default='list', help='show <w-…> で発言の全文')
    x.add_argument('ids', nargs='*'); x.add_argument('--limit', type=int, default=40); x.add_argument('--state', choices=['handled', 'no_action', 'open'], default='handled')
    x.add_argument('--note'); x.set_defaults(fn=words)
    x = sub.add_parser('request', help='本人の言葉を要求として残し、済むまで監視する')
    x.add_argument('sub', nargs='?', choices=['list', 'todo', 'stalled', 'start', 'new', 'add', 'none', 'done', 'hold', 'stop', 'gaps', 'thread', 'reason', 'wait', 'result', 'next', 'unlink'],
                   default='list'); x.add_argument('id', nargs='?')
    x.add_argument('--what'); x.add_argument('--kind', choices=['依頼', '質問']); x.add_argument('--word', action='append', help='w-… か answer:<番号>')
    x.add_argument('--said', action='append', help='言葉の id の代わりに、本人の原文の一部'); x.add_argument('--task', action='append', help='ledger:<タスクの id> / item:<チケット> / pr:#<番号> / pr:<別名>#<番号> / child:<担当>')
    x.add_argument('--meeting', help='会議での本人の言葉を元にするとき: 会議と文字起こしの時刻'); x.add_argument('--quote', help='--meeting の本人の原文')
    x.add_argument('--why'); x.add_argument('--evidence'); x.add_argument('--owner-said'); x.add_argument('--limit', type=int, default=60)
    x.add_argument('--text', help='request result の、何が出来たかの 1〜2 文 (種類と証拠はプログラムが埋める)')
    x.add_argument('--turn', choices=['owner', 'worker', 'other', 'none'], help='new・add・next: 誰の番か (owner あなた・worker 担当が作業中・other ほかを待つ・none 誰も持っていない)')
    x.add_argument('--next', help='new・add・next: 次の手 (誰が何をすれば進むか。この要求の話だけ)'); x.add_argument('--by', help='new・add・next: 次の手を動かす担当。unlink: 外した人 (既定は窓口)')
    x.add_argument('--to', help='unlink: 外したものを移す先の要求 (r-…)'); x.add_argument('--no-request', help='unlink: 外したタスクを、本人の言葉が元でないタスクにする理由')
    x.add_argument('--none', help='unlink: 外した言葉を、応える物が無い言葉にする理由')
    x.set_defaults(fn=request_cmd)
    import coord_waits
    x = sub.add_parser('wait', help='依頼かタスクが待つ外の出来事 (PR・CI・本人の答え・担当が見て確認するもの)。監視が確認して担当を再開させる')
    x.add_argument('sub', choices=['list', 'add', 'arrived', 'again', 'extend', 'drop', 'sweep']); x.add_argument('id', nargs='?', help='arrived・again・extend・drop: 待つものの id (wt-…)')
    x.add_argument('--on', help='add: 依頼 (r-…) かタスク (タスクの id)'); x.add_argument('--what', help='add: 何を待つか')
    x.add_argument('--check', help='add: どこで確認するか pr:#<番号> / ci:#<番号> / item:<チケット> / look:<担当|coord>')
    x.add_argument('--at', help='add・again・extend: 確認する時刻 "YYYY-MM-DD HH:MM" (look は必須)'); x.add_argument('--until', help='add・extend: 期限 (14 日以内。add の既定は 14 日後)')
    x.add_argument('--wake', help='add: 届いたら再開させる担当 (窓口なら coord)'); x.add_argument('--by', help='誰が書いたか (既定は coord)')
    x.add_argument('--evidence', help='arrived: 何で確認したか'); x.add_argument('--note', help='again: 今の状態'); x.add_argument('--why', help='extend・drop: 理由')
    x.add_argument('--all', action='store_true', help='list: 届いた・やめたものも出す'); x.add_argument('--json', action='store_true', help='sweep: 通知を JSON で出す')
    x.set_defaults(fn=coord_waits.wait_cmd)
    x = sub.add_parser('route', help='窓口の受け方の構築し直しの振り分けと比較。hold <担当> --reason で、その担当の質問を自動で出さず窓口が受ける')
    x.add_argument('sub', nargs='?', choices=['compare', 'list', 'hold', 'release', 'holds'], default='compare'); x.add_argument('child', nargs='?')
    x.add_argument('--since'); x.add_argument('--limit', type=int, default=40); x.add_argument('--reason'); x.set_defaults(fn=route_cmd)
    og = sub.add_parser('outgoing', help='人に送る文: 経緯を知らない item_reader の突き合わせ・差し戻しの数').add_subparsers(dest='sub', required=True)
    x = og.add_parser('crosscheck'); x.add_argument('id'); x.set_defaults(fn=outgoing_crosscheck)
    x = og.add_parser('stats'); x.add_argument('--gate', default='', help='前後を分ける時刻 (YYYY-MM-DD HH:MM)。無ければ全部を「後」に数える'); x.set_defaults(fn=outgoing_stats)
    st = sub.add_parser('stalled', help='止まっているタスク (決まった時刻に自動で LLM で洗い出す)').add_subparsers(dest='sub')
    st.add_parser('run').set_defaults(fn=stalled_run)
    st.add_parser('list').set_defaults(fn=stalled_list)
    st.add_parser('table', help='拾えた件・本人が指摘した見落とし・使った枠を、感度と特異度の表にして出す').set_defaults(fn=stalled_table)
    x = st.add_parser('miss', help='本人が指摘した見落とし (洗い出しが拾えなかった止まっているタスク) を残す'); x.add_argument('id'); x.add_argument('--note', default=''); x.set_defaults(fn=stalled_miss)
    x = st.add_parser('verdict', help='拾った件が本当に止まっていたかを残す (止まっていなかったときは --not-stalled)'); x.add_argument('id'); x.add_argument('--not-stalled', action='store_true')
    x.add_argument('--note', default=''); x.set_defaults(fn=stalled_verdict)
    sub.choices['stalled'].set_defaults(fn=stalled_list)
    x = sub.add_parser('step', help='担当がタスクを分けた作業 (深さの限りは無い)。下位のエージェントに渡す作業ごとに足し、証拠を付けて閉じる。担当は coord-report step で呼ぶ')
    x.add_argument('sub', choices=['add', 'done', 'drop', 'list']); x.add_argument('id', nargs='?')
    x.add_argument('--child', help='分けた担当 (coord-report が自分の名前を入れる。無ければ窓口)'); x.add_argument('--what')
    x.add_argument('--parent', help='上のタスク: タスクか作業の id (無ければ、その担当が動かす開いたタスクが 1 つならそれ)')
    x.add_argument('--evidence', help='done: 何で確認したか'); x.add_argument('--why', help='drop: やめた理由')
    x.add_argument('--root', help='list: このタスクの木だけ'); x.set_defaults(fn=step_cmd)
    led = sub.add_parser('ledger').add_subparsers(dest='sub', required=True)
    x = led.add_parser('set'); x.add_argument('row_id'); x.add_argument('--status'); x.add_argument('--needs')
    x.add_argument('--what'); x.add_argument('--section', choices=LEDGER_SECTIONS)
    x.add_argument('--to-section', choices=LEDGER_SECTIONS); x.add_argument('--revisit', type=revisit_time)
    x.add_argument('--why', help='--revisit が 4 時間より先のとき必須: その時刻まで待つ理由 (会議・リリースなど)')
    x.add_argument('--pr', help='このタスクが待つ PR (番号 123 か、別のリポジトリなら <別名>#40。別名はレイヤーの値 repos)。入ったら監視がタスクを閉じる')
    x.add_argument('--parent', help='親のタスクの id (開いたタスク)。none で親を外す。輪になる付け替えは止める')
    x.add_argument('--minutes', help='出どころの議事録のコピーの場所 (< worktree >/<道>.md|txt か絶対パス)。出どころの文は変えず、場所だけを足すか差し替える。同じ時刻の前後が引けなければ書かない')
    x.add_argument('--show-at', type=revisit_time, help='本人の作業のタスク: 一覧に出す約束の時刻'); x.set_defaults(fn=ledger_set)
    x = led.add_parser('add'); x.add_argument('--section', required=True, choices=LEDGER_SECTIONS)
    x.add_argument('--id', required=True); x.add_argument('--what', required=True)
    x.add_argument('--from', dest='from_', required=True); x.add_argument('--needs', required=True)
    x.add_argument('--status', required=True); x.add_argument('--revisit', type=revisit_time); x.add_argument('--why', help='--revisit が 4 時間より先のとき必須: その時刻まで待つ理由 (会議・リリースなど)')
    x.add_argument('--show-at', type=revisit_time, help=f'本人の作業のタスク ({OWNER_WORK_SECTION}) は必須: 一覧に出す約束の時刻')
    x.add_argument('--over-cap', help='手持ちが上限の担当に、急ぎで足す理由')
    x.add_argument('--parent', help='親のタスクの id (開いたタスク)。親は開いた子が全部閉じるまで閉じない')
    x.add_argument('--pr', help='このタスクが待つ PR (番号 123 か、別のリポジトリなら <別名>#40。別名はレイヤーの値 repos)。入ったら監視がタスクを閉じる')
    x.add_argument('--to', help='動かす人: child:<担当> / owner:<一覧のチケット> / coord / event:<出来事> / person:<人>'); x.add_argument('--request', help='元の本人の要求 (r-…)'); x.add_argument('--no-request', help='本人の言葉が元でない理由'); x.set_defaults(fn=ledger_add)
    x = led.add_parser('done'); x.add_argument('row_id'); x.add_argument('--note', required=True)
    x.add_argument('--verified', help='何で確認したか (PR・画面・ログ・本人の答えなど)。無いと閉じない (修正のタスクは確認待ちにする)。' + coord_no_drop.READABLE)
    x.add_argument('--owner-ok', action='store_true', help='直しのタスクを外すことを本人が「外してよい」と答えた (答え drop-<タスクの id> か --source が出典になる)')
    x.add_argument('--source', help='--owner-ok の出典 (w-… / answers[n] / URL / 本人のチケットの id)'); x.set_defaults(fn=ledger_done)
    x = led.add_parser('drop', help='タスクを取り下げる。本人の要求に結ばれていないタスクは --why (窓口の理由) で閉じる。結ばれたタスクは --source (本人の発言の出典) があれば閉じ、無ければ直しのタスクは本人に聞くチケットの下書きにする')
    x.add_argument('row_id'); x.add_argument('--why', required=True)
    x.add_argument('--source', help='本人の発言の出典: w-… / answers[n] / URL / 本人のチケットの id')
    x.add_argument('--with-children', action='store_true', help='開いた子・孫もまとめて同じ出典で取り下げる (付けないと、開いた子があるタスクは取り下げない)')
    x.set_defaults(fn=ledger_drop)
    for y in (led.choices['done'], led.choices['drop']):
        coord_no_drop.add_flags(y)
        y.add_argument('--request-done', action='append', metavar='r-…=<証拠>', help='これが最後の開いたタスクの依頼を、済みにする証拠。"r-1,r-2=<証拠>" とまとめて書ける。重ねられる')
        y.add_argument('--request-next', action='append', metavar='r-…=<次のタスク>', help='これが最後の開いたタスクの依頼の、次にやること 1 行 (タスクを作って結ぶ) か、開いたタスクの id。重ねられる')
    x = led.add_parser('history', help='タスクの出来事 (足した・変えた・渡した・閉じた・取り下げた を誰が何時に)'); x.add_argument('row_id'); x.set_defaults(fn=ledger_history)
    x = led.add_parser('fixes', help='本人の答えの修正を 1 件ずつのタスクにする (全部を選んだ答えは渡すと自動でタスクにする)'); x.add_argument('idx', type=int)
    x.add_argument('--file', help='直しの並び (1 行 1 件)'); x.add_argument('--to', help='持たせる担当 (既定はチケットの担当)'); x.set_defaults(fn=ledger_fixes)
    x = led.add_parser('hand', help='タスクに動かす人を持たせる。担当なら自動で送る'); x.add_argument('row_ids', nargs='+')
    x.add_argument('--over-cap', help='手持ちが上限の担当に、持っている仕事の続きとして渡す理由')
    x.add_argument('--to', required=True); x.add_argument('--revisit', type=revisit_time); x.add_argument('--status')
    x.add_argument('--why', help='--revisit が 4 時間より先のとき必須: その時刻まで待つ理由 (会議・リリースなど)')
    x.add_argument('--checked', help='済んでいそうな PR・コミットを確認した結果 (止められたとき)'); x.set_defaults(fn=ledger_hand)
    x = led.add_parser('remind', help='見直しの時刻を過ぎた担当のタスクを担当へ送り直す (監視が呼ぶ)'); x.set_defaults(fn=ledger_remind)
    x = led.add_parser('due'); x.set_defaults(fn=ledger_due)
    x = led.add_parser('uncandidate', help='タスクの「閉じる候補」のフラグを外す (タスクは開いたまま)')
    x.add_argument('row_ids', nargs='+'); x.set_defaults(fn=ledger_uncandidate)
    for name in ('link', 'unlink'):
        x = led.add_parser(name, help='タスクに「何が済めば始められるか」を書く / 外す ')
        x.add_argument('row_id'); x.add_argument('--on', required=True, help='待つ相手: タスクの id・担当の名前・出来事 (短い名詞)')
        if name == 'link':
            x.add_argument('--what', required=True, help='何が済むと始められるか')
        x.set_defaults(fn=ledger_link)
    tpc = sub.add_parser('topics', help='議事録のトピック (ダッシュボードの切り替え)').add_subparsers(dest='sub', required=True)
    x = tpc.add_parser('routed', help='窓口に届いた行 (作業にする・既存の作業に足す・詳細調査・後でまとめる) を作業にした先を残す'); x.add_argument('ids', nargs='+')
    x.add_argument('--bundle', help='後でまとめるの行をまとめて 1 つの作業にしたときの、まとまりの名前'); x.add_argument('--to', required=True); x.set_defaults(fn=topics_cmd)
    x = tpc.add_parser('result', help='詳細調査の結果をその行に戻す (行は押していない行に戻る)'); x.add_argument('id')
    x.add_argument('--text', required=True); x.add_argument('--by', default=''); x.set_defaults(fn=topics_cmd)
    x = tpc.add_parser('reply', help='本人のコメントへの返事をその行に残す (返事待ちで隠れていた行が本人の画面に戻る)'); x.add_argument('id')
    x.add_argument('--text', required=True); x.add_argument('--by', default=''); x.set_defaults(fn=topics_cmd)
    tpc.add_parser('list', help='押していない行と、窓口に届いてまだ振っていない行').set_defaults(fn=topics_cmd)
    x = tpc.add_parser('check', help='トピックのファイルの全部の行に文脈の行 (中心・相手・あなた・前の決定) があるか。欠けていれば止まる'); x.add_argument('date', nargs='?')
    x.set_defaults(fn=topics_cmd)
    tpc.add_parser('pushbacks', help='日ごとの、本人の差し戻しのコメントの数 (文脈を書いた行と書いていない行)').set_defaults(fn=topics_cmd)
    ngt = sub.add_parser('night', help='夜の整理 (references/night-tidy.md)').add_subparsers(dest='sub', required=True)
    x = ngt.add_parser('run', help=f"片付けと{coord_common.spaced(machine.word('container_tidy'))}を流し、作業の記録の担当へ頼む (sync_live が毎晩 night_tidy_at の時刻に流す)")
    x.add_argument('--force', action='store_true'); x.add_argument('--no-containers', action='store_true'); x.add_argument('--no-steward', action='store_true')
    x = ngt.add_parser('record', help='作業の記録の担当が、読んで判断した結果を残す')
    x.add_argument('--picked', type=int); x.add_argument('--closed-rows', type=int); x.add_argument('--linked', type=int); x.add_argument('--note')
    x.add_argument('--item', action='append', help='本人が決める件のチケットの下書き (coord-checkpoint list の .json)')
    ngt.add_parser('report', help='朝の「夜の整理の結果」のチケットのファイルを書き、パスを出す')
    for x in ngt.choices.values():
        x.add_argument('--day', help='夜の回の日付 YYYY-MM-DD (既定は今日)'); x.set_defaults(fn=night)

    x = sub.add_parser('broadcast'); g = x.add_mutually_exclusive_group(required=True); g.add_argument('--file'); g.add_argument('--text')
    g.add_argument('--list', action='store_true', help='配り終えていない決まりの id と、まだ添えていない担当を出す')
    g.add_argument('--withdraw', metavar='ID', help='配った決まりを取り下げる (--why が要る)。まだ添えていない担当には届かない')
    x.add_argument('--why', help='--withdraw の理由')
    x.add_argument('--to', nargs='+', help=f'送る{layers.child_word()}を絞る (既定は動いている{layers.child_word()}全部)')
    x.add_argument('--urgent', help=f'今すぐ作業中の{layers.child_word()}へ送るときの理由。既定は次の連絡に添える')
    x.add_argument('--area', nargs='+', help=f'この領域の{layers.child_word()}だけに配る (config の child_areas)')
    ignored(x, '--all-reason'); x.set_defaults(fn=broadcast)
    x = sub.add_parser('send'); x.add_argument('child')
    g = x.add_mutually_exclusive_group(required=True); g.add_argument('--file'); g.add_argument('--text')
    x.add_argument('--interrupt', help=f'作業中の{layers.child_word()}へ今すぐ割り込んで届けるときの理由 (安全・本番・今起きている事故だけ)。割り込むと{layers.child_word()}がしかけていた操作が止まることがある。既定は待ち (手が空いたときに届く)')
    x.add_argument('--queue', action='store_true', help='(前の形。今は既定が待ちなので付けなくてよい)')
    x.add_argument('--owner-words', help='本人の言葉の原文。--text / --file は窓口の補足になり、欄を分けて送る')
    x.add_argument('--added', help='--owner-words と一緒に: 本人が言っていない、窓口が足した作業とその理由')
    x.add_argument('--answer', type=int, action='append', help=f'本人の答えを渡す文のとき: answers の番号。relay と同じく relayed_at と{layers.child_word()}の決定のタスクを付ける')
    x.add_argument('--re', action='append', help=f"この連絡で片付ける{layers.child_word()}の{coord_common.spaced(runtime.word('ask_kind'))}の id ({runtime.word('message_id')})。CHILD-ASK-DUE で鳴らなくなり、文の終わりに質問への返事だと示す行が付く (無いと担当の止まる前のフックが返事と数えない)")
    x.add_argument('--area', help=f'新しい件を送るとき: その{layers.child_word()}の担当の範囲 (config の child_areas) のどれに当たるか')
    x.add_argument('--off-area', help=f'新しい件が{layers.child_word()}の担当の範囲の外のとき: 理由 (手が空いている以外)。off-area.jsonl に残る')
    x.add_argument('--note-checked', help='補足の確認の指摘が当たらないときの理由 (note-checks.jsonl に残る)')
    x.add_argument('--now', action='store_true', help=f'前の指示を変える連絡など、待たせると手戻りになるとき: 作業中の{layers.child_word()}にも、今の操作が終わった所で読ませる (今の作業は止めない)。送信キューに残る連絡も同じ 1 通で届く')
    x.add_argument('--later', action='store_true', help=f'返事も作業も要らない連絡: {layers.child_word()}を起こさず、次の連絡の先頭に添える')
    ignored(x, '--about', '--direction-ok', '--design-approved', '--point', '--not-merge', '--points-of'); x.set_defaults(fn=send)
    x = sub.add_parser('threads', help='スレッドの一覧・内容・付け替え (migrate は今の保存先から振り分ける)')
    x.add_argument('sub', nargs='?', choices=['list', 'show', 'migrate', 'move', 'merge', 'title', 'important', 'due', 'close', 'reopen'], default='list')
    x.add_argument('key', nargs='?'); x.add_argument('--to'); x.add_argument('--value'); x.add_argument('--dry-run', action='store_true')
    x.add_argument('--all', action='store_true'); x.add_argument('--limit', type=int, default=30); x.set_defaults(fn=threads_cmd)
    x = sub.add_parser('patrol', help='監査役の定期チェック (通知が無い間に見るものと、次に直す候補)'); x.set_defaults(fn=patrol)
    x = sub.add_parser('improve', help='入れた改善の記録と効き目'); x.add_argument('sub', nargs='?', choices=['list', 'record'], default='list')
    x.add_argument('--kind'); x.add_argument('--what'); x.add_argument('--where'); x.add_argument('--at'); x.set_defaults(fn=improve)
    x = sub.add_parser('off-area', help='範囲の外の件の一覧 (done で閉じる)'); x.add_argument('sub', nargs='?', choices=['list', 'add', 'keep', 'done'], default='list')
    x.add_argument('id', nargs='?'); x.add_argument('--note'); x.add_argument('--child'); x.add_argument('--what'); x.set_defaults(fn=off_area_cmd)

    x = sub.add_parser('reports'); x.add_argument('--peek', action='store_true'); x.add_argument('sub', nargs='?', choices=['done'])
    x.add_argument('child', nargs='?'); x.add_argument('at', nargs='?', help='報告の時刻の頭 (例 YYYY-MM-DD HH:MM)'); x.add_argument('--note', default='')
    x.set_defaults(fn=reports)
    rjp = sub.add_parser('rejections', help='本人のコメントを差し戻しか・何を・理由で分け、統計のページに出す').add_subparsers(dest='sub', required=True)
    x = rjp.add_parser('request', help='分け役に渡す文を 1 まとまり出す'); x.add_argument('--limit', type=int, default=coord_rejections.BATCH); x.set_defaults(fn=rejections_request)
    x = rjp.add_parser('record', help='分け役の答えを残す'); x.add_argument('--agent-id', required=True); x.set_defaults(fn=rejections_record)
    x = sub.add_parser('chat-flag', help='本人が返事の差し戻しのボタンで押した件。list [--all] / done <id> [--answer-at <答え直しの返事の時刻>]')
    x.add_argument('sub', nargs='?', choices=('list', 'done'), default='list'); x.add_argument('id', nargs='?'); x.add_argument('--all', action='store_true')
    x.add_argument('--answer-at', help='答え直しの返事の時刻 (YYYY-MM-DD HH:MM:SS。画面のラベルから飛ぶ先。無ければ閉じた時刻)'); x.add_argument('--note'); x.set_defaults(fn=chat_flag_cmd)
    x = sub.add_parser('relay-auto'); x.add_argument('idx', type=int); x.set_defaults(fn=relay_auto)
    x = sub.add_parser('relay'); x.add_argument('idx', type=int)
    x.add_argument('--added', help='本人が言っていない、窓口が足した作業とその理由。補足と別の欄で届く')
    x.add_argument('--child', action='append', help=f'送り先の{layers.child_word()}。同じ答えが複数の{layers.child_word()}の成果物に効くときは重ねる'); x.add_argument('--note')
    x.add_argument('--re', action='append', help=f"この答えで片付ける{layers.child_word()}の{coord_common.spaced(runtime.word('ask_kind'))}の id ({runtime.word('message_id')})")
    x.add_argument('--note-checked', help='補足の確認の指摘が当たらないときの理由 (note-checks.jsonl に残る)')
    ignored(x, '--about', '--not-merge', '--point', '--points-of', store_true=('--now',)); x.set_defaults(fn=relay)
    x = sub.add_parser('intake', help='毎日のエントリーポイント (その日の議事録・チャット) を読んだ記録。done --read … [--picked N --map <地図>] / list')
    x.add_argument('sub', choices=('done', 'list')); x.add_argument('--read', action='append'); x.add_argument('--picked', type=int)
    x.add_argument('--map'); x.add_argument('--note'); x.add_argument('--limit', type=int, default=10)
    x.add_argument('--minutes', action='append', help='<議事録の URL か ID>=<突き合わせの表 .md>。議事録を読んだ回は会議ごとに要る'); x.set_defaults(fn=intake)
    x = sub.add_parser('child-asks', help=f"30 分を過ぎて片付いていない{layers.child_word()}の{coord_common.spaced(runtime.word('ask_kind'))}。done <id>... --note で片付けたと記録する")
    x.add_argument('sub', nargs='?', choices=('done',)); x.add_argument('ids', nargs='*'); x.add_argument('--note')
    x.add_argument('--limit', type=int, default=50); x.set_defaults(fn=child_asks)

    ans = sub.add_parser('answers').add_subparsers(dest='sub', required=True)
    ans.add_parser('pending').set_defaults(fn=answers_pending)
    x = ans.add_parser('latest', help='チケットの最新の答え。id を並べるか --text に文を渡すと、文に出てくるチケットを引く。無ければ最新の n 件')
    x.add_argument('ids', nargs='*'); x.add_argument('--text'); x.add_argument('-n', type=int, default=3); x.set_defaults(fn=answers_latest)
    x = ans.add_parser('show', help='答えの全文'); x.add_argument('idx', type=int, nargs='+'); x.set_defaults(fn=answers_show)
    x = ans.add_parser('adopt', help='替わる前の内容を見て選んだ物を、今の内容と比べて本人の答えにする'); x.add_argument('idx', type=int)
    x.add_argument('--compared', required=True, help='何を比べ、何が分かったか'); x.set_defaults(fn=answers_adopt)
    x = ans.add_parser('done'); x.add_argument('--track', action='store_true', help='コメントを本人の指摘の追跡に足してから処理する'); x.add_argument('idx', type=int, nargs='+')
    x.add_argument('--no-relay', help=f'{layers.child_word()}へ渡さずに処理済みにするときの一言 (記録に残る)'); x.set_defaults(fn=answers_done)

    x = sub.add_parser('merge-order', help='PR を入れる順番の表 (dashboard/merge-order.json)。引数が無ければ全部を、番号だけならその行を出す (書き換えない)。--set-order で並べ替え、--insert で 1 本を途中に足し、--pr と --state で 1 行を直し、--restore で戻す。'
                       '--state go は前の PR を待たずに入れてよいという意味で、本人の選択が無い PR には効かない (コメントだけの答えなら、選択肢を付けたチケットを出し直す)')
    x.add_argument('prs', nargs='*', help='見る PR'); x.add_argument('--pr', help='直す 1 行の PR'); x.add_argument('--state', choices=('wait', 'ask', 'hold', 'go', 'done')); x.add_argument('--note')
    x.add_argument('--set-order', nargs='+', metavar='PR', help='表の並びをこの順に置き換える。済んでいない PR が抜けるなら、番号を出して断る')
    x.add_argument('--insert', metavar='PR', help='1 本を --after <PR> の次に置く (ほかの並びは変えない。表にある PR なら動かす)。--state・--note・--sha・--alone も一緒に書ける')
    x.add_argument('--drop', nargs='+', metavar='PR', help='--set-order のとき: 済んでいないが表から外してよい PR')
    x.add_argument('--restore', nargs='?', const='last', metavar='時刻', help='直前の書き換えの前の表に戻す。list で残っている表の時刻を出し、時刻を書くとその表に戻す (並べ替えと 1 行の書き換えを 20 回分ずつ残す)')
    x.add_argument('--sha', type=full_sha, help='--pr のとき: 本人が承認したコミット (40 桁)。書いた PR だけを、まとめて入れる組に入れる。--compared も要る')
    x.add_argument('--compared', help='--sha のとき必須: そのコミットの差分を、何 (承認した計画・選んだ案の文) と比べたかを 1 文で。この文だけでは通らない。本人の見たコミットと違えば、承認を引き継げる差だけかをスクリプトが判定し、ほかの差があれば断る')
    x.add_argument('--answer', type=int, help='--sha のとき: 承認の答えの番号 (answers の添字)。PR の番号で承認のチケットが引けない計画の承認で要る')
    x.add_argument('--rule', metavar='名前', help='--sha のとき: 本人に聞かずに入れるなら必須。dashboard/no-ask-rules.json にある、今許可されているルールの名前。承認の答えはルールの物を使う')
    x.add_argument('--after', help='--pr のとき: 先に入れる PR。入るまで組に入れない。--insert のとき: 置く場所の 1 つ前の PR (待つ PR には書かない)')
    x.add_argument('--by', metavar='担当', help='--pr のとき: この PR を入れる担当。順番の通知はこの担当だけに「入れてよい」と送り、ほかの担当のマージは止める。書かなければタスクの担当。no で戻す')
    x.add_argument('--alone', help='--pr のとき: 組に入れずに 1 本で入れる理由。no で組に戻す。入らずに閉じた組にいた PR には、監視が付ける (新しいコミットを --sha で書けば外れる)')
    x.add_argument('--json', action='store_true')
    x.set_defaults(fn=lambda a: __import__('coord_ask_gates').order_command(a))
    chk = sub.add_parser('check').add_subparsers(dest='sub', required=True)
    x = chk.add_parser('list'); x.add_argument('--open', action='store_true', help='済んでいない点検だけを出す'); x.set_defaults(fn=check_list)
    x = chk.add_parser('add'); x.add_argument('--id', required=True); x.add_argument('--due', required=True, type=revisit_time, help='"YYYY-MM-DD HH:MM"')
    x.add_argument('--owner', required=True); x.add_argument('--what', required=True)
    x.set_defaults(fn=check_add)
    x = chk.add_parser('done'); x.add_argument('id'); x.add_argument('--note'); x.set_defaults(fn=check_done)
    x = chk.add_parser('start', help='任せた先の結果を待つ間 (3 時間まで) 期限の点検に数えない'); x.add_argument('id'); x.add_argument('--until', required=True); x.add_argument('--note', required=True); x.set_defaults(fn=check_start)

    x = sub.add_parser('resume'); x.add_argument('--no-restart', action='store_true'); x.set_defaults(fn=resume)
    sub.add_parser('brief', help='窓口の要約の正本 (dashboard/brief.md) を書く').set_defaults(fn=brief)
    x = sub.add_parser('restart', help='要約の正本を書いて窓口の会話を始め直す (エージェントの始め直すコマンド)。打ち込む先 (実行環境の入力の先) の無いチャットの窓口は --to を付けない'); x.add_argument('--to', dest='target', help='打ち込む先')
    x.add_argument('--confirm', action='store_true'); x.set_defaults(fn=restart)
    x = sub.add_parser('queue', help='窓口へ 1 件ずつ渡すキュー'); x.add_argument('--limit', type=int, default=12); x.set_defaults(fn=queue)
    sub.add_parser('audit').set_defaults(fn=audit)
    x = sub.add_parser('audit-items'); x.add_argument('--peek', action='store_true'); x.set_defaults(fn=audit_items)
    x = sub.add_parser('audit-log'); x.add_argument('--item', required=True); x.add_argument('--kind', choices=coord_common.audit_kinds())
    x.add_argument('--withdraw', action='store_true', help='誤った記録を取り消す: --item と --at (取り消す記録の時刻) と --reason')
    x.add_argument('--reason', help='--withdraw の理由')
    x.add_argument('--quote'); x.add_argument('--by', choices=('owner', 'auditor'), help='記録した人 (既定は owner)。--withdraw では取り消した人 (既定は auditor)'); x.add_argument('--at'); x.add_argument('--track', help='本人の指摘で答えか作業が要るもの: 何に答えるかを書くと追跡に足す'); x.set_defaults(fn=audit_log)
    dec = sub.add_parser('decisions').add_subparsers(dest='sub', required=True)
    x = dec.add_parser('list'); x.add_argument('--child'); x.add_argument('--all', action='store_true'); x.set_defaults(fn=decisions_list)
    x = dec.add_parser('show', help='本人の答えの全文'); x.add_argument('ids', nargs='+', help='決定の id・答えの番号 (d<番号>)・チケットの id'); x.set_defaults(fn=decisions_show)
    x = dec.add_parser('mark'); x.add_argument('row_id')
    g = x.add_mutually_exclusive_group(required=True); g.add_argument('--in', dest='where'); g.add_argument('--later', dest='when'); g.add_argument('--none', dest='reason')
    x.add_argument('--quote'); x.add_argument('--wait'); x.add_argument('--owner-said'); x.add_argument('--by-coord', help=f'窓口が{layers.child_word()}の代わりに付ける理由'); x.add_argument('--revisit')
    x.set_defaults(fn=decisions_mark)
    x = dec.add_parser('add'); x.add_argument('--chat-at', required=True); x.add_argument('--quote', required=True)
    g = x.add_mutually_exclusive_group(required=True); g.add_argument('--child', action='append', help=f'決定・やると言ったことを書き写す{layers.child_word()}。重ねられる')
    g.add_argument('--ask', action='store_true', help=f'{layers.child_word()}の成果物でなく、答えか作業が要る本人の質問・指摘として追跡に足す'); x.set_defaults(fn=decisions_add)
    x = sub.add_parser('asks', help='本人の指摘の追跡を見る。asks edit <id> --answer "<文>" で閉じた指摘の答えを直す')
    x.add_argument('sub', nargs='?', choices=('edit',)); x.add_argument('id', nargs='?'); x.add_argument('--answer')
    x.add_argument('--limit', type=int, default=10); x.set_defaults(fn=asks)

    for add in layer_hooks('COORD_COMMANDS'):  # レイヤーが足すコマンド。1 つが落ちてもほかのコマンドは使えるようにする
        try:
            add(sub)
        except Exception as e:  # noqa: BLE001
            print(f'レイヤーのコマンド {getattr(add, "__name__", add)} を足せなかった ({e!r})'[:300], file=sys.stderr)

    a = p.parse_args()
    if getattr(a, 'pass_check', None):
        import coord_trials
        bad = coord_trials.set_passes(a.pass_check)
        if bad:
            die('--pass-check を受け付けなかった:\n  ' + '\n  '.join(bad))
    if getattr(a, 'fn', None) is ledger_set and not any((a.status, a.needs, a.what, a.to_section, a.revisit, a.show_at, a.pr, a.parent is not None, a.minutes)):
        die('--status / --needs / --what / --to-section / --revisit / --show-at / --pr / --parent / --minutes のどれかを付ける')
    # 閉じる・済みにする・取り下げる・待たせる・担当を閉じる操作は、流したセッションの直前の発言と本人の言葉に照らす (coord_op_guard)
    if getattr(a, 'fn', None) in (ledger_done, ledger_drop):  # 依頼が残るかを先に見る (足りないのに、操作の確認でモデルを呼ばない)
        coord_ledger_cmd.close_plan(a, 'done' if a.fn is ledger_done else 'drop')
    import coord_op_guard
    stop = coord_op_guard.entry('coord', sys.argv[1:], os.path.dirname(DASH))
    if stop:
        die(stop)
    a.fn(a)


# 窓口のコマンドの共通のエントリーポイント: 作業の記録のコマンド (coord_ledger_cmd) の名前も coord.<名前> で引ける
import coord_ledger_cmd  # noqa: E402
from coord_ledger_cmd import (  # noqa: E402,F401
    add_fix_rows,
    archive_open_prs,
    close_row,
    done_pr_gate,
    hand_rows_to_child,
    ledger_add,
    ledger_done,
    ledger_drop,
    ledger_due,
    ledger_fixes,
    step_cmd,
    ledger_hand,
    ledger_history,
    ledger_link,
    ledger_uncandidate,
    ledger_remind,
    ledger_row,
    ledger_set,
    mover_or_die,
    refuse_open_children,
    revisit_time,
    unblock_after_answer,
)


# 窓口のコマンドの共通のエントリーポイント: 一覧のチケットのコマンド (coord_todo_cmd) の名前も coord.<名前> で引ける
from coord_todo_cmd import (  # noqa: E402,F401
    NOTE_CHECKS,
    check_note_or_die,
    child_item_fields,
    close_answered_items,
    find_todo_or_draft,
    open_off_area_rows,
    priority_order,
    reading_check_on,
    sort_todo,
    todo_add,
    not_built,
    todo_close,
    todo_close_answered,
    todo_fill_tasks,
    todo_edit,
    todo_edit_with_facts,
    todo_list,
    todo_hold,
    todo_move,
    todo_unhold,
    todo_priority,
    todo_publish,
    todo_publish_blocks,
)


# 窓口のコマンドの共通のエントリーポイント: 本人の要求のコマンド (coord_request_cmd) の名前も coord.<名前> で引ける
from coord_request_cmd import request_cmd, tie_request  # noqa: E402,F401


# 窓口のコマンドの共通のエントリーポイント: 答えの中継のコマンド (coord_relay_cmd) の名前も coord.<名前> で引ける
from coord_relay_cmd import (  # noqa: E402,F401
    after_answers_processed,
    answer_and_item,
    broadcast,
    carry,
    chat_send,
    child_asks,
    current_facts,
    deliver,
    hold_if_gone,
    mark_relayed,
    relay,
    relay_auto,
    remember_sent,
    reply_to_child,
    send,
)


if __name__ == '__main__':
    layers.hold()
    coord_common.scrub_stderr()  # 止める文・注意から本人の原文の引用を外す
    main()
