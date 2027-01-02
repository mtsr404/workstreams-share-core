"""閉じる・済みにする・待たせる・担当を閉じる操作の確認 (coord_op_guard と、入口の決定論の止め)。
本物のモデルは呼ばず、答えを差し替える。会話の記録は試しの小さなファイルを作る"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402
import coord_decisions  # noqa: E402
import coord_movers  # noqa: E402
import coord_op_guard  # noqa: E402
from fakes import FakeLayers  # noqa: E402

WORDS = '甲の枠|乙の上限'  # 試しの値 (本物は個人のレイヤーの self_limit_wait_words)


class SelfLimitWait(unittest.TestCase):
    def test_event_named_after_the_ai_side_limit_is_refused(self):
        """待つ出来事の名前が AI の側の都合 (レイヤーの語) なら、タスクを先へ送らせない"""
        with FakeLayers(personal={'layer.json': {'self_limit_wait_words': WORDS}}):
            import layers  # noqa: F401
            errs = coord_movers.errors({'kind': 'event', 'name': '甲の枠の戻り'}, {}, {}, '2031-01-02 10:00', 0)
            self.assertTrue(errs and '外の出来事でない' in errs[0])
            errs = coord_movers.errors({'kind': 'person', 'name': '乙の上限が明けるまで'}, {}, {}, '2031-01-02 10:00', 0)
            self.assertTrue(errs)
            self.assertFalse(coord_movers.self_limit('取引先の返事'))

    def test_without_the_layer_value_nothing_is_checked(self):
        with FakeLayers():
            self.assertFalse(coord_movers.self_limit('甲の枠の戻り'))


class PlanLeftOnArchive(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(personal={'layer.json': {'retro_command': '/look-back'}})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        self.state = os.path.join(tmp.name, 'state.json')
        self.config = os.path.join(tmp.name, 'config.json')
        self.write(self.state, {'children': [{'key': 'child-a', 'phase': 'done'}], 'ledger': {}})
        self.write(self.config, {'children': {'child-a': 'sess-a'}})
        open(os.path.join(self.dash, 'retro-child-a.md'), 'w').close()
        self.decisions = [{'id': 'd7-child-a', 'child': 'child-a', 'title': '甲の形', 'choices': ['作る'],
                           'mark': {'kind': 'plan', 'where': 'x.md:1', 'quote': '甲', 'revisit': '2031-01-02 10:00'}},
                          {'id': 'd8-child-a', 'child': 'child-a', 'title': '乙', 'mark': {'kind': 'in', 'where': 'y.py:3', 'quote': '乙'}}]
        self.write(coord_decisions.path_in(self.dash), self.decisions)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'CONFIG', self.config),
                  mock.patch.object(coord, 'DASH', self.dash), mock.patch.object(coord.coord_common, 'DASH', self.dash),
                  mock.patch.object(coord, 'load_config', side_effect=lambda: self.read(self.config)),
                  mock.patch.object(coord, 'archive_open_prs', return_value={})):
            p.start()
            self.addCleanup(p.stop)
        import coord_owner_words
        p = mock.patch.object(coord_owner_words, 'TRACE', os.path.join(tmp.name, 'trace.json'))
        p.start()
        self.addCleanup(p.stop)

    def write(self, path, data):
        with open(path, 'w') as f:
            json.dump(data, f)

    def read(self, path):
        with open(path) as f:
            return json.load(f)

    def call(self, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.child_archive(argparse.Namespace(keys=['child-a'], done=False, note='済んだ', no_retro=None, hand_words_to=None, **kw))
            except SystemExit:
                return 1, out.getvalue()
        return 0, out.getvalue()

    def test_plan_decision_stops_the_archive_even_with_decisions_checked(self):
        """計画に入れただけの決定は、--decisions-checked を付けても担当を閉じさせない"""
        code, out = self.call(decisions_checked='読んで確認した')
        self.assertEqual(code, 1)
        self.assertIn('d7-child-a', out)
        self.assertNotIn('d8-child-a', out)
        self.assertEqual([c['key'] for c in self.read(self.state)['children']], ['child-a'])

    def test_plan_decision_held_by_an_open_task_lets_it_close(self):
        """決定の id を書いた開いたタスクがあれば、決定は残るので閉じてよい"""
        s = self.read(self.state)
        s['ledger'] = {'found': [{'id': 'F-x', 'what': 'd7-child-a の甲を作る', 'mover': {'kind': 'coord'}}]}
        self.write(self.state, s)
        self.assertEqual(coord_decisions.plans_left(self.decisions, {'child-a'}, s), [])
        s['ledger'] = {'found': [{'id': 'F-x', 'what': 'd7-child-ab の甲'}]}  # 似た id は数えない
        self.assertEqual(len(coord_decisions.plans_left(self.decisions, {'child-a'}, s)), 1)

    def test_short_decision_id_in_an_open_task_counts(self):
        """タスクは決定を短い id (d7) で書くことが多い。短い id だけのタスクでも決定は持たれているので閉じてよい。
        d7 と d70・d7-<別の担当> は取り違えない (長い id だけで探して、持たれている決定を「持たれていない」と取り違えていた)"""
        s = self.read(self.state)
        for held in ('本人の決定 d7 の甲を作る', '(d7) の甲', 'd7。甲'):
            s['ledger'] = {'found': [{'id': 'F-x', 'what': held, 'mover': {'kind': 'coord'}}]}
            self.assertEqual(coord_decisions.plans_left(self.decisions, {'child-a'}, s), [], held)
        for other in ('d70 の甲', 'd7x の甲', 'id7 の甲', 'd7-child-ab の甲'):
            s['ledger'] = {'found': [{'id': 'F-x', 'what': other}]}
            self.assertEqual(len(coord_decisions.plans_left(self.decisions, {'child-a'}, s)), 1, other)
        self.write(self.state, {**s, 'ledger': {'found': [{'id': 'F-x', 'what': 'd7 の甲を作る', 'mover': {'kind': 'coord'}}]}})
        code, out = self.call(decisions_checked='読んで確認した')
        self.assertNotIn('d7-child-a', out)


class Entry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.coord_dir = tmp.name
        os.makedirs(os.path.join(tmp.name, 'dashboard'))
        self.transcript = os.path.join(tmp.name, 'talk.jsonl')
        open(self.transcript, 'w').close()
        self.calls = []
        self.models = []
        self.answer = '{"contradiction": false, "where": ""}'
        p = mock.patch.object(coord_op_guard.agent, 'recent_context', return_value=[('text', 'まだ残っている')])
        p.start()
        self.addCleanup(p.stop)
        self.extra = set()  # 食い違いで止める操作 (レイヤーの値 op_guard_stop_ops)。既定は無し
        p = mock.patch.object(coord_op_guard, 'stop_ops', side_effect=lambda: self.extra)
        p.start()
        self.addCleanup(p.stop)

    def ask(self, text, name=None):
        self.calls.append(text)
        self.models.append(name)
        answer = self.answer.pop(0) if isinstance(self.answer, list) else self.answer
        if isinstance(answer, Exception):
            raise answer
        return answer, 0.001

    def log(self):
        with open(os.path.join(self.coord_dir, 'dashboard', coord_op_guard.LOG)) as f:
            return [json.loads(x) for x in f]

    def test_parse_only_closing_and_deferring_ops(self):
        self.assertEqual(coord_op_guard.parse('coord ledger done F-1 --note x')[0][:3], ('ledger', 'done', ['F-1']))
        # 引数を id より先に書いても読む (書くと ledger の操作が判定されずに抜けていた)
        self.assertEqual(coord_op_guard.parse('coord ledger done --note "x y" F-1')[0][:3], ('ledger', 'done', ['F-1']))
        self.assertEqual(coord_op_guard.parse('coord ledger set --revisit "2031-01-02 10:00" F-1')[0][:3], ('ledger', 'set', ['F-1']))
        self.assertEqual(coord_op_guard.parse('coord ledger set F-1 --status 進めている'), [])
        self.assertEqual(coord_op_guard.parse('coord ledger set F-1 --revisit "2031-01-02 10:00"')[0][1], 'set')
        self.assertEqual(coord_op_guard.parse("coord-decision mark d7-a --none 'x'")[0][:2], ('decision', 'mark'))
        self.assertEqual(coord_op_guard.parse('coord todo list'), [])

    def test_without_a_remembered_session_nothing_is_asked(self):
        """控えの無いプロセス (監視・人) の操作は見ない"""
        self.assertIsNone(coord_op_guard.entry('coord', ['ledger', 'done', 'F-1', '--note', 'x'], self.coord_dir, ask=self.ask, session='sess-a'))
        self.assertEqual(self.calls, [])

    def test_without_a_chosen_model_nothing_is_judged(self):
        """判定のモデル (レイヤーの値 op_guard_model) を持ち主が決めるまでは、モデルを呼ばない"""
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        with mock.patch.object(coord_op_guard.agent, 'ask_usage', side_effect=AssertionError('呼ばない')):
            self.assertIsNone(coord_op_guard.entry('coord', ['ledger', 'done', 'F-1', '--note', 'x'], self.coord_dir, session='sess-a'))

    def test_decision_mark_labels_what_was_said_before_the_answer(self):
        """決定の記録では、答えが担当に届く前の発言にラベルを付け、前の案との違いを矛盾にしない決まりを渡す"""
        with open(os.path.join(self.coord_dir, 'dashboard', 'decisions.json'), 'w') as f:
            json.dump([{'id': 'd7-a', 'title': '甲の形', 'choices': ['今のまま'], 'note': '',
                        'answered_at': '2015-03-04 03:17:41', 'relayed_at': '2015-03-04 03:19:47'}], f)

        def utc(local):
            return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.mktime(time.strptime(local, '%Y-%m-%d %H:%M:%S'))))
        said = [('text', '甲を作り替える案', utc('2015-03-04 03:18:43')), ('text', '甲は今のまま', utc('2015-03-04 03:20:53')), ('text', '時刻なし', '')]
        with mock.patch.object(coord_op_guard.agent, 'recent_context', return_value=said):
            coord_op_guard.decide("coord-decision mark d7-a --none 'x'", self.coord_dir, self.transcript, ask=self.ask)
            coord_op_guard.decide('coord ledger done F-1 --note x', self.coord_dir, self.transcript, ask=self.ask)
        mark, other = self.calls
        self.assertIn(f'[text・{coord_op_guard.BEFORE}] 甲を作り替える案', mark)
        self.assertIn('[text] 甲は今のまま', mark)
        self.assertIn('[text] 時刻なし', mark)
        self.assertIn('(03-04 03:17 の答え)', mark)
        self.assertIn(coord_op_guard.DECISION_RULE, mark)
        self.assertIn('[text] 甲を作り替える案', other)
        self.assertNotIn(coord_op_guard.BEFORE, other)

    def test_decision_mark_needs_both_models_to_stop(self):
        """決定の記録は 2 段階のモデルが両方とも当てたときだけ止め、前に断った文は次の判定に渡さない"""
        self.extra = {('decision', 'mark'), ('ledger', 'done')}
        yes, no = '{"contradiction": true, "where": "甲"}', '{"contradiction": false, "where": ""}'
        refused = [('result', f'保存した {coord_op_guard.CLASH}: 前の判定の理由')]
        mark = "coord-decision mark d7-a --none 'x'"
        with mock.patch.object(coord_op_guard, 'model', return_value='m1'), mock.patch.object(coord_op_guard, 'model_2', return_value='m2'), \
                mock.patch.object(coord_op_guard.agent, 'recent_context', return_value=refused):
            self.answer = [yes, no]
            self.assertIsNone(coord_op_guard.decide(mark, self.coord_dir, self.transcript, ask=self.ask))
            self.answer = [yes, yes]
            self.assertIn(coord_op_guard.CLASH, coord_op_guard.decide(mark, self.coord_dir, self.transcript, ask=self.ask))
            self.answer = [yes]  # ほかの操作は 1 段階のまま
            self.assertIn(coord_op_guard.CLASH, coord_op_guard.decide('coord ledger done F-1 --note x', self.coord_dir, self.transcript, ask=self.ask))
        self.assertEqual(self.models, ['m1', 'm2', 'm1', 'm2', 'm1'])
        self.assertIn('[result] 保存した', self.calls[0])
        self.assertNotIn('前の判定の理由', self.calls[0])
        self.assertEqual([r['contradiction'] for r in self.log()], [False, True, True])
        self.assertEqual(self.log()[0]['stage2']['contradiction'], False)

    def write_request(self, words=()):
        """要求 r-1 (依頼 甲を本番に入れる) と、結ばれた本人の言葉"""
        dash = os.path.join(self.coord_dir, 'dashboard')
        with open(os.path.join(dash, 'requests.json'), 'w') as f:
            json.dump({'rows': [{'id': 'r-1', 'what': '甲を本番に入れる', 'state': 'open', 'kind': '依頼', 'tasks': [],
                                 'words': [w['id'] for w in words]}]}, f)
        with open(os.path.join(dash, 'owner-words.jsonl'), 'w') as f:
            for w in words:
                f.write(json.dumps(w, ensure_ascii=False) + '\n')

    def test_other_ops_are_judged_and_only_recorded(self):
        """済みにする要求のほかの操作は、直前の発言と照らして判定し、記録だけ残す (止めない)"""
        self.assertTrue(coord_op_guard.remember(self.coord_dir, 'Sess-A', self.transcript))
        self.assertFalse(coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript))  # 前と同じ記録の場所は書き直さない
        self.answer = '{"contradiction": true, "where": "直前に「まだ残っている」と言っていた"}'
        stop = coord_op_guard.entry('coord', ['ledger', 'done', 'F-1', '--note', 'x'], self.coord_dir, ask=self.ask, session='sess-a')
        self.assertIsNone(stop)
        self.assertIn('まだ残っている', self.calls[0])  # 直前の発言が判定に渡る
        self.assertTrue(self.log()[-1]['contradiction'])
        self.assertFalse(self.log()[-1]['stops'])

    def test_what_the_owner_was_told_in_chat_is_shown_to_the_judge(self):
        """本人へ伝えるタスクを閉じるとき、窓口がチャットで返した文のうち、タスクの文と重なる行を渡す (長い返事の終わりにあっても)"""
        dash = os.path.join(self.coord_dir, 'dashboard')
        task = {'id': 'F-1', 'what': '本人へ伝える: 棚の並びは、小さい箱 2 つ・大きい箱 1 つの順をくり返す', 'needs': '送ったら閉じる', 'added_at': '2030-01-02 03:17'}
        with open(os.path.join(dash, 'state.json'), 'w') as f:
            json.dump({'ledger': {'found': [task]}}, f, ensure_ascii=False)
        line = '棚は、小さい箱 2 つ・大きい箱 1 つの順をくり返します'
        chat = {'events': [['2030-01-01 03:17:41', 'reply', '前に書いた: ' + line], ['2030-01-03 03:17:41', 'owner', line],
                           ['2030-01-03 04:17:41', 'reply', '別の件の長い返事。' * 200 + '\n\n- ' + line + '\n- 床の色は変えていません']],
                'files': {'talk': {'offset': 1, 'pending': ['2030-01-03 05:17:41', 'まだ次の届いていない返事です。' + line, '', []]}}}
        with open(os.path.join(dash, 'chat.json'), 'w') as f:
            json.dump(chat, f, ensure_ascii=False)
        now_s = time.mktime(time.strptime('2030-01-04 03:17:41', '%Y-%m-%d %H:%M:%S'))
        got = [x for x in coord_op_guard.sources(('ledger', 'done', ['F-1'], ''), self.coord_dir, now_s) if 'チャットで本人へ返した文' in x]
        self.assertEqual(sorted(x.split('窓口: ')[1] for x in got), sorted(['- ' + line, 'まだ次の届いていない返事です。' + line]))  # 前の返事・本人の言葉・別の行は渡さない
        with open(os.path.join(dash, 'chat.json'), 'w') as f:
            f.write('壊れた記録')
        self.assertFalse([x for x in coord_op_guard.sources(('ledger', 'done', ['F-1'], ''), self.coord_dir, now_s) if 'チャットで本人へ返した文' in x])

    def write_task_with_two_tickets(self):
        """タスク F-1 に結ばれたチケット shelf-a と、同じ語 (本棚の配置) を含む別のチケット floor-b。どちらにも本人の答えがある"""
        dash = os.path.join(self.coord_dir, 'dashboard')
        state = {'ledger': {'found': [{'id': 'F-1', 'what': '本棚の配置を直す', 'from': '一覧のチケット shelf-a'}]},
                 'todo': [{'id': 'shelf-a-0102', 'title': '本棚の配置', 'task': 'F-1'}, {'id': 'floor-b', 'title': '床と本棚の配置', 'task': 'F-2'}]}
        words = [('w-1', 'shelf-a-0102', '03:17:41', '本棚の配置はこれだと狭い'), ('w-2', 'shelf-a-0103', '05:17:41', '本棚の配置はこの形で進める'),
                 ('w-3', 'floor-b', '06:17:41', '本棚の配置の名札を隠す'), ('w-4', None, '04:17:41', '本棚の配置を見たい')]
        with open(os.path.join(dash, 'state.json'), 'w') as f:
            json.dump(state, f, ensure_ascii=False)
        with open(os.path.join(dash, 'answers.json'), 'w') as f:
            json.dump([{'at': '2030-01-02 03:17:41', 'question_id': 'floor-b', 'choices': ['白い床'], 'note': ''}], f, ensure_ascii=False)
        with open(os.path.join(dash, 'owner-words.jsonl'), 'w') as f:
            for i, item, at, text in words:
                f.write(json.dumps({'id': i, 'at': f'2030-01-02 {at}', 'text': text, **({'item': item} if item else {})}, ensure_ascii=False) + '\n')
        return time.mktime(time.strptime('2030-01-02 08:17:41', '%Y-%m-%d %H:%M:%S'))

    def test_answers_to_another_ticket_are_not_given_as_answers_to_this_task(self):
        """同じ語を含む別のチケットへの本人の答えは渡さない。結ばれたチケット (名前の末尾だけが変わった作り直しも) の答えは、古い順に並べて最後の物にラベルを付ける"""
        got = coord_op_guard.sources(('ledger', 'done', ['F-1'], ''), self.coord_dir, self.write_task_with_two_tickets())
        text = '\n'.join(got)
        self.assertNotIn('名札を隠す', text)
        self.assertIn('本棚の配置を見たい', text)  # チケットに付かない言葉 (チャット) は、今までどおり渡す
        mine = [x for x in got if x.startswith('この対象のチケットへの本人の答え')]
        self.assertEqual([('狭い' in x, coord_op_guard.LATEST in x) for x in mine], [(True, False), (False, True)])

    def test_the_answer_named_in_the_command_is_looked_up(self):
        """操作の文が番号か時刻で指す本人の答えは、内容を引いて渡す。まだ来ていない時刻の答えは渡さない"""
        now_s = self.write_task_with_two_tickets()
        for note, want in (('答え 0 のとおり', '白い床'), ('01/02 06:17 の答えのとおり', '名札を隠す')):
            got = coord_op_guard.sources(('ledger', 'done', ['F-1'], ''), self.coord_dir, now_s, f"coord ledger done F-1 --note '{note}'")
            self.assertTrue([x for x in got if x.startswith('操作の文が指す本人の答え') and want in x], note)
        got = coord_op_guard.sources(('ledger', 'done', ['F-1'], ''), self.coord_dir, now_s - 3 * 3600, "coord ledger done F-1 --note '01/02 06:17 の答えのとおり'")
        self.assertNotIn('名札を隠す', '\n'.join(got))

    def test_done_shows_the_answer_the_evidence_points_to_by_time(self):
        """済みにする根拠が時刻だけで本人の答えを指していても、その答えを引いて、最後の答えとして渡す"""
        self.write_request([{'id': 'w-1', 'at': '2030-02-17 03:17:41', 'text': '甲は本番でも見たい'}])
        with open(os.path.join(self.coord_dir, 'dashboard', 'owner-words.jsonl'), 'a') as f:
            f.write(json.dumps({'id': 'w-9', 'at': '2030-02-17 05:17:41', 'item': 'shelf-a', 'text': '赤い棚を左に寄せる'}, ensure_ascii=False) + '\n')
        now_s = time.mktime(time.strptime('2030-02-18 03:17:41', '%Y-%m-%d %H:%M:%S'))
        text = coord_op_guard.done_prompt(coord_op_guard.done_material(self.coord_dir, 'r-1', '2/17 05:17 に本人が決めた', now_s))
        self.assertIn(f'({coord_op_guard.LATEST}) 本人: 赤い棚を左に寄せる', text)

    def test_the_line_for_chat_matches_is_worked_out_once_however_long_the_chat_is(self):
        """重なりの線は返事の行の数によらず 1 回だけ出す (行ごとに出し直すと、返事が増えるほど閉じる操作が 2 乗で遅くなる)。返事が 1 つも無くても落ちない"""
        dash = os.path.join(self.coord_dir, 'dashboard')
        line = '棚は、小さい箱 2 つ・大きい箱 1 つの順をくり返します'
        for replies in ([], ['床の色は変えていません\n' * 300 + line]):
            with open(os.path.join(dash, 'chat.json'), 'w') as f:
                json.dump({'events': [['2030-01-03 04:17:41', 'reply', x] for x in replies]}, f, ensure_ascii=False)
            with mock.patch.object(coord_op_guard, 'max', create=True, side_effect=max) as counted:
                got = coord_op_guard.told_in_chat(dash, '小さい箱 2 つ・大きい箱 1 つの順', '2030-01-01', '2030-01-04')
            self.assertEqual(got, [f'01-03 04:17 窓口: {line}'] if replies else [])
            self.assertLessEqual(counted.call_count, 2)

    def test_a_task_that_is_not_in_the_ledger_does_not_read_the_chat(self):
        """記録に無い id は、タスクの文も足した日も無い。全部の返事と比べずに返す"""
        with mock.patch('coord_chat.replies') as read:
            self.assertEqual(coord_op_guard.told_in_chat(os.path.join(self.coord_dir, 'dashboard'), '', None, '2030-01-04'), [])
        read.assert_not_called()

    def test_ops_named_in_the_layer_are_stopped_on_a_clash(self):
        """レイヤーの値 op_guard_stop_ops に書いた操作は、食い違うと判定したら止め、食い違いと通し方の 1 行を返す"""
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.extra = {('ledger', 'done')}
        self.answer = '{"contradiction": true, "where": "直前に「まだ残っている」と言っていた"}'
        stop = coord_op_guard.entry('coord', ['ledger', 'done', 'F-1', '--note', 'x'], self.coord_dir, ask=self.ask, session='sess-a')
        self.assertIn('まだ残っている', stop)
        self.assertIn(coord_op_guard.PASS_LINE, stop)
        row = self.log()[-1]
        self.assertTrue(row['stops'] and row['contradiction'])
        self.assertEqual(row['cmd'], coord_op_guard.command_mark('coord ' + ' '.join(['ledger', 'done', 'F-1', '--note', 'x'])))
        self.assertIn('ms', row)
        # 食い違わなければ通す。名前の無い操作 (ledger hand) は食い違っても記録だけ
        self.answer = '{"contradiction": false, "where": ""}'
        self.assertIsNone(coord_op_guard.entry('coord', ['ledger', 'done', 'F-1', '--note', 'y'], self.coord_dir, ask=self.ask, session='sess-a'))
        self.answer = '{"contradiction": true, "where": "z"}'
        self.assertIsNone(coord_op_guard.entry('coord', ['ledger', 'hand', 'F-1', '--to', 'w'], self.coord_dir, ask=self.ask, session='sess-a'))
        self.assertFalse(self.log()[-1]['stops'])

    def test_every_stop_is_counted_for_the_trial(self):
        """止めた回と通した回を、効果検証の名前で残す。止める操作でない物 (記録だけ) と、判定を呼べなかった回の止めは数えない"""
        import coord_trials
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.write_request([{'id': 'w-1', 'at': '2030-01-02 03:17:41', 'text': '甲は本番でも見たい'}])
        self.extra = {('ledger', 'done')}
        with mock.patch.object(coord_trials, 'record_judge') as rec, FakeLayers(personal={'layer.json': {'op_guard_model': '軽い'}}):
            def run(answer, *argv):
                self.answer = answer
                coord_op_guard.entry('coord', list(argv), self.coord_dir, ask=self.ask, session='sess-a')
            run('{"contradiction": true, "where": "まだ"}', 'ledger', 'done', 'F-1', '--note', 'x')
            run('{"contradiction": false, "where": ""}', 'ledger', 'done', 'F-1', '--note', 'y')
            run('{"contradiction": true, "where": "z"}', 'ledger', 'hand', 'F-1', '--to', 'w')
            run('{"not_done": true, "which": "A", "where": "本番"}', 'request', 'done', 'r-1', '--evidence', '#12')
            run(ValueError('x'), 'request', 'done', 'r-1', '--evidence', '#12')
            self.assertEqual([c.args[:2] for c in rec.call_args_list],
                             [('op_guard_close_stops', True), ('op_guard_close_stops', False), ('coord-op-guard', True), ('coord-op-guard', False)])
            self.assertIn('まだ', rec.call_args_list[0].args[3])
            rec.side_effect = OSError('書けない')  # 記録が書けなくても、止める結果は変えない
            self.answer = '{"contradiction": true, "where": "まだ"}'
            self.assertIn('まだ', coord_op_guard.entry('coord', ['ledger', 'done', 'F-1', '--note', 'x'], self.coord_dir, ask=self.ask, session='sess-a'))

    def test_done_is_stopped_only_when_both_stages_say_not_done(self):
        """要求を済みにする操作は、1 段階目が止めると答えたときだけ 2 段階目が読み、両方が止めると答えたら止める"""
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.write_request([{'id': 'w-1', 'at': '2030-01-02 03:17:41', 'text': '甲は本番でも見たい'},
                            {'id': 'w-2', 'at': '2030-01-04 03:17:41', 'text': '後で言った乙'}])
        argv = ['request', 'done', 'r-1', '--evidence', '#12 が 検証のブランチ に入った']
        now_s = time.mktime(time.strptime('2030-01-03 03:17:41', '%Y-%m-%d %H:%M:%S'))
        with FakeLayers(personal={'layer.json': {'op_guard_model': '軽い', 'op_guard_model_2': '強い'}}):
            # 1 段階目が通す: 2 段階目を呼ばない
            self.answer = ['{"not_done": false, "which": ""}']
            self.assertIsNone(coord_op_guard.decide(' '.join(['coord'] + argv[:4]) + " '#12 が 検証のブランチ に入った'",
                                                    self.coord_dir, self.transcript, ask=self.ask, now_s=now_s))
            self.assertEqual(self.models, ['軽い'])
            self.assertIn('甲は本番でも見たい', self.calls[0])
            self.assertNotIn('後で言った乙', self.calls[0])  # 済みにする時点より後の言葉は渡さない
            self.assertIn('#12 が 検証のブランチ に入った', self.calls[0])
            # 1 段階目が止め、2 段階目が通す: 通す
            self.answer = ['{"not_done": true, "which": "A"}', '{"not_done": false, "which": ""}']
            self.assertIsNone(coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a'))
            self.assertEqual(self.models[-2:], ['軽い', '強い'])
            self.assertFalse(self.log()[-1]['not_done'])
            self.assertNotIn('evidence', self.log()[-1])  # 通した回の根拠は requests.json の閉じに残るので、ここには書かない
            # 両方が止める: 止めて、型と場所を返す
            self.answer = ['{"not_done": true, "which": "A"}', '{"not_done": true, "which": "A", "where": "依頼の「本番」に根拠が 検証のブランチ だけ"}']
            stop = coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a')
            self.assertIn('本番', stop)
            self.assertIn(coord_op_guard.DONE_TYPES['A'], stop)
            self.assertIn('部分ごと', stop)
            got = self.log()[-1]
            self.assertTrue(got['not_done'] and got['stops'] and got['stage2']['not_done'])
            self.assertEqual(got['evidence'], '#12 が 検証のブランチ に入った')  # 止めた回の根拠は、ほかのどこにも残らないので、測りのためにここへ残す

    def test_done_types_named_in_the_layer_are_only_recorded(self):
        """レイヤーの値 op_guard_log_only_types に書いた型は、両方の段階が当てても止めず、記録に当たりと下げた印を残す。
        どの回にも根拠の指紋 (ev) を残し、根拠を書き直さずに流し直した回を数えられるようにする"""
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.write_request([{'id': 'w-1', 'at': '2030-01-02 03:17:41', 'text': '甲は本番でも見たい'}])
        argv = ['request', 'done', 'r-1', '--evidence', '#12 が  検証のブランチ に入った']
        layer = {'op_guard_model': '軽い', 'op_guard_model_2': '強い', 'op_guard_log_only_types': ['c']}
        with FakeLayers(personal={'layer.json': layer}):
            self.answer = ['{"not_done": true, "which": "C"}', '{"not_done": true, "which": "C", "where": "「まだ」"}']
            self.assertIsNone(coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a'))
            got = self.log()[-1]
            self.assertTrue(got['not_done'] and got['log_only'])
            self.assertFalse(got['stops'])
            self.assertEqual(got['ev'], coord_op_guard.text_mark('#12 が 検証のブランチ に入った'))  # 空白の違いは同じ根拠
            # 下げていない型は止める
            self.answer = ['{"not_done": true, "which": "A"}', '{"not_done": true, "which": "A", "where": "本番"}']
            self.assertIn('本番', coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a') or '')
            self.assertNotIn('log_only', self.log()[-1])

    def test_done_with_the_evidence_written_first_is_still_judged(self):
        """引数を id より先に書いても、--evidence を id と読まずに判定する (読み違えると判定が崩れて通っていた)"""
        self.assertEqual(coord_op_guard.parse("coord request done --evidence '#12 が 検証のブランチ に入った' r-1")[0][:3],
                         ('request', 'done', ['r-1']))
        self.assertEqual(coord_op_guard.parse('coord request done --evidence=x r-1 && echo ok')[0][2], ['r-1'])
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.write_request([{'id': 'w-1', 'at': '2030-01-02 03:17:41', 'text': '甲は本番でも見たい'}])
        with FakeLayers(personal={'layer.json': {'op_guard_model': '軽い', 'op_guard_model_2': '強い'}}):
            self.answer = ['{"not_done": true, "which": "A"}', '{"not_done": true, "which": "A", "where": "本番"}']
            stop = coord_op_guard.entry('coord', ['request', 'done', '--evidence', '#12 が 検証のブランチ に入った', 'r-1'],
                                        self.coord_dir, ask=self.ask, session='sess-a')
            self.assertIn('本番', stop or '')
            self.assertEqual(self.log()[-1]['ids'], ['r-1'])

    def test_done_of_an_unknown_request_passes(self):
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.write_request()
        self.assertIsNone(coord_op_guard.entry('coord', ['request', 'done', 'r-9', '--evidence', 'x'], self.coord_dir, ask=self.ask, session='sess-a'))
        self.assertIn('error', self.log()[-1])
        self.assertEqual(self.calls, [])

    def test_no_contradiction_and_failures_let_it_pass(self):
        coord_op_guard.remember(self.coord_dir, 'sess-a', self.transcript)
        self.write_request()
        argv = ['request', 'done', 'r-1', '--evidence', 'x']
        self.answer = '{"not_done": false, "which": ""}'
        self.assertIsNone(coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a'))
        self.answer = RuntimeError('呼べない')
        self.assertIsNone(coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a'))
        self.assertIn('error', self.log()[-1])
        self.answer = 'JSON でない答え'
        self.assertIsNone(coord_op_guard.entry('coord', argv, self.coord_dir, ask=self.ask, session='sess-a'))



class StopOps(unittest.TestCase):
    def test_two_words_from_the_layer_without_request_done(self):
        """レイヤーの値 op_guard_stop_ops の 2 語の並びだけを取り、済みにする操作 (いつも止める) と崩れた語は外す"""
        import layers
        with mock.patch.object(layers, 'value', return_value=['ledger done', 'decision mark', 'request done', 'x']):
            self.assertEqual(coord_op_guard.stop_ops(), {('ledger', 'done'), ('decision', 'mark')})
        with mock.patch.object(layers, 'value', return_value=None):
            self.assertEqual(coord_op_guard.stop_ops(), set())


if __name__ == '__main__':
    unittest.main()
