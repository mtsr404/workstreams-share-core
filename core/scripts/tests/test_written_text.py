"""レイヤーが並べる文の検査の登録 (coord_item_checks の WRITTEN_TEXT_ERRORS・RELAY_TEXT_ERRORS・REJECTED_ITEM_ERRORS・
OPEN_QUESTION_ERRORS・CHILD_DRAFT_ERRORS) を、コアが流すことのテスト。コアには検査が無く、試しの個人のレイヤーで登録を差す。
レイヤーが足す検査そのものは、そのレイヤーの側のテストで確認する"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402

# 試しの個人のレイヤー: 文に「止め置く」があれば止める。ただし文に「許可」の引用があれば通す (行の出どころと合わせて検める形を試す)
LAYER = '''
MARK = '止め置き (試し)'


def parked_errors(text):
    return [MARK + ': ' + text[:20]] if '止め置く' in text and '「許可」' not in text else []


def push_errors(text, carries_owner_answer):
    return [] if carries_owner_answer or 'push してよい' not in text else ['push の許し (試し)']


def rejected_errors(item, rejections, owner_notes, owner_times):
    return [f"差し戻し {len(rejections)} 回 (試し)"] if len(rejections) > 2 else []


def open_errors(item, others, keeps, keep_reason):
    return ['並べた (試し)'] if keeps and not keep_reason else []


def draft_errors(item):
    return ['窓口だけの行 (試し)'] if '窓口だけ' in str(item.get('checked') or '') else []


WRITTEN_TEXT_ERRORS = ('parked_errors',)
RELAY_TEXT_ERRORS = ('push_errors',)
REJECTED_ITEM_ERRORS = ('rejected_errors',)
OPEN_QUESTION_ERRORS = ('open_errors',)
CHILD_DRAFT_ERRORS = ('draft_errors',)
CHECK_MARKS = ((MARK, 'parked'),)
'''


class NoLayer(unittest.TestCase):
    def test_only_the_commit_permit_runs_without_layers(self):
        with FakeLayers():
            self.assertEqual(cc.written_text_errors('ここで止め置く'), [])
            self.assertEqual(cc.relay_text_errors('棚を並べてよい', False), [])
            self.assertEqual(cc.rejected_item_errors({}, [1, 2, 3]), [])
            self.assertEqual(cc.open_question_errors({}, [], ['a'], None), [])
            self.assertEqual(cc.child_draft_errors({'checked': '窓口だけ'}), [])


class LayerChecksRun(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(personal={'impl': LAYER})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def test_each_list_runs_with_its_arguments(self):
        self.assertTrue(cc.written_text_errors('ここで止め置く')[0].startswith('止め置き (試し)'))
        self.assertEqual(cc.written_text_errors('「許可」があるので止め置く'), [])
        self.assertEqual(cc.relay_text_errors('push してよい', False)[1:], ['push の許し (試し)'])  # コアの commit_permit_errors の後
        self.assertEqual(cc.relay_text_errors('push してよい', True), [])
        self.assertEqual(cc.rejected_item_errors({}, [1, 2, 3], ['原文'], ['2015-04-23 07:15']), ['差し戻し 3 回 (試し)'])
        self.assertEqual(cc.open_question_errors({}, [{'id': 'a'}], ['a'], None), ['並べた (試し)'])
        self.assertEqual(cc.open_question_errors({}, [{'id': 'a'}], ['a'], '理由'), [])
        self.assertEqual(cc.child_draft_errors({'checked': '窓口だけの判断'}), ['窓口だけの行 (試し)'])
        self.assertIn(('止め置き (試し)', 'parked'), cc.check_marks())


class LedgerAndCardRefuse(unittest.TestCase):
    """タスクと担当のカードは、書いて残す文の検査に当たれば書かない。タスクは出どころ (from) と合わせて検め直す"""

    def setUp(self):
        fl = FakeLayers(personal={'impl': LAYER})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'ledger': {'unassigned': [{'id': 'R1', 'what': 'x', 'from': '議事録', 'status': '新規'}], 'on_hold': []},
                       'children': [{'key': 'kid', 'stage': '実装中'}], 'todo': []}, f, ensure_ascii=False)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', tmp.name),
                  mock.patch.object(coord, 'die', side_effect=lambda msg: (_ for _ in ()).throw(SystemExit(msg)))):
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, fn, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            fn(argparse.Namespace(**kw))

    def read(self):
        with open(self.state) as f:
            return json.load(f)

    def ledger_set(self, status):
        self.run_cmd(coord.ledger_set, row_id='R1', section=None, status=status, needs=None, what=None, revisit=None, to_section=None, show_at=None)

    def test_card_and_ledger_refuse(self):
        with self.assertRaises(SystemExit) as e:
            self.run_cmd(coord.child_edit, key='kid', field='stage', value='決まるまで止め置く')
        self.assertIn('止め置き (試し)', str(e.exception))
        self.assertEqual(self.read()['children'][0]['stage'], '実装中')
        with self.assertRaises(SystemExit):
            self.ledger_set('答えが来るまで止め置く')
        self.assertEqual(self.read()['ledger']['unassigned'][0]['status'], '新規')

    def test_the_rows_from_is_read_with_the_new_text(self):
        s = self.read()
        s['ledger']['unassigned'][0]['from'] = '本人の「許可」'
        with open(self.state, 'w') as f:
            json.dump(s, f, ensure_ascii=False)
        self.ledger_set('答えが来るまで止め置く')
        self.assertEqual(self.read()['ledger']['unassigned'][0]['status'], '答えが来るまで止め置く')


if __name__ == '__main__':
    unittest.main()
