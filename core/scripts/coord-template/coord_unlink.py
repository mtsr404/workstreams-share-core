"""要求から誤ったつながり (出典の言葉・タスク) を外す (coord.py request unlink)。

外したものは消さずに、要求の unlinked に 何を・理由・誰が・時刻・送信先 を足す。中央はこの記録を両方のバージョンから合わせ、
古いバージョンを書き戻されても付け直さない。付け直すのは request add (手で付ける) だけで、そのときは記録に付け直しを足す。

外したものが、どの要求にも付かず理由も無いまま残らないように、送信先を 1 つ要る:
  --to r-…         別の要求へ移す (言葉もタスクも)
  --no-request …   タスクを「本人の言葉が元でないタスク」にする理由 (タスクだけ)
  --none …         言葉を「応える物が無い」にする理由 (言葉だけ)
ほかの要求にも付いているものは、送信先を書かなくてよい。
外したものがタスクでも、どこかの要求に付くか理由が付くので、本人の出典が要る取り下げの決まりを回り道させない。
本人の言葉を外すときも本人の出典は求めない。言葉は消えず、別の要求か理由へ移るだけで、外した記録は要求の糸に残る。
"""
import time

import coord_requests as cr


def unlink(data, row, ref, why, by, to=None, no_request=None, none=None, now_s=None):
    """row から ref を外して送信先へ移し、出した文を返す。できなければ ValueError"""
    now = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now_s or time.time()))
    why = ' '.join(str(why or '').split())[:300]
    is_word = str(ref).startswith('w-')
    if not why:
        raise ValueError('--why に外す理由 (どこを読み違えて付けたか) を書く')
    if not is_word and cr.task_error(ref):
        raise ValueError(cr.task_error(ref))
    if ref not in (row['words'] if is_word else row['tasks']):
        raise ValueError(f"{row['id']} に {ref} は付いていない")
    dests = [d for d in (to, no_request, none) if d]
    if len(dests) > 1:
        raise ValueError('送信先は --to・--no-request・--none のどれか 1 つ')
    if is_word and no_request:
        raise ValueError('言葉の送信先は --to r-… か --none "<応える物が無い理由>"')
    if not is_word and none:
        raise ValueError('タスクの送信先は --to r-… か --no-request "<本人の言葉が元でない理由>"')
    target = None
    if to:
        target = cr.find(data, to)
        if target is None or target is row:
            raise ValueError(f'移す先の要求 {to} が無い' if target is None else '移す先が外す元と同じ')
    others = [r['id'] for r in data['rows'] if r is not row and ref in (r['words'] if is_word else r['tasks'])]
    if not dests and not others:
        raise ValueError(f'{ref} はほかのどの要求にも付いていない。送信先を書く: '
                         + ('--to r-… か --none "<応える物が無い理由>"' if is_word else '--to r-… か --no-request "<本人の言葉が元でない理由>"'))
    if is_word:
        row['words'] = [w for w in row['words'] if w != ref]
    else:
        row['tasks'] = [t for t in row['tasks'] if t != ref]
    entry = {'ref': ref, 'at': now, 'why': why, 'by': by}
    if to:
        entry['to'] = to
    elif no_request:
        entry['no_request'] = no_request
    elif none:
        entry['none'] = none
    row.setdefault('unlinked', []).append(entry)
    row['touched_at'] = now
    if target is not None:
        cr.link(data, target, [ref] if is_word else (), () if is_word else [ref], now_s, relink_by=by, reopen=False)
    elif no_request:
        data['no_request'][ref] = no_request
    elif none:
        data['none'][ref] = none
    where = f'{to} へ移した' if to else (f'理由「{no_request or none}」を付けた' if dests else f"{'・'.join(others)} に付いたまま")
    return f"{row['id']} から {ref} を外し、{where} (理由: {why} / {by})"
