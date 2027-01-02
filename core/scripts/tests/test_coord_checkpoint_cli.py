"""coord-checkpoint (担当がチケットの下書きを作って確認する) と、窓口がそれを取り込む todo add --from-child のテスト"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord  # noqa: E402
import coord_checkpoint  # noqa: E402
import coord_common  # noqa: E402
import item_reader  # noqa: E402


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, 'child-a')  # 担当の worktree
        self.coord = os.path.join(tmp.name, 'coord')
        self.dash = os.path.join(self.coord, 'dashboard')
        os.makedirs(self.root)
        os.makedirs(self.dash)
        self.image = os.path.join(self.root, 'shot.png')
        open(self.image, 'w').close()
        config = {'children': {'child-a': 'sess-a'}, 'coordinator_worktree': os.path.join(tmp.name, 'coord-main')}
        for p in (mock.patch.object(coord_checkpoint, 'find_child', return_value=(self.coord, config, 'child-a')),
                  mock.patch.object(coord_checkpoint, 'load_common', return_value=coord_common),
                  mock.patch.object(coord_checkpoint, 'worktree_root', return_value=self.root),
                  mock.patch.dict(os.environ, {coord_checkpoint.runtime.session_env(): 'sess-a'}),
                  mock.patch.object(item_reader, 'ask', return_value=('{"ok": true, "problems": []}', 0.0))):  # 本物の読み手を呼ばない (読み手の試しは test_item_reader)
            p.start()
            self.addCleanup(p.stop)

    def test_order_check_answers_with_the_exit_code(self):
        import coord_ask_gates
        for why, want in (('まだ', coord_checkpoint.TURN_NOT_YET), (None, 0)):
            with mock.patch.object(coord_checkpoint, 'find_child', return_value=(self.coord, {}, 'child-a')), \
                    mock.patch.object(coord_ask_gates, 'turn_refusal', return_value=why) as ask, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(coord_checkpoint.main(['order', '--check', '12']), want)
            self.assertEqual(ask.call_args.args, ('12', os.path.join(self.coord, 'dashboard')))

    def ask(self, row, told=(), route='live', sent=True, stop=None, name='legend'):
        """coord-checkpoint ask を流す。(終わりの番号, 出力, 窓口へ送った引数)"""
        import coord_ask_gates
        import coord_route
        path = os.path.join(self.root, '.scratch', 'coord-points', 'legend.json')
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'item': {'title': '凡例の置き場所'}}, f, ensure_ascii=False)
        config = {'run_id': 'run-a', 'route': route, 'children': {'child-a': 'sess-a'}}
        with mock.patch.object(coord_checkpoint, 'find_child', return_value=(self.coord, config, 'child-a')), \
                mock.patch.object(coord_checkpoint, 'cmd_check', return_value=0), mock.patch.dict(os.environ), \
                mock.patch.object(coord_ask_gates, 'recent_answers', return_value=[]) as recent, mock.patch.object(coord_ask_gates, 'answered_gate', return_value=(bool(stop), stop or '')), \
                mock.patch.object(coord_route, 'submit', return_value=(row, list(told))) as submit, \
                mock.patch.object(coord_checkpoint.runtime, 'notify', return_value=(sent, 'msg_1')) as notify, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            code = coord_checkpoint.main(['ask', name])
        self.submitted, self.looked = submit.call_args, recent.call_args
        return code, out.getvalue(), notify.call_args

    def test_ask_puts_the_item_on_the_list_without_asking_the_coordinator(self):
        for acted in ('published', 'replaced', 'same'):
            code, out, notify = self.ask({'acted': acted, 'id': 'legend'}, ['一覧に出した (legend)'])
            self.assertEqual((code, notify), (0, None), acted)
            self.assertIn('一覧に出した (legend)', out)
        self.assertEqual(self.submitted.args[0], 'child-a')

    def test_ask_runs_the_layer_fills_once_before_listing(self):
        """一覧に出す直前の書き足し (ASK_FILLS) が下書きに残ってから出る。止まる質問では流さない"""
        seen = []

        def fill(item, **ctx):
            seen.append(sorted(ctx))
            item['callout'] = {'title': '大事な所', 'rows': ['棚が変わる']}
            return '枠を付けた'
        layer = mock.Mock(spec=['ASK_FILLS'], ASK_FILLS=(fill,), __name__='layer')
        with mock.patch.object(coord_checkpoint.layers, 'KINDS', ('project',)), mock.patch.object(coord_checkpoint.layers, 'impl', return_value=layer):
            self.ask({'acted': 'published', 'id': 'legend'}, stop='答えがある')
            self.assertEqual(seen, [])
            self.ask({'acted': 'published', 'id': 'legend'})
        self.assertEqual(seen, [['child', 'dash', 'name', 'path', 'root']])
        with open(os.path.join(self.root, '.scratch', 'coord-points', 'legend.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['item']['callout']['rows'], ['棚が変わる'])

    def test_ask_returns_what_to_fix_to_the_child_only(self):
        code, out, notify = self.ask({'acted': 'back'}, ['題が長い'])
        self.assertEqual((code, notify), (1, None))
        self.assertIn('題が長い', out)

    def test_ask_sends_a_question_with_the_reason_when_it_cannot_list(self):
        import coord_wake
        code, out, notify = self.ask({'route': 'coord', 'why': 'ほかの担当の範囲にかかる: 地図'})
        self.assertEqual((code, notify.kwargs['kind']), (0, 'ask'))
        self.assertIn('出せなかった理由: ほかの担当の範囲にかかる: 地図', notify.args[2])
        self.assertIn('legend.json', notify.args[2])
        self.assertIn(coord_wake.CHECKPOINT_SENT, out)
        self.assertEqual(coord_wake.CHECKPOINT_SENT, coord_checkpoint.ASK_SENT)
        self.assertEqual(self.ask({'acted': 'error', 'act_note': '読めない'}, sent=False)[0], 1)

    def test_ask_run_for_another_machine_returns_the_body_to_send(self):
        with mock.patch.dict(os.environ, {coord_checkpoint.runtime.AS_SESSION: 'sess-a', coord_checkpoint.runtime.session_env(): 'sess-watch'}):
            self.assertEqual(coord_checkpoint.runtime.session_id(), 'sess-a')
            with contextlib.redirect_stderr(io.StringIO()):
                code, _, notify = self.ask({'route': 'coord', 'why': 'ほかの担当の範囲にかかる: 地図'})
        self.assertEqual((code, notify), (1, None))

    def test_ask_shows_recent_answers_and_the_order_without_the_coordinator(self):
        code, out, notify = self.ask({}, stop='24 時間以内の本人の答え')
        self.assertEqual((code, notify, self.submitted), (1, None, None))
        self.assertIn('24 時間以内の本人の答え', out)
        with mock.patch('coord_ask_gates.order_note', return_value='順番の表'):  # 順番の前でも止めない
            code, out, notify = self.ask({'acted': 'published', 'id': 'legend'}, ['一覧に出した (legend)'])
        self.assertEqual((code, notify, '順番の表' in out), (0, None, True))

    def test_ask_only_prints_the_command_when_the_route_is_not_live(self):
        code, _, notify = self.ask({}, route='shadow')
        self.assertEqual((code, notify, self.submitted), (0, None, None))

    def test_why_and_body_together_fail_without_a_draft(self):
        """--body は --why の別名なので、両方を渡したらどちらかを黙って捨てずに誤りで止める"""
        a = argparse.Namespace(**{**dict.fromkeys(('kind', 'title', 'decide', 'why_owner', 'checked', 'how', 'work_stage', 'priority', 'due', 'pr', 'purpose',
                                                   'item_file', 'option', 'image', 'approval', 'evidence')), 'body': '本文', 'why': 'なぜ'})
        with self.assertRaises(SystemExit) as e:
            coord_checkpoint.item_of(a)
        self.assertIn('両方は渡せない', str(e.exception))

    def test_body_alone_is_kept_as_why(self):
        ns = dict.fromkeys(('kind', 'title', 'decide', 'why', 'why_owner', 'checked', 'how', 'work_stage', 'priority', 'due', 'pr', 'purpose',
                            'item_file', 'option', 'image', 'approval', 'evidence'))
        self.assertEqual(coord_checkpoint.item_of(argparse.Namespace(**{**ns, 'body': '本文'}))['why'], '本文')

    def test_item_file_wrapped_like_a_draft_is_unwrapped(self):
        """下書きのファイル ({"item": {...}}) をそのまま --item-file に渡しても欄が読まれる (閉じた担当の振り返り: 包んだまま渡して欄が抜けた)"""
        ns = dict.fromkeys(('kind', 'title', 'decide', 'why', 'body', 'why_owner', 'checked', 'how', 'work_stage', 'priority', 'due', 'pr', 'purpose',
                            'option', 'image', 'approval', 'evidence'))
        path = os.path.join(self.root, 'wrapped.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'item': {'title': '題', 'decide': '決めること'}}, f, ensure_ascii=False)
        item = coord_checkpoint.item_of(argparse.Namespace(**{**ns, 'item_file': path, 'decide': '引数が勝つ'}))
        self.assertEqual((item['title'], item['decide']), ('題', '引数が勝つ'))
        # 一番上に item とほかの欄が混ざった形は、どちらかを黙って捨てずに止める (前は外の欄だけを読み、item の中が抜けた)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'item': {'title': 'x', 'why': '中の説明'}, 'facts_table': '/表.md'}, f, ensure_ascii=False)
        with self.assertRaises(SystemExit) as e:
            coord_checkpoint.item_of(argparse.Namespace(**{**ns, 'item_file': path}))
        self.assertIn('欄は item の中に書く', str(e.exception))
        self.assertIn('facts_table', str(e.exception))

    def test_pull_prints_the_item_in_the_list_without_writing(self):
        """pull は一覧の今のチケットを JSON で出すだけ (担当が窓口の記録を自分で開かずに、窓口が直した後の文と計画の要約を読む)"""
        state = {'todo': [{'id': 'scale', 'title': '窓口が直した題', 'plan_summary': '要約の行', 'status': 'open'}],
                 'questions': [{'id': 'old', 'title': '前の質問'}]}
        path = os.path.join(self.dash, 'state.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)
        before = os.stat(path).st_mtime_ns
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(coord_checkpoint.main(['pull', 'scale']), 0)
        self.assertEqual(json.loads(out.getvalue())['title'], '窓口が直した題')
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(coord_checkpoint.main(['pull', 'scale', '--field', 'plan_summary']), 0)
        self.assertEqual(json.loads(out.getvalue()), {'plan_summary': '要約の行'})
        code, text = self.run_cli('pull', 'none')
        self.assertEqual(code, 1)
        self.assertIn('一覧に無い', text)
        self.assertEqual(os.stat(path).st_mtime_ns, before)
        self.assertFalse(os.path.exists(os.path.join(self.root, coord_checkpoint.FOLDER)))  # 下書きも作らない

    def test_pull_looks_in_the_same_lists_as_the_coord(self):
        import coord_decisions
        self.assertEqual(coord_checkpoint.ITEM_LISTS, coord_decisions.ITEM_LISTS)

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = coord_checkpoint.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def list_args(self, *extra):
        return ('list', 'scale', '--kind', 'question', '--title', '地図の下に縮尺の帯を置くか', '--decide', '縮尺の帯を置くか',
                '--why', 'あなたが前に「距離が分からない」と書いたため。帯は 1 km ごとに目盛りが付く', '--why-owner', '地図の飾りはあなたが選ぶ', '--checked', '試しの地図に帯を置いて見た',
                '--option', '置く|距離が読める', '--option', '置かない|地図が広く見える', *extra)

    def test_list_writes_the_item_and_check_passes(self):
        code, out = self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.root, '.scratch', 'coord-points', 'scale.json')) as f:
            item = json.load(f)['item']
        self.assertEqual(item['images'], [{'path': self.image, 'caption': '帯の無い地図'}])
        self.assertEqual(self.run_cli('check', 'scale')[0], 0)

    def test_check_shows_the_warnings_the_layer_picked(self):
        """知らせるだけの注意は、レイヤーの値 child_warnings に並べた物だけを担当に見せ、通す"""
        import coord_item_checks
        import layers
        real = layers.value
        checks = [('wide_warnings', lambda item: ['注意 1']), ('other_warnings', lambda item: ['注意 2'])]
        self.assertEqual(self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))[0], 0)
        for names, shown in ((['wide_warnings'], True), (None, False)):
            with mock.patch.object(coord_item_checks, 'registered', side_effect=lambda n: checks if n == 'ITEM_WARNINGS' else []), \
                    mock.patch.object(layers, 'value', side_effect=lambda k, d=None: names if k == 'child_warnings' else real(k, d)):
                code, out = self.run_cli('check', 'scale')
            self.assertEqual((code, '注意 1' in out, '注意 2' in out), (0, shown, False), out)

    def test_checks_know_which_listed_item_the_draft_replaces(self):
        """登録したチェックに、下書きの名前 (一覧に出す id) が渡る。無いと、差し替える前の自分をほかのチケットと取り違える"""
        import coord_item_checks
        ids = []
        with mock.patch.object(coord_item_checks, 'registered', side_effect=lambda n: [('ids', lambda item: ids.append(item.get('id')) or [])] if n == 'PUBLISH_ERRORS' else []):
            self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))
            self.run_cli('check', 'scale')
        self.assertEqual(ids, ['scale', 'scale'])

    def check_with_readings(self, reads, on=True, picked=('reads',)):
        """AI に読ませるチェックを 1 つ登録した場で check を流す"""
        import coord_item_checks
        import layers
        real = layers.value
        config = {'children': {'child-a': 'sess-a'}, 'reading_check': on}
        with mock.patch.object(coord_checkpoint, 'find_child', return_value=(self.coord, config, 'child-a')), \
                mock.patch.object(coord_item_checks, 'registered', side_effect=lambda n: [('reads', reads)] if n == 'PUBLISH_ERRORS' else []), \
                mock.patch.object(layers, 'value', side_effect=lambda k, d=None: list(picked) if k == 'draft_readings' else real(k, d)):
            return self.run_cli('check', 'scale')

    def test_draft_is_read_before_it_goes_out(self):
        """AI の指摘は、書いた側の下書きのチェックで注意として届き、止めない。同じ下書きは 1 回だけ読む"""
        self.assertEqual(self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))[0], 0)
        seen = []

        def reads(item, enabled=False):
            if not enabled:  # 形のチェックの並びでも呼ばれる (AI には読ませない)
                return []
            seen.append(item['title'])
            return ['読めない所: 「縮尺の帯」']
        for _ in range(2):
            code, out = self.check_with_readings(reads)
            self.assertEqual((code, '読めない所: 「縮尺の帯」' in out), (0, True), out)
        self.assertEqual(len(seen), 1)
        with open(os.path.join(self.dash, 'item-reader.jsonl'), encoding='utf-8') as f:
            rows = [r for r in map(json.loads, f) if r.get('kind') == 'draft']
        self.assertEqual([(r['name'], r['found']) for r in rows], [('scale', {'reads': ['読めない所: 「縮尺の帯」']})])

    def test_title_written_from_the_body_stays_in_the_draft(self):
        """本文を読んだ AI の題が下書きに残り、担当が題を書き直しても、本文が同じなら同じ題に戻る (もう一度は読ませない)"""
        path = os.path.join(self.root, '.scratch', 'coord-points', 'scale.json')
        seen = []

        def reads(item, enabled=False):
            if enabled:
                seen.append(1)
                item['title'] = f'地図の画面: 距離が読めない {len(seen)}'
            return []
        args = list(self.list_args('--image', f'{self.image}|帯の無い地図'))
        for title in ('担当の題', '担当が直した題'):
            args[args.index('--title') + 1] = title
            self.assertEqual(self.run_cli(*args)[0], 0)
            self.assertEqual(self.check_with_readings(reads)[0], 0)
            with open(path, encoding='utf-8') as f:
                self.assertEqual(json.load(f)['item']['title'], '地図の画面: 距離が読めない 1')
        self.assertEqual(len(seen), 1)

    def test_draft_reading_is_off_or_broken_without_stopping(self):
        self.assertEqual(self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))[0], 0)

        def broken(item, enabled=False):
            if enabled:
                raise OSError('x')
            return []
        for kw in ({'on': False}, {'picked': ()}):
            code, out = self.check_with_readings(broken, **kw)
            self.assertEqual((code, '下書きを読ませられなかった' in out), (0, False), out)
        code, out = self.check_with_readings(broken)
        self.assertEqual((code, '下書きを読ませられなかった (OSError' in out), (0, True), out)

    def test_ask_with_a_path_looks_up_answers_by_the_item_name(self):
        self.ask({'acted': 'published', 'id': 'legend'}, name=os.path.join(self.root, '.scratch', 'coord-points', 'legend.json'))
        self.assertEqual(self.looked.args[0], 'legend')

    def test_reader_problems_are_recorded_not_blocking(self):
        """読み手 (Haiku) の指摘は、本人が比べの結果を見るまで止めずに注意で出し、窓口のフォルダに記録する"""
        self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))
        found = ('{"problems": [{"kind": 1, "quote": "縮尺の帯", "fix": "何の帯かを書く"}]}', 0.0013)
        with mock.patch.object(item_reader, 'ask', return_value=found):
            code, out = self.run_cli('check', os.path.join(self.root, '.scratch', 'coord-points', 'scale.json'))  # パスで渡しても、記録は短い名前
        self.assertEqual(code, 0, out)
        self.assertIn('注意 (止めない。item_reader の指摘を記録した', out)
        self.assertIn('「縮尺の帯」 → 画面やコードにある名前に置き換える (何の帯かを書く)', out)
        with open(os.path.join(self.dash, 'item-reader.jsonl'), encoding='utf-8') as f:
            row = json.loads(f.readlines()[-1])
        self.assertEqual((row['child'], row['name'], row['problems'][0]['quote'], row['cost']), ('child-a', 'scale', '縮尺の帯', 0.0013))

    def test_long_item_stops_before_the_reader(self):
        """区切りの無い平文の塊が長いと止める (モデルを使わない)。当たらない理由を書けば通る"""
        self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図', '--why', '帯の話。' * 300))
        with mock.patch.object(item_reader, 'ask') as ask:
            code, out = self.run_cli('check', 'scale')
        self.assertEqual(code, 1, out)
        self.assertIn('本文に、区切りの無い平文の塊が 1200 字ある。200 字以内ごとに', out)
        ask.assert_not_called()  # 字数で止まれば呼び名の確認と読み手に費用を使わない
        with open(os.path.join(self.dash, 'item-reader.jsonl'), encoding='utf-8') as f:
            row = json.loads(f.readlines()[-1])
        self.assertEqual((row['kind'], row['stop']), ('length', True))
        self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図', '--why', '帯の話。' * 300, '--checked', '凡例を原典と照らした\n読み手の指摘は当たらない: 地図の凡例をそのまま引いた'))
        c, o = self.run_cli('check', 'scale')
        self.assertEqual(c, 0, o)

    def test_reader_reply_is_moved_out_of_checked(self):
        """読み手への「当たらない」の返しは、coord-checkpoint list で checked から reader_reply へ移る (本人には出ない)。検査は両方を見るので通る。
        窓口の todo add --from-child で取り込んでも reader_reply は残る"""
        self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図', '--why', '帯の話。' * 300, '--checked', '凡例を原典と照らした\n読み手の指摘は当たらない: 地図の凡例をそのまま引いた'))
        path = os.path.join(self.root, '.scratch', 'coord-points', 'scale.json')
        with open(path) as f:
            item = json.load(f)['item']
        self.assertEqual((item['checked'], item['reader_reply']), ('凡例を原典と照らした', '読み手の指摘は当たらない: 地図の凡例をそのまま引いた'))
        self.assertEqual(self.run_cli('check', 'scale')[0], 0)  # checked から移しても、長さの検査は通る
        state = os.path.join(self.dash, 'state.json')
        with open(state, 'w') as f:
            json.dump({'todo': [], 'todo_drafts': [], 'questions': [], 'children': [{'key': 'child-a'}]}, f)
        with mock.patch.object(coord, 'STATE', state), contextlib.redirect_stdout(io.StringIO()):
            coord.todo_add(argparse.Namespace(id='item-scale', kind=None, task='child-a', title=None, decide=None, why_owner=None, checked=None, why=None, how=None,
                                              work_stage=None, option=None, step=None, multi=False, reply_to=None, reply_choice=None, at=None, from_child=path))
        with open(state) as f:
            got = json.load(f)['todo_drafts'][0]
        self.assertEqual(got['reader_reply'], '読み手の指摘は当たらない: 地図の凡例をそのまま引いた')
        self.assertNotIn('当たらない', got['checked'])

    def test_long_body_cut_by_leads_and_lists_passes(self):
        """全体が長くても、太字の頭・空行・箇条書きで区切ってあれば字数では止めない (読みにくさは全体の字数でなく、区切りの無い平文の塊の長さで決まる)"""
        why = '\n'.join(['決めること: ' + '帯の幅。' * 30, '', 'なぜ今: ' + '凡例が重なる。' * 20, '- ' + '縮尺の帯を下へ。' * 20, '- ' + '凡例を右へ。' * 20])
        self.assertGreater(len(why), 500)
        self.assertEqual(item_reader.length_errors({'why': why}), [])
        self.assertEqual(item_reader.plain_blocks('一行目\n二行目\n\nなぜ今: 三\n四'), [6, 7])
        self.assertTrue(item_reader.length_errors({'why': 'あ' * 201}))
        table = '| 帯 | 幅 |\n|---|---|\n' + ('| ' + '凡例' * 30 + ' | 二 |\n') * 6  # 表の行は平文の塊に数えない
        self.assertEqual(item_reader.length_errors({'why': '見出しの文。\n' + table}), [])

    def test_unexplained_name_is_recorded_not_blocking(self):
        """呼び名の確認 (狭い質問) がチケットの文にある呼び名を当てても止めず、注意で出して記録する。チケットに無い語を引いた答えは当てない"""
        self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図'))
        def answer(quote):
            return lambda text, *a, **k: ('{"hit": true, "quote": "%s"}' % quote if '見るのは 1 つだけ' in text else '{"problems": []}', 0.0009)
        with mock.patch.object(item_reader, 'ask', side_effect=answer('ふくろうの羽根')):
            self.assertEqual(self.run_cli('check', 'scale')[0], 0)
        self.run_cli(*self.list_args('--image', f'{self.image}|帯の無い地図', '--decide', '縮尺の帯を地図の下に置くか'))  # 内容を変えて、前の結果を使わせない
        with mock.patch.object(item_reader, 'ask', side_effect=answer('縮尺の帯')):
            code, out = self.run_cli('check', 'scale')
        self.assertEqual(code, 0, out)
        self.assertIn('注意 (止めない。呼び名の確認の指摘を記録した', out)
        self.assertIn('説明の無い呼び名: 「縮尺の帯」', out)
        with open(os.path.join(self.dash, 'item-reader.jsonl'), encoding='utf-8') as f:
            rows = [json.loads(x) for x in f]
        self.assertTrue(any(r.get('kind') == 'names' and r.get('hit') and not r.get('stop') for r in rows))

    def test_check_reports_missing_figure_video_and_secret(self):
        self.run_cli(*self.list_args('--image', '/no/such.png', '--checked', 'token: abcdefghijklmnop1234'))  # gitleaks:allow (秘密の検査の試しに使う作り物の値)
        code, out = self.run_cli('check', 'scale')
        self.assertEqual(code, 1)
        self.assertIn('図のファイルが無い', out)
        self.assertIn('秘密の値', out)
        self.run_cli(*self.list_args('--image', os.path.join(self.root, 'demo.mp4')))
        self.assertIn('動画を images に入れない', self.run_cli('check', 'scale')[1])

    def test_check_applies_the_coordinators_later_gates_too(self):
        """窓口がチケットを出すときに掛ける検査 (根拠の欄・推測のまま など) を、担当の側の check でも同じく掛ける。
