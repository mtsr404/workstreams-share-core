"""チケットの返事 (reply) が作業中の通知 (担当に調査させている・結果が来たら返す・作り直す予告) なら、チケットを本人の一覧へ出し直さず待ちへ移す。
返事が答えかどうかは文の形で見分ける (使役の形・待たせる言い方・先の約束・予定の言い方。言い切った答えで始まる返事と、済んだことで終わる返事は答え)。
待ちのチケットは返事を答えに書き直すと一覧へ戻り、2 時間たつと窓口へ通知する。本人の質問に返事の無いまま閉じることは止める"""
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

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import layers  # noqa: E402
import coord  # noqa: E402
import coord_common as cc  # noqa: E402
import sync_live  # noqa: E402

PLAN = '担当に、ほかの集計の表が合計の行をどこに置いているかを洗い出させ、同じ置き方で構築し直させます。構築し直した表を今の表と並べて出します'
ANSWER = '件数の列は残し、合計だけ太字にします'


MERGED = mock.patch('coord_requests.pr_fact', lambda ref: {'state': 'merged'})

class ProgressReply(unittest.TestCase):
    def test_progress_notices_and_answers(self):
        for text in ('担当に集計の元を調査させています', '件数を数えさせる。結果が出たら返します', 'kid-h に表の元を頼んでいます。分かり次第、列を足します',
                     '週ごとの件数を問い合わせています', f'{layers.child_word()}に並べ方の見本を渡して、返事を待つ段階です'):
            self.assertTrue(cc.is_progress_reply(text), text)
        for text in (ANSWER, '入れられません。週の表は 5 列までです', '#101 で直りました'):
            self.assertFalse(cc.is_progress_reply(text), text)


class ProgressReplyParaphrases(unittest.TestCase):
    # 使役の作業中の形は、動詞の一覧でなく形で拾う (一覧にすると、載っていない動詞で抜ける)
    def test_causative_in_any_verb(self):
        for text in ('書き出させています', '並べ替えさせています', '選ばせています', f'{layers.child_word()}に見出しの候補を並べさせております', '夕方までお待ちください',
                     'お待たせしております。担当に件数を数えさせています', '件数はしばらくかかります',
                     # 2 文目の使役 (描かせています) と、3 文目の先の約束 (仕上がったら…書き直します) も拾う
                     '表を二つに分ける案に変えます。分けた表の下書きを担当に描かせています。仕上がったらチケットの本文を書き直します',
                     '集計の取り方を変えます。新しい表が揃い次第、チケットを出し直します'):
            self.assertTrue(cc.is_progress_reply(text), text)

    def test_not_causative_or_done(self):
        for text in ('週の区切りを月曜に合わせています', '担当の全員に通知しています', '件数の突き合わせは済ませています', '担当に数え直させ、合計は表の下に足しました',
                     'その列は消していません。見出しの単位が抜けていました。単位を書き足させています'):  # 言い切った答えで始まる返事の後ろの作業中の一言は見ない
            self.assertFalse(cc.is_progress_reply(text), text)


class PlanReplies(unittest.TestCase):
    # 作り直し・調査・出し直しを予告する返事も作業中と数え、次の返事が来るまでチケットを一覧から外しておく
    def test_plans_are_in_progress_in_any_sentence(self):
        for text in (PLAN, '表ごと構築し直します', '担当 H に任せるやり方に変えます', '担当に見出しを縮めさせ、表を添えて聞き直します',
                     '分かりました。合計の行は、置き場所から書き直させます。ほかの表を見て、案を表で出します',
                     '件数を頭から測り直させる。表にして出し直す'):
            self.assertTrue(cc.is_progress_reply(text), text)

    def test_answers_stay_answers(self):
        for text in ('下限は 3 件です', ANSWER, '案 2 で進めます', '列を直しますか？'):
            self.assertFalse(cc.is_progress_reply(text), text)


