"""受付の記録に届いた出来事の振り分け (coord_route) のテスト: 本人の答えは担当へ、担当の下書き付きの質問は一覧・差し戻し・窓口のどれかへ、通知は記録か窓口へ回す。
振り分けの数を今の流れの数と並べ、live のときは一覧に出す・差し替える・担当へ理由を返す"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_route as cr  # noqa: E402

CONFIG = {'children': {'kid-l': 'sess-l', 'kid-m': 'sess-m', 'kid-n': 'sess-n'},
          'child_areas': {'kid-l': ['地図', '見た目の全体'], 'kid-m': ['凡例', '見た目の全体'],
                          'kid-n': ['週の表', '見た目の全体'], 'x': ['見た目の全体']}}


class Route(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.state = {'todo': [{'id': 'entry', 'child': 'kid-m', 'kind': 'question', 'title': '凡例'}],
                      'questions': [{'id': 'dup', 'child': 'kid-l', 'title': 'コピー', 'decide': '順番'}]}

    def draft(self, title, decide='決めること'):
        path = os.path.join(self.dir, 'd.json')
        with open(path, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': title, 'decide': decide}}, f, ensure_ascii=False)
        return path

    def r(self, ev, check=lambda item: []):
        return cr.route(ev, self.state, CONFIG, check)

    def test_answers_go_straight_to_the_child(self):
        self.assertEqual(self.r({'kind': 'answer', 'item': 'dup'})[0], 'deliver')
        route, why, extra = self.r({'kind': 'answer', 'item': 'dup', 'note': 'kid-m の色と合わせる'})
        self.assertEqual((route, extra['also_coord']), ('deliver', ['kid-m']))
        self.assertEqual(self.r({'kind': 'answer', 'item': 'nope'})[0], 'coord')

    def test_child_question_goes_to_the_list_back_or_coord(self):
        ev = {'kind': 'child_ask', 'child': 'kid-l', 'body': f'チケット: {self.draft("地図の縮尺の置き場所")}'}
        self.assertEqual(self.r(ev)[0], 'list')
        self.assertEqual(self.r(ev, check=lambda item: ['案の絵が無い'])[0], 'back')
        ev2 = {'kind': 'child_ask', 'child': 'kid-l', 'body': f'チケット: {self.draft("凡例の箱を地図の隅に移す")}'}
        route, why, _ = self.r(ev2)
        self.assertEqual(route, 'coord')
        self.assertIn('kid-m', why)  # 開いたチケットを持つ kid-m の範囲 (凡例) に触れる
        self.assertEqual(self.r({'kind': 'child_ask', 'child': 'kid-l', 'body': '着手の順を聞きたい'})[0], 'coord')

    def test_revising_own_item_skips_the_area_check(self):
        """同じ id の自分のチケットの差し替えは、ほかの担当の範囲の語があっても一覧へ。ほかの下書きには今までどおり掛ける"""
        ev = {'kind': 'child_ask', 'child': 'kid-l', 'body': f'チケット: {self.draft("地図の隅の箱", "凡例の直しが待っている")}'}  # 下書きの id は d
        own = {'id': 'd', 'child': 'kid-l', 'kind': 'question', 'title': '前の題'}
        entry = self.state['todo'][0]

        def routed(todo=(), waiting=()):
            self.state.update(todo=[entry, *todo], todo_waiting=list(waiting))
            return self.r(ev)[0]
        self.assertEqual(routed(), 'coord')  # 新しいチケット
        self.assertEqual(routed([own]), 'list')
        self.assertEqual(routed(waiting=[own]), 'list')
        self.assertEqual(self.r(ev, check=lambda item: ['案の絵が無い'])[0], 'back')  # 出す前のチェックは差し替えにも掛かる
        # 同じ id で答えの無いチケットの差し替えは、出した担当が別でも掛けない
        for same in ({**own, 'child': 'kid-n'}, {**own, 'child': '', 'task': 'T-9'}):
            self.assertEqual(routed([same]), 'list', same)
        for other in ({**own, 'status': 'done'}, {**own, 'id': 'd-2', 'title': '地図の隅の箱'}):
            self.assertEqual(routed([other]), 'coord', other)

    def test_auditor_question_with_a_draft_is_routed_like_a_child_question(self):
        """監査役の下書き付きの question も、担当の質問と同じ道で振り分ける。status と下書きの無い question は外す"""
        ev = {'kind': 'auditor', 'msg_type': 'question', 'child': 'kid-l', 'body': f'チケット: {self.draft("週の表の注を足すか")}'}
        self.assertTrue(cr.auditor_item_ask(ev))
        self.assertEqual(self.r(ev)[0], 'list')
        self.assertFalse(cr.auditor_item_ask({'kind': 'auditor', 'msg_type': 'status', 'body': f'チケット: {self.draft("x")}'}))
        self.assertFalse(cr.auditor_item_ask({'kind': 'auditor', 'msg_type': 'question', 'body': '窓口へ: 表の注の件'}))

    def test_relative_figure_paths_resolve_from_the_child_worktree(self):
        """下書きの図の相対パスは、担当の worktree を起点に解く (窓口の場所を起点にすると図が見つからない)"""
        wt = os.path.join(self.dir, 'wt')
        os.makedirs(os.path.join(wt, '.scratch', 'map'))
        open(os.path.join(wt, '.scratch', 'map', 'm.png'), 'w').close()
        draft = os.path.join(wt, '.scratch', 'q.json')
        with open(draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't', 'images': [{'path': '.scratch/map/m.png'}]}}, f)
        seen = []
        self.r({'kind': 'child_ask', 'child': 'kid-l', 'body': f'チケット: {draft}'}, check=lambda item: seen.append(item) or [])
        self.assertTrue(os.path.isfile(seen[0]['images'][0]['path']))

    def test_generic_area_does_not_count_as_overlap(self):
        ev = {'kind': 'child_ask', 'child': 'kid-l', 'body': f'チケット: {self.draft("見た目の全体の余白を広げる")}'}
        self.assertEqual(self.r(ev)[0], 'list')

    def test_flags_and_chat(self):
        self.assertEqual(self.r({'kind': 'child_flag', 'subject': '表を出した', 'body': '検査は通った'})[0], 'record')
        self.assertEqual(self.r({'kind': 'child_flag', 'subject': '表の注', 'body': 'kid-n の範囲の外にかかる'})[0], 'coord')
        self.assertEqual(self.r({'kind': 'child_flag', 'body': '窓口に頼むこと: 不要'})[0], 'record')
        self.assertEqual(self.r({'kind': 'child_flag', 'body': '窓口の手: 不要'})[0], 'record')  # 前の書き方も同じに読む
        self.assertEqual(self.r({'kind': 'child_flag', 'body': '窓口に頼むこと: 図の撮り直し'})[0], 'coord')
        self.assertEqual(self.r({'kind': 'owner_child_chat', 'child': 'x'})[0], 'record')
        self.assertEqual(self.r({'kind': 'notice'})[0], 'coord')


class Shadow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (('SHADOW', 's.jsonl'), ('DONE', 'd.json')):
            p = mock.patch.object(cr, name, os.path.join(tmp.name, value))
            p.start()
            self.addCleanup(p.stop)

    def test_first_run_marks_old_events_then_routes_only_new_ones(self):
        state = {'questions': [{'id': 'dup', 'child': 'kid-l'}]}
        old = [{'id': 'ev-k1', 'kind': 'answer', 'item': 'dup', 'at': '2015-04-13 06:00:01'}]
        self.assertEqual(cr.shadow_new(old, state, CONFIG), 0)
        new = old + [{'id': 'ev-k2', 'kind': 'answer', 'item': 'dup', 'at': '2015-04-13 06:00:03'},
                     {'id': 'ev-k3', 'kind': 'coord_send', 'child': 'x'},
                     {'id': 'ev-k4', 'kind': 'auditor', 'msg_type': 'status', 'body': '表の注を見て'}]  # 監査役の status は窓口へ回す
        self.assertEqual(cr.shadow_new(new, state, CONFIG), 1)
        self.assertEqual(cr.shadow_new(new, state, CONFIG), 0)
        with open(cr.SHADOW) as f:
            rows = [json.loads(x) for x in f]
        self.assertEqual([(r['ev'], r['route']) for r in rows], [('ev-k2', 'deliver')])


class Compare(unittest.TestCase):
    def test_numbers_of_the_current_flow_next_to_the_routes(self):
        rows = [{'route': 'deliver', 'item': 'dup', 'at': '2015-04-13 06:00:01'},
                {'route': 'list', 'child': 'kid-l', 'draft': '/wt/.scratch/q.json', 'at': '2015-04-13 06:00:01'},
                {'route': 'coord', 'at': '2015-04-13 06:01:01'}, {'route': 'record', 'at': '2015-04-13 06:02:01'}]
        answers = [{'question_id': 'dup', 'at': '2015-04-13 06:00:01', 'relayed_at': '2015-04-13 06:09:01'}]
        state = {'questions': [{'id': 'q', 'child': 'kid-l', 'published_at': '2015-04-13 06:35:01', 'edited_by_coord': True, 'from_child': '/wt/.scratch/q.json'},
                               {'id': 'other', 'child': 'kid-l', 'published_at': '2015-04-13 06:03:01', 'title': '別の見出し'}]}  # 同じ担当で時刻が近くても、題が違えば別のチケットとみなす
        c = cr.compare(rows, answers, state)
        self.assertEqual((c['deliver']['median_min'], c['deliver']['over_5min']), (9.0, 1))
        self.assertEqual((c['list']['median_min'], c['list']['over_30min'], c['list']['edited_by_coord']), (35.0, 1, 1))
        self.assertEqual(c['coord_share'], 0.25)
        self.assertEqual(c['acted'], {'published': 0, 'replaced': 0, 'same': 0, 'back': 0, 'error': 0, 'not_replied': 0})
        with tempfile.TemporaryDirectory() as d:
            draft = os.path.join(d, 'q.json')
            with open(draft, 'w') as f:
                json.dump({'item': {'title': '凡例の幅'}}, f, ensure_ascii=False)
            copied = {'questions': [{'id': 'q', 'child': 'kid-l', 'title': '凡例の幅', 'published_at': '2015-04-13 06:01:01', 'from_child': '/coord/scratch/copy.json'}]}
            c = cr.compare([{'route': 'list', 'child': 'kid-l', 'draft': draft, 'at': '2015-04-13 06:00:01'}], [], copied)
        self.assertEqual((c['list']['published'], c['list']['edited_by_coord']), (1, 1))  # 窓口が下書きをコピーして出したチケットも、題が同じなら窓口の言い直しに数える
        c = cr.compare([{'route': 'list', 'acted': 'published', 'replied': False}, {'route': 'back', 'acted': 'back', 'replied': True}], [], {})
        self.assertEqual(c['acted'], {'published': 1, 'replaced': 0, 'same': 0, 'back': 1, 'error': 0, 'not_replied': 1})



class Act(unittest.TestCase):
    """route が live のとき、窓口のスクリプトが担当の質問を一覧に出し、出せなければ担当へ理由を返す"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.draft = os.path.join(tmp.name, 'Legend Size!.json')
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't', 'closes': ['prev-q']}}, f)
        self.calls, self.sets = [], []
        # 名前が重なったときの窓口への通知。偽物に替えないと、テストのたびに本物の実行環境へ送る
        import coord_common
        p = mock.patch.object(coord_common, 'notify_coordinator')
        self.told = p.start()
        self.addCleanup(p.stop)

    def run_ok(self, fail_on=None):
        def run(args):
            self.calls.append(args)
            return (1, '前の質問がまだ一覧にある') if fail_on and args[:2] == fail_on else (0, 'ok')
        return run

    def row(self, route='list'):
        return {'route': route, 'child': 'kid-l', 'msg_id': 'm-1', 'draft': self.draft, 'why': '検査で止まる: 表の絵が無い'}

    def test_list_is_added_published_and_answered(self):
        # 同じ id の前のチケットは閉じている (開いていて答えが無ければ、足さずに差し替える。test_route_same_talk)
        out = cr.act(self.row(), {'questions': [{'id': 'legend-size', 'status': 'closed'}], 'todo': [{'id': 'prev-q', 'child': 'kid-l'}]}, self.run_ok())
        self.assertEqual(out, {'acted': 'published', 'id': 'legend-size-2', 'replied': True})
        self.assertEqual(self.calls[0], ['todo', 'add', '--id', 'legend-size-2', '--task', 'kid-l', '--from-child', self.draft])
        self.assertEqual(self.calls[1], ['todo', 'publish', 'legend-size-2', '--closes', 'prev-q'])
        self.assertEqual([c.args[0] for c in self.told.call_args_list], ['ITEM-SUFFIX legend-size-2'])
        self.assertEqual(self.calls[2][:2], ['send', 'kid-l'])
        self.assertIn('一覧に出した', self.calls[2][3])
        self.assertEqual(self.calls[2][-2:], ['--re', 'm-1'])

    def test_closes_naming_an_answered_item_is_dropped(self):
        """closes に挙げたチケットがもう閉じていれば、closes を外して新しいチケットとして出す"""
        cr.act(self.row(), {'questions': [{'id': 'prev-q', 'child': 'kid-l', 'status': 'closed'}]}, self.run_ok())
        self.assertEqual(self.calls[1], ['todo', 'publish', 'legend-size'])

    def test_publish_refusal_takes_the_draft_down_and_tells_the_child(self):
        out = cr.act(self.row(), {}, self.run_ok(fail_on=['todo', 'publish']))
        self.assertEqual(out['acted'], 'back')
        self.assertEqual(self.calls[2][:3], ['todo', 'close', 'legend-size'])
        self.assertIn('前の質問', self.calls[3][3])

    def replace_run(self, out_for_reply='待ちから一覧へ戻した'):
        def run(args):
            if '--set-file' in args:  # 差し替えの中身は一時ファイルで渡り、呼んだ後に消える
                with open(args[-1]) as f:
                    got = json.load(f)
                self.assertRegex(got.pop('replaced_at'), r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')  # いつ差し替えたか (答えと、承認の頭の記録が見る)
                self.sets.append(got)
            self.calls.append(args)
            return (0, out_for_reply) if args[:2] == ['todo', 'edit'] and '--field' in args and args[args.index('--field') + 1] == 'reply' else (0, 'ok')
        return run

    def test_same_title_open_item_is_replaced_in_place(self):
        """同じ題で開いているチケットがあれば、新しく足さずにその内容を差し替える"""
        state = {'todo': [{'id': 'item-a', 'child': 'kid-l', 'kind': 'question', 'title': 't', 'why': '前の本文', 'status': 'open'}]}
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't', 'why': '縮尺は右下に置く'}}, f, ensure_ascii=False)
        out = cr.act(self.row(), state, self.replace_run())
        self.assertEqual((out['acted'], out['id'], out['fields']), ('replaced', 'item-a', ['why']))
        self.assertEqual(self.calls[0][:4], ['todo', 'edit', 'item-a', '--set-file'])
        self.assertEqual(self.sets, [{'why': '縮尺は右下に置く', 'draft_fields': ['kind', 'title', 'why']}])
        self.assertFalse(any(c[:2] == ['todo', 'add'] for c in self.calls))
        self.assertIn('差し替えた', self.calls[-1][3])

    def test_replaced_why_keeps_the_decide_line_on_top(self):
        """差し替えた本文にも、一覧に出すときと同じ「■ 決めること」の行が付く。同じ内容なら差し替えない"""
        import coord_common
        head = coord_common.why_with_decide({'kind': 'question', 'decide': 'この PR を入れるか', 'why': '前の本文'})
        state = {'todo': [{'id': 'item-a', 'child': 'kid-l', 'kind': 'question', 'title': 't', 'decide': 'この PR を入れるか', 'why': head, 'status': 'open'}]}
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't', 'decide': 'この PR を入れるか', 'why': '新しい本文'}}, f, ensure_ascii=False)
        out = cr.act(self.row(), state, self.replace_run())
        self.assertEqual((out['acted'], out['fields']), ('replaced', ['why']))
        self.assertEqual(self.sets[0]['why'], head.replace('前の本文', '新しい本文'))
        self.calls.clear()
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't', 'decide': 'この PR を入れるか', 'why': '前の本文'}}, f, ensure_ascii=False)
        self.assertEqual(cr.act(self.row(), state, self.replace_run())['acted'], 'same')

    def test_replaced_why_with_the_line_already_on_top_keeps_only_one(self):
        """下書きの本文の頭にもう「決めること」「やること」の行があれば、差し替えても 2 つにならない"""
        import coord_common
        for kind in ('question', 'action'):
            top = lambda why: coord_common.why_with_decide({'kind': kind, 'decide': 'この図を貼るか', 'why': why})  # noqa: B023,E731
            state = {'todo': [{'id': 'item-a', 'child': 'kid-l', 'kind': kind, 'title': 't', 'decide': 'この図を貼るか', 'why': top('前の本文'), 'status': 'open'}]}
            self.sets.clear()
            with open(self.draft, 'w') as f:
                json.dump({'item': {'kind': kind, 'title': 't', 'decide': 'この図を貼るか', 'why': top('新しい本文')}}, f, ensure_ascii=False)
            self.assertEqual(cr.act(self.row(), state, self.replace_run())['acted'], 'replaced')
            self.assertEqual(self.sets[0]['why'], top('新しい本文'))
            self.assertEqual(self.sets[0]['why'].count('この図を貼るか'), 1)

    def test_same_content_already_replaced_by_the_coordinator_does_nothing(self):
        state = {'todo': [{'id': 'legend-size', 'child': 'kid-l', 'kind': 'question', 'title': 't', 'status': 'open'}]}
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't'}}, f)
        out = cr.act(self.row(), state, self.replace_run())
        self.assertEqual(out['acted'], 'same')
        self.assertEqual([c[:2] for c in self.calls], [['send', 'kid-l']])
        self.assertIn('差し替え済み', self.calls[0][3])

    def test_waiting_item_of_the_same_name_is_replaced_and_brought_back(self):
        state = {'todo_waiting': [{'id': 'legend-size', 'child': 'kid-l', 'title': '前の見出し', 'status': 'open'}]}
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': '縮尺の見出し', 'keep_reason': '別の話: 週の表の注'}}, f, ensure_ascii=False)
        out = cr.act(self.row(), state, self.replace_run())
        self.assertEqual((out['acted'], out['id']), ('replaced', 'legend-size'))
        back = next(c for c in self.calls if c[:2] == ['todo', 'edit'] and c[4] == 'reply')
        self.assertEqual(back[-2:], ['--keep-reason', '別の話: 週の表の注'])
        self.calls.clear()
        out = cr.act(self.row(), state, self.replace_run(out_for_reply='legend-size は待ちのまま'))
        self.assertEqual(out['acted'], 'back')  # 待ちから戻せないときは担当へ理由を返す
        self.assertIn('戻せなかった', self.calls[-1][3])

    def test_flagged_item_comes_back_only_with_a_new_reply(self):
        """本人が返事を差し戻して下げたチケット: 返事を書き直した出し直しなら差し戻しも閉じて戻し、返事が無い・同じなら本文も替えずに担当へ返す"""
        old = {'id': 'legend-size', 'child': 'kid-l', 'title': '前の見出し', 'status': 'open', 'reply': '右に置く', 'waiting_reason': '差し戻し cf-1',
               'flag_wait': {'ids': ['cf-1'], 'reply': '右に置く', 'at': '2015-03-02 05:13:47', 'place': 1}}

        def ask(**item):
            self.calls.clear()
            with open(self.draft, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': '縮尺の見出し', **item}}, f, ensure_ascii=False)
            base = self.replace_run(out_for_reply='まだ戻していない')
            return cr.act(self.row(), {'todo_waiting': [dict(old)]}, lambda a: (self.calls.append(a), (0, '待ちから一覧へ戻した'))[1] if a[:2] == ['chat-flag', 'done'] else base(a))
        self.assertEqual(ask(reply='縮尺は地図の右下に出ます')['acted'], 'replaced')
        self.assertIn(['chat-flag', 'done', 'cf-1'], self.calls)
        for item in ({}, {'reply': '右に置く'}):
            self.assertEqual(ask(**item)['acted'], 'back')
            self.assertEqual([c[0] for c in self.calls], ['send'])
            self.assertIn('違う答えを書いて', self.calls[0][3])

    def test_a_new_name_with_closes_is_a_new_item_and_closes_the_old_one(self):
        """名前を変えて closes に前の id を書いた下書きは、前のチケットの内容を入れ替えず、新しいチケットとして出して前を閉じる (待ちにあっても)"""
        for place in ('todo', 'todo_waiting'):
            self.calls.clear()
            out = cr.act(self.row(), {place: [{'id': 'prev-q', 'child': 'kid-l', 'title': '前の見出し', 'status': 'open'}]}, self.replace_run())
            self.assertEqual((out['acted'], out['id']), ('published', 'legend-size'))
            self.assertEqual([c[:3] for c in self.calls[:2]], [['todo', 'add', '--id'], ['todo', 'publish', 'legend-size']])
            self.assertEqual(self.calls[1][-2:], ['--closes', 'prev-q'])

    def test_closes_reaches_only_the_childs_own_items(self):
        """closes にほかの担当のチケットの id があっても、一覧でも待ちでも閉じず、担当に伝える"""
        for place in ('todo', 'todo_waiting'):
            self.calls.clear()
            cr.act(self.row(), {place: [{'id': 'prev-q', 'child': 'kid-m', 'title': '前の見出し', 'status': 'open'}]}, self.run_ok())
            self.assertEqual(self.calls[1], ['todo', 'publish', 'legend-size'])
            self.assertIn('prev-q はほかの担当のチケットなので閉じていない', self.calls[2][3])

    def test_closing_an_item_with_an_open_question_needs_the_answer(self):
        """返していない本人の質問が付いたチケットを closes で閉じるときも、新しいチケットの返事に答えが無ければ出さない"""
        old = {'id': 'prev-q', 'child': 'kid-l', 'title': '前の見出し', 'status': 'open', 'published_at': '2015-03-02 03:11:27'}
        rows = [{'question_id': 'prev-q', 'choices': [], 'note': '線はどっちに引くの？', 'at': '2015-03-02 05:13:47'}]
        real = cr.read_json
        for reply, acted in ((None, 'back'), ('担当に確認させています', 'back'), ('右に引きます', 'published')):
            self.calls.clear()
            with open(self.draft, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'closes': ['prev-q'], **({'reply': reply} if reply else {})}}, f, ensure_ascii=False)
            with mock.patch.object(cr, 'read_json', lambda p, d=None: rows if str(p).endswith('answers.json') else real(p, d)):
                self.assertEqual(cr.act(self.row(), {'todo_waiting': [dict(old)]}, self.run_ok())['acted'], acted, reply)
            self.assertEqual(any(c[:2] == ['todo', 'add'] for c in self.calls), acted == 'published')

    def test_what_the_coordinator_decided_stays(self):
        """優先・期限・重要さ・何の承認かは、窓口が決めた値を残す。担当の下書きから来た値なら、新しい下書きに合わせる"""
        fields = {'approval': 'design', 'priority': '高', 'due': '2015-03-09', 'important': 'x'}
        for mine, want in ((['kind', 'title'], ['why']), (['kind', 'title', *fields], ['approval', 'due', 'important', 'priority', 'why'])):
            self.sets.clear()
            with open(self.draft, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'why': '新しい本文', **{k: v + 'z' for k, v in fields.items()}}}, f, ensure_ascii=False)
            cr.act(self.row(), {'todo': [{'id': 'legend-size', 'child': 'kid-l', 'kind': 'question', 'title': 't', 'status': 'open', 'draft_fields': mine, **fields}]}, self.replace_run())
            self.assertEqual(sorted(set(self.sets[0]) - {'draft_fields'}), want)

    def test_a_draft_stopped_before_the_list_keeps_its_name_when_asked_again(self):
        """出す前のチェックで閉じた下書き (本人は見ていない) を出し直しても、名前に -2 を付けない。本人が見たチケットなら付ける"""
        shut = {'id': 'legend-size', 'source': 'child_item', 'status': 'closed', 'child': 'kid-l', 'title': '前の見出し', 'from_child': self.draft}
        self.assertEqual(cr.act(self.row(), {'questions': [shut]}, self.run_ok())['id'], 'legend-size')
        self.assertEqual(cr.act(self.row(), {'questions': [{**shut, 'published_at': '2015-03-02 03:11:27'}]}, self.run_ok())['id'], 'legend-size-2')

    def test_every_field_of_the_draft_is_replaced_at_once(self):
        """下書きの欄は、名前を知らない欄も含めて 1 回で置き換え、下書きから消えた欄は外す。窓口が付けた欄と、本人とのやりとりは残す"""
        old = {'id': 'legend-size', 'child': 'kid-l', 'kind': 'question', 'title': 't', 'plan_mark': '前の計画', 'measured': '前の数', 'priority': '高', 'status': 'open',
               'reply': '窓口の返事', 'published_at': '2015-03-02 03:11:27', 'approval': 'design', 'open': [{'kind': 'url', 'url': 'x', 'worktree': '/w/a'}],
               'draft_fields': ['approval', 'kind', 'measured', 'open', 'plan_mark', 'title']}

        def ask(**draft):
            self.calls.clear(), self.sets.clear()
            with open(self.draft, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'open': [{'kind': 'url', 'url': 'x'}], **draft}}, f, ensure_ascii=False)
            return cr.act(self.row(), {'todo': [dict(old)]}, self.replace_run())
        out = ask(plan_mark='今の計画', approval='plan', reply='担当の返事', status='closed', published_at='z')
        self.assertEqual(self.sets, [{'plan_mark': '今の計画', 'approval': 'plan', 'measured': None, 'draft_fields': ['approval', 'kind', 'open', 'plan_mark', 'title']}])
        self.assertEqual(out['fields'], ['plan_mark', 'approval', 'measured'])
        self.assertIn('返事の欄は変えていない', self.calls[-1][3])
        old['draft_fields'].remove('approval')  # 何の承認かを窓口が決めた
        ask(plan_mark='今の計画', approval='plan', measured='前の数')
        self.assertEqual(self.sets, [{'plan_mark': '今の計画', 'draft_fields': ['kind', 'measured', 'open', 'plan_mark', 'title']}])

    def test_a_refused_replacement_changes_nothing(self):
        with open(self.draft, 'w') as f:
            json.dump({'item': {'kind': 'question', 'title': 't', 'why': '新しい本文', 'how': '選ぶ'}}, f, ensure_ascii=False)
        out = cr.act(self.row(), {'todo': [{'id': 'legend-size', 'child': 'kid-l', 'title': 't', 'status': 'open'}]}, self.run_ok(fail_on=['todo', 'edit']))
        self.assertEqual((out['acted'], [c[:2] for c in self.calls]), ('back', [['todo', 'edit'], ['send', 'kid-l']]))
        self.assertIn('チケットは前のまま', self.calls[1][3])

    def test_a_question_is_not_brought_back_with_the_template_reply(self):
        """本人のコメントが質問なら、返事の無い下書きでは差し替えも戻しもせず、担当に答えを書かせる"""
        old = {'id': 'legend-size', 'child': 'kid-l', 'title': 't', 'status': 'open', 'published_at': '2015-03-02 03:11:27', 'reply': '凡例は右下です', 'reply_at': '2015-03-02 04:12:37'}

        def bring_back(note, reply=None, at='2015-03-02 05:13:47'):
            self.calls.clear()
            with open(self.draft, 'w') as f:
                json.dump({'item': {'kind': 'question', 'title': 't', 'why': '新しい本文', **({'reply': reply} if reply else {})}}, f, ensure_ascii=False)
            rows = [{'question_id': 'legend-size', 'choices': [], 'note': note, 'at': at}]
            real = cr.read_json
            with mock.patch.object(cr, 'read_json', lambda p, d=None: rows if str(p).endswith('answers.json') else real(p, d)):
                return cr.act(self.row(), {'todo_waiting': [dict(old)]}, self.replace_run())['acted']
        for reply in (None, '作り直した: t', '作り直しました。', 't', '凡例は右下です'):  # 最後は、質問より前に書いた返事のまま
            self.assertEqual(bring_back('線はどっちに引くの？', reply), 'back', reply)
            self.assertEqual([c[0] for c in self.calls], ['send'])  # 欄は 1 つも書き換えない
            self.assertIn('"reply"', self.calls[0][3])
        self.assertEqual(bring_back('線はどっちに引くの？', '凡例の幅を 2 倍にします'), 'replaced')
        self.assertEqual(bring_back('線が太い。直して'), 'replaced')  # 質問でないコメントは、今までの文で戻す
        self.assertEqual(next(c for c in self.calls if '--field' in c)[6], '作り直した: t')
        self.assertEqual(bring_back('線はどっちに引くの？', at='2015-03-02 03:41:57'), 'replaced')  # もう返事をした質問

    def test_held_child_is_left_to_the_coordinator(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cr, 'HOLDS', os.path.join(d, 'h.json')):
            with open(cr.HOLDS, 'w') as f:
                json.dump({'kid-l': {'reason': '凡例の色を本人が選ぶまで'}}, f, ensure_ascii=False)
            self.assertEqual(cr.act(self.row(), {}, self.run_ok())['acted'], 'held')
            self.assertEqual(self.calls, [])

    def test_back_answers_the_child_and_other_routes_do_nothing(self):
        self.assertEqual(cr.act(self.row('back'), {}, self.run_ok())['acted'], 'back')
        self.assertIn('表の絵が無い', self.calls[0][3])
        self.calls.clear()
        for route in ('deliver', 'coord', 'record'):
            self.assertEqual(cr.act(self.row(route), {}, self.run_ok()), {})
        self.assertEqual(self.calls, [])

    def test_shadow_new_records_what_act_did(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cr, 'SHADOW', os.path.join(d, 's')), mock.patch.object(cr, 'DONE', os.path.join(d, 'd')):
            cr.shadow_new([], {}, CONFIG)
            ev = [{'id': 'ev-1', 'kind': 'notice', 'at': 'x'}, {'id': 'ev-2', 'kind': 'child_flag', 'body': 'x', 'at': 'y'}]
            boom = lambda row: (_ for _ in ()).throw(RuntimeError('x')) if row['ev'] == 'ev-2' else {'acted': 'none'}  # noqa: E731
            cr.shadow_new(ev, {}, CONFIG, act_fn=boom)
            rows = [json.loads(x) for x in open(cr.SHADOW)]
        self.assertEqual([r.get('acted') for r in rows], ['none', 'error'])

if __name__ == '__main__':
    unittest.main()
