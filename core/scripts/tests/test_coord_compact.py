"""本人の答え待ちに入った担当へ会話の要約を送る判定 (coord_compact.py) のテスト。
答え待ちに入った担当の会話を、その時点で要約にする。すぐまた動く担当 (PR の検査待ち・バックグラウンドの作業中) と、
本人がセッションで話している担当には送らない。同じ待ちで 2 回送らない。

会話の記録の形・文脈の大きさ・要約のコマンドはエージェントのアダプターが持つ。ここでは試しのアダプター (一般の形の行をそのまま
書いた記録と、行の ctx の欄を文脈の大きさにするもの) に置き換えて、コアの判定だけを確認する。本物の形での確認は、
エージェントと実行環境のアダプターのテストにある"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_compact  # noqa: E402
import coord_events  # noqa: E402
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402

AGENT = '''
import glob
import json
import os

COMPACT_COMMAND = '/fold'


def transcript_row(line):
    return json.loads(line) if line.strip().startswith('{') else None


def side_work_files(path):
    return []


def context_size(path):
    with open(path, encoding='utf-8') as f:
        rows = [json.loads(x) for x in f if x.strip()]
    return next((r.get('ctx') or 0 for r in reversed(rows) if r.get('role') == 'assistant' and not r.get('side')), 0)


def session_transcripts(worktree_path, session, roots=None):
    return [p for root in roots or () for p in glob.glob(os.path.join(root, os.path.basename(worktree_path), session + '.log'))]
'''

RUNTIME = '''
WORKTREE_PATH = r'(.*?/\\.places/[^/]+/([^/\\s]+))'
WORDS = {'session_place': '会話のウィンドウ'}
SENT = []


def send_command(cfg, sid, command, timeout=30):
    SENT.append((sid, command, timeout))
    return 0, ''
'''


def at(text):
    return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M:%S'))


T0 = at('2031-05-14 10:49:41')


def say(t, text, context=300_000):
    return {'id': None, 'at': t, 'role': 'assistant', 'side': False, 'meta': False, 'summary': False,
            'blocks': [{'type': 'text', 'text': text}], 'finished': [], 'ctx': context}


def local(t):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))


class CompactDue(unittest.TestCase):
    def setUp(self):
        self.fake = FakeLayers(agent={'impl': AGENT}, runtime={'impl': RUNTIME})
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, 'conv.log')
        self.config = {'children': {'child-a': 's-1', 'child-b': 's-2'}}
        self.state = {'children': [{'key': 'child-a', 'stage': '待ち: 本人の答え (plan-a-3)'}, {'key': 'child-b', 'stage': '実装'}],
                      'todo': [{'id': 'plan-a-3', 'child': 'child-a', 'status': 'open', 'title': '画面の案'}]}
        self.seen = {}

    def write(self, *rows):
        with open(self.path, 'w', encoding='utf-8') as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')
        os.utime(self.path, (rows[-1]['at'], rows[-1]['at']))  # 試しの時刻は先の日付なので、記録の書き換えの時刻も合わせる (1 日より古い記録は見ない)

    def due(self, now, live=None, events=(), processes=(), ci=lambda pr: False, agents=None):
        return coord_compact.compact_due(self.config, self.state, live or {}, now, self.seen, events=list(events), agents=agents,
                                         paths_of=lambda c: [self.path] if c == 'child-a' else [], processes=list(processes), ci=ci)

    def test_waiting_child_is_compacted_once_per_wait(self):
        self.write(say(T0, 'plan-a-3 を一覧に置いた。本人の選択が来るまで止まる。'))
        self.assertEqual(self.due(T0 + 60), ([], []))  # 止まってから間もない (5 分に満たない)
        send, _ = self.due(T0 + 400)
        self.assertEqual([(c, m) for c, m, _ in send], [('child-a', 'plan-a-3')])
        self.assertEqual(self.due(T0 + 900), ([], []))  # 同じ待ちで 2 回送らない
        # チケットが片付くと送った記録は消え、別のチケットで止まり直したときはもう一度送る
        self.state['todo'] = []
        self.assertEqual(self.due(T0 + 1000), ([], []))
        self.state['todo'] = [{'id': 'plan-a-4', 'child': 'child-a', 'status': 'open'}]
        self.state['children'][0]['stage'] = '待ち: 本人の答え (plan-a-4)'
        self.write(say(T0 + 2000, 'plan-a-4 を置いた。また選択を待つ。'))
        self.assertEqual([c for c, _, _ in self.due(T0 + 2400)[0]], ['child-a'])

    def test_not_waiting_on_owner_is_left_alone(self):
        self.state['children'][0]['stage'] = '実装'
        self.state['children'][0]['now'] = '検索の画面を構築している'
        self.write(say(T0, '検索の画面を組み立て中。'))
        self.assertEqual(self.due(T0 + 400), ([], []))

    def test_working_child_is_not_compacted(self):
        self.write(say(T0, '待ちです。'))
        self.assertEqual(self.due(T0 + 400, live={'child-a': {'working': True}}), ([], []))
        self.assertEqual(self.due(T0 + 400, agents={'child-a': [{'state': 'blocked'}]}), ([], []))

    def test_owner_talking_in_session_is_skipped(self):
        self.write(say(T0, '待ちです。'))
        events = [{'kind': 'owner_child_chat', 'child': 'child-a', 'at': local(T0 + 100)}]
        send, skipped = self.due(T0 + 400, events=events)
        self.assertEqual(send, [])
        self.assertEqual(skipped, [('child-a', '本人がこの 30 分に会話のウィンドウで話した')])  # セッションの呼び名はインターフェース runtime.word
        # 30 分たてば送る
        self.assertEqual([c for c, _, _ in self.due(T0 + 100 + 1900, events=events)[0]], ['child-a'])

    def test_soon_moving_child_is_skipped(self):
        self.write(say(T0, '本人の答え待ち。あわせて PR #601 の CI を待っています。'))
        send, skipped = self.due(T0 + 400, ci=lambda pr: True)
        self.assertEqual(send, [])
        self.assertEqual(skipped, [('child-a', 'PR #601 の CI を待っている')])
        # 検査が終わっていれば送る
        self.assertEqual([c for c, _, _ in self.due(T0 + 500, ci=lambda pr: False)[0]], ['child-a'])

    def test_worktree_process_is_skipped(self):
        self.write(say(T0, '待ちです。'))
        send, skipped = self.due(T0 + 400, processes=[(60, 'node /x/.places/repo-q/child-a/node_modules/.bin/runner')])
        self.assertEqual(send, [])
        self.assertIn('プロセス', skipped[0][1])

    def test_small_context_is_not_compacted_and_not_reread(self):
        self.write(say(T0, '待ちです。', context=40_000))
        send, skipped = self.due(T0 + 400)
        self.assertEqual(send, [])
        self.assertEqual(skipped, [('child-a', '文脈が 40k で小さい')])
        self.assertEqual(self.due(T0 + 900), ([], []))  # 記録が進まないかぎり測り直さない

    def test_closed_and_held_cards_are_left_alone(self):
        self.write(say(T0, '待ちです。'))
        self.state['children'][0]['stage'] = '保留: 本人の判断'
        self.assertEqual(self.due(T0 + 400), ([], []))
        self.state['children'][0].update(stage='閉じた', phase='done')
        self.assertEqual(self.due(T0 + 400), ([], []))

    def test_context_tokens_reads_through_the_agent_port(self):
        self.write(say(T0 - 10, 'a', context=10), say(T0, 'b', context=250_010))
        self.assertEqual(coord_compact.context_tokens(self.path), 250_010)

    def test_small_context_is_measured_again_when_conversation_moves(self):
        self.write(say(T0, '待ちです。', context=40_000))
        self.assertEqual(self.due(T0 + 400)[0], [])
        self.write(say(T0 + 500, '届いた連絡に一言返した。引き続き選択を待つ。', context=200_000))
        os.utime(self.path, (T0 + 501, T0 + 501))
        self.assertEqual([c for c, _, _ in self.due(T0 + 900)[0]], ['child-a'])

    def test_failed_send_is_retried_up_to_limit(self):
        self.write(say(T0, '待ちです。'))
        for n in range(coord_compact.COMPACT_SEND_RETRIES):
            self.assertEqual([c for c, _, _ in self.due(T0 + 400 + n)[0]], ['child-a'])
            coord_compact.note_failed(self.seen, 'child-a')
        self.assertEqual(self.due(T0 + 500)[0], [])

    def test_send_compact_uses_the_agent_command_through_the_runtime(self):
        import layers
        self.assertTrue(coord_compact.send_compact({}, 's-1'))
        self.assertEqual(layers.impl('runtime').SENT, [('s-1', '/fold', coord_compact.COMPACT_SEND_TIMEOUT_S)])


class WithoutAdapters(unittest.TestCase):
    def test_nothing_is_sent_without_agent_and_runtime(self):
        with FakeLayers():
            self.assertFalse(coord_compact.send_compact({}, 's-1'))  # 要約のコマンドが無い
            with tempfile.TemporaryDirectory() as d:
                path = os.path.join(d, 'conv.log')
                open(path, 'w').close()
                self.assertEqual(coord_compact.context_tokens(path), 0)


class SyncLiveCompact(unittest.TestCase):
    def test_sends_records_and_skips_once(self):
        with tempfile.TemporaryDirectory() as dash, FakeLayers(agent={'impl': AGENT}, runtime={'impl': RUNTIME}):
            path = os.path.join(dash, 'conv.log')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(json.dumps(say(T0, '待ちです。')) + '\n')
            os.utime(path, (T0, T0))
            config = {'children': {'child-a': 's-1'}}
            state = {'children': [{'key': 'child-a', 'stage': '待ち: 本人の答え'}], 'todo': [{'id': 'q-7', 'child': 'child-a', 'status': 'open'}]}
            events = os.path.join(dash, 'events.jsonl')
            sent = []
            with mock.patch.object(sync_live, 'DASH', dash), mock.patch.object(coord_events, 'EVENTS', events), \
                    mock.patch.object(sync_live.coord_common, 'transcript_paths', lambda c, roots=None: [path]):
                got = sync_live.compact_waiting_children(config, state, {}, T0 + 400, agents={}, send=lambda sid: sent.append(sid) or True, events=[], processes=[])
                again = sync_live.compact_waiting_children(config, state, {}, T0 + 800, agents={}, send=lambda sid: sent.append(sid) or True, events=[], processes=[])
            self.assertEqual((got, again, sent), (['child-a'], [], ['s-1']))
            with open(events, encoding='utf-8') as f:
                rows = [json.loads(line) for line in f]
            self.assertEqual([(r['kind'], r['child'], r['verdict']) for r in rows], [('child_compact', 'child-a', 'sent')])
            with open(os.path.join(dash, coord_compact.COMPACT_STATE), encoding='utf-8') as f:
                self.assertEqual(json.load(f)['children']['child-a']['mark'], 'q-7')


class SharedPlace(unittest.TestCase):
    def test_child_in_shared_worktree_is_found_by_session(self):
        # リポジトリの本体 (ほかのセッションと共有) で動く担当は、 worktree の名前で記録が見つからない。実行環境から引いた会話の id で探す
        with tempfile.TemporaryDirectory() as root, FakeLayers(agent={'impl': AGENT}):
            folder = os.path.join(root, 'repo-q')
            os.makedirs(folder)
            for name in ('mine', 'someone-else'):
                open(os.path.join(folder, f'{name}.log'), 'w').close()
            with mock.patch('coord_common.transcript_paths', lambda c, roots=None: []):
                paths_of = coord_compact.shared_paths_of({}, roots=[root], locate=lambda item: ('/r/repo-q', 'mine') if item['child'] == 'shared' else (None, None))
                self.assertEqual([os.path.basename(p) for p in paths_of('shared')], ['mine.log'])
                self.assertEqual(paths_of('gone'), [])


if __name__ == '__main__':
    unittest.main()
