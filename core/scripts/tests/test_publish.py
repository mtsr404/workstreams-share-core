"""todo add で下書きを作り todo publish で一覧へ出す流れと、出す前の検査 (欄の有無・図のファイル・秘密の値など) のテスト。
publish はほかの読み手の返事を待たずに通る"""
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
from fakes import FakeLayers  # noqa: E402

# 試しの実行環境: 本人の画面で確かめた跡の形を pattern('owner_view_checked') で渡す
FAKE_SCREEN_RUNTIME = """
def pattern(key):
    return 'SCREEN-OK' if key == 'owner_view_checked' else None
"""
import coord  # noqa: E402
import coord_common  # noqa: E402
import coord_item_checks  # noqa: E402
import layers  # noqa: E402

ITEM = {'id': 'q1', 'kind': 'question', 'task': 'kid', 'title': '配達の地図に凡例を付けるか', 'decide': '凡例を付けるか', 'why': '3/27 のあなたの「凡例が欲しい」から。今出す理由: 説明',
        'options': [{'label': 'A', 'description': 'x'}, {'label': 'B', 'description': 'y'}]}


# 試しの個人のレイヤー: 本文が 250 字を超えたら止める検査 (頭の文字列「長い (試し): 」、止めた理由の名前 length)
LONG_LAYER = '''
LONG_MARK = '長い (試し): '


def long_why_errors(item):
    return [LONG_MARK + '本文 (why) が 250 字を超えている'] if len(str(item.get('why') or '')) > 250 else []


ITEM_ERRORS = ('long_why_errors',)
CHECK_MARKS = ((LONG_MARK, 'length'),)
REASON_LABELS = {'length': '長すぎる'}
'''

# 試しの実行環境: 受信箱のメッセージの id は m-<数字>
MESSAGE_ID_RUNTIME = '''
def pattern(key):
    return {'message_id': r'm-\\d+'}.get(key)
'''


class ItemErrors(unittest.TestCase):
    def test_complete_item_passes(self):
        self.assertEqual(coord_common.item_errors(ITEM), [])

    def test_required_fields_and_options(self):
        errors = coord_common.item_errors({'id': 'q1', 'kind': 'question'})
        for k in ('task', 'title', 'decide', 'why'):
            self.assertIn(f'{k} の欄が無い', errors)
        self.assertIn('question には選択肢 (options) が要る', errors)
        self.assertIn('kind は question か action', coord_common.item_errors({**ITEM, 'kind': 'memo'}))

    def test_placeholder_reason_and_checked_are_refused(self):
        # 本人に聞く理由・確認したことを「-」などの埋め草のまま出さない。書けないなら欄ごと外す
        for k in ('why_owner', 'checked'):
            for v in ('-', ' ー ', 'なし'):
                self.assertTrue(any(k in e for e in coord_common.item_errors({**ITEM, k: v})), (k, v))
        self.assertEqual(coord_common.item_errors({**ITEM, 'why_owner': '凡例の位置は見る人の好みで決まる', 'checked': '地図を 3 つの縮尺で開いた'}), [])
        self.assertEqual(coord_common.item_errors(ITEM), [])  # 欄そのものが無いチケットは通す

    def test_layer_item_errors_run_with_the_core_checks(self):
        # 本文の長さのような上限は、レイヤーが ITEM_ERRORS で足す検査。コアはレイヤーの検査を自分の検査のあとに流す。
        # レイヤーが足す検査そのものは、そのレイヤーの側のテストで確認する
        long_item = {**ITEM, 'why': 'あ' * 251}
        with FakeLayers(personal={'impl': LONG_LAYER}):
            self.assertEqual(coord_common.item_errors(ITEM), [])
            self.assertTrue(any(e.startswith('長い (試し): ') for e in coord_common.item_errors(long_item)))
        with FakeLayers():
            self.assertEqual(coord_common.item_errors(long_item), [])

    def test_option_must_not_point_by_number(self):
        # 選択肢で PR を番号だけで指さない (内容を書く)
        errs = coord_common.item_errors({**ITEM, 'options': [{'label': '今週の配布に入れる'}, {'label': 'PR #123 を見てから決める'}]})
        self.assertTrue(any('#123' in e for e in errs), errs)
        self.assertEqual(coord_common.item_errors({**ITEM, 'why': 'PR #123 (凡例の色を 4 色に減らす) を入れる',
                                                    'options': [{'label': '入れる'}, {'label': '色の見本を見てから決める'}]}), [])

    def test_mock_item_needs_images(self):
        # モックのチケットは、どこかで開けると書くだけで済ませず、スクショを添える (一覧は図しか開けない場所からも読まれる)
        errs = coord_common.item_errors({**ITEM, 'why': 'モックはローカルのフォルダに置いた'})
        self.assertTrue(any('スクショ' in e for e in errs), errs)
        errs = coord_common.item_errors({**ITEM, 'evidence': ['/x/mock/index.html']})
        self.assertTrue(any('スクショ' in e for e in errs), errs)
        with tempfile.TemporaryDirectory() as d:
            png = os.path.join(d, 'a.png')
            open(png, 'w').close()
            self.assertEqual(coord_common.item_errors({**ITEM, 'why': 'モックを作った', 'evidence': ['/x/index.html'], 'images': [{'path': png}]}), [])
        self.assertEqual(coord_common.item_errors({**ITEM, 'evidence': ['/x/notes.md']}), [])  # 画面でない資料なら図は要らない


    def test_reply_to_must_be_a_message_id(self):
        # --reply-to は送りの id (担当の名前を入れると答えを渡せない)。id の形は実行環境のアダプターの pattern('message_id')
        with FakeLayers(runtime={'impl': MESSAGE_ID_RUNTIME}):
            self.assertTrue(any('reply_to' in e for e in coord_common.item_errors({**ITEM, 'reply_to': 'kid'})))
            self.assertEqual(coord_common.item_errors({**ITEM, 'reply_to': 'm-1'}), [])

    def test_publish_scope_errors(self):
        others = [{'id': 'r1', 'title': '北の順路'}, {'id': 'r2', 'title': '南の順路'}]
        self.assertEqual(coord_common.publish_scope_errors([], None, None, None), [])
        self.assertEqual(coord_common.publish_scope_errors(others, ['r1'], ['r2'], '配達の地区が違う'), [])
        self.assertTrue(coord_common.publish_scope_errors(others, ['r1'], None, None))  # r2 をどちらにも入れていない
        self.assertTrue(coord_common.publish_scope_errors(others, ['r1', 'r2'], ['r1'], 'x'))  # 両方に書いた

    def test_same_child_open_items_lists_older_items_of_the_same_child(self):
        # 出すときは同じ担当のまだ開いているチケットを並べ、作り直しで古い版が残っていないかを確認させる
        new = {'id': 'lane-3', 'child': 'lane', 'status': 'open'}
        todo = [{'id': 'lane-1', 'child': 'lane', 'status': 'open'}, {'id': 'lane-2', 'task': 'lane', 'status': 'closed'},
                {'id': 'side', 'child': 'y', 'status': 'open'}, new]
        self.assertEqual([t['id'] for t in coord_common.same_child_open_items(todo, new)], ['lane-1'])
        self.assertEqual(coord_common.same_child_open_items(todo, {'id': 'z'}), [])  # 担当が書かれていなければ何も返さない

    def test_list_fields_must_be_arrays_of_objects(self):
        self.assertTrue(any('images は' in e for e in coord_common.item_errors({**ITEM, 'images': 'a.png'})))
        self.assertTrue(any('label が無い' in e for e in coord_common.item_errors({**ITEM, 'options': [{'description': 'x'}]})))

    def test_figures_must_exist_and_not_be_videos(self):
        with tempfile.TemporaryDirectory() as d:
            png = os.path.join(d, 'a.png')
            open(png, 'w').close()
            self.assertEqual(coord_common.item_errors({**ITEM, 'images': [{'path': png}]}), [])
            self.assertTrue(any('図のファイルが無い' in e for e in coord_common.item_errors({**ITEM, 'images': [{'path': os.path.join(d, 'b.png')}]})))
            self.assertTrue(any('動画を images に入れない' in e for e in coord_common.item_errors({**ITEM, 'images': [{'path': os.path.join(d, 'a.mp4')}]})))

    def test_secret_values(self):
        for text in ('sk-ant-api03-zyxwvutsrqponmlkjihgfedc', 'AKIAQRSTUVWXYZ234567', 'ghp_' + 'z' * 36, 'password: Tr4inYard#Gate',  # gitleaks:allow (秘密の検査の試しに使う作り物の値)
                     '-----BEGIN OPENSSH PRIVATE KEY-----'):
            self.assertTrue(coord_common.secret_errors(text), text)
            self.assertTrue(coord_common.item_errors({**ITEM, 'why': f'鍵は {text}'}))
        for text in ('パスワードのフォルダは配達係の上長が知っている', 'token は毎月作り直す決まり', 'API キーの期限を延ばす手順'):
            self.assertEqual(coord_common.secret_errors(text), [], text)


