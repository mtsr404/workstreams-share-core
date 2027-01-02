"""PR を入れる直前に、入れるコミットが、本人の承認の答えが指すコミットかを見る。
- チケットを一覧に出したときの PR の頭 (pr_head) を監視が記録し、答えはその頭への承認とみなす。担当がコマンドに書いたコミットは証拠にしない
- 見せた後に進んだコミットは、窓口が順番の表に書くときに、見せたコミットからの差分をプロジェクトの判定 (approval_carries) に掛け、引き継げる物だけを通す。
  引き継いだ元のコミットを表の行 (carried) に残し、入れる直前はそれを見る。比べた文 (compared) だけでは通さない。
  見せたコミットの記録が無い承認で通すのは、プロジェクトの判定 (approval_covers_docs) がテストと文書だけと見た変更に限る
- どちらも、入れることを含む承認の答えが要る (値 merge_approval_words。この値の無いプロジェクトでは見ない)
進んだ頭に承認を引き継げるかは、ここを通ったコミットを受け取るマージのスクリプトが判定する"""
import os
import re
import time

import codehost
import coord_common
import layers
from coord_common import DASH, STATE, file_lock, read_json, write_json_atomic

FULL = re.compile(r'[0-9a-f]{40}')
BLANK = re.compile(r'<[^<>]*>')
DOCS = 'tests-and-docs'  # 見せたコミットの記録が無い承認で、テストと文書だけの変更として通した行の carried
SHOWN = re.compile(r'(?:聞く|承認する)コミット[^0-9a-f\n]{0,12}([0-9a-f]{7,40})(?![0-9a-f])')
COMMIT = re.compile(r'(?<![0-9a-z])(?=[a-f]*[0-9])(?=[0-9]*[a-f])[0-9a-f]{7,40}(?![0-9a-z])')


def words():
    return tuple(layers.value('merge_approval_words') or ())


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


def shown_commits(pr, item, answer, answers):
    """この答えのときに、チケットが見せていたコミット [40 桁か、本文に短く書いた頭]。選択肢ごとにコミットがあれば、選んだ選択肢の分だけ。
    順は、選択肢・担当が書いた pr_commits・記録した頭 (pr_head)・本文と確認したことに書いたコミットの行 (SHOWN)。答えの後に見せ直した内容は、記録した頭の前の分だけを読む"""
    picked, options = set(answer.get('choices') or []), [o for o in item.get('options') or [] if isinstance(o, dict) and o.get('commit')]
    if options:
        return [o['commit'] for o in options if {o.get('label'), f"{o.get('label')}: {(item.get('pick') or [''])[0]}"} & picked]
    out = [heads_at(item, answer, answers).get(pr)]
    if str(answer.get('at') or '') >= shown_at(item):
        text = f"{item.get('why') or ''}\n{item.get('checked') or ''}"
        out = [(item.get('pr_commits') or {}).get(pr), *out, *SHOWN.findall(text)]
        if not any(out) and len(set(COMMIT.findall(text))) == 1:  # PR を立てる前に聞いた物。コミットが 1 つだけ書いてあれば、それを見せている
            out = COMMIT.findall(text)
    return list(dict.fromkeys(str(x) for x in out if x))


def unrecorded(item, answer):
    """答えのときに、コミットがまだ無かったチケットか (記録はあるが、答えの後に見せ直して使えなくなった物は違う)"""
    return not (item.get('pr_head') or item.get('pr_commits') or any(isinstance(o, dict) and o.get('commit') for o in item.get('options') or [])
                or SHOWN.search(f"{item.get('why') or ''}\n{item.get('checked') or ''}")) and str(answer.get('at') or '') >= shown_at(item)


def carried(pr, sha, item, answer, answers, judge=None, docs=None):
    """コミット sha が、本人の見たコミットと同じか、そこから承認を引き継げるか。(引き継いだ元のコミット, None) か (None, 断る理由)"""
    import coord_ask_gates as gates
    shown, word = shown_commits(pr, item, answer, answers), gates.pr_word(pr)
    if not shown:
        docs = docs or layers.impl_value('approval_covers_docs', None)
        if docs and unrecorded(item, answer) and docs(pr, sha, item):
            return DOCS, None
        return None, f"{word} の承認のチケット {item['id']} に、本人の見たコミットの記録が無い。テストと文書だけの変更でもないので、見せるコミットを書いたチケットで、入れてよいかを本人に聞き直す (--state ask)"
    same = next((s for s in shown if sha.startswith(s)), None)
    if same:
        return same, None
    judge = judge or layers.impl_value('approval_carries', None)
    got = [(s, judge(pr, s, sha)) for s in shown] if judge else []
    hit = next((s for s, ok in got if ok), None)
    if hit:
        return hit, None
    told = f"{word} のコミット {sha[:9]} は、本人の見たコミット {'・'.join(x[:9] for x in shown)} と違う。"
    if any(ok is None for _, ok in got):
        return None, told + '承認を引き継げるかを比べられなかった。同じコマンドをもう一度流す。続くなら、新しいコミットを見せて本人に聞き直す (--state ask)'
    return None, told + '入れる先の取り込みと、テストの修正のほかにも差があるので、新しいコミットを見せて本人に聞き直す (--state ask)'


