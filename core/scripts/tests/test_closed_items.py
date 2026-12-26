"""閉じたチケットを別のファイルに分けた state.json (coord_closed): どの読み方・写し方でも全部が見える・途中で落ちても減らない・
読めない時は 0 件と読まずに止まる・1 つに戻せる・減ったら窓口へ知らせる"""
import ast
import contextlib
import copy
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
CT = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, CT)
import coord_closed as C  # noqa: E402
import coord_common  # noqa: E402
import coord_decisions  # noqa: E402
import coord_night  # noqa: E402
import coord_op_guard  # noqa: E402
import coord_roles  # noqa: E402
import ledger_central  # noqa: E402
import sync_live  # noqa: E402
import sync_watches  # noqa: E402


def row(i, **kw):
    return {'id': f'closed-{i}', 'title': f'閉じた "{i}"\n2 行目', 'status': 'closed', 'n': [1, {'x': None}], **kw}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'state.json')
        self.rows = [row(i) for i in range(5)] + [row('held', held={'at': '2015-01-02 03:04:05'})]
        self.plain = {'todo': [{'id': 'open-1', 'status': 'open'}], 'questions': self.rows, 'updated_at': 'x'}
        C.replace(self.path, self.plain)

    def split(self):
        out = C.split(self.path)
        self.far = os.path.join(self.dir, out['file'])
        return out

    def raw(self):
        with open(self.path, encoding='utf-8') as f:
            return json.load(f)

    def log(self):
        return coord_common.read_jsonl(os.path.join(self.dir, C.LOG))