class ItemCommands:
    """一時の state.json に、窓口のチケットのコマンド (todo add・publish・edit) を流す土台 (TestCase と混ぜて使う。ほかのテストのファイルも使う)"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, 'state.json')
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'todo_drafts': [], 'questions': [], 'children': [{'key': 'kid'}]}, f)
        # 窓口の config.json はフォルダごとに作るもの (テンプレートには無い)。試しの窓口の設定を渡す
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', tmp.name),
                  mock.patch.object(coord, 'load_config', return_value={'children': {}})):
            p.start()
            self.addCleanup(p.stop)

    def add(self, **kw):
        args = dict(id='q1', kind='question', task='kid', title='配達の地図に凡例を付けるか', decide='凡例を付けるか', why_owner='凡例の要否は配達係の使い方で決まる', checked='縮尺を 3 つ変えて地図を見た', why='3/27 のあなたの「凡例が欲しい」から。今出す理由: 説明',
                    how=None, work_stage=None, option=['A|x', 'B|y'], step=None, multi=False, reply_to=None, reply_choice=None, at=None, from_child=None)
        args.update(kw)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.todo_add(argparse.Namespace(**args))
            except SystemExit as e:
                return e.code, out.getvalue()
        return 0, out.getvalue()

    def publish(self, item_id='q1', **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.todo_publish(argparse.Namespace(id=item_id, at=None, **kw))
            except SystemExit as e:
                return e.code, out.getvalue()
        return 0, out.getvalue()

    def read(self):
        with open(self.state) as f:
            return json.load(f)

    def edit(self, field, value, as_json=False, item_id='q1'):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.todo_edit(argparse.Namespace(id=item_id, field=field, value=value, json=as_json, show=False))
            except SystemExit as e:
                return e.code, out.getvalue()
        return 0, out.getvalue()


class AddPublish(ItemCommands, unittest.TestCase):
    def test_near_same_item_of_the_same_child_stops_and_is_not_closed(self):
        # 題がほぼ同じだけのチケットは別の件のことがあるので、閉じずに名前を出して止める。閉じるか残すかを書けば出せる
        self.assertEqual(self.add(id='legend-draft-2-1')[0], 0)
        self.assertEqual(self.publish('legend-draft-2-1')[0], 0)
        self.assertEqual(self.add(id='legend-draft-3', title='配達の地図に凡例を付けるか (作り直し)')[0], 0)
        with mock.patch.object(coord, 'load_config', return_value={'children': {}}):
            code, out = self.publish('legend-draft-3')
        self.assertEqual(code, 1, out)
        self.assertIn('--closes legend-draft-2-1', out)
        self.assertIn('--keeps legend-draft-2-1', out)
        s = self.read()
        self.assertEqual(([t['id'] for t in s['todo']], [t['id'] for t in s['todo_drafts']]), (['legend-draft-2-1'], ['legend-draft-3']))
        with open(self.state, 'w') as f:
            json.dump(s, f)
        self.assertEqual(self.publish('legend-draft-3', closes=['legend-draft-2-1'])[0], 0)
        s = self.read()
        self.assertEqual([t['id'] for t in s['todo']], ['legend-draft-3'])
        old = next(t for t in s['questions'] if t['id'] == 'legend-draft-2-1')
        self.assertEqual(old['status'], 'closed')
        self.assertIn('legend-draft-3 で置き換えた', old['closed_note'])

    def test_near_same_item_can_be_kept_with_a_reason(self):
        self.assertEqual(self.add(id='legend-north')[0], 0)
        self.assertEqual(self.publish('legend-north')[0], 0)
        self.assertEqual(self.add(id='legend-south')[0], 0)
        code, out = self.publish('legend-south', keeps=['legend-north'], keep_reason='北と南の別の地図')
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(t['id'] for t in self.read()['todo']), ['legend-north', 'legend-south'])

    def test_same_stock_decide_with_different_titles_both_stay(self):
        # 決めることが決まった言い方で同じでも、題が違えば別の件。閉じず、止めもしない
        self.assertEqual(self.add(id='map-ink-0327', title='地図の印刷の色を濃くする修正を、棚に出すか', decide='修正を棚に出すか')[0], 0)
        self.assertEqual(self.publish('map-ink-0327')[0], 0)
        self.assertEqual(self.add(id='route-0327', title='雨の日に配達の順路を短くする修正を、棚に出すか', decide='修正を棚に出すか')[0], 0)
        code, out = self.publish('route-0327')
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(t['id'] for t in self.read()['todo']), ['map-ink-0327', 'route-0327'])

    def test_older_version_by_the_id_suffix_is_closed(self):
        # 題を書き直した版でも、id が末尾の版だけ違えば前の版を閉じる
        for old, new in (('guide-0327', 'guide-0327b'), ('guide-0327b', 'guide-0327c'), ('sign-b', 'sign-c'), ('zone', 'zone-2')):
            self.assertEqual(self.add(id=old)[0], 0)
            if not any(t['id'] == old for t in self.read()['todo']):
                self.assertEqual(self.publish(old)[0], 0)
            self.assertEqual(self.add(id=new, title='色の意味を地図の端に書く形に直すか', decide='端に書く形で進めるか')[0], 0)
            code, out = self.publish(new)
            self.assertEqual(code, 0, out)
            self.assertIn(f'前の案を閉じる: {old}', out)
            self.assertEqual([t['id'] for t in self.read()['todo']], [new])
            self.setUp()

    def test_ids_that_differ_by_date_are_not_versions(self):
        self.assertFalse(coord_common.older_version({'id': 'guide-0326'}, {'id': 'guide-0327'}, set()))
        self.assertTrue(coord_common.older_version({'id': 'guide-0326'}, {'id': 'guide-0326b'}, set()))

    def test_items_of_different_tasks_are_never_closed_or_stopped(self):
        # 結ぶタスクが違えば、題が同じでも、id が版だけ違っても、閉じない
        base = {'title': '配達の地図に凡例を付けるか', 'decide': '凡例を付けるか', 'child': 'kid', 'status': 'open'}
        s = {'todo': [dict(base, id='legend-0327', task='T-north')]}
        for iid in ('legend-0327b', 'other-0327'):
            self.assertEqual(coord_common.publish_overlaps(s, dict(base, id=iid, task='T-south')), ([], []))
        self.assertEqual(coord_common.publish_overlaps(s, dict(base, id='legend-0327b', task='T-north')), (['legend-0327'], []))
        self.assertEqual([t['id'] for t in coord_common.publish_overlaps(s, dict(base, id='other-0327', task='T-north'))[1]], ['legend-0327'])

    def test_different_items_of_the_same_child_both_stay(self):
        self.assertEqual(self.add(id='a1')[0], 0)
        self.assertEqual(self.publish('a1')[0], 0)
        self.assertEqual(self.add(id='b1', title='配達の順路を朝に構築し直すか', decide='順路を構築する時刻をいつにするか')[0], 0)
        code, out = self.publish('b1')
        self.assertEqual(code, 0, out)
        self.assertNotIn('前の案を閉じる', out)
        self.assertEqual(sorted(t['id'] for t in self.read()['todo']), ['a1', 'b1'])

    def test_waiting_item_named_by_closes_is_also_replaced_and_card_rewritten(self):
        # 置き換えでは担当へ送らず、担当のカードの古い id を書き換える (送る形は担当を起こすだけで、書き換えの抜けも残った)
        self.assertEqual(self.add(id='map-old')[0], 0)
        self.assertEqual(self.publish('map-old')[0], 0)
        s = self.read()
        s['todo_waiting'] = [s['todo'].pop()]
        s['children'][0]['wait_until'] = '3/28 09:00 map-old の答え'
        with open(self.state, 'w') as f:
            json.dump(s, f)
        self.assertEqual(self.add(id='map-new')[0], 0)
        sent = []
        with mock.patch.object(coord, 'load_config', return_value={'children': {'kid': 'sid'}}), \
                mock.patch.object(coord, 'deliver', side_effect=lambda c, f, t, q=False, **kw: sent.append((c, t)) or 0):
            self.assertEqual(self.publish('map-new', closes=['map-old'])[0], 0)
        self.assertEqual(self.read()['todo_waiting'], [])
        self.assertEqual(sent, [])
        self.assertEqual(self.read()['children'][0]['wait_until'], '3/28 09:00 map-new の答え')

    def test_closing_an_item_with_an_open_question_needs_the_reply(self):
        """返していない本人の質問が付いたチケットを --closes で閉じるとき、新しいチケットの reply に答えが無ければ出さず、何も閉じない"""
        self.assertEqual(self.add(id='map-old')[0], 0)
        self.assertEqual(self.publish('map-old')[0], 0)
        self.assertEqual(self.add(id='map-new', title='配達の順路を地図に描くか')[0], 0)
        asked = os.path.join(os.path.dirname(self.state), 'answers.json')
        with open(asked, 'w') as f:
            json.dump([{'question_id': 'map-old', 'choices': [], 'note': '線はどっちに引くの？', 'at': '2099-03-02 05:13:47'}], f, ensure_ascii=False)
        with mock.patch.object(coord, 'ANSWERS', asked):
            code, out = self.publish('map-new', closes=['map-old'])
            self.assertEqual(code, 1, out)
            self.assertIn('置き換える map-old', out)
            self.assertEqual(([t['id'] for t in self.read()['todo']], [t['id'] for t in self.read()['todo_drafts']]), (['map-old'], ['map-new']))
            self.assertEqual(self.edit('reply', '右の道路の側に引きます', item_id='map-new')[0], 0)
            code, out = self.publish('map-new', closes=['map-old'])
            self.assertEqual(code, 0, out)
        [new] = self.read()['todo']
        self.assertEqual((new['id'], new['reply_at']), ('map-new', new['published_at']))

    def test_priority_set_by_the_coordinator_is_no_longer_from_the_draft(self):
        """todo priority で書いた優先と期限は、担当の下書きから来た欄 (draft_fields) から外す。--due が無ければ期限は外さない"""
        for due, left in ((None, ['why', 'due']), ('2015-03-30', ['why'])):
            with open(self.state, 'w') as f:
                json.dump({'todo': [{**ITEM, 'due': '2015-03-29', 'draft_fields': ['why', 'priority', 'due']}], 'todo_drafts': [], 'questions': [], 'children': []}, f)
            with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(coord, 'load_config', return_value={'priority_order': ['先に見る']}):
                coord.todo_priority(argparse.Namespace(value='先に見る', ids=['q1'], due=due, missing=False))
            self.assertEqual(self.read()['todo'][0]['draft_fields'], left)

    def test_publish_needs_closes_or_keeps_for_open_items_of_the_same_child(self):
        # 同じ担当の開いたチケットと内容が食い違う質問も出せる。注意に並べるだけで、AI に判じさせて止めはしない。
        # 末尾の -<数字> だけが違う id は同じチケットの新しい版とみて、古い方を閉じる
        self.assertEqual(self.add(id='legend-pos')[0], 0)
        self.assertEqual(self.publish('legend-pos')[0], 0)
        self.assertEqual(self.add(id='zoom', title='地図の縮尺を手で変えられるか', decide='二本の指で縮尺を変える形にするか')[0], 0)
        code, out = self.publish('zoom')
        self.assertEqual(code, 0, out)
        self.assertIn('legend-pos', out)  # 注意に出る
        self.assertEqual(sorted(t['id'] for t in self.read()['todo']), ['legend-pos', 'zoom'])  # 別のチケットは残す
        self.assertEqual(self.add(id='zoom-2', title='地図の縮尺を手で変えられるか', decide='二本の指で縮尺を変える形にするか')[0], 0)
        code, out = self.publish('zoom-2')
        self.assertEqual(code, 0, out)
        s = self.read()
        self.assertEqual(sorted(t['id'] for t in s['todo']), ['legend-pos', 'zoom-2'])  # 古い版は閉じた
        self.assertIn('zoom', [t['id'] for t in s['questions'] if t.get('status') == 'closed'])

    def test_add_then_publish_without_a_reader(self):
        code, out = self.add()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read()['todo_drafts'][0]['child'], 'kid')
        code, out = self.publish()
        self.assertEqual(code, 0, out)
        s = self.read()
        self.assertEqual(s['todo_drafts'], [])
        self.assertEqual(s['todo'][0]['id'], 'q1')
        self.assertIn('published_at', s['todo'][0])
        self.assertIn(layers.heading_mark() + ' 決めること', s['todo'][0]['why'])

    def test_add_stops_on_missing_fields_and_secrets(self):
        self.assertEqual(self.add(decide=None)[0], 1)
        self.assertEqual(self.add(option=None)[0], 1)
        code, out = self.add(why='鍵は sk-ant-api03-zyxwvutsrqponmlkjihgfedc')
        self.assertEqual(code, 1)
        self.assertIn('秘密の値', out)
        self.assertEqual(self.read()['todo_drafts'], [])

    def test_publish_rechecks_an_edited_draft(self):
        self.add()
        s = self.read()
        s['todo_drafts'][0]['images'] = [{'path': '/no/such.png'}]
        with open(self.state, 'w') as f:
            json.dump(s, f)
        code, out = self.publish()
        self.assertEqual(code, 1)
        self.assertIn('図のファイルが無い', out)
        self.assertEqual(self.publish('nope')[0], 1)

    def test_old_publish_flags_are_accepted(self):
        with mock.patch.object(sys, 'argv', ['coord.py', 'todo', 'publish', 'q1', '--answer', 'q1: 通す']), \
                mock.patch.object(coord, 'todo_publish') as pub:
            coord.main()
        self.assertEqual(pub.call_args[0][0].id, 'q1')

    def test_owner_name_is_replaced_not_refused(self):
        with mock.patch.object(coord_common, 'OWNER_NAMES', __import__('re').compile('甲')):
            code, out = self.add(why='甲さんの依頼で作った')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read()['todo_drafts'][0]['why'], 'あなたさんの依頼で作った')

    def test_edit_stops_only_on_errors_it_adds(self):
        with open(self.state, 'w') as f:
            json.dump({'todo': [{'id': 'old', 'kind': 'action', 'title': '前のチケット'}], 'todo_drafts': [], 'questions': []}, f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.todo_edit(argparse.Namespace(id='old', field='title', value='前のチケット (書き直し)', json=False, show=False))
        self.assertEqual(self.read()['todo'][0]['title'], '前のチケット (書き直し)')
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.assertRaises(SystemExit):
            coord.todo_edit(argparse.Namespace(id='old', field='images', value='[{"path": "/no/such.png"}]', json=True, show=False))


class Speculation(unittest.TestCase):
    """見込みだけの文は、確認した根拠 (本番のデータを見た等) が無ければ止める"""

    def test_guess_without_evidence_is_refused(self):
        for text in ('配達先の重なりは起きない見込みです', '縮尺の初期値が小さすぎたためと見ています', 'おそらく夜の取り込みが消している'):
            errs = coord_common.speculation_errors({**ITEM, 'why': text})
            self.assertTrue(errs and errs[0].startswith(coord_common.SPECULATION_MARK), text)

    def test_evidence_or_plain_facts_pass(self):
        self.assertEqual(coord_common.speculation_errors({**ITEM, 'why': '無い見込みです', 'evidence': ['配達先の数 (2015-03-29 10:00)']}), [])
        self.assertEqual(coord_common.speculation_errors({**ITEM, 'why': '配達先を数えた。重なりは 0 件'}), [])
        self.assertEqual(coord_common.speculation_errors({**ITEM, 'why': '着く時刻の見込みを書く列'}), [])  # 名詞として使った語は推測の言い方に数えない


class BehaviorVideo(unittest.TestCase):
    """動きを決める質問は動画を添える"""
    ITEM = {**ITEM, 'title': '地図の点を押したときの動きを選ぶ'}

    def test_behavior_question_without_video_is_refused(self):
        errs = coord_common.behavior_without_video_errors({**self.ITEM, 'images': [{'path': 'a.png'}]})
        self.assertTrue(errs and errs[0].startswith(coord_common.NO_VIDEO_MARK))

    def test_video_flows_or_other_questions_pass(self):
        self.assertEqual(coord_common.behavior_without_video_errors({**self.ITEM, 'open': [{'path': '/x/1-all.mp4'}]}), [])
        self.assertEqual(coord_common.behavior_without_video_errors({**self.ITEM, 'flows': [{'option': 'A', 'steps': []}]}), [])
        self.assertEqual(coord_common.behavior_without_video_errors(ITEM), [])
        self.assertEqual(coord_common.behavior_without_video_errors({**self.ITEM, 'kind': 'action'}), [])

    def test_option_pointing_at_a_video_elsewhere_needs_the_video_in_the_item(self):
        """選択肢が別の所の動画 (「PR の動画を見てから決める」) を指すなら、チケットに動画を入れる"""
        pr = {**ITEM, 'title': '凡例の色の直し (PR #123) を今週の配布に入れるか', 'checked': '録画は PR の説明に付けた',
              'options': [{'label': '今週の配布に入れる'}, {'label': 'PR の動画を見てから決める', 'description': '説明に付けた録画を見て決める'}]}
        errs = coord_common.behavior_without_video_errors(pr)
        self.assertTrue(errs and errs[0].startswith(coord_common.NO_VIDEO_MARK), errs)
        self.assertEqual(coord_common.behavior_without_video_errors({**pr, 'open': [{'path': '/x/pr123.mp4'}]}), [])
        self.assertEqual(coord_common.behavior_without_video_errors({**ITEM, 'title': 'PR #1 を出すか', 'why': '凡例の文字の言い回しだけを直した'}), [])


class MissingBasis(unittest.TestCase):
    """欄ごと外して出しても、本人に聞く理由と確認したことの検査を抜けない"""

    def test_missing_fields_are_refused(self):
        errs = coord_common.missing_basis_errors({'id': 'x'})
        self.assertEqual(len(errs), 2)
        self.assertEqual(coord_common.missing_basis_errors({'why_owner': 'a', 'checked': 'b'}), [])


class UnchangedScope(unittest.TestCase):
    """本人の言葉を引いて設計を作り直すなら、言葉が指す範囲の外で変えないものを書く"""
    DESIGN = {**ITEM, 'work_stage': '設計', 'why': 'あなたが頼んだ「凡例を地図の下へ」に沿って並べ直す'}

    def test_design_citing_owner_without_unchanged_line_is_refused(self):
        errs = coord_common.unchanged_scope_errors(self.DESIGN)
        self.assertTrue(errs and errs[0].startswith(coord_common.SCOPE_MARK))

    def test_unchanged_line_other_stage_or_no_owner_words_pass(self):
        self.assertEqual(coord_common.unchanged_scope_errors({**self.DESIGN, 'why': self.DESIGN['why'] + '\n変えないもの: 地図の縮尺と点の形'}), [])
        self.assertEqual(coord_common.unchanged_scope_errors({**self.DESIGN, 'work_stage': '調査'}), [])
        self.assertEqual(coord_common.unchanged_scope_errors({**self.DESIGN, 'why': '点を太くする'}), [])


class OwnerRejections(unittest.TestCase):
    """本人の差し戻しの数え方 (直近の差し戻しをレイヤーの検査に渡す)。数えた結果を使う検査そのものは、その検査を足すレイヤーの側のテストで確認する"""
    NOW = time.mktime(time.strptime('2015-03-28 10:00:30', '%Y-%m-%d %H:%M:%S'))
    ITEMS = [{'id': f'p{i}', 'child': 'child-a'} for i in range(6)] + [{'id': 'q', 'child': 'other'}]

    def rows(self, n, at='2015-03-28 10:00', item='p', by='owner'):
        return [{'at': at, 'item': f'{item}{i}', 'kind': 'x', 'by': by} for i in range(n)]

    def test_counts_only_recent_owner_rejections_of_the_child(self):
        # 直近 (同じ時刻台) の本人の 3 件だけを数える。1 日前・監査役の差し戻し・ほかの担当のチケットは数えない
        rows = self.rows(3) + self.rows(5, at='2015-03-27 10:00') + self.rows(6, by='auditor') + [{'at': '2015-03-28 10:00', 'item': 'q', 'by': 'owner'}]
        self.assertEqual(len(coord_common.recent_owner_rejections(rows, self.ITEMS, 'child-a', self.NOW)), 3)


class PublishBlocks(ItemCommands, unittest.TestCase):
    def test_length_blocks_are_counted(self):
        # 止めた頭の文字列と理由の名前は、検査を持つレイヤーの CHECK_MARKS・REASON_LABELS (ここでは試しの個人のレイヤー)
        fl = FakeLayers(personal={'impl': LONG_LAYER})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        code, out = self.add(id='long', why='あ' * 251)
        self.assertEqual(code, 0)  # 長さは注意に留めて下書きを作る。止めた数には入れる
        self.assertIn('250 字', out)
        with open(os.path.join(coord.DASH, 'publish-blocks.jsonl')) as f:
            rows = [json.loads(l) for l in f if l.strip()]
        self.assertEqual([(r['reason'], r['stage'], r['id']) for r in rows], [('length', 'add', 'long')])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.todo_publish_blocks(argparse.Namespace())
        self.assertIn('長すぎる 1', out.getvalue())
        # 欄が欠けて作れなかった分は、止めた数に足さない
        self.assertNotEqual(self.add(id='short', title='')[0], 0)
        with open(os.path.join(coord.DASH, 'publish-blocks.jsonl')) as f:
            self.assertEqual(len([l for l in f if l.strip()]), 1)


class SameChecked(unittest.TestCase):
    def test_identical_checked_is_refused(self):
        text = '配達の地図を 3 つの縮尺で開いた: 小で 5 か所・中で 2 か所の重なりを直した'
        todo = [{'id': 'a', 'checked': text, 'status': 'open'}, {'id': 'b', 'checked': text, 'status': 'closed'}]
        errs = coord_common.same_checked_errors(todo, {'id': 'c', 'checked': text})
        self.assertTrue(errs and 'a' in errs[0] and ' b' not in errs[0], errs)
        self.assertEqual(coord_common.same_checked_errors(todo, {'id': 'c', 'checked': text.replace('5 か所', '6 か所')}), [])
        self.assertEqual(coord_common.same_checked_errors([{'id': 'a', 'checked': '型の検査は通った'}], {'id': 'c', 'checked': '型の検査は通った'}), [])  # 短い決まり文句は重なっても通す


class ImportanceAxis(unittest.TestCase):
    """重要さと急ぎは分けて扱い、2 つの組み合わせの 4 つで並べる。重要さは本人のその時の言葉か、レイヤーが並べた向きで書き、決まった尺度では書かない"""
    # 重要さの候補はレイヤーの値 important_tags (どのレイヤーに置いてもよい)。先頭が「どちらの向きでも効く」
    TAGS = ('どちらの向きでも効く', '向き A でだけ', '向き B でだけ')

    def setUp(self):
        p = mock.patch.object(coord_item_checks, 'important_tags', lambda: self.TAGS)
        p.start()
        self.addCleanup(p.stop)

    def test_important_values(self):
        for ok in ('「月曜の朝に見たい」(3/29)', *self.TAGS, ''):
            self.assertEqual(coord_common.important_errors(ok), [], ok)
        self.assertTrue(coord_common.important_errors('目標の層 2 に効く'))  # 目標の段階のような尺度は通さない
        self.assertNotIn('期限つき', coord_common.priority_order())

    def test_sort_by_quadrant_then_importance_then_due(self):
        todo = [{'id': 'due-only', 'due': '2015-03-30'},
                {'id': 'plain'},
                {'id': 'one-side', 'important': '向き B でだけ'},
                {'id': 'owner-urgent', 'important': '「今日のうちに見たい」', 'due': '2015-04-06'},
                {'id': 'both', 'important': 'どちらの向きでも効く'}]
        self.assertEqual([t['id'] for t in coord.sort_todo(todo)], ['owner-urgent', 'both', 'one-side', 'due-only', 'plain'])


class WideImagesChecked(unittest.TestCase):
    """幅の広い図は、本人の見る幅 (レイヤーの値 owner_view_px) で開いて読めたと書いてから出す"""
    VIEW = {'min': 800, 'max': 899, 'card': 640, 'check': 820, 'wide': 1000}  # 試しの見る幅

    def setUp(self):
        import struct
        import shutil
        import zlib
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # 見る幅 (使う時に読むレイヤーの値) を試しの見る幅に差し替える
        p = mock.patch.object(coord_item_checks, 'owner_view_px', lambda: dict(self.VIEW))
        p.start()
        self.addCleanup(p.stop)

        def png(name, w, h):
            raw = b''.join(b'\x00' + b'\x00' * w for _ in range(1))
            chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
            data = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
            p = os.path.join(self.tmp, name)
            with open(p, 'wb') as f:
                f.write(data)
            return p
        self.wide, self.narrow = png('wide.png', 1600, 1), png('narrow.png', 950, 1)  # 広い図の幅 1000 の上と下

    def test_wide_image_without_owner_width_check_is_refused(self):
        errs = coord_common.wide_images_unchecked_errors({'images': [{'path': self.wide}], 'checked': '二人で読み合わせた'})
        self.assertTrue(errs and errs[0].startswith(coord_common.WIDE_IMAGE_MARK))
        self.assertIn('wide.png (1600px)', errs[0])

    def test_owner_width_check_narrow_images_or_no_images_pass(self):
        for checked in ('地図を 810 px の幅で開いて凡例まで読めた', '一覧を 866px で開いた', '899 px で見た'):
            self.assertEqual(coord_common.wide_images_unchecked_errors({'images': [self.wide], 'checked': checked}), [], checked)
        self.assertEqual(coord_common.wide_images_unchecked_errors({'images': [{'path': self.narrow}], 'checked': ''}), [])
        self.assertEqual(coord_common.wide_images_unchecked_errors({'checked': ''}), [])
        self.assertEqual(coord_common.wide_images_unchecked_errors({'images': [{'path': '/no/such.png'}]}), [])

    def test_wide_mock_width_is_not_mistaken_for_owner_width(self):
        self.assertTrue(coord_common.wide_images_unchecked_errors({'images': [self.wide], 'checked': '1280px で撮った'}))


class ReadingCheck(unittest.TestCase):
    """出す前に文を AI に 1 回読ませ、日本語として通らない所と、説明の無い外のサービスの名前を指摘させる"""
    ITEM = {**ITEM, 'why': '月末の棚卸しの数を、表にコピーとる形にする'}

    def run_with(self, answer):
        calls = []

        def run(prompt):
            calls.append(prompt)
            return answer
        return calls, run

    def test_problem_quoted_from_the_item_is_refused(self):
        calls, run = self.run_with('{"problems": [{"quote": "コピーとる", "why": "書き方の揺れで読みにくい"}]}')
        errs = coord_common.reading_errors(self.ITEM, enabled=True, run=run)
        self.assertTrue(errs and errs[0].startswith(coord_common.READING_MARK))
        self.assertIn('「コピーとる」', errs[0])
        self.assertIn('表にコピーとる形', calls[0])

    def test_off_by_default_override_and_no_problems_pass(self):
        calls, run = self.run_with('{"problems": [{"quote": "コピーとる", "why": "x"}]}')
        self.assertEqual(coord_common.reading_errors(self.ITEM, run=run), [])
        self.assertEqual(calls, [])
        self.assertEqual(coord_common.reading_errors({**self.ITEM, 'checked': '読みの指摘は当たらない: かな書きは本人の書き方'}, enabled=True, run=run), [])
        self.assertEqual(coord_common.reading_errors(self.ITEM, enabled=True, run=self.run_with('{"problems": []}')[1]), [])

    def test_quote_not_in_the_item_and_broken_answers_do_not_block(self):
        self.assertEqual(coord_common.reading_errors(self.ITEM, enabled=True, run=self.run_with('{"problems": [{"quote": "本文に無い言い回し", "why": "x"}]}')[1]), [])
        self.assertEqual(coord_common.reading_errors(self.ITEM, enabled=True, run=self.run_with('ただの文')[1]), [])

        def boom(prompt):
            raise TimeoutError
        self.assertEqual(coord_common.reading_errors(self.ITEM, enabled=True, run=boom), [])

    def test_answer_in_a_code_fence_is_read(self):
        errs = coord_common.reading_errors(self.ITEM, enabled=True, run=self.run_with('```json\n{"problems": [{"quote": "コピー", "why": "誤字"}]}\n```')[1])
        self.assertTrue(errs)


class EditRunsReadingAndWideChecks(ItemCommands, unittest.TestCase):
    """todo edit でチケットの文や図を書き換えるときも、読みの検査と幅の広い図の検査を通す"""
    def setUp(self):
        super().setUp()
        self.assertEqual(self.add()[0], 0)
        self.answer = '{"problems": []}'
        for p in (mock.patch.object(coord, 'reading_check_on', return_value=True),
                  mock.patch.object(coord_common, 'run_reading', side_effect=lambda prompt: self.answer)):
            p.start()
            self.addCleanup(p.stop)

    def test_broken_text_in_an_edit_is_refused_and_not_saved(self):
        self.answer = '{"problems": [{"quote": "コピーとる", "why": "誤字"}]}'
        code, out = self.edit('why', '3/27 のあなたの「凡例が欲しい」から。今出す理由: 月末の数を表にコピーとる')
        self.assertEqual(code, 0)  # 読みの指摘は注意として出し、書き換えは通す
        self.assertIn(coord_common.READING_MARK, out)

    def test_fine_text_and_other_fields_pass(self):
        self.assertEqual(self.edit('why', '3/27 のあなたの「凡例が欲しい」から。今出す理由: 凡例の置き場所を決める')[0], 0)
        self.answer = '{"problems": [{"quote": "説明", "why": "x"}]}'
        self.assertEqual(self.edit('how', '表で返す')[0], 0)  # how は読ませる欄に入らない


class TitleFromTheBody(EditRunsReadingAndWideChecks):
    """題は、題を見せずに本文を読ませた AI が書いた物に替える。窓口が題だけを書き換えた時も同じ"""
    PARTS = {'place': '配達の地図', 'now': '線の色の意味が分からず、配達先で迷う', 'ask': '凡例を付けるか'}
    NEW = '配達の地図: 線の色の意味が分からず、配達先で迷う。凡例を付けるか'

    def title(self):
        s = self.read()
        return (s['todo'] + s['todo_drafts'])[0]['title']

    def test_the_written_title_is_replaced_when_shown_and_when_edited(self):
        self.answer = json.dumps({'title': self.PARTS, 'problems': []}, ensure_ascii=False)
        self.assertEqual(self.publish()[0], 0)
        self.assertEqual(self.title(), self.NEW)
        code, out = self.edit('title', '地図の色を変える')
        self.assertEqual((code, self.title()), (0, self.NEW), out)
        self.assertIn('題でなく本文を直す', out)

    def test_the_writer_never_sees_the_title(self):
        self.assertNotIn('配達の地図に凡例を付けるか', coord_common.item_reading_text(self.read()['todo_drafts'][0]))

    def test_a_broken_title_keeps_the_old_one(self):
        for bad in (None, '欄の無い題', {**self.PARTS, 'now': ''}, {**self.PARTS, 'now': '地' * 71}, {**self.PARTS, 'ask': 'このまま出すか'}, {**self.PARTS, 'ask': '今までどおり消すか'}):
            item = {'title': '前の題', 'why': '説明'}
            with contextlib.redirect_stderr(io.StringIO()):
                coord_common.reading_errors(item, enabled=True, run=lambda _, bad=bad: json.dumps({'title': bad, 'problems': []}))
            self.assertEqual(item['title'], '前の題', bad)

    def test_this_before_a_name_is_dropped(self):
        item = {'title': '前の題', 'why': '説明'}
        with contextlib.redirect_stderr(io.StringIO()):
            coord_common.reading_errors(item, enabled=True, run=lambda _: json.dumps({'title': {**self.PARTS, 'ask': 'この凡例を付けるか'}}))
        self.assertEqual(item['title'], self.NEW)
        with contextlib.redirect_stderr(io.StringIO()):
            coord_common.reading_errors(item, enabled=True, run=lambda _: json.dumps({'title': {**self.PARTS, 'now': '雨の日は、その日の配達が遅れる'}}))
        self.assertIn('その日の配達', item['title'])

    def test_words_the_owner_gave_stay_in_the_title(self):
        answers = os.path.join(os.path.dirname(self.state), 'answers.json')
        with open(answers, 'w', encoding='utf-8') as f:
            json.dump([{'note': '題は「凡例の色あせ」にして'}], f, ensure_ascii=False)
        for said, title, kept in (('answers[0]: 凡例の色あせ', '地図: 凡例の色あせ', True), ('answers[0]: 凡例の色あせ', '地図: 色', False),
                                  ('answers[0]: 凡例の並び順', '地図: 凡例の並び順', False), ('answers[7]: 凡例の色あせ', '地図: 凡例の色あせ', False), ('凡例の色あせ', '地図: 凡例の色あせ', False)):
            item = {'title': title, 'why': '説明', 'title_said': said}
            with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(coord_common, 'ANSWERS', answers):
                coord_common.reading_errors(item, enabled=True, run=lambda _: json.dumps({'title': self.PARTS}))
            self.assertEqual(item['title'], title if kept else self.NEW, said)

    def test_place_names_are_offered(self):
        with FakeLayers(personal={'layer.json': {'title_places': ['棚', '配達の地図']}}):
            self.assertIn('場所の名前: 棚・配達の地図', coord_common.reading_prompt())

    def test_override_skips_the_remarks_but_not_the_title(self):
        item = {'title': '前の題', 'why': '月末の数を表にコピーとる', 'checked': '読みの指摘は当たらない: 引用'}
        with contextlib.redirect_stderr(io.StringIO()):
            got = coord_common.reading_errors(item, enabled=True, run=lambda _: json.dumps({'title': self.PARTS, 'problems': [{'quote': 'コピーとる', 'why': '誤字'}]}))
        self.assertEqual((got, item['title']), ([], self.NEW))


class ReadOnce(unittest.TestCase):
    """書いた側の下書きをスクリプトが一覧に運ぶときは、下書きのチェックで読ませてあるので、もう一度は読ませない"""

    def test_carried_draft_is_not_read_again(self):
        import layers
        for env, picked, want in (('1', ['reading_errors'], False), ('1', None, True), ('', ['reading_errors'], True)):
            with mock.patch.dict(os.environ, {'COORD_ROUTE_SEND': env}), mock.patch.object(coord, 'load_config', return_value={'reading_check': True}), \
                    mock.patch.object(layers, 'value', side_effect=lambda k, d=None: picked if k == 'draft_readings' else d):
                self.assertEqual(coord.reading_check_on(), want, (env, picked))


class LocalUrlChecked(unittest.TestCase):
    """ローカルの URL (localhost) を出すときは、本人の画面で開けることを確認してから出す"""
    ITEM = {'why': '地図の試作\\n開く先: http://localhost:8123/map/area/3\\n触る所: 凡例', 'checked': 'ローカルの自動操作で開いて撮った'}

    def test_local_url_without_owner_screen_check_is_refused(self):
        errs = coord_common.local_url_unchecked_errors(self.ITEM)
        self.assertTrue(errs and errs[0].startswith(coord_common.LOCAL_URL_MARK))
        self.assertIn('http://localhost:8123/map/area/3', errs[0])
        self.assertNotIn('触る所', errs[0])
        self.assertTrue(coord_common.local_url_unchecked_errors({'options': [{'label': 'A', 'description': 'http://127.0.0.1:8123/x を開く'}]}))

    def test_owner_screen_check_or_no_local_url_pass(self):
        # 実行環境の引き渡しの合図での確認 (pattern('owner_view_checked')) は、実行環境のアダプターのテストで見る。
        # 一般の言い方は、実行環境のアダプターが見分け方を持たないときの既定 (アダプターがあればアダプターの言い方だけを見る)
        with FakeLayers():
            for checked in ('本人の画面で開いた', '本人の画面で押した'):
                self.assertEqual(coord_common.local_url_unchecked_errors({**self.ITEM, 'checked': checked}), [], checked)
        with FakeLayers(runtime={'impl': FAKE_SCREEN_RUNTIME}):
            self.assertEqual(coord_common.local_url_unchecked_errors({**self.ITEM, 'checked': 'SCREEN-OK'}), [])
            self.assertTrue(coord_common.local_url_unchecked_errors({**self.ITEM, 'checked': '本人の画面で開いた'}))
        self.assertEqual(coord_common.local_url_unchecked_errors({'why': 'https://pr-7.preview.example.com/map を見る'}), [])


class RemakeAfterComment(unittest.TestCase):
    """コメントの付いたチケットは、返事を書いてから一覧へ戻す"""
    NOTE = '凡例の色は何色まで増やせる? 印刷すると見分けがつかない'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state, self.answers = os.path.join(tmp.name, 'state.json'), os.path.join(tmp.name, 'answers.json')
        self.item = {'id': 'q1', 'kind': 'question', 'task': 'kid', 'title': '凡例の色の数', 'decide': '色の数を決める', 'why': '目的: 印刷しても読める地図にする', 'why_owner': 'x', 'checked': 'y',
                     'options': [{'label': 'A'}, {'label': 'B'}], 'waiting_since': '2015-03-30 10:00:05'}
        with open(self.state, 'w') as f:
            json.dump({'todo': [], 'todo_waiting': [dict(self.item)], 'todo_drafts': [], 'questions': [], 'children': [{'key': 'kid'}]}, f)
        with open(self.answers, 'w') as f:
            json.dump([{'question_id': 'q1', 'choices': [], 'note': self.NOTE, 'at': '2015-03-30 10:00:01', 'body_hash': coord_common.item_body_hash(self.item)}], f, ensure_ascii=False)
        for p in (mock.patch.object(coord, 'STATE', self.state), mock.patch.object(coord, 'DASH', tmp.name), mock.patch.object(coord, 'ANSWERS', self.answers)):
            p.start()
            self.addCleanup(p.stop)

    def edit(self, field, value, keep_reason=None):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                coord.todo_edit(argparse.Namespace(id='q1', field=field, value=value, json=False, show=False, keep_reason=keep_reason))
            except SystemExit as e:
                return e.code, out.getvalue()
        return 0, out.getvalue()

    def lists(self):
        with open(self.state) as f:
            s = json.load(f)
        return [t['id'] for t in s['todo']], [t['id'] for t in s['todo_waiting']]

    # 返事のほかに求めるものを決める、試しのレイヤー
    REMAKE_LAYER = """
