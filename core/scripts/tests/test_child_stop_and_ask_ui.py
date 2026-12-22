"""担当の止まる前の判断 (coord_turn_rules.child_stop: 待ち先の無い止まり方を止める) と、選択肢のウィンドウを出させない判断
(coord_turn_rules.ask_ui_reason) のテスト。
会話の記録の読み方と質問を送るコマンドの見分けはアダプターが持つ。ここでは試しのアダプター (一般の形の行をそのまま JSON にした記録・
質問を送るコマンドは「SEND-QUESTION」) に置き換えて、コアの判断だけを確認する。本物の記録の形での確認はエージェントのアダプターのテストにある"""
import itertools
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
sys.path.insert(0, HERE)
sys.path.insert(0, TEMPLATE)
from fakes import FakeLayers  # noqa: E402
import coord_common  # noqa: E402
import coord_turn_rules as rules  # noqa: E402
import coord_wake  # noqa: E402
import runtime  # noqa: E402

# 試しのエージェント: 記録の 1 行は一般の形の行 (agent.transcript_row の形) をそのまま JSON にしたもの
AGENT = r'''
import json
import time


def transcript_row(line):
    return json.loads(line) if line.strip().startswith('{') else None


def transcript_events(path, since='', owner_only=False):
    with open(path, encoding='utf-8') as f:
        for line in f:
            r = transcript_row(line)
            if not r:
                continue
            at = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(r['at']))
            for b in r['blocks']:
                if b['type'] == 'text':
                    kind = 'user' if r['role'] == 'user' else 'text'
                elif b['type'] == 'call' and b.get('command'):
                    kind = 'command'
                else:
                    continue
                if owner_only and kind != 'user':
                    continue
                yield at, r.get('id'), kind, b.get('text') or b.get('command')
'''

# 試しの実行環境: 質問を送るコマンドは「SEND-QUESTION」
RUNTIME = r'''
def cmd(key, **kw):
    return {'ask': 'SEND-QUESTION'}.get(key)


def pattern(key):
    return {'ask_sent': r'SEND-QUESTION', 'message_id_written': r'm-\d+'}.get(key)


def delivered_message(text):
    head, _, body = text.partition('\n')
    if not head.startswith('窓口からです。件名: '):
        return None
    subject = head.split('件名: ', 1)[1]
    return {'subject': subject, 'body': body, 'text': body, 'is_reply': subject.startswith('Re:')}
'''

T0 = time.mktime((2015, 1, 5, 11, 0, 0, 0, 0, -1))


def row(at, role, *blocks):
    return json.dumps({'id': None, 'at': at, 'role': role, 'side': False, 'meta': False, 'summary': False,
                       'blocks': list(blocks), 'finished': []}, ensure_ascii=False) + '\n'


def say(at, text):
    return row(at, 'assistant', {'type': 'text', 'text': text})


def hear(at, text):
    return row(at, 'user', {'type': 'text', 'text': text})


def send_question(at, args='--body x'):
    return row(at, 'assistant', {'type': 'call', 'id': f'c{at}', 'name': 'tool', 'input': {}, 'command': f'SEND-QUESTION {args}'})


def question_sent(at, msg_id):
    return row(at, 'user', {'type': 'result', 'call_id': f'c{at}', 'content': f'messageId={msg_id}', 'background': False})


