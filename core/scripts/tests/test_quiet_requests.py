"""途中に本人の不満があった依頼を、直した後の様子で閉じる・開き直す (coord_quiet と、済みにする判定・閉じる条件・監視のつなぎ)。
本物のモデルは呼ばず、答えを差し替える"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_op_guard as guard  # noqa: E402
import coord_quiet as cq  # noqa: E402
import coord_requests as cr  # noqa: E402
from fakes import FakeLayers  # noqa: E402

NOW = time.mktime((2030, 1, 9, 12, 0, 0, 0, 0, -1))
NOT_DONE = '{"not_done": true, "which": "C", "where": "受け入れた答えが無い"}'
DONE = '{"not_done": false, "which": ""}'


def at(hours):
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(NOW - hours * 3600))


class Quiet(unittest.TestCase):
    """依頼 r-1 棚のラベル: 60 時間前に頼み、50 時間前に不満、40 時間前に row-a を直して閉じた"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.dash = tmp.name, os.path.join(tmp.name, 'dashboard')
        os.makedirs(self.dash)
        self.words = [{'id': 'w-a', 'at': at(60), 'text': '棚のラベルを大きく'}, {'id': 'w-b', 'at': at(50), 'text': 'ラベルがまだ小さい'}]
        self.row = {'id': 'r-1', 'what': '棚のラベルを大きくする', 'state': 'open', 'kind': '依頼', 'tasks': ['ledger:row-a'], 'words': ['w-a', 'w-b'],
                    'opened_at': at(60), 'touched_at': at(50)}
        self.state = {'ledger_done': [{'id': 'row-a', 'what': 'ラベル', 'closed_how': 'verified', 'verified': True, 'closed_at': at(40), 'evidence': '棚で見た'}]}
        self.answers, self.events, self.calls, self.replies = [], [], [], []
        layer = FakeLayers(personal={'layer.json': {'op_guard_model': '軽い', 'op_guard_model_2': '強い'}})
        layer.__enter__()
        self.addCleanup(layer.__exit__, None, None, None)
        p = mock.patch.object(cr, 'pr_fact', lambda ref, *a, **k: None)
        p.start()
        self.addCleanup(p.stop)

    def ask(self, text, name):
        self.calls.append((name, text))
        got = self.replies.pop(0)
        if isinstance(got, Exception):
            raise got
        return got, 0.0

    def save(self):
        for name, rows in (('requests.json', {'since': at(100), 'rows': [self.row]}), ('state.json', self.state), ('answers.json', self.answers)):
            with open(os.path.join(self.dash, name), 'w') as f:
                json.dump(rows, f, ensure_ascii=False)
        for name, rows in (('owner-words.jsonl', self.words), ('events.jsonl', self.events)):
            with open(os.path.join(self.dash, name), 'w') as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)

    def done(self, evidence, *replies):
        self.save()
        self.replies, self.calls = list(replies), []
        guard.QUIET_NOTES.clear()
        return guard.decide(f"coord request done r-1 --evidence '{evidence}'", self.dir, None, ask=self.ask, now_s=NOW)

    def test_a_fix_without_a_new_complaint_for_a_day_closes_without_an_acceptance(self):
        self.assertIsNone(self.done('row-a で直した', NOT_DONE, NOT_DONE, DONE))
        self.assertIn('その後 40 時間、同じ事への本人の不満は無い', self.calls[-1][1])
        self.assertIn(cq.NOTE, guard.quiet_note('r-1'))
        self.assertEqual(guard.quiet_note('r-2'), '')

    def test_a_pass_in_the_first_look_leaves_no_note(self):
        self.assertIsNone(self.done('row-a で直した', DONE))
        self.assertEqual((len(self.calls), guard.quiet_note('r-1')), (1, ''))

    def test_less_than_a_day_still_stops_and_says_when(self):
        self.state['ledger_done'][0]['closed_at'] = at(10)
        stop = self.done('row-a で直した', NOT_DONE, NOT_DONE)
        self.assertIn(at(-14)[:16] + ' まで', stop)

    def test_a_fix_before_the_last_complaint_or_not_named_does_not_count(self):
        self.assertIn('根拠に書く', self.done('直した', NOT_DONE, NOT_DONE))  # 直した物が入った記録を根拠に書いていない
        self.words.append({'id': 'w-c', 'at': at(30), 'text': 'また小さい'})
        self.row['words'].append('w-c')
        self.assertIn('根拠に書く', self.done('row-a で直した', NOT_DONE, NOT_DONE))
        self.words[-1]['choice_only'] = True  # 選択だけの答えは、直した後の不満に数えない
        self.assertIsNone(self.done('row-a で直した', NOT_DONE, NOT_DONE, DONE))

    def test_an_unlinked_complaint_after_the_fix_stops(self):
        self.words += [{'id': 'w-x', 'at': at(20), 'text': 'ラベル、また小さくなってるぞ'}, {'id': 'w-y', 'at': at(19), 'text': '床の色は?'}]
        hit = '{"hits": [{"word": "w-x", "request": "r-1", "why": "同じラベル"}, {"word": "w-zz", "request": "r-1"}]}'
        stop = self.done('row-a で直した', NOT_DONE, NOT_DONE, hit, hit)
        self.assertIn('w-x 同じラベル', stop)
        self.assertNotIn('w-zz', stop)  # 渡していない言葉の id は数えない
        self.assertNotIn('床の色', self.calls[-1][1])  # 2 段階目は当たった言葉だけを読む
        # 2 段階目が外せば、不満は無い
        self.assertIsNone(self.done('row-a で直した', NOT_DONE, NOT_DONE, hit, '{"hits": []}', DONE))

    def test_a_fix_of_another_thing_still_stops(self):
        stop = self.done('row-a で直した', NOT_DONE, NOT_DONE, '{"not_done": true, "which": "A"}', '{"not_done": true, "which": "A", "where": "棚でなく床"}')
        self.assertIn('棚でなく床', stop)
        self.assertEqual(guard.quiet_note('r-1'), '')

    def test_numbers_in_the_evidence_are_opened_for_the_judge(self):
        self.answers = [{'question_id': 'ask-a', 'choices': ['大きいラベル'], 'note': '', 'at': at(45)}, {'question_id': 'ask-b', 'note': '先の答え', 'at': at(-1)}]
        self.state['questions'] = [{'id': 'ask-a', 'title': 'ラベルの形'}]
        self.events = [{'op': 'add', 'id': 'ev-7', 'at': at(39), 'kind': 'child_flag', 'subject': '入れた', 'body': 'INSTALL_APPLIED'},
                       {'op': 'add', 'id': 'ev-8', 'at': at(38), 'kind': 'coord_send', 'body': 'INSTALL_APPLIED を頼む'}]
        self.save()
        said, other = cq.refs('d0 と answers[1] と ev-7 と row-a', self.dash, self.state, self.answers, at(0))
        self.assertEqual([t for _, t in said], ['[チケット「ラベルの形」への答え] 選択: 大きいラベル / '])  # 先の時刻の答えは渡さない
        self.assertEqual([x.split()[0] for x in other], ['ev-7', '閉じたタスク'])
        self.assertIsNone(self.done('d0', DONE))
        self.assertIn('大きいラベル', self.calls[0][1])
        fix = lambda ev: (cq.quiet_fix(self.row, ev, self.dash, self.state, self.words, cr.pr_fact, NOW) or {}).get('fix')  # noqa: E731
        self.assertEqual((fix('ev-7'), fix('ev-8')), ('ev-7 の記録で入った', None))  # 窓口の依頼の文は、入れた記録に数えない

    def test_only_a_later_look_at_the_effect_does_not_hold_a_request(self):
        look = {'id': 'row-b', 'what': 'ラベルの効き目を数える', 'needs': '月末に効き目を見て、続けるかを決める', 'revisit_at': at(-200)}
        row = {**self.row, 'tasks': ['ledger:row-b']}
        left = lambda **kw: cr.finish_error(row, '版 4 を配った', {'ledger': {'found': [{**look, **kw}]}}, lambda p: None)  # noqa: E731
        real = cr.effect_only
        with mock.patch.object(cr, 'effect_only', lambda r, now_s: real(r, NOW)):
            self.assertIsNone(left())
            self.assertIn('row-b', left(revisit_at=at(1)))  # 見る日が来ていれば今の仕事
            self.assertIn('row-b', left(needs='効き目を見て、ラベルを直す'))
            self.assertIn('row-b', left(what='ラベルの表', needs='客の進みを見る'))

    def closed(self, by):
        self.row.update(state='done', closed={'at': at(5), 'by': by})
        return {'rows': [self.row], 'none': {}, 'no_request': {}}

    def test_a_new_complaint_reopens_once_and_words_are_read_once(self):
        data = self.closed('row-a / ' + cq.NOTE)
        self.words += [{'id': 'w-old', 'at': at(6), 'text': '閉じる前の話'}, {'id': 'w-x', 'at': at(1), 'text': 'またラベルが小さい'}]
        hit = '{"hits": [{"word": "w-x", "request": "r-1", "why": "同じラベル"}]}'
        self.replies = [RuntimeError('呼べない'), hit, hit]
        with self.assertRaises(RuntimeError):
            cq.new_complaints(data, self.words, NOW, self.dash, self.ask)
        hits = cq.new_complaints(data, self.words, NOW, self.dash, self.ask)  # 失敗した回の言葉は、もう一度見る
        self.assertNotIn('閉じる前の話', self.calls[-1][1])
        self.assertEqual(cq.reopen(data, hits, NOW), ['r-1'])
        self.assertEqual((self.row['state'], self.row['words'][-1], self.row['turn']['who']), ('open', 'w-x', 'none'))
        self.assertIn(cq.NOTE, self.row['reopened'][0]['by'])
        self.closed('row-a / ' + cq.NOTE)
        self.assertEqual(cq.new_complaints(data, self.words, NOW, self.dash, self.ask), [])  # 見た言葉ではモデルを呼ばない

    def test_other_closings_are_not_watched(self):
        self.words.append({'id': 'w-x', 'at': at(1), 'text': 'またラベルが小さい'})
        self.assertEqual(cq.new_complaints(self.closed('row-a'), self.words, NOW, self.dash, self.ask), [])
        self.assertEqual(self.calls, [])

    def test_the_result_of_a_quiet_closing_points_to_the_fix_not_to_the_complaint(self):
        self.words[1]['item'] = 'ask-a'
        self.closed(f'ev-7 で直した / {cq.NOTE}')
        got = cr.result_of({**self.row, 'tasks': ['item:ask-a']}, {}, [], self.words, lambda p: None, [], NOW)
        self.assertEqual((got['kind'], got['evidence']), ('出した', ['ev-7']))


if __name__ == '__main__':
    unittest.main()
