"""受付の記録 (coord_events) に、本人の回答・自動の通知・担当の会話での本人の発言・inbox の送り文を書く所。
記録するだけで、窓口が順に処理する仕組みは持たない。
"""
import os
import time

import layers
import runtime

import coord_events as ev
from coord_common import read_json

INBOX_WINDOW_S = 6 * 3600  # inbox を読むたびに記録へコピーするのは、直近 6 時間に届いた分 (同じ msg は key で 1 件)


def record_answer(idx, entry, item, auto_child, children, now_s=None):
    own = auto_child or item.get('child') or item.get('task')
    return ev.add('answer', key=f'answer:{idx}', now_s=now_s, child=own if own in (children or {}) else None, item=entry.get('question_id'),
                  answer_idx=idx, choices=entry.get('choices') or [], note=entry.get('note') or '', subject=item.get('title'))


def record_notice(subject, body, urgent=False, now_s=None):
    return ev.add('notice', now_s=now_s, subject=subject, body=str(body)[:4000], urgent=urgent or None)


def record_owner_child_chat(child, text, now_s=None):
    return ev.add('owner_child_chat', now_s=now_s, child=child, subject=f'本人が{layers.child_word()}の会話で話した', body=str(text)[:4000])


def inbox_kind(msg, names, auditor):
    """inbox の 1 通の種類: 監査役からは auditor、担当の question は child_ask、担当のほかの送り文は child_flag"""
    if names.get(msg.get('from_handle')) == auditor and auditor:
        return 'auditor'
    return 'child_ask' if msg.get('type') == 'question' else 'child_flag'


def coordinator_handle(run_id, registry_dir=None):
    """窓口のセッションの送り手の名前 (定期チェックの自動の通知は窓口のセッションの名前で inbox に入るので、担当の送り文と分ける)"""
    path = os.path.join(registry_dir or layers.registry_dir(), f'{run_id}.json')
    sid = read_json(path, {}).get('coordinator_session')
    return runtime.session_handle(sid) if sid else None


def record_inbox(messages, run_id, names, auditor=None, now_s=None, window_s=INBOX_WINDOW_S, path=None, own=None):
    """窓口の inbox に届いた担当と監査役の送り文を、記録にコピーする。返り値は足した id"""
    from coord_common import message_time_s
    now_s = time.time() if now_s is None else now_s
    seen = {r.get('key') for r in ev._read_lines(path) if r.get('op') == 'add' and str(r.get('key') or '').startswith('msg:')}
    added = []
    for m in map(runtime.normalize_message, messages or []):  # inbox の形のそろえ方は実行環境のアダプターが持つ
        if m.get('to_handle') != runtime.run_handle(run_id) or not m.get('id') or f"msg:{m['id']}" in seen or (own and m.get('from_handle') == own):
            continue
        try:
            if now_s - message_time_s(m) > window_s:
                continue
        except (ValueError, TypeError):
            continue
        child = (names or {}).get(m.get('from_handle'))
        added.append(ev.add(inbox_kind(m, names or {}, auditor), key=f"msg:{m['id']}", now_s=now_s, path=path, child=child,
                            sender=None if child else m.get('from_handle'), msg_id=m['id'], msg_type=m.get('type'),
                            msg_at=m.get('created_at'), thread_id=m.get('thread_id'),
                            subject=str(m.get('subject') or '')[:300], body=str(m.get('body') or '')[:4000]))
    return added
