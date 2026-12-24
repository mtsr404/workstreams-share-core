"""入っている全部のチェックのページ (coord_checks): 登録に並ぶ物が全部出る・数えている物とそうでない物を分ける・1 日 1 回だけ作る"""
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

TESTS = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(TESTS, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, TESTS)
import coord_checks  # noqa: E402
from fakes import FakeLayers  # noqa: E402

TODAY, SINCE = '2099-03-20', '2099-02-18'
LAYER = '''
def trial_errors(item):
    """棚の名前が無ければ止める (止めない)"""
    return []


def old_warnings(item):
    return []


def outside(state, since, today):
    state['seen'] = state.get('seen', 0) + 1
    if state['seen'] == 3:
        raise ValueError('読めない')
    return {'places': {'far': ['外', '外の物']}, 'rows': [{'place': 'far', 'name': 'x', 'n': state['seen']}], 'rules': [{'id': 'A-1'}]}


PUBLISH_ERRORS = ('trial_errors',)
ITEM_WARNINGS = ('old_warnings',)
CHECK_LEVELS = {'trial_errors': 'block'}
CHECK_SOURCES = (outside,)
'''


class Words(unittest.TestCase):
    def test_what_happens_is_left_without_how_strong_it_is(self):
        for doc, want in (('名前が無ければ止める', '名前が無い'), ('表が付いていなければ注意を出す (止めない)。次の文', '表が付いていない'),
                          ('同じ棚を書いていたら止める理由', '同じ棚を書いている'), ('図があれば注意を返す', '図がある'), ('番号の\n並びが崩れているなら止める', '番号の並びが崩れている'),
                          ('色を見る (甲。乙も見る)。あと', '色を見る'), ('', '')):
            self.assertEqual(coord_checks.sentence(doc), want)

    def test_who_decided(self):
        day = '/'.join('23')
        self.assertEqual(coord_checks.who(f'# 棚を足す ({day} 10:20 本人の答え)'), f'{day} 10:20 本人の答え')
        self.assertEqual(coord_checks.who('本人の承認なしに触らない'), '')


