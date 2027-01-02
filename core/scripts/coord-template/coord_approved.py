"""PR を入れる直前に、入れるコミットが、本人の承認の答えが指すコミットかを見る。
- チケットを一覧に出したときの PR の頭 (pr_head) を監視が記録し、答えはその頭への承認とみなす。担当がコマンドに書いたコミットは証拠にしない
- 計画の承認と、選んだ後に変える物は、窓口が順番の表に、比べた相手の文 (compared) と一緒に書いたコミットだけを通す
- どちらも、入れることを含む承認の答えが要る (値 merge_approval_words。この値の無いプロジェクトでは見ない)
進んだ頭に承認を引き継げるかは、ここを通ったコミットを受け取るマージのスクリプトが判定する"""
import os
import re
import time

import codehost
import coord_common
import layers
from coord_common import DASH, STATE, file_lock, read_json, write_json_atomic

SINCE = 'approved-since.json'  # 頭の記録を始めた時刻。これより前に出したチケットは、窓口が表に書いたコミットだけで通す
FULL = re.compile(r'[0-9a-f]{40}')
BLANK = re.compile(r'<[^<>]*>')


def words():
    return tuple(layers.value('merge_approval_words') or ())


def since(dash=None):
    path = os.path.join(dash or DASH, SINCE)
    got = (read_json(path, {}) or {}).get('at')
    if not got:
        got = time.strftime('%Y-%m-%d %H:%M:%S')
        write_json_atomic(path, {'at': got})
    return got


def shown_at(item):
    """チケットを最後に本人へ見せた時刻 (出した時刻・返事を付けて一覧へ戻した時刻・担当の下書きの内容に差し替えた時刻のいちばん遅いもの)。
    差し替えを入れないと、差し替えの前の頭のまま残り、新しい内容への承認で、もう要らない古い頭が通る"""
    return max(str(item.get(k) or '') for k in ('published_at', 'reply_at', 'replaced_at'))


def asked_prs(item):
    """チケットが入れる承認を聞いている PR の番号 [番号]。入れる承認を聞くチケットでなければ空"""
    import coord_ask_gates as gates
    if not words() or not item.get('pr') or not shown_at(item) or not gates.ordered_item(item):
        return []
    return [n for n in (gates.pr_number(p) for p in coord_common.pr_field_refs(item.get('pr'))) if n]


def wanted(item):
    """頭を記録する PR の番号 [番号]。もう今の見せ方で記録してあれば空"""
    prs = asked_prs(item)
    kept = item.get('pr_head') or {}
    return [n for n in prs if kept.get('shown_at') != shown_at(item) or n not in (kept.get('heads') or {})]


def past_records(kept, item):
    """差し替えの前の内容で見せていたときの記録。答えの後に差し替えても、その答えが指すコミットを変えない。
    返事を付けて出し直したときは残さない (本人に聞き直しているので、前の答えでは入れない)"""
    if not kept.get('heads') or shown_at(item) != str(item.get('replaced_at') or ''):
        return []
    return [*(kept.get('past') or []), {'shown_at': kept.get('shown_at'), 'heads': kept['heads']}]


def heads_at(item, answer, answers):
    """この答えのときに見せていた PR の頭 {PR の番号: コミット}。記録が無ければ空"""
    record, at = item.get('pr_head') or {}, str(answer.get('at') or '')
    shown = str(record.get('shown_at') or '')
    if at >= shown:
        # 差し替えの後、頭を記録する前の答え。前の内容の頭を、新しい内容への承認とみなさない
        return {} if str(item.get('replaced_at') or '') > shown and at >= shown_at(item) else record.get('heads') or {}
    if any(isinstance(a, dict) and a.get('question_id') == item.get('id') and str(a.get('at') or '') > at for a in answers):
        return {}  # 差し替えた後に本人がまた答えた。前の承認では入れない
    return next((p.get('heads') or {} for p in reversed(record.get('past') or []) if at >= str(p.get('shown_at') or '')), {})


def read_head(pr):
    repo, n = coord_common.pr_repo_num(pr)
    fact = codehost.pr_view(n, repo=repo, fields='head_sha') if repo else None
    sha = str((fact or {}).get('head_sha') or '')
    return sha if FULL.fullmatch(sha) else None


def record_heads(path=None, head=read_head):
    """一覧のチケットに PR の頭を書く (出した直後と、監視が 1 分ごと)。書いたチケットの id。
    まだ push していないコミットで聞くときは、担当が下書きの pr_commits {PR の番号: 40 桁} に書く (答えの前に書かれた物なので、答えはそれを指す)。
    コードホストに聞くのはロックの外で、その間に見せ直されたチケットは次の回に回す"""
    path = path or STATE
    if not words():
        return []
    since(os.path.dirname(os.path.abspath(path)))
    got = {}
    for t in (read_json(path, {}) or {}).get('todo') or []:
        for n in wanted(t) if isinstance(t, dict) else []:
            told = str((t.get('pr_commits') or {}).get(n) or '')
            sha = told if FULL.fullmatch(told) else head(n)
            if sha:
                got.setdefault(t.get('id'), (shown_at(t), {}))[1][n] = sha
    if not got:
        return []
    done = []
    with file_lock(path):
        state = read_json(path, {})
        for t in state.get('todo') or []:
            hit = got.get(t.get('id')) if isinstance(t, dict) else None
            if hit and hit[0] == shown_at(t):
                kept = t.get('pr_head') or {}
                same = kept.get('shown_at') == hit[0]
                t['pr_head'] = {'shown_at': hit[0], 'heads': {**(kept.get('heads') or {} if same else {}), **hit[1]},
                                'at': time.strftime('%Y-%m-%d %H:%M:%S')}
                past = kept.get('past') or [] if same else past_records(kept, t)
                if past:
                    t['pr_head']['past'] = past
                done.append(t.get('id'))
        if done:
            write_json_atomic(path, state)
    return done


