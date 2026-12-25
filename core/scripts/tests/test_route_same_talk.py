"""担当の下書きが、一覧に出ていて答えの無い同じ話のチケットに当たれば、新しい 1 枚を足さずに差し替える (coord_route.item_to_replace)。
同じ話は、id が同じか、PR と承認の種類が同じ。どの担当の物でもよい。
前は同じ担当の物だけを探したので、別の担当が同じ id で出し直すと -2 の付いた 2 枚目が並んだ"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import coord_route as cr  # noqa: E402
import layers  # noqa: E402

KIDS = {'children': {'map-kid': 'a', 'monitor-kid': 'b'}}
LISTED = {'id': 'merge-map', 'child': 'monitor-kid', 'task': 'monitor-kid', 'kind': 'question', 'title': '地図の凡例を入れるか', 'pr': '41', 'approval': 'ship',
          'status': 'open', 'source': 'child_item', 'published_at': '2015-04-13 06:00:01', 'from_child': '/w/monitor-kid/merge-map.json', 'reply_to': 'm-9'}


class SameTalk(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir, self.calls, self.sets, self.answers, self.told = t.name, [], [], [], []
        real_value, real_read = layers.value, cr.read_json
        for target, name, value in ((cr, 'HOLDS', os.path.join(t.name, 'holds.json')), (cr, 'SHADOW', os.path.join(t.name, 'shadow.jsonl')),
                                    (cr, 'STATE', os.path.join(t.name, 'state.json')), (cr, 'load_config', lambda: KIDS), (cr, '_publish_check', lambda item: []),
                                    (cr, 'read_json', lambda p, d=None: self.answers if p == cc.ANSWERS else real_read(p, d)),
                                    (layers, 'value', lambda k, *a: {'ship_it': 'ship'} if k == 'approval_aliases' else real_value(k, *a)),
                                    (cc, 'notify_coordinator', lambda s, b: self.told.append(s))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def draft(self, name='merge-map', **item):
        path = os.path.join(self.dir, name + '.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'item': {'kind': 'question', 'title': '地図の凡例と注を入れるか', 'pr': '41', 'approval': 'ship', **item}}, f, ensure_ascii=False)
        return path

    def run_ok(self, args):
        if '--set-file' in args:
            with open(args[-1], encoding='utf-8') as f:
                self.sets.append(json.load(f))
        self.calls.append(args)
        return 0, 'ok'

    def act(self, path, *todo, child='map-kid', **state):
        self.calls.clear()
        self.sets.clear()
        return cr.act({'route': 'list', 'child': child, 'msg_id': 'm-1', 'draft': path}, {'todo': [dict(t) for t in todo], **state}, run=self.run_ok)

    def added(self):
        return [c[3] for c in self.calls if c[:2] == ['todo', 'add']]

    def test_the_same_id_of_another_child_is_replaced_and_no_second_item_appears(self):
        # 実際にあった場面: monitor-kid の名前で出ているチケットを、map-kid が同じ id で直して出し直した
        path = self.draft()
        out = self.act(path, LISTED)
        self.assertEqual((out['acted'], out['id'], out['took_from'], out['told_before'], self.added(), self.told), ('replaced', 'merge-map', 'monitor-kid', True, [], []))
        want = self.sets[0]
        self.assertEqual((want['title'], want['child'], want['from_child'], want['reply_to']), ('地図の凡例と注を入れるか', 'map-kid', path, None))
        to_before = [c for c in self.calls if c[:2] == ['send', 'monitor-kid']]
        self.assertEqual(len(to_before), 1)
        self.assertNotIn('\n', to_before[0][3])  # 前の担当へは 1 行
        self.assertNotIn('--re', to_before[0])  # 新しい担当の質問への返事にしない
        self.assertIn('本人の答えはあなたへ届く', next(c for c in self.calls if c[:2] == ['send', 'map-kid'])[3])

    def test_the_head_is_recorded_right_after_the_replacement(self):
        import coord_approved
        seen = []
        with mock.patch.object(coord_approved, 'record_heads', lambda path=None: seen.append((path, len(self.sets)))):
            self.act(self.draft(), LISTED)
        self.assertEqual(seen, [(cr.STATE, 1)])
        with mock.patch.object(coord_approved, 'record_heads', side_effect=OSError('x')), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.act(self.draft(), LISTED)['acted'], 'replaced')  # 残せなくても差し替えは終わる
        self.assertIn('頭を残せなかった', err.getvalue())

    def test_the_same_pr_and_approval_under_another_name_is_replaced(self):
        for approval in ('ship', ['ship'], 'ship_it', ['ship', 'none']):  # 配列と 1 つの値・別の書き方・none の有無は同じ承認
            for pr in ('41', 41, '#41'):
                out = self.act(self.draft('merge-map-notes', approval=approval, pr=pr), LISTED)
                self.assertEqual((out['acted'], out['id'], self.added()), ('replaced', 'merge-map', []), (approval, pr))
        self.assertIn('merge-map-notes は足していない', self.calls[-1][3])

    def test_the_same_child_under_another_name_is_replaced_too(self):
        own = {**LISTED, 'child': 'map-kid', 'task': 'map-kid'}
        path = self.draft('merge-map-b')
        out = self.act(path, own)
        self.assertEqual((out['acted'], out['id'], self.added()), ('replaced', 'merge-map', []))
        self.assertNotIn('took_from', out)
        self.assertEqual([c[1] for c in self.calls if c[0] == 'send'], ['map-kid'])
        # 本人がコメントして待ちに移った後も、同じ下書きの作り直しは同じ 1 枚に当たる
        kept = {**own, **{k: v for k, v in self.sets[0].items() if k != 'draft_fields'}}
        self.answers = [{'question_id': 'merge-map', 'at': '2015-04-13 07:00:01', 'choices': [], 'note': '注の字が小さい'}]
        hit = cr.item_to_replace(path, {'title': '注の行を太くした', 'pr': '41', 'approval': 'ship'}, 'map-kid', {'todo_waiting': [kept]})
        self.assertEqual(hit and hit[1]['id'], 'merge-map')

    def test_another_question_is_added(self):
        for name, item, listed in (('merge-map-c', {'approval': 'design'}, LISTED), ('merge-map-c', {'pr': '42'}, LISTED), ('merge-map-c', {'pr': None}, LISTED),
                                   ('merge-map-c', {'pr': '41, 42'}, LISTED), ('merge-map-c', {'approval': None}, {**LISTED, 'approval': None}),
                                   ('merge-map-c', {'approval': 'none'}, {**LISTED, 'approval': 'none'}), ('merge-map-c', {}, {**LISTED, 'status': 'closed'})):
            out = self.act(self.draft(name, **item), listed)
            self.assertEqual((out['acted'], self.added()), ('published', [name]), item)
        # id が同じでも、両方に PR が書いてあって違えば別の話
        self.act(self.draft(pr='42'), LISTED)
        self.assertEqual(self.added(), ['merge-map-2'])

    def test_a_reason_for_another_talk_adds_one_and_the_next_round_stays_on_it(self):
        path = self.draft(**{cr.SEPARATE: '注の色だけの話'})
        out = self.act(path, LISTED)
        self.assertEqual((out['acted'], self.added()), ('published', ['merge-map-2']))
        self.act(self.draft('merge-map-d', **{cr.SEPARATE: '注の色だけの話'}), LISTED)
        self.assertEqual(self.added(), ['merge-map-d'])
        self.assertEqual(self.act(self.draft(**{cr.SEPARATE: ' '}), LISTED)['acted'], 'replaced')  # 理由が空なら別の話と見ない
        # 足した 1 枚を同じ下書きで直すと、その 1 枚が替わる (-3 を足さず、元の 1 枚にも触らない)
        path = self.draft(**{cr.SEPARATE: '注の色だけの話'})
        out = self.act(path, LISTED, {**LISTED, 'id': 'merge-map-2', 'child': 'map-kid', 'from_child': path})
        self.assertEqual((out['acted'], out['id'], self.added()), ('replaced', 'merge-map-2', []))

    def test_a_kept_item_needs_the_words_for_another_talk(self):
        for reason, acted in ((f'{cr.SEPARATE}: 注の色だけ', 'published'), ('急ぐので並べる', 'replaced')):
            own = {**LISTED, 'child': 'map-kid'}
            self.assertEqual(self.act(self.draft('merge-map-e', keeps=['merge-map'], keep_reason=reason), own)['acted'], acted, reason)
        self.assertEqual(self.act(self.draft('merge-map-e', keep_reason=f'{cr.SEPARATE}: 色'), LISTED)['acted'], 'replaced')  # どのチケットかを keeps に書いていない

    def test_asking_again_after_an_answer_adds_a_new_item(self):
        self.answers = [{'question_id': 'merge-map', 'at': '2015-04-13 07:00:01', 'choices': ['入れる']}]
        self.assertEqual((self.act(self.draft('merge-map-f'), LISTED)['acted'], self.added()), ('published', ['merge-map-f']))
        self.act(self.draft(), LISTED)
        self.assertEqual(self.added(), ['merge-map-2'])
        self.act(self.draft('merge-map-f'), questions=[{**LISTED, 'status': 'closed'}])
        self.assertEqual(self.added(), ['merge-map-f'])
        # コメントに返事を書いて出し直したチケットは、また答えを待っている
        self.assertEqual(self.act(self.draft('merge-map-f'), {**LISTED, 'reply_at': '2015-04-13 08:00:01'})['acted'], 'replaced')

    def test_closes_of_the_own_item_still_opens_the_new_name(self):
        self.act(self.draft('merge-map-g', closes=['merge-map']), {**LISTED, 'child': 'map-kid'})
        self.assertEqual((self.added(), self.calls[1][-2:]), (['merge-map-g'], ['--closes', 'merge-map']))
        self.assertEqual(self.act(self.draft('merge-map-g', closes=['merge-map']), LISTED)['acted'], 'replaced')  # ほかの担当の物は閉じられないので差し替える

    def test_a_refused_replacement_changes_nothing_and_tells_nobody_else(self):
        def run(args):
            self.calls.append(args)
            return (1, '題が長い') if args[:2] == ['todo', 'edit'] else (0, 'ok')
        self.calls.clear()
        out = cr.act({'route': 'list', 'child': 'map-kid', 'msg_id': 'm-1', 'draft': self.draft()}, {'todo': [dict(LISTED)]}, run=run)
        self.assertEqual((out['acted'], [c[1] for c in self.calls if c[0] == 'send']), ('back', ['map-kid']))

    def test_the_direct_ask_really_sends_the_line_to_the_former_owner(self):
        with open(cr.STATE, 'w', encoding='utf-8') as f:
            json.dump({'todo': [LISTED]}, f, ensure_ascii=False)
        with mock.patch.object(cc, 'child_handles', lambda c: {}):
            row, told = cr.submit('map-kid', self.draft(), run=self.run_ok, messages=[], marks={})
        self.assertEqual((row['acted'], cr.on_list(row), row['told_before']), ('replaced', True, True))
        self.assertEqual([c[1] for c in self.calls if c[0] == 'send'], ['monitor-kid'])  # 出した担当へはコマンドの出力で伝える
        self.assertIn('差し替えた', told[0])


class RealEdit(unittest.TestCase):
    """todo edit の本物に流す: 担当・答えの届け先・下書きの場所が一度に替わり、id と出した時刻は残る"""

    def test_owner_and_answer_route_move_together(self):
        with tempfile.TemporaryDirectory() as d:
            state = os.path.join(d, 'state.json')
            old = {**LISTED, 'decide': '凡例を入れるか', 'why': '凡例が無いと色の意味が分からない', 'options': [{'label': 'A', 'description': 'x'}, {'label': 'B', 'description': 'y'}]}
            with open(state, 'w', encoding='utf-8') as f:
                json.dump({'todo': [old]}, f, ensure_ascii=False)
            sets = os.path.join(d, 'set.json')

            def run(args):
                if args[:2] == ['todo', 'edit']:
                    with open(args[-1], encoding='utf-8') as src, open(sets, 'w', encoding='utf-8') as dst:
                        dst.write(src.read())
                    with mock.patch.dict(os.environ, {'COORD_ROUTE_SEND': '1'}), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        coord.todo_edit(argparse.Namespace(id=args[2], field=None, value=None, json=False, show=False, set_file=sets))
                return 0, 'ok'
            draft = os.path.join(d, 'merge-map.json')
            item = {k: old[k] for k in ('kind', 'decide', 'why', 'options', 'pr', 'approval')}
            with open(draft, 'w', encoding='utf-8') as f:
                json.dump({'item': {**item, 'title': '地図の凡例と注を入れるか'}}, f, ensure_ascii=False)
            with mock.patch.object(coord, 'STATE', state), mock.patch.object(coord, 'DASH', d), mock.patch.object(cr, 'load_config', lambda: KIDS), \
                    mock.patch.object(cr, 'HOLDS', os.path.join(d, 'holds.json')):
                out = cr.act({'route': 'list', 'child': 'map-kid', 'msg_id': 'm-1', 'draft': draft}, {'todo': [old]}, run=run)
            with open(state, encoding='utf-8') as f:
                left = json.load(f)['todo']
        self.assertEqual((out['acted'], len(left)), ('replaced', 1))
        t = left[0]
        self.assertEqual((t['id'], t['published_at'], t['child'], t['from_child'], t['title']),
                         ('merge-map', LISTED['published_at'], 'map-kid', draft, '地図の凡例と注を入れるか'))
        self.assertNotIn('reply_to', t)
        self.assertGreater(t['replaced_at'], t['published_at'])
        self.assertNotIn('edited_by_coord', t)


if __name__ == '__main__':
    unittest.main()
