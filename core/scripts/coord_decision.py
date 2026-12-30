#!/usr/bin/env python3
"""担当が、窓口から渡された本人の決定に、成果物のどこに入れたかを記録する。

  coord-decision list [--all]                     (自分への本人の決定。既定は記録の無いものだけ)
  coord-decision find <語>... [--limit N]         (全部の担当への本人の過去の答えを語で探す。窓口に聞く前に流す。
                                                   語を全部含む答えが無ければ、1 語ずつの件数と題を並べる。
                                                   決定の番号 (d<番号>) で引くと全文が出る。並べた長い答えは切れ、残りの字数が付く)
  coord-decision mark <id> --in <ファイル:行> --quote "<その場所にある決定の一文>" [--revisit "YYYY-MM-DD HH:MM"]
                                                  (--in は入れた場所 (ファイル:行・PR の番号) だけ。その行・--quote・commit の文に本人の言葉の原文を写さない。
                                                   根拠は決定の番号 と言い換えた要約で書く。引用があると止める)
                                                  (.scratch など git に入らない場所は --revisit が無いとはじく。「計画に入れた」になり、
                                                   その時刻に PR か git のファイルへ移したかを確認する)
  coord-decision mark <id> --in "#<PR の番号>@<マージの commit>" --quote "<その commit の文にある一文>"
                                                  (PR のマージで済んだ決定。commit の文に PR の番号があり、共有のブランチに入っているかを確認する)
  coord-decision mark <id> --later "YYYY-MM-DD HH:MM" --wait "<何を待つか>" --owner-said "<後にしてよいと本人が言った原文>"
  coord-decision mark <id> --none "<成果物の形に効かない理由>"
                                                  (作業が済んだ答えには使えない。「<その決定の id> 済み」の報告がある決定ははじく。
                                                   作業で済ませたなら、入れた場所を --in で書く)

窓口が relay で渡した本人の答えは、担当ごとの作業の記録に積まれる。記録の無い決定が残っていると、窓口は設計・計画・PR の承認を
一覧に出せず、実装を始めさせる連絡も送れない。入れた場所は設計書・コード・手順書など git で残るファイルにし、
後で窓口のスクリプトが開き直して引用の一文がまだあるかを確認する。本人の答えに時期が無いのに後に回すなら、記録ではなく窓口へ質問として送って本人に聞く。
どの窓口の担当かは実行環境のセッションの id と窓口の登録簿から引く (coord-report と同じ)。
"""
import argparse
import os
import sys
import time

from coord_report import find_child, runtime, layers


