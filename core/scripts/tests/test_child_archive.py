"""coord.py child archive のテスト: 終わった担当のカードを一覧から外し、config からも消す。
worktree が無くなった担当のカードが残り続けないようにするため"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
from fakes import FakeLayers  # noqa: E402

RETRO = '/look-back'  # 担当を閉じる前に流す振り返りのコマンド (個人のレイヤーの retro_command の試しの値)


class ChildArchive(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(personal={'layer.json': {'retro_command': RETRO}})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        self.config = os.path.join(tmp.name, 'config.json')
        with open(self.state, 'w') as f:
            json.dump({'children': [{'key': 'child-a', 'phase': 'human_waiting'}, {'key': 'child-b', 'phase': 'done'},
                                    {'key': 'child-c', 'phase': 'working'}, {'key': 'child-d', 'phase': 'working'}],
                       'todo': [{'id': 'item-c', 'task': 'child-c'}, {'id': 'item-d', 'task': '凡例の色', 'child': 'child-d'}]}, f)
        self.cfg = {'run_id': 'run-a', 'children': {'child-a': 'sess-a', 'child-c': 'sess-c', 'child-d': 'sess-d'}}
        with open(self.config, 'w') as f:
            json.dump(self.cfg, f)
        self.dash = tmp.name
        for name in ('child-a', 'child-b', 'child-c', 'child-d'):  # 消す前の retro は済んでいる (retro の決まりは RetroBeforeArchive で見る)
            open(os.path.join(self.dash, f'retro-{name}.md'), 'w').close()
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'CONFIG', self.config),
                  mock.patch.object(coord.coord_common, 'DASH', self.dash),
                  mock.patch.object(coord, 'load_config', side_effect=lambda: self.read(self.config)),
                  mock.patch.object(coord, 'archive_open_prs', return_value={})):
            p.start()
            self.addCleanup(p.stop)
        import coord_owner_words
        self.trace = os.path.join(tmp.name, 'owner-words-trace.json')
        p = mock.patch.object(coord_owner_words, 'TRACE', self.trace)
        p.start()
        self.addCleanup(p.stop)

    def call(self, keys=(), done=False, note='フォルダを閉じたので外す', no_retro=None, hand_words_to=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.child_archive(argparse.Namespace(keys=list(keys), done=done, note=note, no_retro=no_retro, hand_words_to=hand_words_to))
            except SystemExit:
                return 1, out.getvalue()
        return 0, out.getvalue()

    def read(self, path):
        with open(path) as f:
            return json.load(f)

    def test_moves_cards_and_drops_sessions(self):
        self.assertEqual(self.call(['child-a'], done=True)[0], 0)
        s = self.read(self.state)
        self.assertEqual([c['key'] for c in s['children']], ['child-c', 'child-d'])
        self.assertEqual(sorted(c['key'] for c in s['children_archived']), ['child-a', 'child-b'])
        self.assertEqual(next(c for c in s['children_archived'] if c['key'] == 'child-a')['session'], 'sess-a')
        self.assertEqual(self.read(self.config)['children'], {'child-c': 'sess-c', 'child-d': 'sess-d'})
        self.assertEqual(self.read(self.config)['run_id'], 'run-a')

    def test_child_with_open_items_stays(self):
        code, out = self.call(['child-c'])
        self.assertEqual(code, 1)
        self.assertIn('child-c', out)
        self.assertEqual(len(self.read(self.state)['children']), 4)

    def test_item_child_field_wins_over_task_heading(self):
        code, out = self.call(['child-d'])
        self.assertEqual(code, 1)
        self.assertIn('child-d', out)


class RetroBeforeArchive(ChildArchive):
    """振り返り (retro) が済んでいない担当は外さない"""

    test_moves_cards_and_drops_sessions = None  # 親のクラスのテストは、child-a の振り返りの記録を消したこの場では成り立たない
    test_child_with_open_items_stays = None
    test_item_child_field_wins_over_task_heading = None

    def setUp(self):
        super().setUp()
        os.remove(os.path.join(self.dash, 'retro-child-a.md'))

    def test_child_without_retro_is_not_archived(self):
        code, out = self.call(['child-a'])
        self.assertEqual(code, 1)
        self.assertIn('振り返り', out)
        self.assertIn('child-a', [c['key'] for c in self.read(self.state)['children']])

    def test_reason_lets_it_close_and_is_kept(self):
        self.assertEqual(self.call(['child-a'], no_retro='担当のフォルダを閉じる手順で、セッションも一緒に閉じた')[0], 0)
        moved = next(c for c in self.read(self.state)['children_archived'] if c['key'] == 'child-a')
        self.assertIn('一緒に閉じた', moved['no_retro'])
        self.assertEqual(self.call(['child-c'], no_retro='短い')[0], 1)  # 理由が 10 字に満たなければ外さない (child-c は開いたチケットも持つ)

    def test_sent_retro_counts(self):
        with open(os.path.join(self.dash, 'events.jsonl'), 'w') as f:
            f.write(json.dumps({'op': 'add', 'id': 'ev-900001', 'at': '2015-03-16 10:00:04', 'kind': 'coord_send', 'child': 'child-a',
                                'body': RETRO}) + '\n')
        self.assertEqual(self.call(['child-a'])[0], 0)

    def test_night_sends_retro_first_and_archives_the_next_night(self):
        """本物の夜の整理 (coord.night run) を流す。外す担当の選び方 (closed_children) だけを決めて、振り返りと外す段階を見る"""
        import coord_night
        sent = []
        for p in (mock.patch.object(coord, 'child_retro', side_effect=lambda a: sent.append(a.key)),
                  mock.patch.object(coord_night, 'closed_children',  # child-a と child-b が閉じている (外した担当はカードから消える)
                                    side_effect=lambda st, *a, **k: ([c['key'] for c in st['children'] if c['key'] in ('child-a', 'child-b')], [])),
                  mock.patch.object(coord_night, 'NIGHT_DIR', os.path.join(self.dash, 'night')),
                  mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord, 'LIVE', os.path.join(self.dash, 'live.json'))):
            p.start()
            self.addCleanup(p.stop)

        def night(day):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                coord.night(argparse.Namespace(sub='run', day=day, force=False, no_containers=True, no_steward=True))
            return coord_night.read_report(day)['tidy']

        first = night('2014-04-28')
        self.assertEqual(sent, ['child-a'])  # child-b には振り返りの記録があり、retro を送る相手でない
        self.assertEqual((first['retro_sent'], first['archived_children']), (['child-a'], ['child-b']))
        self.assertIn('child-a', [c['key'] for c in self.read(self.state)['children']])  # 振り返りを流した夜は外さない
        open(os.path.join(self.dash, 'retro-child-a.md'), 'w').close()  # 振り返りが済んだ
        second = night('2014-04-29')
        self.assertEqual((second['retro_sent'], second['archived_children']), ([], ['child-a']))
        self.assertIn('child-a', [c['key'] for c in self.read(self.state)['children_archived']])
        self.assertEqual(sent, ['child-a'])


class OwnerWordsBlockArchive(ChildArchive):
    def test_child_holding_owner_words_stays_until_handed(self):
        """渡した本人の言葉を持ったまま閉じない (閉じた担当に渡した言葉が放置される)"""
        with open(self.trace, 'w') as f:
            json.dump({'word-a': {'state': 'stuck', 'ref': 'child-a', 'resent_s': 1}, 'word-b': {'state': 'routed', 'ref': 'child-d'},
                       'word-c': {'state': 'handled', 'ref': 'child-a'}}, f)
        code, out = self.call(['child-a'])
        self.assertEqual(code, 1)
        self.assertIn('word-a', out)
        self.assertEqual(self.call(['child-a'], hand_words_to='child-z')[0], 1)  # 渡す先は今いる担当に限る
        self.assertEqual(self.call(['child-a'], hand_words_to='child-d')[0], 0)
        t = self.read(self.trace)
        self.assertEqual((t['word-a']['state'], t['word-a']['ref'], t['word-a']['handed_from']), ('routed', 'child-d', 'child-a'))
        self.assertNotIn('resent_s', t['word-a'])
        self.assertEqual(t['word-c']['ref'], 'child-a')  # handled の言葉は付け替えの対象外

class UnmarkedDecisionsBlockArchive(ChildArchive):
    """担当へ渡した本人の決定のうち、扱いの記録 (mark) の無いものが残っていれば、その担当を外さない"""

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.dash, 'decisions.json'), 'w') as f:
            json.dump([{'id': 'dec-a1', 'child': 'child-a', 'title': '地図の向きを北にする', 'relayed_at': '2015-03-13 10:00:01', 'mark': None},
                       {'id': 'dec-a2', 'child': 'child-a', 'title': '縮尺は決めた', 'relayed_at': '2015-03-13 10:00:02', 'mark': {'kind': 'none'}},
                       {'id': 'dec-d1', 'child': 'child-d', 'title': 'x', 'relayed_at': '2015-03-13 10:00:03', 'mark': None}], f, ensure_ascii=False)
        p = mock.patch.object(coord, 'DASH', self.dash)
        p.start()
        self.addCleanup(p.stop)

    def call(self, keys=(), done=False, note='閉じる', no_retro=None, decisions_checked=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.child_archive(argparse.Namespace(keys=list(keys), done=done, note=note, no_retro=no_retro, decisions_checked=decisions_checked))
            except SystemExit:
                return 1, out.getvalue()
        return 0, out.getvalue()

    def test_child_with_unmarked_decision_is_not_archived(self):
        code, out = self.call(['child-a'])
        self.assertEqual(code, 1)
        self.assertIn('dec-a1', out)
        self.assertNotIn('dec-a2', out)
        self.assertEqual([c['key'] for c in self.read(self.state)['children']][0], 'child-a')

    def test_checked_reason_lets_it_close_and_is_kept(self):
        self.assertEqual(self.call(['child-a'], decisions_checked='PR #101 の差分で地図の向きを見た')[0], 0)
        c = next(c for c in self.read(self.state)['children_archived'] if c['key'] == 'child-a')
        self.assertEqual((c['decisions_checked'], c['unmarked_decisions']), ('PR #101 の差分で地図の向きを見た', ['dec-a1']))

    def test_children_without_unmarked_decisions_close_as_before(self):
        self.assertEqual(self.call([], done=True)[0], 0)  # child-b には決定が無い

    test_moves_cards_and_drops_sessions = None  # child-a に扱いの記録の無い決定があるこの場では、親のクラスのテストは成り立たない


if __name__ == '__main__':
    unittest.main()