class Build(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        env = mock.patch.dict(os.environ, {'COORD_TRIALS_DIR': os.path.join(tmp.name, 'trials')})
        env.start()
        self.addCleanup(env.stop)
        trial = {'kind': 'check', 'label': '棚の名前が無い', 'added': '2099-03-10', 'until': '2099-03-24', 'asked_by': '試しの依頼'}
        self.fake = FakeLayers(personal={'impl': LAYER, 'layer.json': {'pc_state_dir': tmp.name, 'check_trials': {'trial_errors': trial}, 'check_baseline': ['old_warnings']}})
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__)
        import layers
        p = mock.patch.object(layers, 'pc_state', side_effect=lambda n: os.path.join(tmp.name, n))
        p.start()
        self.addCleanup(p.stop)

    def log(self, day, name, level='block'):
        d = os.path.join(self.dash, 'trials')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f'runs-{day[:4]}{day[5:7]}.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'at': day + ' 10:00:00', 't': 'gate', 'fired': {name: {'level': level, 'n': 1, 'sample': 'x'}}}) + '\n')

    def rows(self, day=TODAY):
        out = coord_checks.build(self.dash, day)
        return {r['name']: r for r in out['rows']}, out

    def test_every_registered_check_is_on_the_page(self):
        import coord_trials
        rows, _ = self.rows()
        self.assertEqual([n for n in coord_trials.registered_names() if n not in rows], [])

    def test_counts_and_dates(self):
        self.log('2099-03-12', 'trial_errors')
        self.log('2099-03-15', 'old_warnings', 'warn')
        self.log('2099-01-02', 'trial_errors')  # 期間の外
        rows, out = self.rows()
        t, o = rows['trial_errors'], rows['old_warnings']
        self.assertEqual((t['what'], t['act'], t['state'], t['block'], t['last'], t['added'], t['by']), ('棚の名前が無い', 'block', 'trial', 1, '2099-03-12', '2099-03-10', '試しの依頼'))
        self.assertEqual((o['act'], o['warn'], o['added'], o['since']), ('warn', 1, f'<{TODAY}', TODAY))
        self.assertEqual((out['since'], out['places']['far'][0], out['rules']), (SINCE, '外', [{'id': 'A-1'}]))
        rows, _ = self.rows('2099-03-21')  # 入った日と数え始めた日は、次の回も変わらない
        self.assertEqual((rows['old_warnings']['added'], rows['old_warnings']['since']), (f'<{TODAY}', TODAY))

    def test_older_stops_are_given_to_the_function_that_names_the_constant(self):
        with open(os.path.join(self.dash, 'publish-blocks.jsonl'), 'w', encoding='utf-8') as f:
            for r in ({'at': '2099-03-01 10:00:00', 'reason': 'shelf'}, {'at': '2099-03-02 10:00:00', 'reason': 'door'}, {'at': '2099-01-02 10:00:00', 'reason': 'shelf'}):
                f.write(json.dumps(r) + '\n')
        marks = coord_checks._named_marks({'a.py': "SHELF_MARK = '棚の色が'\n"}, [('棚の色が', 'shelf'), ('戸が', 'door')])
        self.addCleanup(coord_checks._BLOCKS.clear)
        self.assertEqual(coord_checks._blocks_before(self.dash, SINCE, marks, 'return [SHELF_MARK + name]'), ['2099-03-01'])
        self.assertEqual(coord_checks._blocks_before(self.dash, SINCE, marks, "return ['戸が開いている']"), ['2099-03-02'])
        self.assertEqual(coord_checks._blocks_before(self.dash, SINCE, marks, 'return [OTHER_SHELF_MARK]'), [])

    def test_a_broken_source_keeps_its_last_rows(self):
        self.rows()
        self.assertEqual(self.rows()[1]['failed'], [])
        with mock.patch('sys.stderr'):
            rows, out = self.rows()
        self.assertEqual((out['failed'], rows['x']['n']), (['outside'], 2))
        self.assertNotIn('parts', coord_checks.page())

    def test_built_once_a_day_in_another_process(self):
        import time
        now, made = time.mktime((2099, 3, 20, 9, 0, 0, 0, 0, -1)), []

        class Proc:
            def poll(self):
                return 0
        start = lambda argv, **kw: made.append(argv) or Proc()  # noqa: E731
        coord_checks._RUN.clear()
        self.addCleanup(coord_checks._RUN.clear)
        self.assertTrue(coord_checks.refresh_due(now, start))
        self.assertFalse(coord_checks.refresh_due(now + 60, start))
        coord_checks._RUN.clear()
        self.assertFalse(coord_checks.refresh_due(now + 120, start))  # ほかの窓口が始めたばかり
        self.assertTrue(coord_checks.refresh_due(now + 3700, start))  # 作れていなければ、1 時間後にもう一度
        self.rows()
        self.assertFalse(coord_checks.refresh_due(now + 9000, start))
        self.assertTrue(coord_checks.refresh_due(now + 86400, start))
        self.assertEqual(len(made), 3)
        self.assertTrue(made[0][1].endswith('coord_checks.py'))


class Page(unittest.TestCase):
    def test_page_is_linked_and_reads_the_api(self):
        read = lambda n: open(os.path.join(TEMPLATE, 'dashboard', n), encoding='utf-8').read()  # noqa: E731
        self.assertIn('href="checks.html"', read('index.html'))
        self.assertIn('href="checks.html"', read('trials.html'))
        page = read('checks.html')
        self.assertIn("fetch('/api/checks'", page)
        self.assertIsNone(re.search(r'const D ?=|/\*DATA', page))


if __name__ == '__main__':
    unittest.main()