def covers_merge(item, answer):
    """この答えが、入れることまで承認しているか。設計だけ・計画だけの承認は含まない"""
    import coord_ask_gates as gates
    if not item or not gates.approves(answer):
        return False
    if set(layers.value('ordered_approvals') or ()) & set(gates.coord_checkpoints.approvals_of(item)):
        return True
    picked = [str(c) for c in answer.get('choices') or []]
    texts = [str(item.get(k) or '') for k in ('title', 'decide', 'how')] + picked + [
        str(o.get('description') or '') for o in item.get('options') or [] if isinstance(o, dict) and str(o.get('label')) in picked]
    return any(re.search(w, t) for w in words() for t in texts)


def compared_error(text):
    """窓口が表に書く、コミットを何と比べたかの文の誤り。無ければ None"""
    text = ' '.join(str(text or '').split())
    if len(text) < 10 or BLANK.search(text):
        return ('コミット (--sha) を書くときは、差分を何と比べたかを --compared "<承認した計画・選んだ案の文と、比べて分かったこと>" に 1 文で書く。'
                '承認に無い変更が差分にあれば、書かずに本人へ聞き直す (--state ask)')
    return None


def refusal(pr, sha, row, state, answers, dash=None, head=read_head):
    """PR pr にコミット sha を入れてはいけない理由の文。入れてよければ None。sha が無いコマンドは、今の頭を入れる物として見る"""
    if not words():
        return None
    import coord_ask_gates as gates
    word, row = gates.pr_word(pr), row or {}
    sha = sha or head(pr)
    if not sha:
        return f'{word} の頭を読めないので、承認されたコミットかを照らせない。読めるようになってから、同じコマンドを流す'
    items = gates.approval_items(pr, state)
    mine = lambda t, a: gates.answer_for(t, a, pr, row.get('compared'))  # noqa: E731  1 件ずつ決めた答えは、この PR の分だけを読む
    given = [x for a in reversed(answers) if isinstance(a, dict) and a.get('question_id') in items for x in [mine(items[a['question_id']], a)] if gates.approves(x)]
    answer = next((a for a in given if covers_merge(items[a['question_id']], a)), given[0] if given else None)  # 後から別のことを決めた答えで、入れる承認を隠さない
    item = items.get(answer['question_id']) if answer else None
    # 同じ名前で出し直したチケットの新しい頭を、前の答えへの承認とみなさない
    kept = heads_at(item, answer, answers) if item and answer else {}
    if kept.get(pr) == sha:
        return None if covers_merge(item, answer) else f"{word} への答え (チケット {item['id']}) は、入れることまで承認していない。入れてよいかを本人に聞く"
    if row.get('sha') == sha:
        if row.get('compared'):
            n = row.get('answer')
            if n is not None:
                answer = answers[n] if isinstance(n, int) and 0 <= n < len(answers) else None
                item = next((t for k in ('questions', 'todo_waiting', 'todo') for t in state.get(k) or [] if isinstance(t, dict) and answer and t.get('id') == answer.get('question_id')), None)
            import coord_no_ask
            wrong = coord_no_ask.refusal(row.get('rule'), n, item, dash, answers)
            if wrong or row.get('rule'):  # 聞かずに入れる変更は、ルールの許可の答えが承認になる
                return f'{word}: {wrong}' if wrong else None
            if answer and covers_merge(item, mine(item, answer)):
                return None
            return (f'{word} の順番の表のコミットに、入れることまで承認した本人の答えが付いていない。窓口が、その答えの番号を merge-order --pr {pr} --sha … --compared … --answer <番号> で書く。'
                    '設計だけ・計画だけの承認なら、入れてよいかを本人に聞く')
        if not item or (not kept and shown_at(item) < since(dash)):
            return None if item else f'{word} の承認の答えが、PR の番号では見つからない。窓口が、比べた相手と答えの番号を merge-order --pr {pr} --sha … --compared … --answer <番号> で書く'
    want = kept.get(pr)
    return (f"{word} に入れようとしているコミット {sha[:9]} は、本人の承認が指すコミットでない ({'承認のときの頭は ' + want[:9] if want else '承認のときの頭の記録が無い'}"
            f"{'、窓口が順番の表に書いたのは ' + row['sha'][:9] if row.get('sha') else ''})。"
            + (f'承認の後に、入れる先の取り込みやテストの修正だけで進んだのなら、承認されたコミット {want} を渡す (引き継げるかはマージのスクリプトが決める)。' if want else '')
            + '計画の承認や、選んだ後に変えた物なら、窓口が差分を承認の文と比べて、順番の表に書いてから流す。担当が書いたコミットは証拠にならない')
