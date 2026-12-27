"""一覧に出すフックの行 (hook_checks): 止めた文をフックのコードと照らして数え、会話の記録は増えた分だけを読む"""
import datetime
import json
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(HERE, '..', '..', '..', 'scripts', 'coord-template'), os.path.join(HERE, '..', '..', '..', 'core', 'scripts', 'coord-template')):
    sys.path.insert(0, p)
import layers  # noqa: E402

hc = layers.module('agent', 'hook_checks')

DAY = '/'.join('23')
GUARD = '''"""PreToolUse (Bash): 棚の色を変えるコマンドを止める hook (DAY 本人の指摘)"""
COLOR = f'棚の色は {1} 色まで。色を減らしてから流し直す'
print({"permissionDecision": "deny"})
'''
GUARD = GUARD.replace('DAY', DAY)
QUIET = '"""PostToolUse: 棚の写しを取る"""\nprint(1)\n'


def denied(uid, day, text):
    return json.dumps({'uuid': uid, 'timestamp': f'{day}T03:00:00Z', 'toolDenialKind': 'permission-rule',
                       'message': {'content': [{'type': 'tool_result', 'content': f'PreToolUse:Bash hook error: {text}'}]}}, ensure_ascii=False) + '\n'


def stopped(uid, day, command):
    return json.dumps({'uuid': uid, 'timestamp': f'{day}T03:00:00Z', 'attachment': {'type': 'hook_blocking_error', 'hookEvent': 'Stop',
                                                                                 'blockingError': {'blockingError': '続ける', 'command': command}}}, separators=(',', ':')) + '\n'


class HookChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        os.makedirs(f'{self.d}/hooks')
        os.makedirs(f'{self.d}/log/w')
        for n, t in (('color-guard.py', GUARD), ('copy-shelf.py', QUIET)):
            with open(f'{self.d}/hooks/{n}', 'w', encoding='utf-8') as f:
                f.write(t)
        hook = lambda n: {'hooks': [{'command': f'python3 "$HOME/x/hooks/{n}"'}]}  # noqa: E731
        with open(f'{self.d}/settings.json', 'w') as f:
            json.dump({'hooks': {'PreToolUse': [hook('color-guard.py')], 'PostToolUse': [hook('copy-shelf.py')]}}, f)
        self.today = time.strftime('%Y-%m-%d')
        self.log = f'{self.d}/log/w/a.jsonl'

    def write(self, *lines, mode='a', path=None):
        with open(path or self.log, mode, encoding='utf-8') as f:
            f.write(''.join(lines))

    def rows(self, state, since='2015-03-01'):
        got = hc.hook_check_rows(state, since, self.today, roots=[f'{self.d}/log'], home=self.d, repo='')
        return {r['name']: r for r in got['rows']}

    def test_date_in_the_code_of_a_january_hook_is_last_year(self):
        for made, back, seen in (('2016-01-03', 14, True), ('2016-01-03', 95, False), ('2015-04-10', 21, True), ('2015-04-10', -70, False)):  # 2 か月より前と、後の日付は見ない
            day = datetime.date.fromisoformat(made) - datetime.timedelta(days=back)
            self.assertEqual(self.born(made, f'{day.month}/{day.day} の指摘'), day.isoformat() if seen else made, (made, back))

    def born(self, made, code):
        at = time.mktime(time.strptime(made + ' 12', '%Y-%m-%d %H'))
        with mock.patch.object(hc.os, 'stat', lambda p: types.SimpleNamespace(st_birthtime=at, st_mtime=at)), mock.patch.object(hc.glob, 'glob', lambda p: []), \
                mock.patch.object(hc, '_read', lambda p: code):
            return hc._born('/shelf/color-guard.py')

    def test_stops_are_matched_to_the_hook_and_read_once(self):
        state, text = {}, '棚の色は 4 色まで。色を減らしてから流し直す'
        self.write(denied('u-1', '2015-03-25', text), denied('u-2', '2015-03-26', 'ほかの物が止めた'), stopped('u-3', '2015-03-27', 'python3 "$HOME/x/hooks/color-guard.py"'))
        r = self.rows(state)['color-guard.py']
        self.assertEqual((r['block'], r['last'], r['act'], r['counted'], r['what'], r['by']), (2, '2015-03-27', 'block', True, '棚の色を変えるコマンドを止める', f'{DAY} 本人の指摘'))
        self.assertEqual(self.rows(state)['color-guard.py']['block'], 2)  # 読み終えた分は数え直さない
        self.write(denied('u-1', '2015-03-25', text), denied('u-4', '2015-03-28', text)[:-1])  # 引き継いだ会話の写しと、書きかけの行
        self.assertEqual(self.rows(state)['color-guard.py']['block'], 2)
        self.write('\n')
        self.assertEqual(self.rows(state)['color-guard.py']['block'], 3)
        self.assertEqual(self.rows(state, '2015-03-27')['color-guard.py']['block'], 2)  # 期間の外は落とす

    def test_hook_that_only_records_is_not_counted_as_zero(self):
        r = self.rows({})['copy-shelf.py']
        self.assertEqual((r['act'], r['counted'], r['what'], r['sub']), ('notice', False, '棚の写しを取る', 'PostToolUse'))

    def test_text_in_two_hooks_is_given_to_none(self):
        find = hc.Finder({'personal/a.py': {'同じ長さの文の断片'}, 'personal/b.py': {'同じ長さの文の断片'}})
        self.assertEqual(find('同じ長さの文の断片がある'), '')
        self.assertEqual(find('["$CLAUDE_PROJECT_DIR/.claude/hooks/c.sh"]: 止めた'), 'repo/c.sh')


if __name__ == '__main__':
    unittest.main()
