"""登録の並び (README の「登録できる名前」の全部) の 1 つが例外を出しても、同じ並びのほかの関数と呼び手が続くことのテスト (決めたこと 8)。

試しのレイヤーが、関数の並びのどれにも「例外を出す関数」を先に、「呼ばれたことを書く関数」を後に置く。
コアの読み手を 1 つずつ呼び、例外が外へ出ないことと、後ろの関数まで流れたことを確認する。
README に名前を足したら、下の READERS (関数の並び) か VALUES (値の並び) に足す。足さないと test_every_registered_name_is_tried が落ちる。
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
import coord  # noqa: E402
import coord_checkpoints  # noqa: E402
import coord_common  # noqa: E402
import coord_item_checks  # noqa: E402
import coord_stats  # noqa: E402
import coord_todo_cmd  # noqa: E402
import coord_turn_rules  # noqa: E402
import coord_wake  # noqa: E402
import sync_live  # noqa: E402
import sync_notices  # noqa: E402
from test_core_rules import registered_names  # noqa: E402

# 値を並べる登録 (関数ではないので例外を出さない): 名前 → 理由
VALUES = {
    'CHECK_MARKS': '(頭の文字列, 理由の名前) の組の並び',
    'CHECK_LEVELS': '{検査の名前: 強さ} の表',
    'PHRASES': '{鍵: 正規表現} の表',
    'EDIT_RULES': '{検査の名前: (欄, 欄)} の表',
    'REASON_LABELS': '{理由の名前: 言葉} の表',
    'EVENT_KINDS': '出来事の種類の名前の並び',
    'DRAFT_FIELDS': '(欄, 説明) の組の並び',
}

ITEM = {'id': 'q-1', 'title': '試しの題', 'decide': '試しの決めること'}


def _patrol():
    return coord.with_layer_findings([], {})


def _commands():
    with mock.patch.object(sys, 'argv', ['coord.py', 'fake-ok']), contextlib.redirect_stdout(io.StringIO()):
        coord.main()


def _row_keeps():
    state = {'ledger': {'doing': [{'id': 'P-1', 'pr': '#123', 'status': '#123 のマージ待ち'}]}}
    coord_common.close_rows_on_merged_pr(state, '2001-01-01 00:00', pr=lambda n: {'state': 'merged', 'base': 'main'}, skip_sections=())


def _interrupt():
    with mock.patch.object(coord_turn_rules.coord_roles, 'in_coord', return_value=True):
        coord_turn_rules.interrupt_note('試しの文', 'session-1', paths=[])


def _stop_misread():
    with mock.patch.object(coord_turn_rules, 'human_texts', return_value=['試しの文']):
        coord_turn_rules.stop_misread('止められたので終える', None)


def _shape():
    rows = [{'name': 'kid', 'path': '/nowhere/kid', 'branch': 'feature-x', 'id': 'w-1'}]
    with mock.patch.object(coord_wake, 'workspace_rows', return_value=rows):
        coord_wake.shape_problems('kid', {}, True, lambda path, branch: [{'number': 123, 'state': 'open', 'base': 'main'}])


def _draft_fills():
    import coord_checkpoint
    with tempfile.TemporaryDirectory() as d:
        coord_checkpoint.fill_plan(object(), os.path.join(d, 'draft.json'), {'item': dict(ITEM)})


def _ask_fills():
    import coord_checkpoint
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'draft.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'item': dict(ITEM)}, f)
        coord_checkpoint.fill_at_ask(path, d, d, 'kid-x', 'draft')


# 関数の並びの名前 → コアの読み手を呼ぶ試し
def _workspace_placement():
    import coord_send_guard
    with mock.patch.object(coord_send_guard.runtime, 'new_workspace', return_value={'name': 'kid-x', 'repo': '', 'elsewhere': False}):
        coord_send_guard.workspace_placement_refusal('試しのコマンド', 'sid-x', '/x', coord_dir='/x')


def _check_sources():
    import tempfile
    import coord_checks
    with tempfile.TemporaryDirectory() as d, mock.patch.object(coord_checks.layers, 'pc_state', side_effect=lambda n: os.path.join(d, n)), \
            mock.patch.object(coord_checks, 'skill_rows', return_value=[]):
        coord_checks.build(d)


READERS = {
    'ITEM_ERRORS': lambda: coord_item_checks.item_errors(dict(ITEM)),
    'PUBLISH_ERRORS': lambda: coord_item_checks.publish_errors(dict(ITEM)),
    'ITEM_WARNINGS': lambda: coord_item_checks.item_warnings(dict(ITEM)),
    'DRAFT_FILLS': _draft_fills,
    'ASK_FILLS': _ask_fills,
    'WRITTEN_TEXT_ERRORS': lambda: coord_item_checks.written_text_errors('試しの文'),
    'RELAY_TEXT_ERRORS': lambda: coord_item_checks.relay_text_errors('試しの文', False),
    'REJECTED_ITEM_ERRORS': lambda: coord_item_checks.rejected_item_errors(dict(ITEM), []),
    'OPEN_QUESTION_ERRORS': lambda: coord_item_checks.open_question_errors(dict(ITEM), [], [], ''),
    'CHILD_DRAFT_ERRORS': lambda: coord_item_checks.child_draft_errors(dict(ITEM)),
    'REMAKE_ERRORS': lambda: coord_item_checks.remake_after_comment_errors({**ITEM, 'reply': '直した'}, [{'question_id': 'q-1', 'choices': [], 'note': '試しの文', 'at': '2001-01-01 11:11:11'}]),
    'COORD_COMMANDS': _commands,
    'ON_ANSWERS_PROCESSED': lambda: coord.after_answers_processed([1]),
    'ITEM_PINNED': lambda: coord_todo_cmd.sort_todo([dict(ITEM)], order=('x',)),
    'PATROL_FINDINGS': _patrol,
    'DUE_NOTICES': lambda: sync_notices.layer_notices({}, {}, 0),
    'WATCH_STEPS': lambda: sync_live.run_watch_steps([]),
    'OWNER_TEXT_FIXES': lambda: coord_common.plain_owner_items({'todo': [dict(ITEM)]}),
    'ROW_KEEPS_WAITING': _row_keeps,
    'CHECK_SOURCES': _check_sources,
    'STATS_TILES': lambda: coord_stats.layer_tiles({}, 0),
    'APPROVAL_MOMENT_GUESSES': lambda: coord_checkpoints.moments_of(dict(ITEM)),
    'SHOWN_TEXT_SCRUBS': lambda: coord_turn_rules.scrub('試しの文'),
    'INTERRUPT_NOTES': _interrupt,
    'STOP_MISREAD_CHECKS': _stop_misread,
    'WORKSPACE_SHAPE_CHECKS': _shape,
    'WORD_CLOSE_CHECKS': lambda: __import__('coord_owner_words').close_errors('試しの発言', '試しのメモ'),
    'REMOTE_WORKTREE_RM': lambda: coord.remove_remote_worktrees({'kid-x': {'host': 'srv-x', 'path': '/x/kid-x'}}),
    'WORKSPACE_PLACEMENT': _workspace_placement,
    'WORKTREE_IN_USE': lambda: __import__('coord_worktree_gc').in_use('/x/kid-x'),
    'REMOTE_MODEL_COUNTS': lambda: __import__('coord_models').remote_counts({'child_hosts': {}}, 'kid-x', 0, 1),
}

# 後ろの関数が返すもの (呼び手がその形を読む並びだけ)。無ければ None
OK_RETURNS = {
    'OWNER_TEXT_FIXES': '([], [])',
    'SHOWN_TEXT_SCRUBS': 'args[0]',
    'REMOTE_WORKTREE_RM': "(True, '消した')",
    'REMOTE_MODEL_COUNTS': "({'m': 1}, {})",
}


def fake_impl():
    lines = ['CALLS = []', '', 'def _boom(*args, **kw):', "    raise RuntimeError('試しの壊れた登録')", '']
    for name in READERS:
        ret = OK_RETURNS.get(name, 'None')
        lines += [f'def ok_{name.lower()}(*args, **kw):', f'    CALLS.append({name!r})']
        if name == 'COORD_COMMANDS':
            lines += ["    args[0].add_parser('fake-ok').set_defaults(fn=lambda a: None)"]
        lines += [f'    return {ret}', '']
        lines += [f'{name} = (_boom, ok_{name.lower()})', '']
    return '\n'.join(lines)


class Registrations(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        os.makedirs(os.path.join(t.name, 'project'))
        with open(os.path.join(t.name, 'project', 'impl.py'), 'w', encoding='utf-8') as f:
            f.write(textwrap.dedent(fake_impl()))
        p = mock.patch.dict(os.environ, {'COORD_LAYERS_DIR': t.name})
        p.start()
        self.addCleanup(p.stop)
        self.fake = coord.layers.impl('project')

    def tearDown(self):
        for k in [k for k in sys.modules if k.startswith('coord_layer_')]:
            sys.modules.pop(k)  # 本物のアダプターを読み直させる

    def test_every_registered_name_is_tried(self):
        names = {n for n in registered_names() if n.isupper()} - {'CTX_KEYS', 'MOMENT_NAMES', 'WORK_STAGES', 'SHARED_BRANCHES',
                                                                   'BASE_BRANCH', 'PR_WAIT_EXTRA', 'UNWRAPPED_LINE_HEADS', 'WORDS',
                                                                   'MERGE_HOLD', 'WRITTEN_WORDS_HELP', 'WRITTEN_TEXT_REWRITE',
                                                                   'PR_CREATE_ERRORS'}  # 例外を出したときは test_ask_gates・test_coord_report・test_fix_at_once が試す
        self.assertEqual(sorted(names - set(READERS) - set(VALUES)), [], 'README の登録の名前に、試しの読み手が無い')
        self.assertEqual(sorted((set(READERS) | set(VALUES)) - names), [], 'README に無い名前を試している')

    def test_one_failing_function_does_not_stop_the_rest(self):
        for name, read in READERS.items():
            with self.subTest(name=name):
                del self.fake.CALLS[:]
                with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
                    try:
                        read()
                    except SystemExit:
                        pass
                    except Exception as e:  # noqa: BLE001
                        self.fail(f'{name} の 1 つの関数の例外で、呼び手が止まった ({e!r})')
                self.assertIn(name, self.fake.CALLS, f'{name} の 1 つの関数の例外で、後ろの関数が流れなかった')
                del err

    def test_guarded_keeps_name_and_attributes(self):
        def check(item):
            raise ValueError('x')
        check.after = '見出し'
        g = coord.layers.guarded(check, '試し', lambda *a: ['既定'])
        self.assertEqual((g.__name__, g.after), ('check', '見出し'))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(g({}), ['既定'])
        self.assertIn('注意: 試し check が失敗した', err.getvalue())


if __name__ == '__main__':
    unittest.main()
