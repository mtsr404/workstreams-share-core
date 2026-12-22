"""new-coord.sh が作った窓口のフォルダに、最初の config.json・state.json・answers.json を書く。

  python3 new_coord_config.py <窓口のフォルダ> <run_id> <ポート> <題> <本人の名前 (, 区切り)> < worktree > <実行環境の CLI> <実行環境の本体>

シェルのヒアドキュメントで渡さない: bash のバージョンによっては、ヒアドキュメントの一時ファイルを TMPDIR でなく決まったフォルダに作り、
書ける所を限った囲い (比較の囲いなど) の中で落ちる (tests/test_shell_no_heredoc.py)。
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))  # <スキル>/scripts


def main(d, run, port, title, owners, wt, cli, app):
    cfg = {
        'title': title, 'coordinator_label': os.path.basename(wt) + ' のセッション', 'coordinator_worktree': wt,
        'run_id': run, 'port': int(port), 'runtime_cli': cli, 'runtime_app': app,
        'owner_names': [n.strip() for n in owners.split(',') if n.strip()],
        'ledger_sections': {'unassigned': '担当がいないもの', 'human': '本人にしかできないこと'},
        'children': {}, 'child_reports': True,
        # スキルのフォルダ。担当に渡すコマンドと文書のパスは、ここから作る
        'skill_dir': os.path.dirname(HERE),
    }
    # 中央の記録のコード (スキルのフォルダの central)。窓口のフォルダからは見えないので、場所を書いておく
    central = os.path.normpath(os.path.join(HERE, '..', 'central'))
    if os.path.isdir(central):
        cfg['ledger_central_root'] = central
    json.dump(cfg, open(os.path.join(d, 'config.json'), 'w'), ensure_ascii=False, indent=1)
    dash = os.path.join(d, 'dashboard')
    state = {'updated_at': time.strftime('%Y-%m-%d %H:%M'), 'run_id': run, 'summary': '', 'questions': [], 'children': [],
             'ledger': {k: [] for k in cfg['ledger_sections']}, 'todo': [], 'scheduled_checks': []}
    json.dump(state, open(os.path.join(dash, 'state.json'), 'w'), ensure_ascii=False, indent=1)
    json.dump([], open(os.path.join(dash, 'answers.json'), 'w'))


if __name__ == '__main__':
    main(*sys.argv[1:9])
