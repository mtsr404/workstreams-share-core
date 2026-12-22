"""本人の発言を 1 本の記録に残し、さかのぼって片付いたかを突き合わせることのテスト。
会話の記録の形はエージェントのアダプターが読む。ここでは試しのアダプター (一般の形の行をそのまま書いた記録) に置き換えて、コアの集め方と突き合わせ方を確認する。
本物の記録の形・実行環境が入れる文・個人の中継の頭の文字列での確認はエージェントのアダプターのテスト"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import agent  # noqa: E402
import layers  # noqa: E402
import coord_owner_words as ow  # noqa: E402

NOW = time.time()


def rec(uid, text, ago=7200, kind='user'):
    """記録の 1 行 (agent.transcript_row の一般の形)"""
    return {'id': uid, 'at': int(NOW - ago), 'role': kind, 'side': False, 'meta': False, 'summary': False,
            'blocks': [{'type': 'text', 'text': text}], 'finished': []}


def fake_files(name, roots=None):
    """試しの記録の保存先: <フォルダ>/< worktree の名前>/*.jsonl"""
    import glob
    return [p for r in roots or () for p in glob.glob(os.path.join(r, name, '*.jsonl'))]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.root = os.path.join(self.dir, 'records')
        for name, value in (('WORDS', 'w.jsonl'), ('TRACE', 't.json'), ('OFFSETS', 'o.json'), ('ANSWERS', 'a.json'), ('DASH', ''), ('STATE', 's.json')):
            p = mock.patch.object(ow, name, os.path.join(self.dir, value))
            p.start()
            self.addCleanup(p.stop)
        for name, value in (('transcript_row', lambda line: json.loads(line) if line.strip() else None), ('transcript_files', fake_files)):
            p = mock.patch.object(agent, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.config = {'children': {'child-a': 's'}, 'auditor': 'audit', 'run_id': 'r'}
        self.registry = {'coordinator_worktree': '/x/coord-main'}

    def write_transcript(self, place, records, name='s.jsonl', mode='w'):
        d = os.path.join(self.root, place)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), mode) as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def collect(self):
        return ow.collect(self.config, roots=[self.root], now_s=NOW, registry=self.registry)


class Collect(Base):
    def test_owner_words_from_every_session_once_and_only_new_lines(self):
        self.write_transcript('coord-main', [rec('u1', '凡例の色はいくつ?'),
                                              rec('u3', 'ダッシュボードからの自動通知です'), rec('u7', '窓口からです。\n線を太くして'), rec('u8', f'窓口の{ow.layers.scripts_word()}からの自動の通知です'), rec('u10', f'あなたは 凡例 の{layers.child_word()}です。y'), rec('u11', 'SCALE-DUE 3 件 目盛り'), rec('u12', '本人の答え: 「三色で」'), rec('a1', '塗ります', kind='assistant')])
        self.write_transcript('child-a', [rec('u4', '縮尺の目盛りは何段階?')])
        self.write_transcript('other-run', [rec('u5', '外の取り組みの発言')])
        self.assertEqual(self.collect(), 2)
        rows = ow.read_rows()
        self.assertEqual({r['text'] for r in rows}, {'凡例の色はいくつ?', '縮尺の目盛りは何段階?'})
        self.assertEqual({r['place'] for r in rows}, {'coord-main', 'child-a'})
        self.assertEqual(self.collect(), 0)
        self.write_transcript('coord-main', [rec('u6', '目盛りは五段階で')], mode='a')
        self.assertEqual(self.collect(), 1)

    def test_answer_notes_from_the_dashboard(self):
        with open(ow.ANSWERS, 'w') as f:
            json.dump([{'question_id': 'dup', 'choices': ['1'], 'note': '凡例を左上に寄せて', 'at': time.strftime('%Y-%m-%d %H:%M:%S')},
                       {'question_id': 'x', 'choices': ['A'], 'note': '', 'at': time.strftime('%Y-%m-%d %H:%M:%S')}], f, ensure_ascii=False)
        self.assertEqual(self.collect(), 2)  # 選択だけの答えも、要求の元の言葉として残す (片付きの判定には回さない)
        rows = ow.read_rows()
        self.assertIn('[チケット dup への答え]', rows[0]['text'])
        self.assertEqual([bool(r.get('choice_only')) for r in rows], [False, True])

    def test_old_answers_are_taken_in_but_not_judged(self):
        """7 日より古い答えも、答えを集め始める前の答えが記録に入るよう取り込むが、片付いたかの確認には回さない"""
        old = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() - 30 * 86400))
        now = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(ow.ANSWERS, 'w') as f:
            json.dump([{'question_id': 'old', 'choices': ['コメント'], 'note': '凡例を左上に寄せて', 'at': old},
                       {'question_id': 'new', 'choices': ['コメント'], 'note': '色を薄くして', 'at': now}], f, ensure_ascii=False)
        self.assertEqual(self.collect(), 2)
        rows = {r['item']: r for r in ow.read_rows()}
        self.assertTrue(rows['old'].get('late'))
        self.assertFalse(rows['new'].get('late'))
        later = time.time() + 3600  # 30 分より新しい発言は確認しないので、時刻を進めて見る
        self.assertEqual([r['item'] for r in ow.open_words(ow.read_rows(), {}, later)], ['new'])
        self.assertEqual(self.collect(), 0)  # 2 回目は足さない


class DashboardAfter(Base):
    def test_relay_and_later_version_of_the_item_count_as_the_reply(self):
        at = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - 7200))
        later = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - 3600))
        with open(ow.ANSWERS, 'w') as f:
            json.dump([{'question_id': 'dup', 'choices': [], 'note': '縮尺の目盛りを細かく。急ぎで', 'at': at}], f, ensure_ascii=False)
        with open(os.path.join(self.dir, 'events.jsonl'), 'w') as f:
            f.write(json.dumps({'kind': 'coord_send', 'at': later, 'child': 'child-a', 'body': '【本人の言葉】 > 縮尺の目盛りを細かく。急ぎで → 目盛りを足して'}, ensure_ascii=False) + '\n')
        with open(ow.STATE, 'w') as f:
            json.dump({'questions': [{'id': 'dup', 'why': 'あなたの「縮尺の目盛りを細かく」に答えて: 目盛りを十段階にした', 'revised_at': later}]}, f, ensure_ascii=False)
        self.collect()
        w = ow.read_rows()[0]
        text = ow.after_text(w)
        self.assertIn('窓口→child-a', text)
        self.assertIn('目盛りを十段階にした', text)


class Trace(Base):
    def setUp(self):
        super().setUp()
        self.write_transcript('coord-main', [rec('u1', '縮尺は何分の一?'), rec('u2', '地図の川を青くして'),
                                              rec('b2', '地図の川は水色に塗り直した', kind='assistant'), rec('u3', '了解'),
                                              rec('u4', 'いま書いた追加の依頼', ago=60)])
        self.collect()
        self.ids = {r['text']: r['id'] for r in ow.read_rows()}

    def judge(self, prompt):
        return json.dumps({'words': [
            {'id': self.ids['縮尺は何分の一?'], 'state': 'open', 'left': '縮尺をまだ答えていない', 'to': '窓口'},
            {'id': self.ids['地図の川を青くして'], 'state': 'handled', 'evidence': '川は水色に塗り直した'},
            {'id': self.ids['了解'], 'state': 'no_action'}]}, ensure_ascii=False)

    def test_open_handled_and_no_action_with_evidence_from_the_material(self):
        out = ow.trace(run=self.judge, now_s=NOW, state={})
        got = {w['text']: r['state'] for w, r in out}
        self.assertEqual(got, {'縮尺は何分の一?': 'open', '地図の川を青くして': 'handled', '了解': 'no_action'})  # 30 分より新しい依頼は突き合わせない
        left = ow.left_words()
        self.assertEqual([w['text'] for w, _ in left], ['縮尺は何分の一?'])
        self.assertEqual(ow.trace(run=lambda p: self.fail('6 時間は突き合わせ直さない'), now_s=NOW + 60, state={}), [])

    def test_word_written_in_a_ledger_row_is_routed_to_that_row_without_judging(self):
        """発言の id を含むタスクがあれば、判定役に聞かずに、そのタスクへ渡した発言として扱う"""
        wid = self.ids['地図の川を青くして']
        state = {'ledger': {'unassigned': [{'id': 'W-river-blue', 'what': f'地図の川を青くする ({wid})'}]}}
        seen = []
        out = ow.trace(run=lambda p: seen.append(p) or self.judge(p), now_s=NOW, state=state)
        got = {w['id']: r for w, r in out}
        self.assertEqual((got[wid]['state'], got[wid]['ref']), ('routed', 'W-river-blue'))
        self.assertTrue(all(f'"id": "{wid}"' not in p for p in seen))  # 判定役へ渡す発言の一覧には入れない (タスクの本文としては材料に出る)

    def test_made_up_evidence_stays_open(self):
        fake = lambda p: json.dumps({'words': [{'id': i, 'state': 'handled', 'evidence': '材料に無い文'} for i in self.ids.values()]}, ensure_ascii=False)
        out = ow.trace(run=fake, now_s=NOW, state={})
        self.assertTrue(all(r['state'] == 'open' for _, r in out))

    def test_words_without_a_verdict_are_left_for_the_next_run(self):
        partial = lambda p: json.dumps({'words': [{'id': self.ids['了解'], 'state': 'no_action'}]}, ensure_ascii=False)
        out = ow.trace(run=partial, now_s=NOW, state={})
        self.assertEqual([w['text'] for w, _ in out], ['了解'])
        self.assertEqual(ow.left_words(), [])
        self.assertEqual(len(ow.open_words(ow.read_rows(), json.load(open(ow.TRACE)), NOW)), 2)

    def test_evidence_survives_small_copy_changes_but_not_inventions(self):
        body = '縮尺の目盛りを 3 人の担当に分けて描いています。child-d に塗らせる部分**（線の色は元のまま残しました）'
        self.assertTrue(ow.evidence_in('縮尺の目盛りを、3 人の担当に分けて描いています', body))
        self.assertTrue(ow.evidence_in('child-d に塗らせる部分（線の色は元のまま残しました）', body))
        self.assertFalse(ow.evidence_in('目盛りの数を数えて返しました', body))
        self.assertFalse(ow.evidence_in('', body))

    def test_mark_by_hand(self):
        ow.trace(run=self.judge, now_s=NOW, state={})
        ow.mark([self.ids['縮尺は何分の一?']], 'handled', '縮尺を返した')
        self.assertEqual(ow.left_words(), [])


class LedgerSaidDone(Base):
    """担当がタスクに w-… 済み と書いた発言は、発言の記録の側でも片付いたとして閉じる"""

    def test_said_done_words_are_closed_and_not_yet_words_stay(self):
        status = ('2015-03-16 14:00 child-b: W-map-legend 済み: w-0000000001・w-0000000002 (二つとも凡例の色の依頼) 済み #123 で塗った'
                  ' / w-0000000003 済み 凡例の枠を細くした / w-0000000004 まだ: 色見本が 1 枚足りない / w-0000000005 は見本待ち')
        state = {'ledger': {'found': [{'id': 'W-map-legend', 'status': status}]}}
        trace = {w: {'state': 'open'} for w in ('w-0000000001', 'w-0000000002', 'w-0000000003', 'w-0000000004', 'w-0000000005')}
        trace['w-00000000f1'] = {'state': 'handled'}
        with open(ow.TRACE, 'w') as f:
            json.dump(trace, f)
        self.assertEqual(ow.close_said_done(state), ['w-0000000001', 'w-0000000002', 'w-0000000003'])
        t = json.load(open(ow.TRACE))
        self.assertEqual({w for w, r in t.items() if r['state'] == 'open'}, {'w-0000000004', 'w-0000000005'})
        self.assertIn('#123', t['w-0000000001']['evidence'])
        self.assertEqual(ow.close_said_done(state), [])

    def test_words_said_done_in_a_report_are_closed(self):
        with open(ow.TRACE, 'w') as f:
            json.dump({'w-0000000011': {'state': 'open'}, 'w-0000000012': {'state': 'open'}}, f)
        reports = {'child-b': [{'at': '2015-03-16 13:01', 'text': 'w-0000000011 済み: 凡例の色を三色にした'}],
                   'child-a': [{'at': '2015-03-16 13:03', 'text': 'W-map-scale / w-0000000012 残り: 縮尺の目盛りがまだ'}]}
        self.assertEqual(ow.close_said_done({}, reports), ['w-0000000011'])
        self.assertIn('child-b の報告 03-16 13:01', json.load(open(ow.TRACE))['w-0000000011']['evidence'])

    def test_ids_only_mentioned_in_the_explanation_are_not_closed(self):
        self.assertEqual(ow.done_ids_in('w-0000000003 済み 色を一段薄くした (w-0000000006 の案は見送り)'), ['w-0000000003'])
        self.assertEqual(ow.done_ids_in('w-0000000004・w-0000000006 済み 凡例は消した (w-0000000005 を参照)'), ['w-0000000004', 'w-0000000006'])
        self.assertEqual(ow.done_ids_in('済み: w-00000000f1'), ['w-00000000f1'])
        self.assertEqual(ow.done_ids_in('w-00000000f2 は見本待ち'), [])


class DispatchBriefIsNotOwnerWords(unittest.TestCase):
    def test_worker_brief_is_skipped(self):
        # 窓口が担当を立てたときの依頼の文を本人の発言として拾わない
        self.assertTrue(ow.not_owner().match(f'あなたは 地図づくり の窓口 ({layers.parent_word()}) の担当です。child-e は凡例を'))
        self.assertFalse(ow.not_owner().match('凡例の担当は誰?'))


class Routed(Base):
    """渡し先へ渡しただけの発言は片付いたにしない。タスクやチケットが開いたままなら、まだ残りとして扱う"""

    def test_trace_keeps_routed_words_with_their_ref(self):
        state = {'ledger': {'human': [{'id': 'H-scale-bar', 'what': '縮尺の帯', 'status': '縮尺の帯の PR #45 は見直し待ち'}]}, 'todo': []}
        w = {'id': 'w-1', 'at': '2015-03-11 10:00:01', 'place': 'coord-main', 'text': '縮尺の帯は入った?', 'uuid': 'u', 'path': ''}
        with open(ow.WORDS, 'w') as f:
            f.write(json.dumps(w, ensure_ascii=False) + '\n')
        judged = {'words': [{'id': 'w-1', 'state': 'routed', 'ref': 'H-scale-bar', 'evidence': '縮尺の帯の PR #45 は見直し待ち'}]}
        with mock.patch.object(ow, 'after_text', return_value=''):
            ow.trace(run=lambda p: json.dumps(judged, ensure_ascii=False), now_s=NOW, state=state)
        r = json.load(open(ow.TRACE))['w-1']
        self.assertEqual((r['state'], r['ref']), ('routed', 'H-scale-bar'))
        judged['words'][0]['ref'] = 'H-none'
        with open(ow.TRACE, 'w') as f:
            json.dump({}, f)
        with mock.patch.object(ow, 'after_text', return_value=''):
            ow.trace(run=lambda p: json.dumps(judged, ensure_ascii=False), now_s=NOW, state=state)
        self.assertEqual(json.load(open(ow.TRACE))['w-1']['state'], 'open')  # 渡し先が材料のどこにも無ければ、残りに戻す

    def test_follow_closes_or_marks_stuck(self):
        with open(ow.TRACE, 'w') as f:
            json.dump({'w-a': {'state': 'routed', 'ref': 'q-done', 'routed_s': NOW - 3600},
                       'w-b': {'state': 'routed', 'ref': 'R-open', 'routed_s': NOW - 3 * 86400},
                       'w-c': {'state': 'routed', 'ref': '#45', 'routed_s': NOW - 3 * 86400},
                       'w-d': {'state': 'routed', 'ref': 'R-open', 'routed_s': NOW - 3600}}, f)
        state = {'questions': [{'id': 'q-done'}], 'ledger': {'human': [{'id': 'R-open'}]}}
        self.assertEqual(ow.follow_routed(state, NOW, pr_state=lambda n: 'open'), (1, 2))
        t = json.load(open(ow.TRACE))
        self.assertEqual({k: v['state'] for k, v in t.items()}, {'w-a': 'handled', 'w-b': 'stuck', 'w-c': 'stuck', 'w-d': 'routed'})

    def test_stuck_is_counted_from_when_the_owner_said_it(self):
        """突き合わせを始めた日より前の発言は、突き合わせた時刻でなく本人が言った時刻から数える"""
        with open(ow.TRACE, 'w') as f:
            json.dump({'w-old': {'state': 'routed', 'ref': 'child-c', 'routed_s': NOW - 3600},
                       'w-new': {'state': 'routed', 'ref': 'child-c', 'routed_s': NOW - 3600}}, f)
        said = {'w-old': NOW - 21 * 86400, 'w-new': NOW - 7200}
        with ow.file_lock(ow.TRACE):
            self.assertEqual(ow._follow_routed({}, NOW, lambda n: 'open', said=said), (0, 1))
        t = json.load(open(ow.TRACE))
        self.assertEqual((t['w-old']['state'], t['w-new']['state']), ('stuck', 'routed'))

    def test_routed_to_a_live_child_name_says_the_tool_cannot_tell(self):
        """担当の名前に渡しただけの発言は、担当がいれば「見当たらない」でなく自動で見分けられないと出す"""
        with open(ow.TRACE, 'w') as f:
            json.dump({'w-kid': {'state': 'routed', 'ref': 'child-b', 'routed_s': NOW - 3 * 86400},
                       'w-gone': {'state': 'routed', 'ref': 'child-c', 'routed_s': NOW - 3 * 86400}}, f)
        with ow.file_lock(ow.TRACE):
            ow._follow_routed({'children': [{'key': 'child-b'}]}, NOW, lambda n: 'open', said={})
        t = json.load(open(ow.TRACE))
        self.assertIn('自動で見分けられない', t['w-kid']['left'])
        self.assertIn('見当たらない', t['w-gone']['left'])


class MergeKeepsMarks(Base):
    """突き合わせの結果を書き戻すとき、その間に手で付けた記録を上書きしない"""

    def test_marks_after_the_trace_started_are_kept(self):
        with open(ow.TRACE, 'w') as f:
            json.dump({'w-a': {'state': 'no_action', 'by': 'hand', 'checked_s': NOW + 10},
                       'w-b': {'state': 'handled', 'by': 'hand', 'checked_s': NOW - 3600},
                       'w-c': {'state': 'handled', 'by': 'follow', 'checked_s': NOW + 5}}, f)
        ow._merge_trace({'w-a': {'state': 'open', 'checked_s': NOW}, 'w-b': {'state': 'open', 'checked_s': NOW},
                         'w-new': {'state': 'open', 'checked_s': NOW}})
        t = json.load(open(ow.TRACE))
        self.assertEqual({k: v['state'] for k, v in t.items()}, {'w-a': 'no_action', 'w-b': 'open', 'w-c': 'handled', 'w-new': 'open'})


class Duplicates(Base):
    """セッションを引き継いだときのコピーに同じ発言が並んでも、1 件として扱う"""

    def test_copies_are_marked_and_not_judged_again(self):
        same = {'at': '2015-03-08 10:00:02', 'place': 'child-b', 'text': '目盛りの刻みを細かく'}
        with open(ow.WORDS, 'w') as f:
            for i, wid in enumerate(('w-1', 'w-2', 'w-3')):
                f.write(json.dumps({**same, 'id': wid, 'uuid': f'u{i}', 'path': f'p{i}'}, ensure_ascii=False) + '\n')
            f.write(json.dumps({**same, 'id': 'w-4', 'text': '川の名前', 'uuid': 'u9', 'path': 'p'}, ensure_ascii=False) + '\n')
        self.assertEqual(ow.mark_duplicates(), 2)
        t = json.load(open(ow.TRACE))
        self.assertEqual({k: v['state'] for k, v in t.items()}, {'w-2': 'no_action', 'w-3': 'no_action'})
        self.assertIn('w-1', t['w-2']['evidence'])
        self.assertEqual(ow.mark_duplicates(), 0)


if __name__ == '__main__':
    unittest.main()
