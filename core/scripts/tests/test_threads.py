"""coord_threads のテスト: チケット・トピック・タスク・窓口とのやり取りを、話ごとのスレッドにまとめる"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_threads as T  # noqa: E402

NOW = time.mktime(time.strptime('2015-04-12 18:00:01', '%Y-%m-%d %H:%M:%S'))


def q(id_, child='child-a', at='2015-04-12 08:00:01', **kw):
    return {'id': id_, 'kind': 'question', 'child': child, 'task': child, 'title': f'{id_} の題', 'why': 'あなたの「凡例を上に」から', 'published_at': at, 'status': 'open', **kw}


def topic(id_, text, decision=None, date='2015-04-12'):
    return {'id': id_, 'text': text, 'who': 'Cさん', 'source': '00:04', 'decision': decision, 'comments': [], 'research': [], 'replies': [],
            '_date': date, '_meeting': '週の打ち合わせ', '_when': '08:30'}


def universe(state, answers=(), topics=(), pairs=()):
    return T.Universe(state, list(answers), list(topics), list(pairs), now=NOW)


class Linking(unittest.TestCase):
    def test_reask_closes_and_replacement_note_join(self):
        state = {'todo': [q('legend-look-2', reask_of='legend-look'), q('printer-holder')],
                 'questions': [q('legend-look', status='closed', closed_note='legend-look-2 で聞き直す'),
                               q('paper-count', status='closed', closed_note='済んだ。printer-holder・toner-order とまとめて閉じた')]}
        m = T.assign(universe(state), {})
        self.assertEqual(m['item:legend-look'], m['item:legend-look-2'])
        # 閉じた理由に並べて書いただけの別の id はつながない (続きと分かる言い方の直前の id だけをつなぐ)
        self.assertNotEqual(m['item:paper-count'], m['item:printer-holder'])

    def test_keeps_are_other_threads(self):
        state = {'todo': [q('sidebar-resize', keeps={'ids': ['banner-color'], 'reason': '別の話: 上の帯'}), q('banner-color')]}
        m = T.assign(universe(state), {})
        self.assertNotEqual(m['item:sidebar-resize'], m['item:banner-color'])

    def test_same_child_same_stem_join_but_not_across_children(self):
        state = {'todo': [q('garden-scales'), q('garden-page'), q('garden-other', child='child-b')]}
        m = T.assign(universe(state), {})
        self.assertEqual(m['item:garden-scales'], m['item:garden-page'])
        self.assertNotEqual(m['item:garden-scales'], m['item:garden-other'])

    def test_short_or_generic_stem_does_not_join(self):
        state = {'todo': [q('lamp-audit'), q('lamp-wiring'), q('notice-a'), q('notice-b')]}
        m = T.assign(universe(state), {})
        self.assertNotEqual(m['item:lamp-audit'], m['item:lamp-wiring'])
        self.assertNotEqual(m['item:notice-a'], m['item:notice-b'])

    def test_old_closed_items_only_when_linked(self):
        state = {'todo': [q('shelf-v3', reask_of='shelf-v2')],
                 'questions': [q('shelf-v2', at='2015-03-31 08:00:01', status='closed'), q('stray-old', at='2015-03-31 08:00:01', status='closed')]}
        u = universe(state)
        self.assertIn('shelf-v2', u.items)
        self.assertNotIn('stray-old', u.items)

    def test_ledger_and_topic_links(self):
        state = {'todo': [q('route-sort-button', ledger_row='W-route')], 'ledger': {'found': [{'id': 'W-route', 'what': '道順の並べ替え', 'status': '担当が作業中'}]}}
        tps = [topic('2015-04-12#3', '配達の人に聞き取り', decision={'choice': 'raise', 'routed': 'route-sort-button を足した'})]
        m = T.assign(universe(state, topics=tps), {})
        self.assertEqual(m['ledger:W-route'], m['item:route-sort-button'])
        self.assertEqual(m['topic:2015-04-12#3'], m['item:route-sort-button'])

    def test_thread_field_wins(self):
        state = {'todo': [q('garden-scales'), q('garden-page', thread='th-garden-page')]}
        m = T.assign(universe(state), {})
        self.assertEqual(m['item:garden-page'], 'th-garden-page')


class Chat(unittest.TestCase):
    """窓口とのやり取りは話ごとのスレッドに分けず、時刻順に並べる (スレッドの対応に入れない・付け替えない)"""
    def test_chat_pairs_are_not_assigned_to_threads(self):
        state = {'todo': [q('legend-look-2')]}
        tps = [topic('2015-04-12#4', '印刷の許可')]
        pairs = [{'at': '2015-04-12 09:00:01', 'said': '凡例はどこまで進んだ?', 'reply': 'legend-look-2 を出し直した'},
                 {'at': '2015-04-12 09:00:02', 'said': '配達の件', 'reply': 'タスクに足した (元は 4/12 のトピック 4)'},
                 {'at': '2015-04-12 09:00:03', 'said': '温室の図が読みにくい', 'reply': '手を入れる'}]
        m = T.assign(universe(state, topics=tps, pairs=pairs), {})
        self.assertEqual([k for k in m if k.startswith('chat:')], [])
        self.assertIn('item:legend-look-2', m)
        self.assertFalse(hasattr(T, 'candidates'))  # 発言を話に振り分ける候補も出さない

    def test_chat_rows_cannot_be_moved(self):
        with self.assertRaises(ValueError):
            T.move('chat:2015-04-12 09:00:01', 'th-x', path='/nonexistent/threads.json')


class Build(unittest.TestCase):
    def build(self, state, answers=(), topics=(), pairs=(), doc=None, live=None):
        u = universe(state, answers, topics, pairs)
        return T.build({}, doc=doc or {}, live=live or {}, now=NOW, universe=u)

    def test_one_current_question_rest_queued(self):
        state = {'todo': [q('poster-a', at='2015-04-12 07:00:01'), q('poster-b', at='2015-04-12 08:00:01')], 'todo_drafts': [q('poster-c')]}
        th = next(iter(self.build(state).values()))
        self.assertEqual(th['status'], 'あなた待ち')
        self.assertEqual([t['id'] for t in th['current']], ['poster-a'])
        self.assertEqual([t['id'] for t in th['queued']], ['poster-b', 'poster-c'])

    def test_answered_question_is_not_current_until_revised(self):
        state = {'todo': [q('poster-a', revised_at='2015-04-12 08:00:01')]}
        answers = [{'question_id': 'poster-a', 'choices': ['コメント'], 'note': '字が小さい', 'at': '2015-04-12 09:00:01'}]
        th = next(iter(self.build(state, answers=answers).values()))
        self.assertEqual((th['status'], th['current']), ('担当が作業中', []))
        state['todo'][0]['revised_at'] = '2015-04-12 10:00:01'  # 窓口が直したら、また今の質問
        th = next(iter(self.build(state, answers=answers).values()))
        self.assertEqual(th['status'], 'あなた待ち')

    def test_only_important_and_urgent_run_in_parallel(self):
        both = {'due': '2015-04-13 08:30', 'important': '後の作業の向きが決まる'}
        state = {'todo': [q('poster-a', **both), q('poster-b', **both), q('poster-c', due='2015-04-13 08:30')]}
        th = next(iter(self.build(state).values()))
        self.assertEqual([t['id'] for t in th['current']], ['poster-a', 'poster-b'])
        self.assertEqual(th['quadrant_label'], '重要で急ぐ')

    def test_states(self):
        state = {'questions': [q('stamp-old', status='closed', closed_note='片付いた')],
                 'ledger': {'on_hold': [{'id': 'HOLD-a', 'what': '鍵の付け替え', 'revisit_at': '2015-05-21 08:30'}],
                            'found': [{'id': 'F-a', 'what': '棚のラベルの作り直し', 'status': '進めている'}]}}
        tps = [topic('2015-04-12#1', '雨どいの掃除')]
        out = self.build(state, topics=tps)
        by = {th['title']: th for th in out.values()}
        self.assertEqual(by['雨どいの掃除']['status'], '新しい話題')
        self.assertEqual(by['鍵の付け替え']['status'], '眠る')
        self.assertEqual(by['鍵の付け替え']['wake_at'], '2015-05-21 08:30')
        self.assertEqual(by['棚のラベルの作り直し']['status'], '担当が作業中')
        self.assertEqual(by['stamp-old の題']['status'], '済んだ')
        self.assertEqual(by['stamp-old の題']['closed_reason'], '片付いた')

    def test_flow_and_decided(self):
        state = {'todo': [q('poster-b', reask_of='poster-a')], 'questions': [q('poster-a', status='closed', closed_note='poster-b で聞き直す')]}
        answers = [{'question_id': 'poster-a', 'choices': ['3 枚組で'], 'note': '縦長の版は要らない', 'at': '2015-04-12 09:00:01'},
                   {'question_id': 'poster-a', 'choices': ['コメント'], 'note': '字が小さい', 'at': '2015-04-12 08:00:02'}]
        th = next(iter(self.build(state, answers=answers).values()))
        kinds = [e['kind'] for e in th['flow']]
        self.assertIn('answer', kinds)
        self.assertIn('closed', kinds)
        self.assertEqual(len(th['decided']), 1)  # 選択肢でなくコメントで返した答えは、決まったことの一覧に入らない
        self.assertIn('3 枚組で', th['decided'][0]['text'])
        self.assertEqual([e['at'] for e in th['flow']], sorted(e['at'] for e in th['flow']))

    def test_closed_by_coordinator_and_title_override(self):
        state = {'ledger': {'found': [{'id': 'F-a', 'what': '棚のラベルの作り直し'}]}}
        u = universe(state)
        tid = T.assign(u, {})['ledger:F-a']
        out = T.build({}, doc={'threads': {tid: {'closed': {'reason': '今回は入れない'}, 'title': '棚のラベル'}}}, live={}, now=NOW, universe=u)
        self.assertEqual(out[tid]['status'], '済んだ')
        self.assertEqual(out[tid]['title'], '棚のラベル')
        self.assertEqual(out[tid]['closed_reason'], '今回は入れない')

    def test_summaries_sort_waiting_first_by_quadrant(self):
        state = {'todo': [q('kiwi-plain'), q('plum-due', due='2015-04-13 08:30'), q('fig-imp', important='後の作業の向きが決まる')],
                 'ledger': {'found': [{'id': 'F-a', 'what': '棚のラベルの作り直し'}]}}
        rows = T.summaries(self.build(state))
        self.assertEqual([r['question_id'] for r in rows[:3]], ['fig-imp', 'plum-due', 'kiwi-plain'])
        self.assertEqual(rows[3]['status'], '担当が作業中')


class TopicTitle(unittest.TestCase):
    def test_title_is_the_decision_only(self):
        text = ('あなたに: 図の凡例を表の上に移すか決めてほしい (開いている #4 の下書きに足す手もある)。'
                'Cさん (#連絡)「凡例が上にあると先に読める」')
        self.assertEqual(T.topic_title(text), '図の凡例を表の上に移すか決めてほしい')
        self.assertEqual(T.topic_title('次の打ち合わせに印刷係も入れる'), '次の打ち合わせに印刷係も入れる')
        self.assertTrue(T.topic_title('あ' * 200).endswith('…'))


class Persist(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = os.path.join(self.dir, 'threads.json')

    def test_move_overrides_links_and_keeps_history(self):
        state = {'todo': [q('garden-scales'), q('garden-page')]}
        u = universe(state)
        T.move('item:garden-page', 'th-garden-page', path=self.path)
        doc = T.load_doc(self.path)
        m = T.assign(u, doc)
        self.assertEqual(m['item:garden-page'], 'th-garden-page')
        self.assertNotEqual(m['item:garden-scales'], 'th-garden-page')
        self.assertEqual(doc['moves'][0]['to'], 'th-garden-page')

    def test_new_item_joins_persisted_thread(self):
        doc = {'members': {'item:poster-a': 'th-poster'}}
        state = {'todo': [q('poster-b', reask_of='poster-a')], 'questions': [q('poster-a', status='closed')]}
        self.assertEqual(T.assign(universe(state), doc)['item:poster-b'], 'th-poster')

    def test_merge_moves_every_row(self):
        state = {'todo': [q('poster-a'), q('tripod-in-result')]}
        u = universe(state)
        with mock.patch.object(T, 'gather', lambda config: u):
            src = T.assign(u, {})['item:tripod-in-result']
            dst = T.assign(u, {})['item:poster-a']
            self.assertEqual(T.merge(src, dst, {}, path=self.path), 1)
        m = T.assign(u, T.load_doc(self.path))
        self.assertEqual(m['item:tripod-in-result'], dst)

    def test_backup_copies_originals(self):
        src = os.path.join(self.dir, 'state.json')
        with open(src, 'w') as f:
            json.dump({'todo': []}, f)
        out = T.backup([src, os.path.join(self.dir, 'missing.json')], stamp='run-a')
        self.assertEqual(out, [src + '.bak-threads-run-a'])
        with open(out[0]) as f:
            self.assertEqual(json.load(f), {'todo': []})


# レイヤーが足す検査そのものは、そのレイヤーの側のテストで確認する


if __name__ == '__main__':
    unittest.main()
