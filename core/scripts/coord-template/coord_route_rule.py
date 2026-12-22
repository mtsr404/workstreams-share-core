"""担当へ新しい依頼を送る前の、送り先の決まり。止めずに注意だけ出す。

担当が作業中で、次のどれかを持つなら、その担当に積まずに手の空いた担当か新しい担当へ出す (決まりの 2 と 5):
  あなた待ち (本人がコメントした後に直していないチケット・本人の決定でまだ記録の無い物) / 届いていない依頼 (送信キュー) / 本人が「高」にしたチケット
例外 (同じ担当に積んでよい): 同じファイルを書き換える直しで分けると衝突するとき・その担当が出したチケットへの本人のコメント。
当たったら注意を出し、dashboard/route-warn.jsonl に 1 行残す (夜の整理が、注意が出たのに積んだ件を数えて朝の報告に出す)"""
import json
import os
import time

LOG = 'route-warn.jsonl'


def _items(state):
    return [t for k in ('todo', 'questions', 'todo_waiting') for t in state.get(k) or [] if isinstance(t, dict)]


def owner_waiting(child, state, answers, decisions):
    """あなた待ちの数: この担当のチケットで、本人のコメントの後に直していない物 + この担当への本人の決定で記録の無い物"""
    last = {}
    for a in answers or []:
        if isinstance(a, dict) and str(a.get('note') or '').strip():
            last[a.get('question_id')] = max(str(a.get('at') or ''), last.get(a.get('question_id'), ''))
    redo = [t['id'] for t in _items(state) if t.get('child') == child and t.get('id') in last
            and str(t.get('revised_at') or '') < last[t['id']]]
    unmarked = [d.get('id') for d in decisions or [] if isinstance(d, dict) and d.get('child') == child and not d.get('mark')]
    return redo + unmarked


def high_items(child, state, priority):
    return [t['id'] for t in _items(state) if t.get('child') == child and ((priority or {}).get(t.get('id')) or {}).get('level') == 'high']


def check(child, state, answers, decisions, live_children, outbox, priority):
    """当たれば {working, waiting, outbox, high}、当たらなければ None"""
    working = bool(((live_children or {}).get(child) or {}).get('working'))
    if not working:
        return None
    waiting, high = owner_waiting(child, state, answers, decisions), high_items(child, state, priority)
    if not (waiting or outbox or high):
        return None
    return {'working': True, 'waiting': waiting, 'outbox': len(outbox or []), 'high': high}


def warning_text(child, hit):
    parts = []
    if hit['waiting']:
        parts.append(f"あなた待ち {len(hit['waiting'])} 件 ({', '.join(hit['waiting'][:3])})")
    if hit['outbox']:
        parts.append(f"届いていない依頼 {hit['outbox']} 通")
    if hit['high']:
        parts.append(f"高のチケット {len(hit['high'])} 件 ({', '.join(hit['high'][:3])})")
    return (f"注意 (送り先の決まり): {child} は作業中で、{'・'.join(parts)} を持つ。新しい依頼は手の空いた担当か新しい担当へ出す。"
            "同じファイルを書き換えて分けると衝突する直しか、その担当のチケットへの本人のコメントなら、本文に「あなた待ちの <項目> の後にする」と順番を書いて積んでよい")


def record(dash, child, hit, now=None):
    try:
        with open(os.path.join(dash, LOG), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': now or time.strftime('%Y-%m-%d %H:%M:%S'), 'child': child, 'waiting': len(hit['waiting']),
                                'outbox': hit['outbox'], 'high': len(hit['high'])}, ensure_ascii=False) + '\n')
    except OSError:
        pass


def day_count(dash, day):
    """その日 (YYYY-MM-DD) に注意が出たのに送った件数と、担当ごとの数"""
    rows = []
    try:
        with open(os.path.join(dash, LOG), encoding='utf-8') as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if str(r.get('at') or '').startswith(day):
                    rows.append(r)
    except OSError:
        return 0, {}
    by = {}
    for r in rows:
        by[r.get('child')] = by.get(r.get('child'), 0) + 1
    return len(rows), by
