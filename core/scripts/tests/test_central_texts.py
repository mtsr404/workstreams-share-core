"""中央の記録 (central の ledger.ts) と coord_common.py の両方にある拒否の文が、中央と同じか。正本は中央。
語の置き換えで、片方だけ直して文がずれた。直すときは中央を直し、coord_common を合わせる"""
import os
import re
import sys
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
import coord_common  # noqa: E402
from fakes import FakeLayers  # noqa: E402

LEDGER_TS = os.path.join(TESTS, '..', '..', 'central', 'src', 'core', 'domain', 'ledger.ts')


def ts_function(name):
    with open(LEDGER_TS, encoding='utf-8') as f:
        src = f.read()
    start = src.index(f'function {name}(')
    return src[start:src.index('\n}\n', start)]


def ts_text(template, **values):
    """TS のテンプレートの文字列 (`…${x}…`) に値を入れる。${a.join(", ")} は並びを「, 」でつなぐ"""
    def put(m):
        expr = m.group(1)
        joined = re.fullmatch(r'(\w+)\.join\("(.*)"\)', expr)
        return joined.group(2).join(values[joined.group(1)]) if joined else str(values[expr])
    return re.sub(r'\$\{([^}]+)\}', put, template)


class CentralIsTheOriginal(unittest.TestCase):
    def test_open_children_text_is_the_same_as_central(self):
        body = ts_function('openChildrenError')
        template = ''.join(re.findall(r'`([^`]*)`', body))
        self.assertTrue(template)
        self.assertEqual(coord_common.open_children_error('F-a', ['F-b', 'F-c']),
                         ts_text(template, id='F-a', children=['F-b', 'F-c']))

    def test_parent_texts_are_the_same_as_central(self):
        body = ts_function('parentError')
        texts = [m.group(1) or m.group(2) for m in re.finditer(r'return (?:"([^"]*)"|`([^`]*)`);', body)]
        self.assertEqual(len(texts), 3, texts)
        state = {'ledger': {'found': [{'id': 'F-a'}, {'id': 'F-b', 'parent': 'F-a'}]}}
        with FakeLayers():
            got = [coord_common.ledger_parent_error(state, 'F-a', 'F-a'),
                   coord_common.ledger_parent_error(state, 'F-a', 'F-zz'),
                   coord_common.ledger_parent_error(state, 'F-a', 'F-b')]
        self.assertEqual(got, [ts_text(texts[0]), ts_text(texts[1], parent='F-zz'), ts_text(texts[2], parent='F-b', id='F-a')])


if __name__ == '__main__':
    unittest.main()
