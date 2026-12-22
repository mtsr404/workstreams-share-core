"""会話の記録 (Claude Code の jsonl) を、コアの判断 (本人の言葉の見分け・選択肢のウィンドウ・ツールの取り消し・担当の待ち先の無い止まり方) が読めるかのテスト。
見るのは記録の読み方 (impl.py の transcript_events・last_tool_denial・transcript_row): 本人の発言の行・質問を送ったシェルのコマンド・裏に回ったサブエージェント。
判断そのもの (登録簿での担当の見分け・カードの段階・一覧のチケット・同じ文の重なり) は、コアの tests/test_child_stop_and_ask_ui.py が試しのアダプターで確認する。
流し方: 組み立てたフォルダの根で python3 layers/agent/hooks/tests/test_transcripts.py"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _base import TEMPLATE, hear, row, run, say, write  # noqa: E402
import agent  # noqa: E402
import coord_turn_rules as rules  # noqa: E402
import coord_wake  # noqa: E402
import runtime  # noqa: E402


def stamp(ago=60):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - ago))


class Transcript(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def file(self, *rows):
        path = os.path.join(self.dir, f't{len(os.listdir(self.dir))}.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(rows)
        return path


class OwnerWords(Transcript):
    def test_what_is_and_is_not_the_owner(self):
        path = self.file(hear(stamp(), '<task-notification>x', uuid='a'), hear(stamp(), '[Request interrupted by user]', uuid='b'),
                         row('user', stamp(), [{'type': 'tool_result', 'content': 'x'}], uuid='c'),
                         hear(stamp(), 'ダッシュボードからの自動通知です (本人の指示ではありません)。', uuid='d'),
                         hear(stamp(), '凡例はそのままで', uuid='e'), say(stamp(), '描き直します'))
        owners = [(uid, rules.owner_text(kind, text)) for _, uid, kind, text in rules.turns(path) if rules.owner_text(kind, text)]
        self.assertEqual(owners, [('e', '凡例はそのままで')])
        self.assertEqual(rules.human_texts(path), ['凡例はそのままで'])

    def test_owner_reply_decide_reads_the_transcript(self):
        path = self.file(hear(stamp(120), '質問に答えて。凡例の色はいくつ?', uuid='q1'), say(stamp(60), '目盛りの幅を揃えました'))
        reason = rules.owner_reply_decide(rules.turns(path), {}, time.time(), lambda items: [{'id': items[0]['id'], 'why': '凡例の色の数に触れていない'}])
        self.assertIn('凡例の色', reason)

    def test_human_texts_newest_first_and_limited(self):
        path = self.file(*[hear(stamp(100 - i), f'文 {i}', uuid=f'u{i}') for i in range(8)])
        self.assertEqual(rules.human_texts(path), ['文 7', '文 6', '文 5', '文 4', '文 3'])
        self.assertEqual(rules.human_texts(None), [])


class ToolDenial(Transcript):
    def denied(self, kind):
        return self.file(hear(stamp(), 'x'), json.dumps({'type': 'user', 'toolUseResult': "The user doesn't want to take this action right now.",
                                                         'toolDenialKind': kind, 'timestamp': '2015-04-21T10:00:05Z'}) + '\n', say(stamp(), 'y'))

    def test_interrupts_and_refusals(self):
        self.assertEqual(agent.last_tool_denial(self.denied('cancelled')), {'kind': 'cancelled', 'at': '2015-04-21T10:00:05Z', 'interrupt': True})
        self.assertTrue(agent.last_tool_denial(self.denied('interrupted'))['interrupt'])
        self.assertFalse(agent.last_tool_denial(self.denied('rejected'))['interrupt'])
        self.assertIsNone(agent.last_tool_denial(self.file(hear(stamp(), 'x'))))
        self.assertIsNone(agent.last_tool_denial(os.path.join(self.dir, 'none.jsonl')))

    def test_the_denial_text_is_known(self):
        import re
        self.assertTrue(re.search(agent.tool_denial_text(), "The user doesn't want to take this action right now."))


class AskUi(Transcript):
    """窓口の担当・監査役のセッションにも選択肢のウィンドウを出させない。本人がその会話で選択肢で聞くよう言ったときだけ通す"""

    def setUp(self):
        super().setUp()
        coord = os.path.join(self.dir, 'coord')
        os.makedirs(coord)
        write(os.path.join(coord, 'config.json'), {'auditor': 'rev-a'})
        self.reg = os.path.join(self.dir, 'local-1.json')
        write(self.reg, {'coordinator_session': 's-hub', 'coord_dir': coord,
                         'children': {'helper-a': 's-a', 'rev-a': 's-rev'}})
        p = mock.patch.object(runtime, 'worktree_path_pattern', lambda: r'(.*?/places/([^/\s]+))')
        p.start()
        self.addCleanup(p.stop)
        self.wt = '/x/places'

    def ask(self, sid, cwd=None, owner_said=None):
        path = self.file(hear(stamp(), owner_said)) if owner_said else self.file()
        return rules.ask_ui_reason(sid, cwd, path, [self.reg])

    def test_owner_asking_for_choices_in_the_session_passes(self):
        # 記録の user の行に、選択肢で聞いてと頼む言い方 (値 owner_asked_for_choices。ここでは試しの値) があるときだけ通す
        with mock.patch.object(rules, 'asked_for_choices', return_value=('候補を並べて',)):
            self.assertIsNotNone(self.ask('s-a', owner_said='描き進めて'))
            self.assertIsNone(self.ask('s-a', owner_said='配色は候補を並べて'))

@unittest.skipIf(runtime.pattern('ask_sent') == runtime.NEVER, '実行環境のアダプターに、問いを送るコマンドの見分けが無い')
class ChildStop(Transcript):
    """担当の待ち先の無い止まり方を止める (見分けは窓口のフォルダの coord_wake.stop_reason)"""

    def setUp(self):
        super().setUp()
        self.coord = os.path.join(self.dir, 'coord')
        os.makedirs(os.path.join(self.coord, 'dashboard'))
        shutil.copy(os.path.join(TEMPLATE, 'coord_wake.py'), self.coord)
        shutil.copy(os.path.join(TEMPLATE, 'layers.py'), self.coord)
        shutil.copytree(os.path.join(TEMPLATE, 'layers'), os.path.join(self.coord, 'layers'))
        self.state = {'children': [{'key': 'legend', 'stage': '凡例の描き直し'}], 'todo': [], 'todo_drafts': []}
        self.answers = []
        self.ask_cmd = runtime.send_line('ask', 'x', 's', 'b')

    def decide(self, *rows):
        path = os.path.join(self.coord, 't.jsonl')
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(rows)
        return rules.child_stop(self.coord, 'legend', path, state=self.state, answers=self.answers)

    def test_waiting_on_coordinator_without_asking_is_blocked(self):
        reason = self.decide(hear('2015-04-10T10:00:01Z', '窓口からです。凡例の一段目を描く'),
                             say('2015-04-10T10:00:02Z', '窓口へ描いた図を送りました。差分は返事を見てから出します。'))
        self.assertIn(runtime.word('ask_kind', '質問'), reason)  # 質問の種類の呼び名は実行環境の言葉
        self.assertIn('凡例の描き直し', reason)

    def test_question_sent_and_not_answered_lets_it_stop(self):
        rows = [hear('2015-04-10T10:00:01Z', '窓口からです。この配色で描いてよいかを質問で聞く'),
                run('2015-04-10T10:00:02Z', self.ask_cmd),
                say('2015-04-10T10:00:03Z', '窓口へ質問を送りました。答えが出てから差分を出します。')]
        self.assertIsNone(self.decide(*rows))
        # 質問への返事だと示す行の無い連絡 (決まりの一斉連絡など) は返事と数えない
        self.assertIsNone(self.decide(*rows, hear('2015-04-10T10:00:04Z', '窓口からです。図の余白は広めにとる'), say('2015-04-10T10:00:05Z', '窓口に聞いた配色が決まるまで、凡例には手を付けません。')))
        answer = '窓口からです。その配色でよい\n\n' + coord_wake.reply_line(['msg_0a1b2c3d4e5f'])
        self.assertIsNotNone(self.decide(*rows, hear('2015-04-10T10:00:04Z', answer), say('2015-04-10T10:00:05Z', '描き始めます。')))

    def test_background_work_running_lets_it_stop_until_its_notice(self):
        launch = run('2015-04-10T10:00:01Z', '', name='Agent', id='toolu_0002', run_in_background=True)
        launch += row('user', '2015-04-10T10:00:02Z', [{'type': 'tool_result', 'tool_use_id': 'toolu_0002', 'content': 'Async agent launched successfully.'}])
        idle = say('2015-04-10T10:00:03Z', '図はサブエージェントが描いていて、まだ途中です。')
        self.assertIsNone(self.decide(launch, idle))
        notice = hear('2015-04-10T10:00:04Z', '<task-notification><tool-use-id>toolu_0002</tool-use-id><status>completed</status></task-notification>')
        self.assertIsNotNone(self.decide(launch, idle, notice, say('2015-04-10T10:00:05Z', '凡例の一段目を描き終えました。')))

if __name__ == '__main__':
    unittest.main()