class RoundTrip(Base):
    def test_split_then_join_is_the_same(self):
        out = self.split()
        self.assertEqual((out['count'], out['kept']), (5, 1))
        with open(out['backup'], encoding='utf-8') as f:
            self.assertEqual(json.load(f), self.plain)
        self.assertEqual([t['id'] for t in self.raw()['questions']['kept']], ['closed-held'])
        self.assertIsNone(C.split(self.path))  # 2 回目は何もしない
        self.assertEqual(C.load(self.path), self.plain)
        self.assertEqual(C.join(self.path), 6)
        self.assertEqual(self.raw(), self.plain)
        self.assertIsNone(C.join(self.path))

    def test_every_way_of_copying_keeps_the_closed_items(self):
        self.split()
        new = lambda: coord_common.read_json(self.path, {})  # noqa: E731
        ways = {'dict': dict, 'unpack': lambda s: {**s}, 'kwargs': lambda s: (lambda **k: k)(**s), 'copy': copy.copy, 'method': lambda s: s.copy(),
                'deepcopy': copy.deepcopy, 'items': lambda s: {k: v for k, v in s.items()}, 'zip': lambda s: dict(zip(s, s.values())),
                'or': lambda s: s | {}, 'ror': lambda s: {} | s, 'update': lambda s: (lambda d: d.update(s) or d)({}),
                'indent': lambda s: json.loads(json.dumps(s, indent=1)),
                'names': coord_common.replace_owner_names}
        for name, fn in ways.items():
            with self.subTest(name):
                self.assertEqual(fn(new()), self.plain)

    def test_dumps_is_whole_or_an_error(self):
        """dict の中を直に読む json.dumps (Python による) は、閉じたチケットを落とした物を作らずにエラーになる"""
        self.split()
        s = C.load(self.path)
        try:
            self.assertEqual(json.loads(json.dumps(s)), self.plain)
        except TypeError as e:
            self.assertIn('_Unread', str(e))
        s['questions']
        self.assertEqual(json.loads(json.dumps(s)), self.plain)

    def test_every_way_of_reading_the_file(self):
        self.split()
        want = [t['id'] for t in self.rows]
        for name, read in (('common', coord_common.read_json), ('guard', coord_op_guard._read), ('roles', coord_roles.read_json)):
            with self.subTest(name):
                self.assertEqual([t['id'] for t in read(self.path, {})['questions']], want)
        self.assertLessEqual(set(want), set(coord_decisions.read_items(self.dir)))

    def test_light_helpers_do_not_read_the_items(self):
        self.split()
        s = C.load(self.path)
        with mock.patch.object(C, '_items', side_effect=AssertionError('全部を読んだ')):
            self.assertEqual(C.count(s), 6)
            self.assertEqual(C.ids(s), {t['id'] for t in self.rows})
            self.assertEqual([t['id'] for t in C.held(s)], ['closed-held'])
            self.assertIn('closed-3', ledger_central.owner_items(s))
            m = C.mapped(s, lambda v: coord_common.replace_owner_names(v))
            coord_common.write_json_atomic(self.path, m)
        self.assertEqual(C.load(self.path), self.plain)
        for f in (C.count, C.ids, C.held):  # 分けていない state でも同じ答え
            self.assertEqual(f(self.plain), f(C.load(self.path)))

    def test_backup_is_one_whole_file(self):
        self.split()
        base = os.path.join(self.dir, 'night')
        dest = coord_night.backup_state(self.path, '2015-01-02', base)
        with open(os.path.join(dest, 'state.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f), self.plain)


class Writing(Base):
    def setUp(self):
        super().setUp()
        self.split()

    def write(self, state):
        coord_common.write_json_atomic(self.path, state)

    def ids(self):
        return [t['id'] for t in C.load(self.path)['questions']]

    def test_closing_adds_one_line(self):
        size = os.path.getsize(self.far)
        s = C.load(self.path)
        s['questions'].append(row('new'))
        self.write(s)
        with open(self.far, 'rb') as f:
            f.seek(size)
            self.assertEqual(f.read().count(b'\n'), 1)
        self.write(s)  # 同じ物でもう 1 回書いても足さない
        s['questions'].append(row('new2'))  # 同じ物を続けて直して書く (サーバーの答えの受け口)
        self.write(s)
        self.assertEqual(self.ids(), [f'closed-{i}' for i in (0, 1, 2, 3, 4, 'held', 'new', 'new2')])

    def test_untouched_state_does_not_touch_the_file(self):
        before = os.stat(self.far).st_mtime_ns
        s = C.load(self.path)
        s['todo'].append({'id': 'open-2'})
        self.write(s)
        self.assertEqual((os.stat(self.far).st_mtime_ns, len(self.ids())), (before, 6))
        self.assertEqual(len(C.load(self.path)['todo']), 2)

    def test_edit_remove_reorder_and_plain_dict(self):
        s = C.load(self.path)
        s['questions'][1]['title'] = '直した'
        self.write(s)
        self.assertEqual(C.load(self.path)['questions'][1]['title'], '直した')
        self.assertEqual(self.ids()[:3], ['closed-0', 'closed-1', 'closed-2'])
        s = {**C.load(self.path)}
        s['questions'] = [t for t in s['questions'] if t['id'] != 'closed-2']
        self.write(s)
        self.assertNotIn('closed-2', self.ids())
        s = copy.deepcopy(C.load(self.path))
        s['questions'].reverse()
        want = [t['id'] for t in s['questions']]
        self.write(s)
        self.assertEqual(self.ids(), want)

    def test_held_item_moves_between_the_two(self):
        s = C.load(self.path)
        s['questions'][0]['held'] = {'at': '2015-01-02 03:04:05'}
        del s['questions'][5]['held']
        self.write(s)
        self.assertEqual([t['id'] for t in self.raw()['questions']['kept']], ['closed-0'])
        self.assertEqual(self.ids(), [t['id'] for t in self.rows])  # 並びも変わらない

    def test_items_the_file_cannot_hold_stay_in_state(self):
        s = C.load(self.path)
        odd = [{'title': 'id なし'}, {'id': 'a"b'}, {'id': 'twice', 'n': 1}, {'id': 'twice', 'n': 2}, {'id': 7}]
        s['questions'] += odd
        self.write(s)
        self.assertEqual(C.load(self.path)['questions'], s['questions'])

    def test_write_elsewhere_is_whole(self):
        other = os.path.join(self.dir, 'other')
        os.mkdir(other)
        for p in (os.path.join(self.dir, 'copy.json'), os.path.join(other, 'state.json')):
            coord_common.write_json_atomic(p, C.load(self.path))
            with open(p, encoding='utf-8') as f:
                self.assertEqual(json.load(f), self.plain)

    def test_write_without_the_field_is_refused(self):
        with self.assertRaises(C.ClosedUnreadable):
            self.write({'todo': []})
        self.assertEqual(len(self.ids()), 6)

    def test_raw_header_written_back_as_is(self):
        self.write({**self.raw(), 'updated_at': 'y'})
        self.assertEqual((len(self.ids()), C.load(self.path)['updated_at']), (6, 'y'))

    def test_compact_keeps_the_items_and_old_files(self):
        for n in range(6):
            s = C.load(self.path)
            for t in s['questions']:
                t['title'] = f'{n} 回目'
            self.write(s)
        before = C.load(self.path)
        want = before.full()
        old = C.load(self.path)  # 詰め直す前に読み、まだ閉じたチケットを読んでいない処理
        self.assertTrue(C.compact(self.path))
        self.assertEqual(C.load(self.path), want)
        self.assertEqual(old, want)
        self.assertIsNone(C.compact(self.path))


class Crash(Base):
    def setUp(self):
        super().setUp()
        self.split()

    def test_stop_between_the_two_writes(self):
        """閉じたチケットを足した後、state.json を入れ替える前に落ちる。前の場所に残り、二重に出ない"""
        s = C.load(self.path)
        t = s['todo'].pop()
        t['status'] = 'closed'
        s['questions'].append(t)
        with mock.patch.object(C, 'replace', side_effect=OSError('落ちた')), self.assertRaises(OSError):
            coord_common.write_json_atomic(self.path, s)
        self.assertEqual(C.load(self.path), self.plain)
        s = C.load(self.path)  # 次の書き込みは、確定していない行の後ろには足さない
        s['questions'].append(row('next'))
        coord_common.write_json_atomic(self.path, s)
        got = C.load(self.path)
        self.assertEqual(([t['id'] for t in got['todo']], len(got['questions'])), (['open-1'], 7))
        self.assertEqual(self.raw()['questions']['closed_in'], 'closed-items.2.jsonl')
        self.assertEqual([(r['lines'], r['broken'], r['ids'], r['missing']) for r in self.log() if 'lines' in r], [(1, 0, ['open-1'], [])])

    def test_half_written_last_line(self):
        with open(self.far, 'ab') as f:
            f.write(b'["open-1",{"title":"\xe3\x81')
        self.assertEqual(C.load(self.path), self.plain)
        s = C.load(self.path)
        s['questions'].append(row('next'))
        coord_common.write_json_atomic(self.path, s)
        self.assertEqual(len(C.load(self.path)['questions']), 7)
        self.assertEqual([(r['broken'], r['ids'], r['missing']) for r in self.log() if 'lines' in r], [(1, ['open-1'], [])])

    def test_every_cut_point(self):
        """追記をどこで切っても、読める件数は変わらない"""
        with open(self.far, 'rb') as f:
            whole = f.read()
        more = C._line('closed-x', row('x'))
        for n in range(len(more) + 1):
            with open(self.far, 'wb') as f:
                f.write(whole + more[:n])
            C._INDEX.clear()
            self.assertEqual(len(C.load(self.path)['questions']), 6)

    def test_unreadable_is_an_error_not_zero(self):
        with open(self.far, 'rb') as f:
            whole = f.read()
        lines = whole.split(b'\n')
        cases = {'無い': None, '短い': whole[:-3], '行が足りない': b'\n'.join(lines[:-2]) + b'\n', '空': b'',
                 '途中の行が壊れた': whole.replace(b'["closed-2",{', b'["closed-2",[', 1), '中身が壊れた': whole.replace(b'"status":"closed"', b'"status" "closed"', 1),
                 '文字が壊れた': whole.replace('閉じた'.encode(), b'\xff' * 9, 1)}
        for name, blob in cases.items():
            with self.subTest(name):
                C._INDEX.clear()
                if blob is None:
                    os.rename(self.far, self.far + '.away')
                else:
                    with open(self.far, 'wb') as f:
                        f.write(blob)
                for read in (lambda: coord_common.read_json(self.path, {})['questions'], lambda: {**coord_roles.read_json(self.path, {})},
                             lambda: coord_op_guard._read(self.path, {}).get('questions'), lambda: coord_decisions.read_items(self.dir), lambda: C.join(self.path)):
                    with self.assertRaises(C.ClosedUnreadable):
                        read()
                self.assertEqual(coord_common.read_json(self.path, {})['todo'], self.plain['todo'])  # 本人の一覧は読める
                if blob is None:
                    os.rename(self.far + '.away', self.far)
                with open(self.far, 'wb') as f:
                    f.write(whole)
        C._INDEX.clear()
        self.assertEqual(C.load(self.path), self.plain)

    def test_two_processes_lose_nothing(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import coord_closed as C, fcntl\n'
                'p, who = sys.argv[2:]\n'
                'for i in range(40):\n'
                '    with open(p + ".lock", "w") as f:\n'
                '        fcntl.flock(f, fcntl.LOCK_EX)\n'
                '        s = C.load(p); s["questions"].append({"id": f"{who}-{i}"}); C.write(p, s)\n')
        ps = [subprocess.Popen([sys.executable, '-c', code, CT, self.path, w]) for w in ('a', 'b', 'c')]
        self.assertEqual([p.wait() for p in ps], [0, 0, 0])
        self.assertEqual(len({t['id'] for t in C.load(self.path)['questions']}), 126)


class Watch(Base):
    def setUp(self):
        super().setUp()
        self.split()
        self.sent = []
        p = mock.patch.object(sync_live, 'DASH', self.dir)
        p.start()
        self.addCleanup(p.stop)

    def look(self, state=None):
        return sync_watches.watch_closed_items(state or C.load(self.path), lambda s, b: self.sent.append((s, b)) or True)

    def test_tells_when_items_vanish(self):
        self.look()
        self.assertEqual(self.sent, [])
        s = C.load(self.path)
        back = s['questions'].pop(0)  # 一覧へ戻した分は通知しない
        s['todo'].append(back)
        coord_common.write_json_atomic(self.path, s)
        self.look()
        self.assertEqual(self.sent, [])
        s = C.load(self.path)
        s['questions'] = [t for t in s['questions'] if t['id'] not in ('closed-1', 'closed-2')]
        coord_common.write_json_atomic(self.path, s)
        self.assertEqual(self.look(), ['closed-1', 'closed-2'])
        self.assertIn('5 件から 3 件', self.sent[0][0])
        self.look()
        self.assertEqual(len(self.sent), 1)

    def test_tells_once_when_unreadable(self):
        self.look()
        os.rename(self.far, self.far + '.away')
        C._INDEX.clear()
        self.look()
        self.look()
        self.assertEqual([s for s, _ in self.sent], ['CLOSED-ITEMS 閉じたチケットを読めない'])


class Command(Base):
    def test_commands(self):
        run = lambda *a: subprocess.run([sys.executable, os.path.join(CT, 'coord_closed.py'), *a, self.path], capture_output=True, text=True)  # noqa: E731
        self.assertIn('分けていない', run('status').stdout)
        self.assertEqual(json.loads(run('split').stdout)['split']['count'], 5)
        self.assertEqual(json.loads(run('status').stdout)['read'], 6)
        self.assertEqual(json.loads(run('join').stdout), {'join': 6})
        self.assertEqual(self.raw(), self.plain)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(C.main(['split', '/x/other.json']), 2)


class NoDirectRead(unittest.TestCase):
    def test_state_json_is_read_through_coord_closed(self):
        """state.json の名前を書く関数の中で、json.load を直に呼ばない (分けた形を読めず、閉じたチケットを 0 件と読む)"""
        allowed = {('update_coord_config.py', 'main'), ('new_coord_config.py', 'main'), ('coord_closed.py', 'load'), ('coord_closed.py', '_raw_header'),
                   ('coord_route.py', 'route')}  # 作業の記録の区分だけを読む・新しく作る・下書きのファイルを読む
        files = glob.glob(os.path.join(HERE, '..', '*.py')) + glob.glob(os.path.join(CT, '**', '*.py'), recursive=True)
        bad = []
        for f in files:
            with open(f, encoding='utf-8') as fh:
                tree = ast.parse(fh.read())
            for fn in ast.walk(tree):
                if not isinstance(fn, (ast.FunctionDef, ast.Lambda)):
                    continue
                named = any(isinstance(n, ast.Constant) and n.value == 'state.json' or isinstance(n, ast.Name) and n.id == 'STATE' for n in ast.walk(fn))
                loads = any(isinstance(n, ast.Attribute) and n.attr == 'load' and isinstance(n.value, ast.Name) and n.value.id == 'json' for n in ast.walk(fn))
                if named and loads and (os.path.basename(f), getattr(fn, 'name', '')) not in allowed:
                    bad.append(f'{os.path.basename(f)}:{fn.lineno} {getattr(fn, "name", "lambda")}')
        self.assertEqual(bad, [])


if __name__ == '__main__':
    unittest.main()