担当のローカルで直せれば、窓口とのやり取りが 1 往復減るため"""
        self.run_cli('list', 'scale', '--kind', 'question', '--title', '縮尺の帯', '--decide', '帯を置くか', '--why', '距離のため',
                     '--option', '置く|距離が読める', '--option', '置かない|広い')
        code, out = self.run_cli('check', 'scale')
        self.assertEqual(code, 1)
        self.assertIn('why_owner の欄が無い', out)
        self.assertIn('checked の欄が無い', out)

    def test_old_flags_are_accepted(self):
        """前の版との互換: 動いている窓口が前の版の引数を案内したままでも、担当の下書きを止めない (受けて使わない)"""
        code, out = self.run_cli(*self.list_args('--moment', 'PR を作る前', '--area', '地図の画面', '--decides-on', 'screen'))
        self.assertEqual(code, 0, out)

    def test_draft_path_is_read_as_its_name(self):
        """名前の代わりに下書きのパスを渡しても同じ下書きを見る。別の場所の下書きの絶対パスは断る"""
        self.assertEqual(self.run_cli(*self.list_args())[0], 0)
        self.assertEqual(self.run_cli('check', '.scratch/coord-points/scale.json')[0], 0)
        self.assertEqual(self.run_cli('check', 'coord-points/scale.json')[0], 0)
        self.assertEqual(self.run_cli('check', os.path.join(self.root, '.scratch', 'coord-points', 'scale.json'))[0], 0)
        other = os.path.join(os.path.dirname(self.root), 'child-b', '.scratch', 'coord-points', 'scale.json')
        self.assertNotEqual(self.run_cli('check', other)[0], 0)

    def test_bad_name_is_refused(self):
        self.assertNotEqual(self.run_cli('list', '../x', '--title', 't', '--decide', 'd')[0], 0)

    def test_coordinator_imports_the_child_item(self):
        self.run_cli(*self.list_args())
        path = os.path.join(self.root, '.scratch', 'coord-points', 'scale.json')
        state = os.path.join(self.dash, 'state.json')
        with open(state, 'w') as f:
            json.dump({'todo': [], 'todo_drafts': [], 'questions': [], 'children': [{'key': 'child-a'}]}, f)
        with mock.patch.object(coord, 'STATE', state), contextlib.redirect_stdout(io.StringIO()):
            coord.todo_add(argparse.Namespace(id='item-scale', kind=None, task='child-a', title=None, decide=None, why_owner=None, checked=None, why=None, how=None,
                                              work_stage=None, option=None, step=None, multi=False, reply_to=None, reply_choice=None, at=None, from_child=path))
        with open(state) as f:
            item = json.load(f)['todo_drafts'][0]
        self.assertEqual((item['id'], item['task'], item['child'], item['source']), ('item-scale', 'child-a', 'child-a', 'child_item'))
        self.assertEqual(len(item['options']), 2)
        # 受け方が live のとき窓口のスクリプトも同じ下書きを取り込む。2 度目は別の id でも止める
        args = argparse.Namespace(id='item-scale-2', kind=None, task='child-a', title=None, decide=None, why_owner=None, checked=None, why=None, how=None,
                                  work_stage=None, option=None, step=None, multi=False, reply_to=None, reply_choice=None, at=None, from_child=path)
        with mock.patch.object(coord, 'STATE', state), mock.patch.object(coord, 'die', side_effect=lambda msg: (_ for _ in ()).throw(SystemExit(msg))), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as e:
                coord.todo_add(args)
        self.assertIn('item-scale として取り込み済み', str(e.exception))




class ListHelpShowsLimits(unittest.TestCase):
    """list の --help に、check が止める字数と図の幅の決まりを、check と同じ関数の値で出す (書いてから止められて知る往復を減らす)"""

    def test_help_has_block_max_and_widths_from_the_same_values(self):
        from fakes import FakeLayers
        with FakeLayers(project={'layer.json': {'item_block_max_chars': 150, 'owner_view_px': {'min': 800, 'max': 900, 'check': 850, 'wide': 1000},
                                                'pc_screenshot_px': 1300}}):
            import coord_item_checks
            text = coord_checkpoint.writing_limits()
            self.assertIn(f'{item_reader.block_max()} 字まで', text)
            self.assertIn('150 字まで', text)
            self.assertIn('1000px を超える図', text)
            self.assertIn(f'「{coord_item_checks.owner_check_width()} で開いて読めた」', text)
            self.assertIn('1300px 以上', text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
                coord_checkpoint.main(['list', '--help'])
            self.assertIn('書く前の決まり', out.getvalue())



class CoordCommonFromTheCoordFolder(unittest.TestCase):
    """担当の側の check は、窓口のフォルダの coord_common を使う (config.json の coordinator_worktree を引くため)。
    引数を構築するときに coord-template の coord_common を先に読み込むと、load_common が窓口の版を読めず、
    計画の検査が「動かさない」と見て plan_summary を書かなかった"""

    def test_parsing_does_not_import_coord_common_before_load_common(self):
        import subprocess
        code = ("import sys; sys.path[:0] = [sys.argv[1], sys.argv[2]]\n"
                "import coord_checkpoint as c\n"
                "def found(*a):\n"
                "    print('loaded' if 'coord_common' in sys.modules else 'not loaded'); raise SystemExit(0)\n"
                "c.find_child = found\n"
                "for argv in (['check', 'x'], ['list', 'x', '--title', 't'], ['ask', 'x']):\n"
                "    try: c.main(argv)\n"
                "    except SystemExit: pass\n")
        r = subprocess.run([sys.executable, '-c', code, os.path.join(HERE, '..'), os.path.join(HERE, '..', 'coord-template')],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.split(), ['not', 'loaded'] * 3, r.stderr)

if __name__ == '__main__':
    unittest.main()