def load(coord_dir):
    sys.path.insert(0, coord_dir)
    import coord_decisions  # noqa: E402  窓口のフォルダにある同じ版を使う
    return coord_decisions


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    x = sub.add_parser('list'); x.add_argument('--all', action='store_true')
    x = sub.add_parser('find', help='本人の過去の答え (全部の担当) を語で探す。窓口に聞く前に流す'); x.add_argument('words', nargs='+')
    x.add_argument('--limit', type=int, default=10)
    x = sub.add_parser('mark'); x.add_argument('id')
    g = x.add_mutually_exclusive_group(required=True)
    g.add_argument('--in', dest='where', help='入れた場所 (ファイル:行・#PR@commit) だけを書く。その行・--quote・commit の文に本人の言葉の原文を写さない (引用があると止める)'); g.add_argument('--later', dest='when'); g.add_argument('--none', dest='reason', help='成果物の形に効かない理由 (日程の了承だけ・「見た」だけなど)。作業が済んだ答えには使えない (済んだ報告のある決定ははじく。入れた場所を --in で書く)')
    x.add_argument('--quote'); x.add_argument('--wait'); x.add_argument('--owner-said')
    x.add_argument('--revisit', help='.scratch など git に入らない場所に入れたとき、PR か git のファイルへ移したかを確認する時刻')
    a = p.parse_args(argv)
    found = find_child(runtime.session_id(), layers.registry_files())
    if not found:
        print(f'このセッションは窓口の{layers.child_word()}として登録されていない', file=sys.stderr)
        return 1
    coord_dir, config, child = found
    # 同じセッションを 2 つの担当の名前で持つことがある。その名前の決定を全部扱う
    sid = (config.get('children') or {}).get(child)
    names = [n for n, s in (config.get('children') or {}).items() if sid and runtime.session_key(s) == runtime.session_key(sid)] or [child]
    cd = load(coord_dir)
    dash = os.path.join(coord_dir, 'dashboard')
    rows = cd.read_rows(dash)
    reports, items = (cd.read_reports(dash), cd.read_items(dash)) if a.cmd in ('find', 'list', 'mark') else (None, None)
    # 担当の名前でなくタスクの id で記録された、自分の質問への決定 (窓口のフォルダの版が古ければ見ない)
    asked = (cd.asked_ids(rows, names, set(config.get('children') or {}), items, dash)
             if a.cmd in ('list', 'mark') and hasattr(cd, 'asked_ids') else set())
    if a.cmd == 'list':
        print('\n'.join(cd.list_lines([dict(r, child=child) if r['id'] in asked else r for r in rows], names, a.all, reports, items)))
        return 0
    if a.cmd == 'find':
        rows = rows + cd.answer_rows(dash, rows)  # 担当へ渡していない答え (窓口のチケットへの答え) も探す
        hits = cd.search(rows, a.words, a.limit, reports, items, rest=True)
        if hits:
            print('\n'.join(hits))
            return 0
        # 語を全部含む答えが無ければ、1 語ずつ探して題だけを並べる (語を全部含む答えが無くても、1 語ずつなら見つかることがある)
        each = cd.search_each(rows, a.words, a.limit) if len(a.words) > 1 else []
        if each:
            print('\n'.join(each))
            print('(語を全部含む答えは無い。上は 1 語ずつの答えの題だけ。当てはまりそうなら、その番号 (d<番号>) で find を流して答えを読み、質問の「探した決定:」に書く)')
        else:
            print(f"「{' '.join(a.words)}」を含む本人の答えは無い" + (' (1 語ずつでも無い)' if len(a.words) > 1 else '')
                  + f"。窓口に聞く質問に「探した決定: 無し ({' '.join(a.words)})」と書く")
        return 0
    mark, errors = cd.mark_from_args(a, cwd=os.getcwd())
    if errors:
        print('記録しなかった:\n  ' + '\n  '.join(errors), file=sys.stderr)
        return 2
    row = next((r for r in rows if r['id'] == a.id), None)
    done = cd.done_report_for_none(row, reports, items) if row and mark.get('kind') == 'none' else None
    if done:
        print(f"記録しなかった: 作業の報告に「済み」がある ({done[0]} {done[1]}: {done[2][:120]})。済んだ作業は --in <成果物のファイル:行> (マージで済んだなら --in \"#<PR>@<マージの commit>\") --quote \"<入れた一文>\" で、どこで済んだかを記録する", file=sys.stderr)
        return 2
    import coord_op_guard  # 窓口のフォルダにある同じ版 (load で道に足した)
    stop = coord_op_guard.entry('coord-decision', sys.argv[1:] if argv is None else argv, coord_dir)
    if stop:
        print('記録しなかった: ' + stop, file=sys.stderr)
        return 2
    whole = cd.text_before_mark(row, mark) if hasattr(cd, 'text_before_mark') else None  # 窓口のフォルダの版が古ければ出さない
    if whole:
        print(whole)
    try:
        cd.set_mark(dash, a.id, names, mark, time.strftime('%Y-%m-%d %H:%M:%S'), **({'asked': asked} if asked else {}))
    except KeyError as e:
        print(str(e).strip("'"), file=sys.stderr)
        return 2
    print(f"{a.id} に記録した ({mark['kind']})")
    return 0


if __name__ == '__main__':
    sys.exit(main())
