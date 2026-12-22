"""coord_transcript のテスト。窓口と担当の会話の記録から、時刻で絞った発言と本人の言葉を取り出す"""
import json
import os
import sys
import contextlib
import io
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import layers  # noqa: E402
import coord_transcript as ct  # noqa: E402


class FakeAgent:
    """試しのエージェントのインターフェース: 記録は 1 行 1 つの JSON {at, uid, kind, text}"""

    @staticmethod
    def transcript_events(path, since='', owner_only=False):
        with open(path, encoding='utf-8') as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r['at'] < since or (owner_only and r['kind'] not in ('user', 'queued')):
                    continue
                yield r['at'], r.get('uid'), r['kind'], r['text']

    @staticmethod
    def first_user_text(path):
        return next(((at, t) for at, _, k, t in FakeAgent.transcript_events(path) if k == 'user'), None)


def setUpModule():
    global _patches
    _patches = [mock.patch.object(ct.agent, name, getattr(FakeAgent, name)) for name in ('transcript_events', 'first_user_text')]
    for p in _patches:
        p.start()


def tearDownModule():
    for p in _patches:
        p.stop()


def user(text, at='2015-02-28 10:00:01', kind='user', **kw):
    return {'at': at, 'kind': kind, 'text': text, **kw}


class Classify(unittest.TestCase):
    def test_owner_words(self):
        self.assertEqual(ct.classify('user', '棚の段階はいくつ?', set()), [('本人', '棚の段階はいくつ?')])

    def test_message_from_coordinator_is_not_owner(self):
        self.assertEqual(ct.classify('user', '担当への送り文', {'担当への送り文'}), [('窓口から', '担当への送り文')])

    def test_message_absorbed_mid_turn_is_read(self):
        # 作業の途中に届いた連絡も読む (これを読まないと「届いていない」と誤る)
        self.assertEqual(ct.classify('queued', '窓口から。\n段階の数を 4 に直す', set())[0][0], '窓口から (作業の途中に届いた)')

    def test_actions_text_and_readers(self):
        self.assertEqual(ct.classify('text', '本文', set()), [('本文', '本文')])
        self.assertEqual(ct.classify('command', './coord.py todo publish item-a --answer "item-a: 4 段階"', set())[0][0], '操作')
        self.assertEqual(ct.classify('command', 'ls', set()), [])
        self.assertEqual(ct.classify('subagent', '{"prompt": "棚を数える"}', set())[0][0], ct.agent.word('subagent', '下位のエージェント'))  # 呼び名はエージェントの言葉 subagent (アダプターが無ければ一般の呼び名)

    def test_same_row_in_two_records_is_read_once(self):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for n in ('a', 'b'):
                paths.append(os.path.join(d, n))
                with open(paths[-1], 'w', encoding='utf-8') as f:
                    f.write(json.dumps(user('写った行', uid='u-0001'), ensure_ascii=False) + '\n')
            self.assertEqual([t for _, _, t in ct.read_all_events(paths, '', set())], ['写った行'])


class ReadEvents(unittest.TestCase):
    def test_since_filters(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 't')
            with open(path, 'w') as f:
                f.write(json.dumps(user('前の月の行', at='2014-08-22 09:00:01')) + '\n' + json.dumps(user('後の月の行', at='2014-09-22 09:00:01')) + '\n')
            self.assertEqual([t for _, _, t in ct.read_events(path, '2014-09-05', set())], ['後の月の行'])