class Base(unittest.TestCase):
    EXTRA_LAYERS = {}  # 試しのレイヤーに足す種類 (値など)

    def setUp(self):
        fl = FakeLayers(agent={'impl': AGENT}, runtime={'impl': RUNTIME}, **self.EXTRA_LAYERS)
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def file(self, *rows_):
        path = os.path.join(self.dir, f't{len(os.listdir(self.dir))}.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(rows_)
        return path


class AskUi(Base):
    """窓口・担当・監査役の会話に選択肢のウィンドウを出させない。本人がその会話で選択肢で聞くよう言ったときだけ通す
    (本人の依頼の仕方は値 owner_asked_for_choices。ここでは試しのプロジェクトのレイヤーに置く)"""
    EXTRA_LAYERS = {'project': {'layer.json': {'owner_asked_for_choices': ['ボタンで選ばせて']}}}

    def setUp(self):
        super().setUp()
        coord = os.path.join(self.dir, 'coord')
        os.makedirs(coord)
        with open(os.path.join(coord, 'config.json'), 'w') as f:
            json.dump({'auditor': 'auditor-a'}, f)
        self.reg = os.path.join(self.dir, 'local-1.json')  # 登録簿の名前は <run_id>.json (run_ の頭を仮定しない)
        p = mock.patch.object(runtime, 'worktree_path_pattern', lambda: '')  # 担当の作業場所は窓口の作業場所の隣 (コアの既定)
        p.start()
        self.addCleanup(p.stop)
        self.wt = '/x/repo'
        with open(self.reg, 'w') as f:
            json.dump({'coordinator_session': 'sess-coord', 'coord_dir': coord, 'coordinator_worktree': os.path.join(self.wt, 'coord-wt'),
                       'children': {'child-a': 'sess-a', 'auditor-a': 'sess-auditor'}}, f)

    def ask(self, sid, cwd=None, owner_said=None):
        path = self.file(hear(T0, owner_said)) if owner_said else self.file()
        return rules.ask_ui_reason(sid, cwd, path, [self.reg])

    def test_children_auditor_and_coordinator_are_denied(self):
        self.assertIn('本人に質問を出さない', self.ask('sess-a'))
        self.assertIn('SEND-QUESTION', self.ask('sess-a'))  # 質問の送り方は実行環境のコマンド
        self.assertIn('監査役', self.ask('sess-auditor'))
        self.assertIn('todo add', self.ask('sess-coord'))

    def test_without_session_the_worktree_name_finds_the_child(self):
        self.assertIn('本人に質問を出さない', self.ask(None, os.path.join(self.wt, 'child-a', 'src')))
        self.assertIn('監査役', self.ask('unknown', os.path.join(self.wt, 'auditor-a')))

    def test_owner_asking_for_choices_in_the_session_passes(self):
        self.assertIsNone(self.ask('sess-a', owner_said='この件はボタンで選ばせて'))
        self.assertIsNotNone(self.ask('sess-a', owner_said='この件は文で書いて'))

    def test_sessions_outside_the_registry_pass(self):
        self.assertIsNone(self.ask('sess-other', os.path.join(self.wt, 'other-wt')))
        self.assertIsNone(self.ask(None, '/elsewhere'))
        self.assertIsNone(self.ask(None, None))


class ChildStop(Base):
    """担当の待ち先の無い止まり方を止める (見分けは窓口のフォルダにある coord_wake.stop_reason)"""

    def setUp(self):
        super().setUp()
        self.coord = os.path.join(self.dir, 'coord')
        os.makedirs(os.path.join(self.coord, 'dashboard'))
        shutil.copy(os.path.join(TEMPLATE, 'coord_wake.py'), self.coord)
        self.state = {'children': [{'key': 'child-a', 'stage': '棚のラベルの作り直し'}], 'todo': [], 'todo_drafts': []}
        self.answers = []
        self.nth = itertools.count(1)

    def decide(self, *rows_):
        path = os.path.join(self.coord, 't.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(rows_)
        return rules.child_stop(self.coord, 'child-a', path, state=self.state, answers=self.answers)

    def test_waiting_on_coordinator_without_asking_is_blocked(self):
        reason = self.decide(hear(T0, '窓口からです。上の段階からラベルを貼る'), say(T0 + 1200, '窓口へ下書きを回しました。push は返事が来てから進めます。'))
        self.assertIsNotNone(reason)
        self.assertIn('棚のラベルの作り直し', reason)  # 担当のカードの今の段階を添える

    def test_final_text_from_the_hook_is_read_before_the_transcript(self):
        """会話記録にまだ最後の本文が書かれていないとき、記録の末尾は 1 つ前の途中の文。
        フックが受け取った最後の本文に waiting: の相手があれば止まってよい"""
        path_rows = (hear(T0, '窓口からです。上の段階からラベルを貼る'), say(T0 + 1200, 'ラベルの寸法を測っています。'))
        self.assertIsNotNone(self.decide(*path_rows))
        path = os.path.join(self.coord, 't.jsonl')
        final = 'ラベルを貼り終えました。\nwaiting: 倉庫の担当の甲さんが棚を空けること'
        self.assertIsNone(rules.child_stop(self.coord, 'child-a', path, state=self.state, answers=self.answers, final_text=final))
        self.assertIsNotNone(rules.child_stop(self.coord, 'child-a', path, state=self.state, answers=self.answers, final_text='ラベルを貼り終えました。'))

    def test_card_held_by_owner_lets_it_stop(self):
        last = say(T0, '表の集計を窓口へ回しました。')
        self.assertIsNotNone(self.decide(last))
        for stage in ('保留: 本人が棚の寸法を決めたら', '保留：本人の返事待ち', '保留 (本人が止めた)', '保留中', '保留'):
            self.state['children'][0]['stage'] = stage
            self.assertIsNone(self.decide(last))
        self.state['children'][0]['stage'] = '保留のラベルを外す作業'  # 保留が作業の名前の一部なら数えない
        self.assertIsNotNone(self.decide(last))

    def test_handed_over_child_without_rows_may_stop(self):
        """作業を引き継ぎ、閉じられるのを待つ担当は、持っているタスクが無ければ止まってよい"""
        last = say(T0, '棚のラベルの作業は別の担当へ渡しました。')
        self.assertIsNotNone(self.decide(last))
        self.state['children'][0]['stage'] = '引き継ぎ済み (ラベルの作業は別の担当へ)'
        self.assertIsNone(self.decide(last))
        self.state['ledger'] = {'found': [{'id': 'F-fuda', 'mover': {'kind': 'child', 'name': 'child-a'}}]}
        self.assertIsNotNone(self.decide(last))  # タスクを持ったままなら止まれない

    def test_child_whose_card_was_archived_may_stop(self):
        last = say(T0, '検品を終えました。残りはありません。')
        self.assertIsNotNone(self.decide(last))
        self.state['children_archived'] = [self.state['children'].pop(0)]
        self.assertIsNone(self.decide(last))

    def test_question_sent_and_not_answered_lets_it_stop(self):
        rows_ = [hear(T0, '窓口からです。この並べ方でよいかを本人に聞く'), send_question(T0 + 360), say(T0 + 370, '窓口に質問を出しました。返事が来たら push します。')]
        self.assertIsNone(self.decide(*rows_))
        answer = hear(T0 + 960, '窓口からです。その並べ方でよい\n\n' + coord_wake.reply_line(['m-1']))
        self.assertIsNotNone(self.decide(*rows_, answer, say(T0 + 1020, '承知です。')))

    def after_question(self, *texts, args='--subject "棚の \\"上\\" の段の並べ方" --body x'):
        """質問 m-7 を送った後に窓口から texts が届いて止まろうとしたときの、止める文 (止まってよければ None)"""
        return self.decide(send_question(T0, args), question_sent(T0, 'm-7'), *[hear(T0 + 60 * i, t) for i, t in enumerate(texts, 1)],
                           say(T0 + 900, f'並べ方の返事を窓口から待っています。({next(self.nth)} 回目)'))  # 同じ文で続けて止めると 3 度目は通すので、文を変える

    def test_notice_after_the_question_is_not_its_answer(self):
        notice = '窓口からです。\n【待機中に増えた決まり。今の作業から従ってください】\n棚の写真は横向きで撮る'
        self.assertIsNone(self.after_question(notice))
        self.assertIsNone(self.after_question('ダッシュボードからの自動通知です (本人の指示ではありません)。\n決まりが増えました'))
        self.assertIsNone(self.after_question('窓口からです。別の棚の寸法を測っておいて\n\n' + coord_wake.reply_line(['m-6'])))  # 別の質問への返事
        self.assertIsNone(self.after_question('窓口からです。件名: Re: 棚の寸法の報告\n受け取った寸法で進める'))  # 別の連絡への返信

    def test_reply_to_the_question_is_its_answer(self):
        for answer in ('窓口からです。左から並べる\n\n' + coord_wake.reply_line(['m-6', 'm-7']) + '\n\n【今の記録】\n- 棚: 作業中',
                       '窓口からです。件名: Re: 棚の "上" の段の並べ方\n左から並べる'):
            self.assertIsNotNone(self.after_question(answer), answer)
            self.assertIsNotNone(self.after_question(answer, '窓口からです。棚の写真は横向きで撮る'), answer)  # 返事の後に一斉連絡が来ても、返事は届いたまま
        # 質問の件名が会話の記録から読めないときは、返信なら返事とみなす (答えの届いた担当を止めたままにしない)
        for args in ('--subject "$S" --body x', '--body x'):
            self.assertIsNotNone(self.after_question('窓口からです。件名: Re: 棚の並べ方\n左から並べる', args=args), args)

    def test_new_question_after_the_answer_waits_again(self):
        self.assertIsNone(self.decide(send_question(T0), question_sent(T0, 'm-7'), hear(T0 + 60, '窓口からです。左から\n\n' + coord_wake.reply_line(['m-7'])),
                                      send_question(T0 + 120), question_sent(T0 + 120, 'm-8'), say(T0 + 180, '次の質問の返事を窓口から待っています。')))

    def test_outbox_sent_as_a_reply_counts_only_with_the_question_id(self):
        # 送信キューの文は、担当の最新の質問への返信の形でまとめて届く
        def outbox(text):
            return '窓口からです。件名: Re: 棚の "上" の段の並べ方\n' + coord_common.outbox_body([{'text': text}])
        self.assertIsNone(self.after_question(outbox('棚の写真は横向きで撮る')))
        self.assertIsNotNone(self.after_question(outbox('左から並べる\n\n' + coord_wake.reply_line(['m-7']))))

    def test_question_id_in_a_reply_line_is_not_a_heard_id(self):
        # 返事の行の id は担当が出した質問のもの。窓口の通知を待つ欄 (waiting: 窓口 <届いた連絡の id>) の id に数えない
        tail = coord_wake.transcript_tail(self.file(send_question(T0), question_sent(T0, 'm-7'), hear(T0 + 60, '窓口からです。m-5 を見て\n\n' + coord_wake.reply_line(['m-7']))))
        self.assertEqual((tail['heard_ids'], tail['answered']), (['m-5'], T0 + 60))

    def test_own_item_in_owner_list_lets_it_stop_until_answered(self):
        self.state['todo'] = [{'id': 'item-a', 'child': 'child-a', 'revised_at': '2015-01-08 20:00'}]
        self.assertIsNone(self.decide(say(T0, 'item-a の返事が来るまで手を止めます。')))
        self.answers = [{'question_id': 'item-a', 'at': '2015-01-08 20:10'}]
        self.assertIsNotNone(self.decide(say(T0, 'item-a の返事が来るまで手を止めます。')))

    def test_closed_card_lets_it_stop(self):
        self.state['children'][0]['stage'] = '閉じた (PR #45 マージ)'
        self.assertIsNone(self.decide(say(T0, '片付けました。')))

    def test_named_wait_other_than_coordinator_lets_it_stop(self):
        for text in ('#45 の検査の結果を監視しています。出たら窓口へ回します。', '業者の見積もりが届くのを待っています。'):
            self.assertIsNone(self.decide(say(T0, text)), text)
        for text in ('本人が選ぶまで待つ。', '窓口がよいと言ったら push します。窓口の返事を待ちます。'):
            self.assertIsNotNone(self.decide(say(T0, text)), text)

    def test_same_text_blocked_twice_then_lets_go(self):
        rows_ = [say(T0, '結果を書き残しました。')]
        self.assertIsNotNone(self.decide(*rows_))
        self.assertIsNotNone(self.decide(*rows_))
        self.assertIsNone(self.decide(*rows_))

    def test_question_still_open_at_the_coordinator_lets_it_stop(self):
        rows_ = [send_question(T0), hear(T0 + 60, '窓口からです。棚の件を続けてください\n\n' + coord_wake.reply_line(['m-7'])), say(T0 + 900, '組み立てています。')]
        self.assertIsNotNone(self.decide(*rows_))
        with open(os.path.join(self.coord, 'dashboard', 'dep-asks.json'), 'w') as f:
            json.dump([{'child': 'child-a', 'subject': '棚の段階数を増やすか'}], f, ensure_ascii=False)
        self.assertIsNone(self.decide(*rows_))

    def test_coordinator_without_wake_module_never_blocks(self):
        os.remove(os.path.join(self.coord, 'coord_wake.py'))
        self.assertIsNone(self.decide(say(T0, '結果を書き残しました。')))


if __name__ == '__main__':
    unittest.main()
