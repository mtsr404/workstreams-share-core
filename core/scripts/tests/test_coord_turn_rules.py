"""coord_roles・coord_turn_rules (エージェントのフックが呼ぶ、窓口の決まりの機械の確認) のうち、どのアダプターにも頼らない部分のテスト。
会話の記録の形・実行環境のコマンドに頼る部分は、エージェント・実行環境のレイヤーのテストにある。
流し方: 組み立てたフォルダの根で python3 -m unittest discover -s scripts/tests -p 'test_coord_turn_rules.py'"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, HERE)
import coord_roles  # noqa: E402
import coord_turn_rules as rules  # noqa: E402
from fakes import FakeLayers  # noqa: E402

T0 = 1_447_000_000.0


def write(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)


class Roles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.coord = os.path.join(self.dir, 'coord')
        os.makedirs(self.coord)
        write(os.path.join(self.coord, 'config.json'), {'children': {'child-b': 'sess-b', 'aud': 'sess-aud'}, 'auditor': 'aud'})
        self.reg = os.path.join(self.dir, 'run_a.json')
        write(self.reg, {'coordinator_session': 'sess-front', 'coord_dir': self.coord, 'coordinator_worktree': os.path.join(self.dir, 'wt')})

    def test_coordinator(self):
        self.assertEqual(coord_roles.coord_dir_of('sess-front', [self.reg]), self.coord)
        self.assertTrue(coord_roles.is_coordinator('sess-front', [self.reg]))
        for sid in ('sess-b', None, ''):
            self.assertIsNone(coord_roles.coord_dir_of(sid, [self.reg]), sid)

    def test_broken_registry_is_skipped(self):
        bad = os.path.join(self.dir, 'run_bad.json')
        with open(bad, 'w') as f:
            f.write('{')
        self.assertEqual(coord_roles.coord_dir_of('sess-front', [bad, self.reg]), self.coord)

    def test_coordinator_by_worktree_without_session(self):
        os.makedirs(os.path.join(self.dir, 'wt', 'sub'))
        self.assertEqual(coord_roles.coord_dir_for(None, os.path.join(self.dir, 'wt', 'sub'), [self.reg]), self.coord)
        self.assertIsNone(coord_roles.coord_dir_for('sess-b', '/', [self.reg]))

    def test_child_and_auditor(self):
        self.assertEqual(coord_roles.child_of('sess-b', [self.reg]), (self.coord, 'child-b'))
        self.assertIsNone(coord_roles.child_of('sess-aud', [self.reg]))  # 監査役は担当の決まりで止めない
        self.assertEqual(coord_roles.auditor_of('sess-aud', [self.reg]), (self.coord, 'aud'))
        self.assertIsNone(coord_roles.auditor_of('sess-b', [self.reg]))
        self.assertTrue(coord_roles.in_coord('sess-b', [self.reg]))
        self.assertTrue(coord_roles.in_coord('sess-front', [self.reg]))
        self.assertFalse(coord_roles.in_coord('other', [self.reg]))

    def test_in_coordination(self):
        os.makedirs(os.path.join(self.dir, 'wt'))
        self.assertTrue(coord_roles.in_coordination('x', os.path.join(self.dir, 'wt'), [self.reg]))
        self.assertTrue(coord_roles.in_coordination('sess-b', '/', [self.reg]))
        self.assertFalse(coord_roles.in_coordination('other', '/', [self.reg]))

    def test_coordinator_worktrees_include_absorbed_coordinators(self):
        coord = os.path.join(self.dir, 'front-a', '.scratch', 'k', 'coord')
        os.makedirs(coord)
        absorbed = os.path.join(self.dir, 'front-b', '.scratch', 'y', 'coord')  # 吸収した窓口のフォルダは作らない (パスだけを渡す)
        write(os.path.join(coord, 'config.json'), {'children': {'child-b': 'x'}, 'archived_coords': [absorbed]})
        reg = os.path.join(self.dir, 'reg-b.json')
        write(reg, {'coord_dir': coord, 'coordinator_worktree': os.path.join(self.dir, 'front-a')})
        self.assertEqual(sorted(coord_roles.coordinator_worktrees([reg])), ['front-a', 'front-b'])
        self.assertEqual(coord_roles.coordinator_children([reg]), {'child-b': coord})


class AfterCompact(unittest.TestCase):
    def test_tells_resume_and_carries_rules(self):
        out = rules.context_after_compact('/coord', 'R の全文')
        self.assertIn('/coord で ./coord.py resume', out)
        self.assertTrue(out.endswith('R の全文'))
        self.assertIn(rules.rules_full_path(), out)
        self.assertIn('全文を読む', out)  # 要点だけを戻し、全文を読むよう案内する
        self.assertNotEqual(rules.rules_path(), rules.rules_full_path())

    def test_outdated_copy(self):
        self.assertIn('update-coord.sh /coord', rules.context_after_compact('/coord', 'r', outdated=True))

    def test_full_rules_list_layer_rules(self):
        # 持ち主・製品の決まりはレイヤーの rules にあるので、全文のフォルダにレイヤーの coordinator-rules.md も並べる
        with tempfile.TemporaryDirectory() as d:
            for kind in ('project', 'personal', 'machine'):
                os.makedirs(os.path.join(d, 'layers', kind, 'rules'))
            for kind in ('project', 'personal'):
                open(os.path.join(d, 'layers', kind, 'rules', 'coordinator-rules.md'), 'w').close()
            with open(os.path.join(d, 'layers', 'machine', 'rules', 'coordinator-rules-core.md'), 'w') as fh:
                fh.write('machine の要約')
            with mock.patch.object(rules.layers, 'skill_dir', return_value=d):
                full = rules.rules_full_path()
                self.assertEqual(full.split('、'), [os.path.join(d, 'references', 'coordinator-rules.md'),
                                                   os.path.join(d, 'layers', 'project', 'rules', 'coordinator-rules.md'),
                                                   os.path.join(d, 'layers', 'personal', 'rules', 'coordinator-rules.md')])
                self.assertIn(full, rules.context_after_compact('/coord', 'r'))
                self.assertIn('machine の要約', rules.layer_rules())  # 実行環境・エージェント以外の種類 (PC) の要点も戻す
        self.assertNotIn('update-coord', rules.context_after_compact('/coord', 'r'))
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'coord.py'), 'w') as f:
                f.write('v1')
            self.assertTrue(rules.coord_is_outdated(d))
            with open(os.path.join(d, 'coord.py'), 'w') as f:
                f.write("y = 'publish'")
            self.assertFalse(rules.coord_is_outdated(d))

    def test_stays_within_the_limit(self):
        self.assertEqual(len(rules.context_after_compact('/coord', 'あ' * 20000, outdated=True)), rules.MAX_CHARS)
        self.assertEqual(len(rules.context_after_compact('/coord', 'あ' * 20000, limit=3000)), 3000)

    def test_real_rules_fit_without_cutting(self):
        with open(rules.rules_path(), encoding='utf-8') as f:
            text = f.read()
        self.assertTrue(rules.context_after_compact('/coord', text, outdated=True).endswith(text))

    def test_brief_comes_first_after_clear(self):
        text = rules.context_after_clear('/c', '# 要約 v2\n' + 'い' * 9000, 'きまり' * 3000)
        self.assertTrue(text.startswith('【窓口を始め直した】'))
        self.assertIn('coord.py queue', text)
        self.assertIn('# 要約 v2', text)
        self.assertLessEqual(len(text), rules.MAX_CHARS)

    def test_domain_sections_come_back(self):
        with tempfile.TemporaryDirectory() as d:
            doc = os.path.join(d, 'terms.md')
            with open(doc, 'w') as f:
                f.write('# 用語\n## 2. 似た語\n棚 P は倉庫 Q の段階\n### 細目\n奥\n## 3. 続き\n関係ない段階\n')
            write(os.path.join(d, 'config.json'), {'domain_docs': [{'path': doc, 'heading': '## 2. 似た語'}]})
            excerpt, paths = rules.domain_excerpt(d)
            self.assertIn('倉庫 Q の段階', excerpt)
            self.assertIn('奥', excerpt)
            self.assertNotIn('関係ない段階', excerpt)
            out = rules.context_after_compact(d, 'RULES', domain=(excerpt, paths))
            self.assertIn('製品の言葉の抜き書き', out)
            self.assertLessEqual(len(out), rules.MAX_CHARS)
        self.assertNotIn('製品の言葉', rules.context_after_compact('/x', 'RULES'))

    def test_session_start_by_source(self):
        with tempfile.TemporaryDirectory() as d:
            coord = os.path.join(d, 'coord')
            os.makedirs(os.path.join(coord, 'dashboard'))
            reg = os.path.join(d, 'run_a.json')
            write(reg, {'coordinator_session': 'sess-front', 'coord_dir': coord})
            self.assertIsNone(rules.session_start_context('other', 'summarized', paths=[reg]))
            self.assertTrue(rules.session_start_context('sess-front', 'summarized', paths=[reg]).startswith('【窓口の決まりを戻した】'))
            self.assertIsNone(rules.session_start_context('sess-front', 'started', paths=[reg]))  # 要約が無い started は新しい会話
            with open(os.path.join(coord, 'dashboard', 'brief.md'), 'w') as f:
                f.write('# 要約 v1')
            self.assertTrue(rules.session_start_context('sess-front', 'cleared', paths=[reg]).startswith('【窓口を始め直した】'))
            self.assertTrue(rules.session_start_context('sess-front', 'started', paths=[reg]).startswith('【窓口を始め直した】'))
            later = time.time() + rules.BRIEF_FRESH_S + 60
            self.assertIsNone(rules.session_start_context('sess-front', 'started', now=later, paths=[reg]))

    def test_child_context_adds_the_project_lines(self):
        # 要約で抜けやすいプロジェクトの今の手順 (値 child_compact_lines) を、担当の要約の後の案内に足す
        with tempfile.TemporaryDirectory() as d, FakeLayers(project={'values.d/hooks.json': {'child_compact_lines': ['棚へ入れるのは ./bin/shelf-put <番号>']}}):
            coord = os.path.join(d, 'coord')
            os.makedirs(os.path.join(coord, 'dashboard'))
            write(os.path.join(coord, 'config.json'), {'title': '倉庫', 'children': {'kid': 'sess-kid'}})
            reg = os.path.join(d, 'run_a.json')
            write(reg, {'coordinator_session': 'sess-front', 'coord_dir': coord})
            out = rules.session_start_context('sess-kid', 'summarized', paths=[reg])
            self.assertIn('kid', out)
            self.assertIn('棚へ入れるのは ./bin/shelf-put <番号>', out)
            # 要約の後にスクリプトを名前だけで呼んで command not found になる往復があった。絶対パスで戻す
            # coord-ci-watch も名前だけで呼んで command not found になる往復があった
            for name in ('coord-report', 'coord-checkpoint', 'coord-decision', 'coord-ci-watch'):
                self.assertIn(os.path.join('scripts', name), out.split('スクリプトは絶対パスで呼ぶ (PATH に無い): ')[1])

    def test_child_context_keeps_the_lines_of_every_layer(self):
        # 後の層が勝つ読み方だと、個人の層の行がプロジェクトの層の行を消していた。全部の層の行を層の順に足す
        with tempfile.TemporaryDirectory() as d, FakeLayers(project={'values.d/hooks.json': {'child_compact_lines': ['棚へ入れるのは ./bin/shelf-put <番号>']}},
                                                            personal={'values.d/hooks.json': {'child_compact_lines': ['前置きは短く書く']}}):
            coord = os.path.join(d, 'coord')
            os.makedirs(os.path.join(coord, 'dashboard'))
            write(os.path.join(coord, 'config.json'), {'title': '倉庫', 'children': {'kid': 'sess-kid'}})
            reg = os.path.join(d, 'run_a.json')
            write(reg, {'coordinator_session': 'sess-front', 'coord_dir': coord})
            out = rules.session_start_context('sess-kid', 'summarized', paths=[reg])
            self.assertLess(out.index('棚へ入れるのは'), out.index('前置きは短く書く'))

    def test_session_start_kind_comes_from_the_agent(self):
        """エージェントの起点の名前から一般の種類への読み替えは、エージェントのアダプターの session_start_kind が持つ"""
        import agent
        with FakeLayers():
            self.assertEqual(agent.session_start_kind('summarized'), 'summarized')  # アダプターが無ければそのまま
        with FakeLayers(agent={'impl': "def session_start_kind(source):\n    return {'zip': 'summarized'}.get(source, source)\n"}):
            self.assertEqual(agent.session_start_kind('zip'), 'summarized')
            self.assertEqual(agent.session_start_kind('other'), 'other')


class Ack(unittest.TestCase):
    def test_finds_numbers(self):
        text = '表を見て\n[受け取りの番号 ev-900021 / /tmp/front box]\n次の行 [受け取りの番号 ev-900022 / /y]'
        self.assertEqual(rules.acks_in(text), [('ev-900021', '/tmp/front box'), ('ev-900022', '/y')])
        self.assertEqual(rules.acks_in('番号を書いていない行'), [])

    def test_first_time_is_silent_second_time_warns(self):
        seen = set()

        def fake(ev_id, coord_dir, child):
            first = ev_id not in seen
            seen.add(ev_id)
            return first
        prompt = 'x [受け取りの番号 ev-900047 / /c]'
        self.assertIsNone(rules.ack_context(prompt, 'sid', fake))
        self.assertIn('2 度届いた', rules.ack_context(prompt, 'sid', fake))

    def test_cancelled_tells_not_to_act(self):
        text = rules.ack_context('x [受け取りの番号 ev-900047 / /c]', 'sid', lambda *a: 'cancelled')
        self.assertIn('取り消した', text)
        self.assertNotIn('2 度届いた', text)

    def test_unknown_coord_dir_and_errors_do_not_warn(self):
        self.assertIsNone(rules.ack_context('x [受け取りの番号 ev-900047 / /no/such]', 'sid'))

        def broken(*a):
            raise RuntimeError('読めない')
        self.assertIsNone(rules.ack_context('x [受け取りの番号 ev-900047 / /c]', 'sid', broken))


class LiveQueue(unittest.TestCase):
    """監視の書いた列 (coord-queue.json) の頭の 1 件を、窓口の止まり際に差し戻しの理由として出す"""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.dash = os.path.join(self.dir, 'dashboard')
        os.makedirs(self.dash)
        write(os.path.join(self.dir, 'config.json'), {'coord_queue': 'live'})

    def put(self, name, obj):
        write(os.path.join(self.dash, name), obj)

    def queue(self, rows, at=T0):
        self.put('coord-queue.json', {'at': at, 'rows': rows})

    def ask(self, i, age=25):
        return {'kind': 'ask', 'id': i, 'child': 'child-c', 'age_min': age, 'title': f'担当の質問 {i}', 'how': f'child-asks done {i}'}

    def test_hands_head_and_owner_talk_first(self):
        self.put('answers.json', [{'question_id': 'item-d', 'at': '2015-04-29 10:00:01'}])
        self.queue([{'kind': 'answer', 'id': 'item-d', 'age_min': 2, 'title': '本人の答え item-d', 'how': 'relay'}, self.ask('ask-a')])
        reason = rules.coordinator_stop(self.dir, T0 + 10)
        self.assertIn('本人の答え item-d', reason)
        self.assertIn('本人の話は列より先', reason)
        self.assertIn('ほかに 1 件', reason)

    def test_done_after_write_is_skipped(self):
        self.queue([self.ask('ask-a'), self.ask('ask-b', 7)])
        self.put('child-asks.json', {'ask-a': {'via': 'done'}})
        self.assertIn('ask-b', rules.coordinator_stop(self.dir, T0 + 10))
        self.put('child-asks.json', {'ask-a': {'via': 'done'}, 'ask-b': {'via': 'listed'}})
        self.assertIsNone(rules.coordinator_stop(self.dir, T0 + 10))

    def test_processed_answer_and_published_draft_are_skipped(self):
        self.put('answers.json', [{'question_id': 'item-d', 'processed_at': '2015-04-29 10:00:02'}])
        self.put('state.json', {'todo_drafts': []})
        self.queue([{'kind': 'answer', 'id': 'item-d', 'age_min': 2, 'title': 'x', 'how': 'y'},
                    {'kind': 'draft', 'id': 'draft-a', 'age_min': 25, 'title': 'x', 'how': 'y'}])
        self.assertIsNone(rules.coordinator_stop(self.dir, T0 + 10))

    def test_stale_queue_and_off_config_do_nothing(self):
        self.queue([self.ask('ask-a')])
        self.assertIsNone(rules.coordinator_stop(self.dir, T0 + 600))  # 監視が止まっている
        write(os.path.join(self.dir, 'config.json'), {})  # 列を渡す設定が無い
        self.assertIsNone(rules.coordinator_stop(self.dir, T0 + 10))

    def test_same_head_stops_twice_then_lets_go(self):
        self.queue([self.ask('ask-a')])
        self.assertIsNotNone(rules.coordinator_stop(self.dir, T0 + 10))
        self.assertIsNotNone(rules.coordinator_stop(self.dir, T0 + 20))
        self.assertIsNone(rules.coordinator_stop(self.dir, T0 + 30))
        self.queue([self.ask('ask-b')], at=T0 + 30)
        self.assertIsNotNone(rules.coordinator_stop(self.dir, T0 + 40))


class EventsFlow(unittest.TestCase):
    """前の版との互換: config の flow が events (受付の記録を正本にした前の版の窓口) でも、今の窓口のスクリプトには作業列が無いので止めない。
    flow が legacy (既定) でも止めない"""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        os.makedirs(os.path.join(self.dir, 'dashboard'))
        for f in ('coord_events.py', 'layers.py', 'runtime.py', 'agent.py', 'codehost.py', 'machine.py'):
            if os.path.exists(os.path.join(TEMPLATE, f)):
                shutil.copy(os.path.join(TEMPLATE, f), self.dir)
        self.flow('events')
        sys.modules.pop('coord_events', None)
        sys.path.insert(0, self.dir)
        import coord_events
        self.ev = coord_events
        self.path = os.path.join(self.dir, 'dashboard', 'events.jsonl')
        self.addCleanup(lambda: (sys.path.remove(self.dir), sys.modules.pop('coord_events', None)))

    def flow(self, value):
        write(os.path.join(self.dir, 'config.json'), {'flow': value})

    def test_without_work_queue_lets_it_stop(self):
        self.assertFalse(hasattr(self.ev, 'release_expired'))  # 作業列 (期限で列を放す処理) は外してある
        self.ev.add('notice', queue=True, subject='x', path=self.path, now_s=T0)
        self.assertIsNone(rules.coordinator_stop(self.dir, T0))

    def test_legacy_does_nothing(self):
        self.flow('legacy')
        self.assertIsNone(rules.coordinator_stop(self.dir, T0))


class AuditorStop(unittest.TestCase):
    """監査役は、期限の来た点検・渡していない本人の発言・次に直す候補があれば止まらない。無ければ止まってよい"""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.dash = os.path.join(self.dir, 'dashboard')
        os.makedirs(os.path.join(self.dash, 'words'))
        write(os.path.join(self.dir, 'config.json'), {'children': {'child-b': 'sess-b', 'aud': 'sess-aud'}, 'auditor': 'aud'})
        self.state({})
        self.improved(T0 - 600)

    def state(self, s):
        write(os.path.join(self.dash, 'state.json'), s)

    def improved(self, at_s):
        with open(os.path.join(self.dash, 'improvements.jsonl'), 'w') as f:
            f.write(json.dumps({'at': time.strftime('%Y-%m-%d %H:%M', time.localtime(at_s)), 'kind': 'x'}) + '\n')

    def words(self, trace):
        write(os.path.join(self.dash, 'owner-words-trace.json'), trace)

    def test_due_check_comes_first(self):
        self.state({'scheduled_checks': [
            {'id': 'check-future', 'owner': 'aud', 'due': '2098-03-10 00:00', 'what': 'x'},
            {'id': 'check-team-b', 'owner': 'child-b', 'due': '2001-02-05 03:00', 'what': 'x'},
            {'id': 'check-closed', 'owner': 'aud', 'due': '2001-02-05 03:00', 'what': 'x', 'done': True},
            {'id': 'check-due', 'owner': 'aud', 'due': '2000-07-19 06:00', 'what': '並べ直す'}]})
        self.words({'w-9': {'state': 'open'}})
        reason = rules.auditor_stop(self.dir, 'aud', T0)
        self.assertIn('check-due', reason)
        self.assertIn('check done', reason)

    def test_check_waiting_on_a_delegate_is_skipped_until_its_time(self):
        until = time.strftime('%Y-%m-%d %H:%M', time.localtime(T0 + 3600))
        self.state({'scheduled_checks': [{'id': 'check-held', 'owner': 'aud', 'due': '2001-02-05 03:00', 'what': 'x', 'started_until': until}]})
        self.assertNotIn('check-held', rules.auditor_stop(self.dir, 'aud', T0) or '')
        self.assertIn('check-held', rules.auditor_stop(self.dir, 'aud', T0 + 2 * 3600) or '')

    def test_words_not_held_anywhere_come_next(self):
        self.words({'w-1a2b3c4d5e': {'state': 'open'}, 'w-2b3c4d5e6f': {'state': 'open'}, 'w-3c4d5e6f7a': {'state': 'handled'}})
        with open(os.path.join(self.dash, 'words', 'child-b.md'), 'w') as f:
            f.write('w-1a2b3c4d5e を渡した')
        reason = rules.auditor_stop(self.dir, 'aud', T0)
        self.assertIn('w-2b3c4d5e6f', reason)
        self.assertNotIn('w-1a2b3c4d5e', reason)
        self.state({'ledger': {'found': [{'id': 'L-1', 'status': 'w-2b3c4d5e6f 途中'}]}})
        self.assertNotIn('w-2b3c4d5e6f', rules.auditor_stop(self.dir, 'aud', T0) or '')

    def test_quiet_improvements_then_nothing_to_do(self):
        self.improved(T0 - 3 * 3600)
        self.assertIn('patrol', rules.auditor_stop(self.dir, 'aud', T0))
        self.improved(T0 - 600)
        self.assertIsNone(rules.auditor_stop(self.dir, 'aud', T0 + 1))  # 改善が新しく、ほかに無ければ差し戻さない

    def test_no_improvement_candidates_no_push(self):
        self.improved(T0 - 3 * 3600)
        with mock.patch.object(rules, 'improvement_candidates', return_value=0):
            self.assertIsNone(rules.auditor_stop(self.dir, 'aud', T0))
        with mock.patch.object(rules, 'improvement_candidates', return_value=2):
            reason = rules.auditor_stop(self.dir, 'aud', T0)
            self.assertIn('patrol', reason)
            # 「機械で止める」と決め打たず、同じ差し戻しを減らす改善 (注意・自動化・作業の流れ・決まり) を促す
            self.assertIn('同じ差し戻しを減らす改善 (注意・自動化・作業の流れ・決まり)', reason)
            self.assertNotIn('機械で止める', reason)
        with mock.patch.object(rules, 'improvement_candidates', return_value=None):  # 数を返せないときは候補があるのと同じ扱い
            self.assertIn('patrol', rules.auditor_stop(self.dir, 'aud', T0 + 5))

    def test_candidates_are_counted_with_the_coord_dir_tools(self):
        with open(os.path.join(self.dir, 'coord.py'), 'w') as f:
            f.write('def improvement_candidate_count():\n    return 0\n')
        self.assertEqual(rules.improvement_candidates(self.dir), 0)
        os.remove(os.path.join(self.dir, 'coord.py'))
        self.assertIsNone(rules.improvement_candidates(self.dir))

    def test_long_report_in_the_session_goes_to_the_dashboard(self):
        long = '## 報告\n' + '目次の並びを見直した' * 80
        self.assertIn('ダッシュボードのチケット', rules.auditor_report_in_session(self.dir, long))
        self.assertTrue(rules.auditor_report_in_session(self.dir, long))
        self.assertIsNone(rules.auditor_report_in_session(self.dir, long))  # 同じ本文で 3 回目は止めない
        self.assertIsNone(rules.auditor_report_in_session(self.dir, '表 item-e は一覧に載せた。'))

    def test_same_item_blocked_twice_then_lets_go(self):
        self.improved(T0 - 3 * 3600)
        self.assertTrue(rules.auditor_stop(self.dir, 'aud', T0))
        self.assertTrue(rules.auditor_stop(self.dir, 'aud', T0))
        self.assertIsNone(rules.auditor_stop(self.dir, 'aud', T0))


class OwnerReplyDecide(unittest.TestCase):
    """窓口が本人の言葉に答えないまま応答を終えない。出来事は turns の形 (時刻の秒, 行の id, 種類, 本文)"""
    NOW = time.time()

    def user(self, uid, text, ago=60):
        return (self.NOW - ago, uid, 'user', text)

    def bot(self, text):
        return (self.NOW - 30, None, 'text', text)

    def test_question_buried_by_other_work_is_sent_back_and_ok_after_two(self):
        recs = [self.user('u-1', '質問に答えて。保存先の話はどうなった'), self.bot('目次の並べ替えを終えました')]
        checked = {}
        judge = lambda items: [{'id': 'u-1', 'why': '保存先の話に触れていない'}]  # noqa: E731
        reason = rules.owner_reply_decide(recs, checked, self.NOW, judge)
        self.assertIn('保存先の話', reason)
        self.assertEqual(checked['u-1'], 'blocked:1')
        self.assertIsNotNone(rules.owner_reply_decide(recs, checked, self.NOW, judge))
        self.assertEqual(checked['u-1'], 'ok')  # 2 回差し戻したら通す (同じ差し戻しを繰り返さない)
        self.assertIsNone(rules.owner_reply_decide(recs, checked, self.NOW, judge))

    def test_answered_words_are_marked_and_not_judged_again(self):
        recs = [self.user('u-1', '表の列はいくつ?'), self.bot('列は 4 つで、右端が合計です')]
        calls, checked = [], {}
        self.assertIsNone(rules.owner_reply_decide(recs, checked, self.NOW, lambda items: calls.append(items) or []))
        self.assertEqual(checked, {'u-1': 'ok'})
        self.assertIsNone(rules.owner_reply_decide(recs, checked, self.NOW, lambda items: calls.append(items) or []))
        self.assertEqual(len(calls), 1)

    def test_answer_without_quoting_the_owner_is_sent_back_twice_then_ok(self):
        """答えていても本人の文を引いていなければ差し戻す (タブの組が、引いた本文をその文の答えに入れるため)。短い文は引かなくてよい"""
        said = '凡例の箱を地図の左上に移せる?'
        recs = [self.user('u-1', said), self.bot('移せる。左上に移した図を一覧に出した')]
        checked = {}
        reason = rules.owner_reply_decide(recs, checked, self.NOW, lambda items: [])
        self.assertIn('本人の文を引かずに答えている', reason)
        self.assertIn(f'`> {said}`', reason)
        self.assertIsNotNone(rules.owner_reply_decide(recs, checked, self.NOW, lambda items: []))
        self.assertIsNone(rules.owner_reply_decide(recs, checked, self.NOW, lambda items: []))  # 2 回で通す
        quoted = [self.user('u-2', said), self.bot(f'> {said}\n移せる。')]
        self.assertIsNone(rules.owner_reply_decide(quoted, {}, self.NOW, lambda items: []))
        self.assertIsNone(rules.owner_reply_decide([self.user('u-3', '表の列はいくつ?'), self.bot('4 つ')], {}, self.NOW, lambda items: []))

    def test_no_owner_words_means_no_judge_and_silence_is_sent_back_without_judge(self):
        recs = [self.user('n', 'ダッシュボードからの自動通知\nDONE item-e'), self.bot('了解')]
        self.assertIsNone(rules.owner_reply_decide(recs, {}, self.NOW, lambda items: self.fail('呼ばない')))
        self.assertIn('本文を 1 行も', rules.owner_reply_decide([self.user('u-1', '凡例の色はいくつ?')], {}, self.NOW, lambda items: self.fail('呼ばない')))

    def test_final_text_counts_and_judge_failure_passes(self):
        self.assertIsNone(rules.owner_reply_decide([self.user('u-1', '版の番号は?')], {}, self.NOW, lambda items: [], final_text='版の番号は 3 です'))
        self.assertIsNone(rules.owner_reply_decide([self.user('u-1', '版の番号は?'), self.bot('3 です')], {}, self.NOW, lambda items: 1 / 0))

    def test_old_words_are_left_alone(self):
        old = self.user('u-0', '古い行', ago=rules.WINDOW_S + 60)
        self.assertIsNone(rules.owner_reply_decide([old], {}, self.NOW, lambda items: self.fail('呼ばない')))

    def test_tool_results_are_not_owner_words(self):
        self.assertIsNone(rules.owner_text('user', ''))
        self.assertIsNone(rules.owner_text('text', '書き手の行'))
        self.assertEqual(rules.owner_text('user', '別の案もある'), '別の案もある')


class WrittenText(unittest.TestCase):
    """窓口が本人へ書いて終える文を、レイヤーが登録した検査 (WRITTEN_TEXT_ERRORS) で差し戻す。同じ文は 2 回まで"""
    LAYER = ("WRITTEN_TEXT_ERRORS = ('stop_errors',)\n"
             "def stop_errors(text):\n"
             "    return ['止めずに続ける形に書く'] if 'また今度にします' in text else []\n")
    TEXT = '表の直しは、続きをまた今度にします。合図があれば進めます。'

    def test_blocked_twice_then_let_go(self):
        with FakeLayers(personal={'impl': self.LAYER}):
            checked = {}
            self.assertIn('止めずに続ける形', rules.written_text_reason(self.TEXT, checked))
            self.assertTrue(rules.written_text_reason(self.TEXT, checked))
            self.assertIsNone(rules.written_text_reason(self.TEXT, checked))

    def test_text_not_hit_and_no_registration_pass(self):
        with FakeLayers(personal={'impl': self.LAYER}):
            self.assertIsNone(rules.written_text_reason('表を 2 枚足しました', {}))
        with FakeLayers():
            self.assertIsNone(rules.written_text_reason(self.TEXT, {}))


class OwnerQuestion(unittest.TestCase):
    """窓口が返事の文で本人に質問を書いて終えたら差し戻す。質問は一覧のチケットに出す"""
    def test_question_endings_are_found(self):
        for text in ('表を 2 枚足しました。これも足しますか?', '直した。\n入れ替えてよいでしょうか', 'この形で進めてよいか', '次はどちらにするか決めていただきたい。'):
            self.assertTrue(rules.owner_question(text), text)

    def test_plain_report_and_quotes_pass(self):
        for text in ('表を 2 枚足しました。入れ替えは 18:30 に済みました。',
                     '本人のコメント「これ入れますか?」に答えて、チケットを書き直した。',
                     '> 担当: 入れてよいですか?\n窓口がチケット swap-a に出した。',
                     '```\nif ok?\n```\n検査は通った。',
                     'https://example.test/a?b=1 を開いた。'):
            self.assertIsNone(rules.owner_question(text), text)

    def test_reason_points_to_the_item_list_and_stops_after_the_limit(self):
        checked = {}
        text = '直しました。これも足しますか?'
        first = rules.owner_question_reason(text, checked)
        self.assertIn('todo add で一覧のチケットに出し', first)
        self.assertTrue(rules.owner_question_reason(text, checked))
        self.assertIsNone(rules.owner_question_reason(text, checked))  # 同じ文で 2 回まで (止まらなくならない)


class Shown(unittest.TestCase):
    def test_walks_nested_values(self):
        with mock.patch.object(rules, 'layer_fns', return_value=[lambda t: t.replace('消す', '')]):
            self.assertEqual(rules.shown({'a': ['消す文', 1], 'b': '消す'}), {'a': ['文', 1], 'b': ''})



class PrReadyRefusal(unittest.TestCase):
    """PR を ready にするコマンドの前に、レイヤーの登録 PR_READY_CHECKS を流す (フック coord-pr-ready-guard)"""

    def refusal(self, command, fns, kind=('ready', '12')):
        with mock.patch.object(rules.codehost, 'pr_command', return_value=kind), \
                mock.patch.object(rules, 'layer_fns', return_value=fns):
            return rules.pr_ready_refusal(command, '/w/a')

    def test_first_reason_of_the_layers_stops(self):
        seen = []

        def quiet(number, cwd):
            seen.append((number, cwd))

        self.assertEqual(self.refusal('gh pr ready 12', [quiet, lambda n, c: '先にローカルの検査の結果を残す', lambda n, c: '二つ目']),
                         '先にローカルの検査の結果を残す')
        self.assertEqual(seen, [('12', '/w/a')])

    def test_other_commands_and_no_reason_pass(self):
        self.assertIsNone(self.refusal('gh pr merge 12', [lambda n, c: '止める'], kind=('merge', '12')))
        self.assertIsNone(self.refusal('ls', [lambda n, c: '止める'], kind=None))
        self.assertIsNone(self.refusal('gh pr ready 12', [lambda n, c: None]))

    def test_a_broken_layer_check_does_not_stop(self):
        def boom(n, c):
            raise RuntimeError('壊れた検査')
        self.assertIsNone(self.refusal('gh pr ready 12', [boom]))


if __name__ == '__main__':
    unittest.main()