def wants_body(item, comment, n):
    return [] if '答えて' in item['why'] else [f"{comment['at']} の {n} 番目に本文で答える (試し)"]


REMAKE_ERRORS = (wants_body,)
CHECK_LEVELS = {'wants_body': 'block'}
"""

    def test_reply_brings_it_back_and_an_empty_reply_does_not(self):
        with FakeLayers():
            self.edit('reply', '')
            self.assertEqual(self.lists(), ([], ['q1']))
            self.assertEqual(self.edit('reply', '色は 4 色まで')[0], 0)
        self.assertEqual(self.lists(), (['q1'], []))

    def test_layer_can_ask_for_more_than_a_reply(self):
        with FakeLayers(personal={'impl': self.REMAKE_LAYER}):
            code, out = self.edit('reply', '色は 4 色まで')
            self.assertNotEqual(code, 0)
            self.assertIn('0 番目に本文で答える (試し)', out)
            self.assertEqual(self.edit('why', 'コメントに答えて: 色は 4 色まで')[0], 0)
            self.assertEqual(self.edit('reply', '直した')[0], 0)
        self.assertEqual(self.lists(), (['q1'], []))

    # 試しの個人のレイヤー: 同じ担当の開いた質問と並べるなら、残す理由に「別件」と書かせる (並べてよいかを決めるのはレイヤー)
    ONE_QUESTION_LAYER = """