def approved_by(pr, state, answers, n=None, compared=None):
    """PR pr の承認の (チケット, 答え)。n は窓口が書いた答えの番号。無ければ PR の番号を持つチケットのいちばん新しい承認"""
    import coord_ask_gates as gates
    if n is not None:
        answer = answers[n] if isinstance(n, int) and 0 <= n < len(answers) else None
        item = next((t for k in ('questions', 'todo_waiting', 'todo') for t in state.get(k) or [] if isinstance(t, dict) and answer and t.get('id') == answer.get('question_id')), None)
        return item, gates.answer_for(item, answer, pr, compared)
    items = gates.approval_items(pr, state)
    given = [x for a in reversed(answers) if isinstance(a, dict) and a.get('question_id') in items
             for x in [gates.answer_for(items[a['question_id']], a, pr, compared)] if gates.approves(x)]  # 1 件ずつ決めた答えは、この PR の分だけを読む
    answer = next((a for a in given if covers_merge(items[a['question_id']], a)), given[0] if given else None)  # 後から別のことを決めた答えで、入れる承認を隠さない
    return (items.get(answer['question_id']) if answer else None), answer


def not_covered(pr):
    import coord_ask_gates as gates
    return (f'{gates.pr_word(pr)} の順番の表のコミットに、入れることまで承認した本人の答えが付いていない。窓口が、その答えの番号を merge-order --pr {pr} --sha … --compared … --answer <番号> で書く。'
            '設計だけ・計画だけの承認なら、入れてよいかを本人に聞く')


def table_commit(pr, sha, n, compared, state, answers, judge=None, docs=None):
    """窓口が順番の表にコミットを書くときの (引き継いだ元のコミット, None) か (None, 断る理由)"""
    if not words():
        return None, None
    item, answer = approved_by(pr, state, answers, n, compared)
    return carried(pr, sha, item, answer, answers, judge, docs) if item and answer and covers_merge(item, answer) else (None, not_covered(pr))


def refusal(pr, sha, row, state, answers, dash=None, head=read_head):
    """PR pr にコミット sha を入れてはいけない理由の文。入れてよければ None。sha が無いコマンドは、今の頭を入れる物として見る"""
    if not words():
        return None
    import coord_ask_gates as gates
    word, row = gates.pr_word(pr), row or {}
    sha = sha or head(pr)
    if not sha:
        return f'{word} の頭を読めないので、承認されたコミットかを照らせない。読めるようになってから、同じコマンドを流す'
    item, answer = approved_by(pr, state, answers, compared=row.get('compared'))
    # 同じ名前で出し直したチケットの新しい頭を、前の答えへの承認とみなさない
    kept = heads_at(item, answer, answers) if item and answer else {}
    if kept.get(pr) == sha:
        return None if covers_merge(item, answer) else f"{word} への答え (チケット {item['id']}) は、入れることまで承認していない。入れてよいかを本人に聞く"
    if row.get('sha') == sha:
        if row.get('compared'):
            n = row.get('answer')
            if n is not None:
                item, answer = approved_by(pr, state, answers, n, row['compared'])
            import coord_no_ask
            wrong = coord_no_ask.refusal(row.get('rule'), n, item, dash, answers)
            if wrong or row.get('rule'):  # 聞かずに入れる変更は、ルールの許可の答えが承認になる
                return f'{word}: {wrong}' if wrong else None
            if not (answer and covers_merge(item, answer)):
                return not_covered(pr)
            # 判定は表に書くときに済んでいる。ここでは、引き継いだ元が、その答えで見せたコミットかだけを見る
            return carried(pr, sha, item, answer, answers, lambda _, shown, __: shown == row.get('carried'), lambda *_: row.get('carried') == DOCS)[1]
    want = kept.get(pr)
    return (f"{word} に入れようとしているコミット {sha[:9]} は、本人の承認が指すコミットでない ({'承認のときの頭は ' + want[:9] if want else '承認のときの頭の記録が無い'}"
            f"{'、窓口が順番の表に書いたのは ' + row['sha'][:9] if row.get('sha') else ''})。"
            + (f'承認の後に、入れる先の取り込みやテストの修正だけで進んだのなら、承認されたコミット {want} を渡す (引き継げるかはマージのスクリプトが決める)。' if want else '')
            + '選んだ後に変えた物なら、窓口が merge-order --sha で順番の表に書いてから流す (引き継げない差があれば断られ、本人に聞き直す)。担当が書いたコミットは証拠にならない')
