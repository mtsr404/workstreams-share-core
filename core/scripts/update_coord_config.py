"""update-coord.sh が揃えた後に窓口の config.json を書き足す。

  python3 update_coord_config.py <窓口の config.json> <スキルのフォルダ>

シェルのヒアドキュメントで渡さない: bash のバージョンによっては、ヒアドキュメントの一時ファイルを TMPDIR でなく決まったフォルダに作り、
書ける所を限った囲い (比較の囲いなど) の中で落ちる (tests/test_shell_no_heredoc.py)。
"""
import json
import os
import sys


def main(p, skill_dir):
    c = json.load(open(p, encoding='utf-8'))
    c['child_reports'] = True
    c.setdefault('skill_dir', skill_dir)  # 担当に渡すコマンドと文書の道の元
    # 作業の記録の区分がコードに書いてあった頃の窓口は config に無い
    if 'ledger_sections' not in c:
        with open(os.path.join(os.path.dirname(p), 'dashboard', 'state.json'), encoding='utf-8') as f:
            c['ledger_sections'] = {k: k for k in json.load(f).get('ledger', {})}
    json.dump(c, open(p + '.tmp', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    os.replace(p + '.tmp', p)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