def one_at_a_time(item, others, keeps, keep_reason):
    return ['並べた (試し): ' + ' '.join(o['id'] for o in others)] if keeps and '別件' not in str(keep_reason or '') else []


OPEN_QUESTION_ERRORS = ('one_at_a_time',)
"""

    def one_question_layer(self):
        fl = FakeLayers(personal={'impl': self.ONE_QUESTION_LAYER})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)

    def test_same_child_question_already_listed_keeps_it_waiting(self):
        """待たせている間に同じ担当の作り直しの質問が一覧に出ていたら、戻さずに待ちに置く。戻すと同じ話が二重に並ぶ (並べてよいかはレイヤーの OPEN_QUESTION_ERRORS が決める)"""
        self.one_question_layer()
        with open(self.state) as f:
            s = json.load(f)
        s['todo'].append({'id': 'q1-v2', 'kind': 'question', 'task': 'kid', 'child': 'kid', 'title': '凡例の色の数 (作り直し)', 'decide': '色の数を決める', 'status': 'open'})
        with open(self.state, 'w') as f:
            json.dump(s, f, ensure_ascii=False)
        self.assertEqual(self.edit('why', 'あなたの「凡例の色は何色まで増やせる」に答えて: 色は 4 色までに絞る')[0], 0)
        code, out = self.edit('reply', '直した')
        self.assertNotEqual(code, 0)
        self.assertIn('同じ担当の質問がもう一覧にある', out)
        self.assertEqual(self.lists(), (['q1-v2'], ['q1']))

    def test_other_thread_reason_lets_it_come_back(self):
        """別件だと --keep-reason に書けば戻せる"""
        self.one_question_layer()
        with open(self.state) as f:
            s = json.load(f)
        s['todo'].append({'id': 'q-pr', 'kind': 'question', 'task': 'kid', 'child': 'kid', 'title': '配達の通知の PR', 'decide': 'x', 'status': 'open'})
        with open(self.state, 'w') as f:
            json.dump(s, f, ensure_ascii=False)
        self.assertEqual(self.edit('why', 'あなたの「凡例の色は何色まで増やせる」に答えて: 色は 4 色までに絞る')[0], 0)
        code, out = self.edit('reply', '直した')
        self.assertNotEqual(code, 0)
        self.assertIn('--keep-reason', out)
        self.assertEqual(self.edit('reply', '直した', keep_reason='別件: 片方は凡例の色、もう片方は配達の通知の PR')[0], 0)
        self.assertIn('q1', self.lists()[0])

    def test_question_the_owner_lowered_does_not_keep_it_waiting(self):
        """本人が下げた質問は、一覧に並んでいる質問に数えない"""
        self.one_question_layer()
        with open(self.state) as f:
            s = json.load(f)
        s['todo'].append({'id': 'q-low', 'kind': 'question', 'task': 'kid', 'child': 'kid', 'title': '別の質問', 'decide': 'x', 'status': 'open'})
        s['todo'].append({'id': 'q-morning', 'kind': 'question', 'task': 'kid', 'child': 'kid', 'title': '朝の質問', 'decide': 'x', 'status': 'open'})
        with open(self.state, 'w') as f:
            json.dump(s, f, ensure_ascii=False)
        lowered = os.path.join(os.path.dirname(self.state), 'lowered.json')
        with open(lowered, 'w') as f:
            json.dump({'q-low': {'at': '2015-03-31 02:00:01'}, 'q-morning': {'at': '2015-03-30 10:00:09', 'until': '2015-03-31 08:00:01'}}, f)
        p = mock.patch.object(coord, 'LOWERED', lowered)
        p.start()
        self.addCleanup(p.stop)
        self.assertEqual(self.edit('why', 'あなたの「凡例の色は何色まで増やせる」に答えて: 色は 4 色までに絞る')[0], 0)
        with mock.patch.object(coord.time, 'strftime', return_value='2015-03-31 09:00:01'):  # 朝まで下げた q-morning は戻っている
            self.assertIn('q-morning', self.edit('reply', '直した')[1])
        with open(lowered, 'w') as f:
            json.dump({'q-low': {'at': '2015-03-31 02:00:01'}, 'q-morning': {'at': '2015-03-31 02:00:01'}}, f)
        self.assertEqual(self.edit('reply', '直した')[0], 0)
        self.assertIn('q1', self.lists()[0])


class PrItemBehaviorIsLeftToTheLayer(unittest.TestCase):
    """題に動きの語が無く、説明だけが動きを書く PR のチケットに動画を求めるかは、プロジェクトの決まり (レイヤーが PUBLISH_ERRORS で足す)。
    コアの behavior_without_video_errors は、題・決めることが挙動の質問のときだけ動画を求める"""
    ITEM = {'kind': 'question', 'title': '配達の通知の帯: 仕上げた。PR にするか', 'decide': 'この帯の変更を出すか',
            'why': '点に触れると帯が下から伸び、指を離すと縮む。'}

    def test_core_alone_does_not_ask_for_a_video(self):
        self.assertEqual(coord_common.behavior_without_video_errors(dict(self.ITEM)), [])
        self.assertTrue(coord_common.behavior_without_video_errors({**self.ITEM, 'title': '触れたときの動き'}))


if __name__ == '__main__':
    unittest.main()