class OwnerWordsAreNotMixed(unittest.TestCase):
    """担当の記録から本人の言葉を取り出すとき、ダッシュボードの自動の通知と、窓口が担当を立てたときの依頼の文は本人の言葉に入れない"""

    def test_dashboard_notice_and_dispatch_are_not_owner(self):
        self.assertEqual(ct.classify('user', 'ダッシュボードからの自動通知です (本人の指示ではありません)。x', set()), [])
        dispatch = f'あなたは 在庫 の窓口 ({layers.parent_word()}) の担当です。child-a の受け持ちは…'
        self.assertEqual(ct.classify('user', dispatch, set())[0][0], '窓口から')

    def write(self, d, name, rows):
        path = os.path.join(d, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)
        return path

    def test_first_prompt_after_naming_session_is_found(self):
        with tempfile.TemporaryDirectory() as d:
            naming = self.write(d, 'a.jsonl', [user('ダッシュボードからの自動通知です。題を付ける')])
            work = self.write(d, 'b.jsonl', [user('棚の数え方を調査して (頭書きの無い依頼の文)'), user('段階の数は 4 で')])
            firsts = [(ct.first_user_entry(p) or (None, None))[1] for p in (naming, work)]
            self.assertEqual(next(t for t in firsts if t and ct.incoming(t, set(), '')), '棚の数え方を調査して (頭書きの無い依頼の文)')

    def run_main(self, d, name, children):
        os.makedirs(os.path.join(d, 'coord'), exist_ok=True)
        with open(os.path.join(d, 'coord', 'config.json'), 'w') as f:
            json.dump({'children': children, 'coordinator_worktree': '/w/coord-main'}, f)
        paths = [self.write(d, 'naming.jsonl', [user('ダッシュボードからの自動通知です。題を付ける')]),
                 self.write(d, 'work.jsonl', [user('棚の数え方を調査して'), user('段階の数は 4 で', at='2015-02-28 11:00:01')])]
        out = os.path.join(d, 'ow.md')
        with mock.patch.object(ct, 'transcript_paths', return_value=paths), \
                mock.patch.object(sys, 'argv', ['coord-transcript', name, '--who', 'owner', '--out', out, '--coord-dir', os.path.join(d, 'coord')]), \
                contextlib.redirect_stdout(io.StringIO()):
            ct.main()
        return open(out, encoding='utf-8').read()

    def test_dispatch_is_dropped_only_for_the_coordinators_children(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertNotIn('棚の数え方を調査して', self.run_main(d, 'child-a', {'child-a': 'sid'}))
        with tempfile.TemporaryDirectory() as d:
            # 窓口の担当でないセッションは本人が始めたものなので、最初の発言も本人の言葉に数える
            self.assertIn('棚の数え方を調査して', self.run_main(d, 'own-session', {'child-a': 'sid'}))

    def test_archived_child_still_drops_the_dispatch(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'coord', 'dashboard'))
            with open(os.path.join(d, 'coord', 'dashboard', 'state.json'), 'w') as f:
                json.dump({'children_archived': [{'key': 'old-child'}]}, f)
            self.assertNotIn('棚の数え方を調査して', self.run_main(d, 'old-child', {}))

    def test_broken_state_does_not_stop_the_reader(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'coord', 'dashboard'))
            with open(os.path.join(d, 'coord', 'dashboard', 'state.json'), 'w') as f:
                f.write('[]')
            self.assertIn('段階の数は 4 で', self.run_main(d, 'child-a', {'child-a': 'sid'}))

    def test_out_writes_only_owner_words_with_times(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, 'owner-words.md')
            ct.write_owner_words(out, 'child-p', [('2015-03-05 10:00:03', '本人', '列の幅をそろえて')])
            text = open(out, encoding='utf-8').read()
        self.assertIn('## 03/05 10:00\n\n列の幅をそろえて', text)
        self.assertNotIn('題を付ける', text)  # 本人の言葉でない行は書かない


class ShortenSaysItWasCut(unittest.TestCase):
    """切った報告には切ったと書く (切られた報告を全文と思い込んで誤って指摘しないように)"""

    def test_long_text_says_it_was_cut(self):
        out = ct.shorten('あ' * 1000)
        self.assertTrue(out.startswith('あ' * 400))
        self.assertIn('全 1000 字のうち 400 字。全文は --full', out)

    def test_short_text_is_unchanged(self):
        self.assertEqual(ct.shorten('段階は  4 つ\nある'), '段階は 4 つ ある')


if __name__ == '__main__':
    unittest.main()