class DoneFirstReply(unittest.TestCase):
    # 最初の文でチケットを直したと言い切った返事は、後ろの別の件の作業中の一言で待ちに残さない
    # (待ちに残すと、担当は返事が届いていないと見て同じ下書きを送り直す)
    def test_done_first_then_side_note(self):
        for text in ('凡例の色を、薄い背景でも読める濃さにして地図の上に入れました。印刷すると色が薄くなる件は、専任の担当が原因を調査しています。',
                     '合計の行を表の下に足しました。週の区切りの件は担当に確認させています',
                     '担当に確認させ、結果は本文に足しました！ 開く先の件は担当が調査しています'):
            self.assertFalse(cc.is_progress_reply(text), text)
            self.assertIsNone(cc.progress_hit(text), text)
        # 直したことの言い切りでない・同じチケットの残りがある返事は、今までどおり待ちへ移す
        for text in ('ご指摘を受け入れました。担当に作り直させています', '表を直しました。ただし合計の行はまだで、担当に作り直させています',
                     '確認して足しました。お待ちください'):
            self.assertTrue(cc.is_progress_reply(text), text)
        # 窓口に見せる言い回しは、文の中で先に出るもの
        self.assertEqual(cc.progress_hit('しばらくかかります。担当に調査させています'), 'しばらくかかり')
        # 「分かりました」は直したことの言い切りではない。後ろの予定で待ちへ移す
        self.assertTrue(cc.is_progress_reply('分かりました。合計の行は、置き場所から書き直させます'))
        self.assertIn('調査させ', cc.progress_hit('担当に集計の元を調査させています'))


class WaitingFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        item = {'id': 'item-w', 'kind': 'question', 'title': '週の表に合計の行を足すか', 'decide': '行を足すか', 'why': '合計が無い',
                'why_owner': '本人が選んだ並び', 'checked': '前の表を見た', 'how': '選ぶ', 'work_stage': '設計',
                'options': [{'label': '足す', 'description': 'x'}, {'label': '足さない', 'description': 'y'}]}
        with open(self.state, 'w') as f:
            json.dump({'todo': [item], 'todo_drafts': [], 'questions': []}, f, ensure_ascii=False)
        p = mock.patch.object(coord, 'STATE', self.state)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(coord, 'item_errors', return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def edit(self, field, value, show=False):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            coord.todo_edit(argparse.Namespace(id='item-w', field=field, value=value, json=False, show=show))
        return out.getvalue()

    def read(self):
        with open(self.state) as f:
            return json.load(f)

    def test_set_file_replaces_several_fields_and_checks_once(self):
        """欄を 1 つずつ替えると、まだ替えていない欄との組で検査に止められる。set-file は複数の欄をまとめて替え、検査を 1 回だけ流す"""
        def stale(t):  # 本文だけ新しく、選択肢が古いままの組を止める試しの検査
            return ['本文と選択肢が食い違う (試し)'] if t.get('why') == '合計は表の下に置く' and t['options'][0]['label'] == '足す' else []
        with mock.patch.object(coord, 'item_errors', side_effect=stale):
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.edit('why', '合計は表の下に置く')  # 1 欄だけ替えると止まる
            path = os.path.join(os.path.dirname(self.state), 'set.json')
            with open(path, 'w') as f:
                json.dump({'why': '合計は表の下に置く', 'options': [{'label': '下に置く', 'description': 'z'}, {'label': '上に置く', 'description': 'w'}]}, f, ensure_ascii=False)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                coord.todo_edit(argparse.Namespace(id='item-w', field=None, value=None, json=False, show=False, set_file=path))
        t = self.read()['todo'][0]
        self.assertEqual((t['why'], t['options'][0]['label']), ('合計は表の下に置く', '下に置く'))
        self.assertIn('item-w.why', out.getvalue())
        self.assertIn('item-w.options', out.getvalue())

    def test_a_question_is_not_brought_back_with_the_template_reply(self):
        """本人の質問に、作り直したことと題だけの返事では、待ちから一覧へ戻さない。間に書いた作業中の通知は答えに数えない"""
        path = os.path.join(os.path.dirname(self.state), 'answers.json')
        with open(path, 'w') as f:
            json.dump([{'question_id': 'item-w', 'choices': [], 'note': '合計はどこに出るの？', 'at': '2015-03-02 05:13:47'}], f, ensure_ascii=False)
        # レイヤーの、本文を作り直したかのチェックは外す (ここで見るのは返事の欄だけ)
        with mock.patch.object(coord, 'ANSWERS', path), mock.patch.object(cc, 'remake_after_comment_errors', return_value=[]):
            self.edit('reply', '担当に合計の出し方を確認させています')
            for reply in ('作り直した: 週の表に合計の行を足すか', '作り直しました'):
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as err:
                    self.edit('reply', reply)
                self.assertIn('03/02 05:13 のコメントは質問', err.getvalue())
                self.assertEqual(self.read()['todo'], [])
            self.edit('reply', '表のいちばん下に出ます')
        self.assertEqual([t['id'] for t in self.read()['todo']], ['item-w'])

    def test_set_file_takes_a_field_off_and_remembers_whose_it_is(self):
        """値が null の欄は外す。窓口が書き換えた欄は、担当の下書きから来た欄の記録から外す。スクリプトが下書きを当てた分は窓口の言い直しに数えない"""
        with coord.StateEdit() as s:
            s['todo'][0].update(source='child_item', draft_fields=['how', 'why', 'work_stage'])
        path = os.path.join(os.path.dirname(self.state), 'set.json')

        def put(**fields):
            with open(path, 'w') as f:
                json.dump(fields, f, ensure_ascii=False)
            with contextlib.redirect_stdout(io.StringIO()):
                coord.todo_edit(argparse.Namespace(id='item-w', field=None, value=None, json=False, show=False, set_file=path))
            return self.read()['todo'][0]
        with mock.patch.dict(os.environ, {'COORD_ROUTE_SEND': '1'}):
            t = put(work_stage=None, why='合計は下', draft_fields=['how', 'why'])
        self.assertEqual((t.get('work_stage'), t['why'], t['draft_fields'], t.get('edited_by_coord')), (None, '合計は下', ['how', 'why'], None))
        self.assertNotIn('work_stage', t)
        t = put(why='合計は表の下')
        self.assertEqual((t['draft_fields'], t['edited_by_coord']), (['how'], ['why']))

    def test_a_flagged_item_waits_for_the_flag_to_be_closed(self):
        """本人が返事を差し戻して下げたチケットは、返事を書き直しただけでは戻さない (chat-flag done で戻す)。
        作業中の通知を書いても、どの差し戻しを待っているかは残す。同じ担当の開いた質問があっても、返事の書き直しは止めない"""
        with coord.StateEdit() as s:
            t = s['todo'].pop()
            t.update(reply='右に足す', waiting_since='2015-03-02 05:13:47', waiting_reason='差し戻し cf-1', flag_wait={'ids': ['cf-1'], 'reply': '右に足す', 'at': '2015-03-02 05:13:47', 'place': 1})
            s['todo_waiting'] = [t]
        with mock.patch.object(cc, 'open_question_errors', return_value=['同じ担当の質問がある']):
            self.edit('reply', '担当に合計の出し方を確認させています')
            self.assertEqual(self.read()['todo_waiting'][0]['waiting_reason'], '差し戻し cf-1')
            msg = self.edit('reply', '合計は表のいちばん下に出ます')
        self.assertIn('chat-flag done cf-1', msg)
        s = self.read()
        self.assertEqual((s['todo'], s['todo_waiting'][0]['reply']), ([], '合計は表のいちばん下に出ます'))
        self.edit('reply', '合計を出させています', show=True)
        self.assertTrue(self.read()['todo_waiting'][0]['flag_wait']['show'])

    def test_progress_reply_hides_the_item_until_the_result(self):
        msg = self.edit('reply', '担当に合計の出し方を確認させています。結果が届いたら返します')
        s = self.read()
        self.assertEqual(s['todo'], [])
        self.assertEqual(s[cc.TODO_WAITING][0]['id'], 'item-w')
        self.assertNotIn('revised_at', s[cc.TODO_WAITING][0])  # 出し直した時刻 (revised_at) は付けない
        self.assertIn('待ちへ移した', msg)
        self.assertIn('--field reply で書き直すと一覧に戻る', msg)
        # 待ちの間に作業中の通知をもう一度書いても、一覧には戻らない
        self.edit('reply', '引き続き件数を数えさせています')
        self.assertEqual(self.read()['todo'], [])
        # 担当の結果を本文 (why) だけに書いても、返事が作業中のままなので一覧に戻さない
        msg = self.edit('why', '担当の確認で、合計は表の下に置けると分かった')
        s = self.read()
        self.assertEqual(s['todo'], [])
        self.assertEqual(s[cc.TODO_WAITING][0]['why'], '担当の確認で、合計は表の下に置けると分かった')
        self.assertIn('待ちのまま', msg)
        # 返事 (reply) を答えに書き直したら、一覧へ戻して出し直す
        msg = self.edit('reply', ANSWER)
        s = self.read()
        self.assertEqual([t['id'] for t in s['todo']], ['item-w'])
        self.assertIn('revised_at', s['todo'][0])
        self.assertNotIn('waiting_since', s['todo'][0])
        self.assertIn('一覧へ戻した', msg)

    def test_done_first_reply_brings_the_item_back_and_the_worker_stops_waiting(self):
        import coord_wake
        s = self.read()
        s['todo'][0]['child'] = 'kid-a'
        with open(self.state, 'w') as f:
            json.dump(s, f, ensure_ascii=False)
        self.edit('reply', '担当に動画を撮り直させています')
        self.assertEqual([t['id'] for t in coord_wake.waiting_items(self.read(), 'kid-a')], ['item-w'])
        # 待ちのまま残したときは、どの言い回しで作業中と読んだかを窓口に出す
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.edit('reply', '引き続き件数を数えさせています')
        self.assertIn('待ちのまま (一覧に戻していない)', err.getvalue())
        self.assertIn('返事の「させています」を作業中の通知と読んだ', err.getvalue())
        msg = self.edit('reply', '凡例の色を濃くして地図の上に入れました。印刷すると色が薄くなる件は、専任の担当が原因を調査しています。')
        self.assertIn('一覧へ戻した', msg)
        self.assertEqual(coord_wake.waiting_items(self.read(), 'kid-a'), [])  # 担当の止まる前の検査も待ちと見ない

    def test_plan_reply_hides_the_item(self):
        # 作り直しを予告する返事では一覧に出し直さない
        msg = self.edit('reply', PLAN)
        self.assertEqual(self.read()['todo'], [])
        self.assertIn('待ちへ移した', msg)

    def test_answer_reply_is_shown_as_before(self):
        self.edit('reply', ANSWER)
        s = self.read()
        self.assertEqual([t['id'] for t in s['todo']], ['item-w'])
        self.assertIn('revised_at', s['todo'][0])

    def test_show_forces_listing(self):
        self.edit('reply', '担当に数えさせ、行は足さないと決めました', show=True)
        self.assertEqual([t['id'] for t in self.read()['todo']], ['item-w'])

    def test_close_refuses_while_owner_question_is_unanswered(self):
        """本人のコメントが質問なのに返事 (reply) を書かず、答えを閉じた記録にだけ書いて閉じることは止める"""
        a_path = os.path.join(os.path.dirname(self.state), 'a.json')
        with open(a_path, 'w') as f:
            json.dump([{'question_id': 'item-w', 'at': '2999-03-03 10:00:01', 'choices': [], 'note': '合計はどの列の和ですか?'}], f)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(coord, 'ANSWERS', a_path), self.assertRaises(SystemExit):
            coord.todo_close(argparse.Namespace(id='item-w', note='件数の列の和だと答えた', answered_in=None))
        self.assertTrue(any(t['id'] == 'item-w' for k in ('todo', cc.TODO_WAITING) for t in self.read().get(k, [])))  # 閉じていない
        # 答えた場所 (answered_in) を書けば閉じられる
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(coord, 'ANSWERS', a_path), MERGED:
            coord.todo_close(argparse.Namespace(id='item-w', note='閉じる', answered_in='窓口のチャットの 3 通目', merged_pr='#12'))
        self.assertEqual(self.read()['questions'][0]['answered_in'], '窓口のチャットの 3 通目')

    def test_close_without_the_owner_deciding_makes_a_ticket_instead(self):
        a_path = os.path.join(os.path.dirname(self.state), 'a.json')
        with open(a_path, 'w') as f:
            json.dump([{'question_id': 'item-w', 'at': '2999-03-03 10:00:01', 'choices': [], 'note': 'こんなに手間をかける話じゃない'}], f)

        def close(**kw):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), mock.patch.object(coord, 'ANSWERS', a_path):
                coord.todo_close(argparse.Namespace(id='item-w', note='何も作らずに終える', answered_in=None, **kw))
        with self.assertRaises(SystemExit):
            close(owner_said='手間をかける話じゃない', left='表の合計が合わないまま')
        self.assertEqual(self.read().get('todo_drafts') or [], [])
        with self.assertRaises(SystemExit):
            close()
        s = self.read()
        self.assertTrue(any(t['id'] == 'item-w' for k in ('todo', cc.TODO_WAITING) for t in s.get(k, [])))
        self.assertEqual([(d['id'], d['closes']) for d in s['todo_drafts']], [('stop-item-w', ['item-w'])])
        with open(a_path, 'w') as f:
            json.dump([{'question_id': 'item-w', 'at': '2999-03-03 10:00:01', 'choices': [], 'note': 'もういらない'}], f)
        close(owner_said='もういらない', left='表の合計が合わないまま')
        self.assertEqual(self.read()['questions'][0]['closed_way']['how'], 'owner')

    def test_close_passes_when_the_comment_is_not_a_question(self):
        a_path = os.path.join(os.path.dirname(self.state), 'a.json')
        with open(a_path, 'w') as f:
            json.dump([{'question_id': 'item-w', 'at': '2999-03-03 10:00:01', 'choices': [], 'note': 'ひとまず、合計の行は太字にした。'}], f)
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(coord, 'ANSWERS', a_path), MERGED:
            coord.todo_close(argparse.Namespace(id='item-w', note='閉じる', answered_in=None, merged_pr='#12'))
        self.assertEqual(self.read()['questions'][0]['status'], 'closed')

    def test_waiting_item_can_be_closed_and_is_due_after_two_hours(self):
        self.edit('reply', '担当に件数を数えさせています')
        notified = {}
        now = time.time() + cc.TODO_WAITING_DUE_S + 60
        subject, body = sync_live.waiting_notification(self.read(), notified, now)
        self.assertEqual(subject, 'TODO-WAITING-DUE 1 件')
        self.assertIn('item-w', body)
        self.assertIsNone(sync_live.waiting_notification(self.read(), {}, time.time()))  # 待ちに移して 2 時間を過ぎるまでは通知しない
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(coord, 'ANSWERS', os.path.join(os.path.dirname(self.state), 'a.json')), MERGED:
            coord.todo_close(argparse.Namespace(id='item-w', note='表ごと要らなくなった', sent_checked=None, answered_in=None, merged_pr='#12'))
        s = self.read()
        self.assertEqual(s[cc.TODO_WAITING], [])
        self.assertEqual(s['questions'][0]['status'], 'closed')


if __name__ == '__main__':
    unittest.main()
