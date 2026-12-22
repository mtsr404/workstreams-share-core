"""前の版の言い方の表 (OLD_PHRASES) の組ごとに、記録を読む正規表現が前の言い方の文も今と同じに読むか。
前の語の置き換えで、読む側が新しい語しか受けない形になり、前の版の記録 (窓口の手: なし・[台帳の行 X]) を取りこぼした"""
import os
import sys
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
import re  # noqa: E402

import coord_busy  # noqa: E402
import coord_child_msgs  # noqa: E402
import coord_movers  # noqa: E402
import coord_report  # noqa: E402
import coord_route  # noqa: E402
import lang_ja  # noqa: E402
from fakes import FakeLayers  # noqa: E402

# 前の版の言い方 → 今の言い方 (前の語の置き換え)。前の版が記録・報告に書いた文を、記録を読む正規表現が今の言い方と同じに読むか。
# 次に語を置き換えるときは、ここに組を足す (手順は持ち主のリポジトリの、語の置き換えの文書)
OLD_PHRASES = {
    '窓口の手': '窓口に頼むこと',
    '台帳の行': 'タスク',
}


def found(pattern):
    return lambda text: bool(re.search(pattern, text))


def group1(pattern):
    def read(text):
        m = pattern.search(text)
        return m.group(1).strip() if m else None
    return read


# (読む物の名前, 文を読む関数, 今の言い方で書いた見本の文)。見本の読みは「何かを読み取った」ものにする (前の言い方で読めなくなったら差が出る)
READERS = [
    ('lang_ja needs_coordinator', found(lang_ja.PHRASES['needs_coordinator']), ['済んだ。\n窓口に頼むこと: 一覧に出す']),
    ('lang_ja no_coordinator_work', found(lang_ja.PHRASES['no_coordinator_work']), ['済んだ。\n窓口に頼むこと: なし']),
    ('coord_busy REPORT_NO_ASK', found(coord_busy.REPORT_NO_ASK), ['窓口に頼むこと: なし']),
    ('coord_busy COORD_HAND', group1(coord_busy.COORD_HAND), ['窓口に頼むこと: 一覧に出す']),
    ('coord_busy LEDGER_TAG', group1(coord_busy.LEDGER_TAG), ['[タスク F-ab-0101] 受けた']),
    ('coord_movers ROW_HEAD', group1(coord_movers.ROW_HEAD), ['[タスク F-ab-0101] 済み: 直した']),
    ('coord_route FLAG_COORD', found(coord_route.FLAG_COORD), ['窓口に頼むこと: 一覧に出す']),
    ('coord_report REPORT_ASKS', found(coord_report.REPORT_ASKS), ['窓口に頼むこと: 一覧に出す']),
    ('coord_child_msgs REPORT_ASKS', found(coord_child_msgs.REPORT_ASKS), ['窓口に頼むこと: 一覧に出す']),
]
# 何も無いと読むべき見本 (前の言い方に替えても、読み取らないまま)
NOT_READ = [
    ('coord_report REPORT_ASKS', found(coord_report.REPORT_ASKS), ['窓口に頼むこと: なし']),
    ('coord_child_msgs REPORT_ASKS', found(coord_child_msgs.REPORT_ASKS), ['窓口に頼むこと: なし']),
    ('coord_route FLAG_COORD', found(coord_route.FLAG_COORD), ['窓口に頼むこと: なし']),
]


def to_old(text, new, old):
    return text.replace(new, old)


class OldPhrasesStillRead(unittest.TestCase):
    def test_every_pair_is_read_by_every_reader_that_reads_the_new_phrase(self):
        with FakeLayers():
            checked = set()
            for old, new in OLD_PHRASES.items():
                for name, read, samples in READERS:
                    for sample in samples:
                        if new not in sample:
                            continue
                        now = read(sample)
                        self.assertTrue(now, f'{name} が今の言い方の見本を読まない: {sample}')
                        self.assertEqual(read(to_old(sample, new, old)), now, f'{name} が前の言い方「{old}」を読まない')
                        checked.add(new)
            self.assertEqual(checked, set(OLD_PHRASES.values()), '表の今の言い方のうち、どの読む物の見本にも無いものがある (見本を足す)')

    def test_none_stays_none_in_the_old_phrasing(self):
        with FakeLayers():
            for old, new in OLD_PHRASES.items():
                for name, read, samples in NOT_READ:
                    for sample in samples:
                        if new in sample:
                            self.assertFalse(read(sample), f'{name}: {sample}')
                            self.assertFalse(read(to_old(sample, new, old)), f'{name} が前の言い方「{old}」で読み違える')


if __name__ == '__main__':
    unittest.main()
