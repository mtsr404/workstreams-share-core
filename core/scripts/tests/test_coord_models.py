"""一覧のチケットの上に出す、内容を作るのに使ったモデル (coord_models)。数え方は試しのエージェントのアダプターで置き換える"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_models as cm  # noqa: E402
from fakes import FakeLayers  # noqa: E402

AGENT = '''
CALLS = []


def model_counts(worktree_path, since_s, until_s, session=None, roots=None):
    CALLS.append((worktree_path, since_s, until_s, session))
    return {'model-big': 5, 'model-small': 1}, {'model-small': 3}


def model_label(model):
    return {'model-big': 'Big 2', 'model-small': 'Small 1'}.get(model, model)


def lite_models():
    return 'Small'
'''


def at(text):
    return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M:%S'))


class Labels(unittest.TestCase):
    def test_label_names_main_and_sub(self):
        with FakeLayers(agent={'impl': AGENT}):
            self.assertEqual(cm.label_of({'model-big': 5, 'model-small': 1}, {'model-small': 3}), 'Big 2・Small 1 / 下請け Small 1 (3 本)')
            self.assertEqual(cm.label_of({'model-big': 1}, {}), 'Big 2 / 下請けなし')
            self.assertEqual(cm.label_of({}, {'model-small': 1}), '不明')

    def test_without_agent_adapter_it_is_unknown(self):
        with FakeLayers():
            item = {'id': 'q-1', 'child': 'child-a', 'published_at': '2031-05-14 10:49:41'}
            got = cm.item_models({}, item, {'coordinator_worktree': '/nowhere/coord-main'})
            self.assertEqual(got['label'], '不明')


class Window(unittest.TestCase):
    def test_previous_version_of_the_same_item_starts_the_window(self):
        state = {'questions': [{'id': 'plan-a-1', 'published_at': '2031-05-14 08:23:19'}]}
        item = {'id': 'plan-a-2', 'published_at': '2031-05-14 10:49:41'}
        since, until = cm.window_of(state, item, cm.stamp_of(item))
        self.assertEqual((since, until), (at('2031-05-14 08:23:19'), at('2031-05-14 10:49:41')))

    def test_minimum_and_maximum_window(self):
        item = {'id': 'x', 'child': 'child-a', 'published_at': '2031-05-14 10:49:41'}
        state = {'todo': [{'id': 'y', 'child': 'child-a', 'published_at': '2031-05-14 10:48:41'}]}
        since, until = cm.window_of(state, item, cm.stamp_of(item))
        self.assertEqual(until - since, cm.MIN_WINDOW_S)
        since, until = cm.window_of({}, item, cm.stamp_of(item))
        self.assertEqual(until - since, cm.MAX_WINDOW_S)


class Fill(unittest.TestCase):
    def test_fill_writes_models_for_items_without_them_and_rewritten_ones(self):
        with tempfile.TemporaryDirectory() as d, FakeLayers(agent={'impl': AGENT}):
            coord = os.path.join(d, 'coord-main')
            os.makedirs(coord)
            state = {'todo': [{'id': 'q-1', 'published_at': '2031-05-14 10:49:41'},
                              {'id': 'q-2', 'published_at': '2031-05-14 10:49:41', 'models': {'label': 'Big 2 / 下請けなし', 'until': at('2031-05-14 10:49:41')}}]}
            done = cm.fill(state, {'coordinator_worktree': coord})
            self.assertEqual(done, ['q-1'])
            self.assertEqual(state['todo'][0]['models']['label'], 'Big 2・Small 1 / 下請け Small 1 (3 本)')
            self.assertEqual(state['todo'][0]['models']['worktree'], 'coord-main')
            state['todo'][1]['revised_at'] = '2031-05-14 11:43:07'
            self.assertTrue(cm.needs_models(state['todo'][1]))

    def test_dedicated_worktree_reads_all_and_shared_one_reads_the_session(self):
        with FakeLayers(runtime={'impl': r"WORKTREE_PATH = r'(.*?/\.places/[^/]+/([^/\s]+))'"}):
            places = {'child-a': ('/home/u/.places/repo/child-a', 's-1'), 'child-b': ('/home/u/repo', 's-2')}
            locate = cm.locator({'children': {'child-a': 's-1', 'child-b': 's-2'}}, places=places, provider=lambda sid: 'conv-' + sid)
            self.assertEqual(locate({'child': 'child-a'}), ('/home/u/.places/repo/child-a', None))
            self.assertEqual(locate({'child': 'child-b'}), ('/home/u/repo', 'conv-s-2'))
            self.assertEqual(locate({'from_child': '/home/u/.places/repo/child-c/.scratch/x.json'}), ('/home/u/.places/repo/child-c', None))


class Stamps(unittest.TestCase):
    def test_publishing_does_not_move_the_version_time(self):
        # 出した時刻は内容が変わらないので数えない (下書きで拾った後に出しただけで範囲が数秒に縮まない)。どちらも無い古いチケットだけ使う
        item = {'id': 'x', 'drafted_at': '2031-05-14 06:53:29', 'published_at': '2031-05-14 07:14:36'}
        self.assertEqual(cm.stamp_of(item), at('2031-05-14 06:53:29'))
        self.assertEqual(cm.stamp_of({'id': 'y', 'published_at': '2031-05-14 07:14:36'}), at('2031-05-14 07:14:36'))

    def test_rewrite_counts_from_the_previous_pick_but_not_beyond_a_day(self):
        item = {'id': 'x', 'revised_at': '2031-05-14 11:43:07', 'models': {'label': 'Big 2', 'until': at('2031-05-14 11:31:52')}}
        self.assertEqual(cm.window_of({}, item, cm.stamp_of(item)), (at('2031-05-14 11:31:52'), at('2031-05-14 11:43:07')))
        item['models']['until'] = at('2031-05-12 07:24:48')  # 前に拾ったのが 1 日より前なら、ほかのチケットと同じ見方 (最大 1 日)
        since, until = cm.window_of({}, item, cm.stamp_of(item))
        self.assertEqual(until - since, cm.MAX_WINDOW_S)


class Locate(unittest.TestCase):
    def test_shared_place_without_session_and_removed_child_are_unknown(self):
        # 共有の worktree でも会話の id が無ければ、その場所の誰の会話も数えない。config に名前の無い担当にも、窓口の worktree を当てない
        with FakeLayers(runtime={'impl': r"WORKTREE_PATH = r'(.*?/\.places/[^/]+/([^/\s]+))'"}):
            config = {'coordinator_worktree': '/home/u/.places/repo/coord-main', 'children': {'child-b': 's-2'}}
            locate = cm.locator(config, places={'child-b': ('/home/u/repo', 's-2')}, provider=lambda sid: None)
            self.assertEqual(locate({'child': 'child-b'}), (None, None))
            self.assertEqual(locate({'child': 'child-closed'}), (None, None))
            self.assertEqual(locate({'title': '担当の名前の無いチケット'}), ('/home/u/.places/repo/coord-main', None))

    def test_publish_fast_path_only_with_draft_file(self):
        with FakeLayers(runtime={'impl': r"WORKTREE_PATH = r'(.*?/\.places/[^/]+/([^/\s]+))'"}):
            self.assertEqual(cm.draft_place({'from_child': '/home/u/.places/repo/child-c/.scratch/x.json'}), ('/home/u/.places/repo/child-c', None))
            self.assertIsNone(cm.draft_place({'child': 'child-c'}))


class Retry(unittest.TestCase):
    def test_unknown_is_retried_a_few_times(self):
        item = {'id': 'x', 'child': 'nobody', 'drafted_at': '2031-05-14 10:49:41'}
        state = {'todo': [item]}
        none = lambda t: (None, None)  # noqa: E731
        with FakeLayers(agent={'impl': AGENT}):
            cm.fill(state, {}, locate=none)
            self.assertEqual(item['models']['label'], '不明')
            self.assertFalse(cm.needs_models(item, now_s=item['models']['checked_at'] + 60))
            self.assertTrue(cm.needs_models(item, now_s=item['models']['checked_at'] + 700))
            for _ in range(6):
                item['models']['checked_at'] -= 700
                if cm.needs_models(item):
                    item['models'] = cm.item_models(state, item, {}, locate=none)
            self.assertEqual(item['models']['tries'], 6)
            item['models']['checked_at'] -= 700
            self.assertFalse(cm.needs_models(item))  # 6 回で諦める (画面は「不明」のまま)
            # 数え方の版が上がると、回数を使い切った「不明」も 1 回だけ数え直す (入れ替えの前に諦めたチケット)
            old = dict(item['models'], ver=cm.MODELS_VER - 1)
            self.assertTrue(cm.needs_models(dict(item, models=old)))
            again = cm.item_models(state, dict(item, models=old), {}, locate=none)
            self.assertEqual((again['tries'], again['ver']), (1, cm.MODELS_VER))
            self.assertFalse(cm.needs_models(dict(item, models=again), now_s=again['checked_at'] + 60))
            old.pop('ver')  # 版の欄が無い前の記録も同じ
            self.assertTrue(cm.needs_models(dict(item, models=old)))
            # worktree が分かるようになった後の取り直しでは、数えた名前が入る
            item['models']['tries'] = 1
            cm.fill(state, {}, locate=lambda t: ('/home/u/.places/repo/child-c', None))
            self.assertEqual(item['models']['label'], 'Big 2・Small 1 / 下請け Small 1 (3 本)')



# 試しの実行環境: 受信箱のメッセージ m-1 の送り主は orca 形式のセッション、worktree の一覧はそのセッションを素の id で持つ
SENDER_RUNTIME = r"""
WORKTREE_PATH = r'(.*?/\.places/[^/]+/([^/\s]+))'


def session_key(sid):
    import re
    return re.sub(r'^[a-z_]+:', '', str(sid or '').strip().lower()).replace('_', '-')


def inbox_message(message_id, deep=False):
    return {'m-1': {'from_handle': 'kind_id:s_9'}, 'm-2': {'from_handle': 'kind_id:s_8'}}.get(message_id)


def worktree_ps(cfg, timeout=60):
    return []


def workspace_rows(ps):
    return [{'path': '/home/u/.places/repo/child-x', 'agents': [{'sid': 's-9'}]}, {'path': '/home/u/repo', 'agents': [{'sid': 's-8'}]}]
"""


class BySender(unittest.TestCase):
    def test_item_whose_child_field_is_a_task_id_is_found_by_the_sender(self):
        # 担当の欄にタスクの id が入り、下書きを /tmp に写して足したチケットも、返事先のメッセージの送り主の worktree で数える
        with FakeLayers(runtime={'impl': SENDER_RUNTIME}):
            locate = cm.locator({'coordinator_worktree': '/home/u/.places/repo/coord-main', 'children': {}}, places={}, provider=lambda sid: 'conv-' + sid)
            self.assertEqual(locate({'child': 'F-task-1', 'from_child': '/tmp/spec/a.json', 'reply_to': 'm-1'}), ('/home/u/.places/repo/child-x', None))
            self.assertEqual(locate({'child': 'F-task-2', 'reply_to': 'm-2'}), ('/home/u/repo', 'conv-s-8'))  # 共有の worktree は会話で絞る
            self.assertEqual(locate({'child': 'F-task-3', 'reply_to': 'm-404'}), (None, None))


class ChildCounted(unittest.TestCase):
    def test_models_counted_on_the_child_side_are_kept_when_the_coordinator_cannot_read(self):
        # 別の機械で動く担当: 窓口の PC に会話の記録が無いので、担当の側の coord-checkpoint list が数えた分を使う
        child = {'label': 'Big 2 / 下請けなし', 'main': {'model-big': 3}, 'sub': {}, 'until': at('2031-05-14 10:03:17'), 'by': 'child'}
        item = {'id': 'w-1', 'child': 'far-child', 'drafted_at': '2031-05-14 10:07:43', 'models': dict(child)}
        with FakeLayers(agent={'impl': AGENT}):
            got = cm.item_models({}, item, {}, locate=lambda t: (None, None))
            self.assertEqual((got['label'], got['by']), ('Big 2 / 下請けなし', 'child'))
            self.assertEqual(cm.item_models({}, item, {}, locate=lambda t: ('/w/far', None))['label'], 'Big 2・Small 1 / 下請け Small 1 (3 本)')  # 拾えれば窓口の数え

    def test_own_models_reads_the_newest_conversation(self):
        with tempfile.TemporaryDirectory() as d, FakeLayers(agent={'impl': AGENT + f"""

def transcript_files(worktree_name, roots=None):
    import glob
    return glob.glob({d!r} + '/*.jsonl')
"""}):
            old, new = os.path.join(d, 'old-conv.jsonl'), os.path.join(d, 'now-conv.jsonl')
            for p in (old, new):
                open(p, 'w').close()
            os.utime(old, (1, 1))
            got = cm.own_models('/w/child-y', now_s=at('2031-05-14 12:13:29'))
            self.assertEqual((got['session'], got['by'], got['worktree']), ('now-conv', 'child', 'child-y'))
            import layers
            self.assertEqual(layers.impl('agent').CALLS[-1][3], 'now-conv')
        with FakeLayers():
            self.assertIsNone(cm.own_models('/w/child-y'))



REMOTE_COUNT_LAYER = """
CALLS = []


def far_counts(cfg, child, since_s, until_s):
    CALLS.append(child)
    return ({'model-big': 4}, {}) if child == 'far-kid' else None


REMOTE_MODEL_COUNTS = (far_counts,)
"""


class FarChild(unittest.TestCase):
    def test_child_on_another_machine_is_counted_by_the_layer(self):
        # 窓口の PC に会話の記録が無い別の機械の担当は、レイヤーが登録した数え (REMOTE_MODEL_COUNTS) で数える
        config = {'child_hosts': {'far-kid': {'host': 'far', 'path': '/far/w', 'session': 'kind_id:s_7'}}, 'children': {'far-kid': 'kind_id:s_7'}}
        item = {'id': 'w-1', 'child': 'far-kid', 'drafted_at': '2031-05-14 10:07:43'}
        with FakeLayers(agent={'impl': AGENT}, project={'impl': REMOTE_COUNT_LAYER}):
            got = cm.item_models({}, item, config, locate=lambda t: (None, None))
            self.assertEqual((got['label'], got['remote']), ('Big 2 / 下請けなし', 'far-kid'))
            self.assertEqual(cm.item_models({}, {'id': 'w-2', 'child': 'near-kid'}, config, locate=lambda t: (None, None))['label'], '不明')


QUIET_AGENT = """
CALLS = []


def model_counts(worktree_path, since_s, until_s, session=None, roots=None):
    CALLS.append((worktree_path, since_s, until_s))
    if worktree_path != '/home/u/.places/repo/coord-main' or until_s - since_s < WIDE:
        return {}, {}
    return {'model-big': 2}, {}


def model_label(model):
    return {'model-big': 'Big 2'}.get(model, model)


WIDE = 0
"""
ROOT = '/home/u/.places/repo/coord-main'
FAR_CONFIG = {'coordinator_worktree': ROOT, 'children': {'far-kid': 'kind_id:s_7'},
              'child_hosts': {'far-kid': {'host': 'far', 'path': '/far/w', 'session': 'kind_id:s_7'}}}


class WhoWroteIt(unittest.TestCase):
    """チケットの文を書いた人の会話で数えるか (窓口と担当を取り違えない)"""

    def models(self, item, agent=QUIET_AGENT, config=None):
        with FakeLayers(agent={'impl': agent}, runtime={'impl': SENDER_RUNTIME}, project={'impl': REMOTE_COUNT_LAYER}):
            config = config or FAR_CONFIG
            return cm.item_models({}, item, config, locate=cm.locator(config, places={}, provider=lambda sid: None))

    def test_copied_draft_of_a_far_child_is_counted_from_that_child(self):
        # 下書きのコピーは窓口の worktree の中にある。担当の欄がタスクの id でも、パスの担当の名前で引く
        item = {'id': 'w-1', 'task': 'F-task-1', 'drafted_at': '2031-05-14 10:07:43', 'from_child': ROOT + '/copies/far-kid/points/w-1.json'}
        got = self.models(item)
        self.assertEqual((got['label'], got['remote'], got['worktree']), ('Big 2 / 下請けなし', 'far-kid', 'far-kid'))

    def test_copied_draft_never_gets_the_coordinator_model(self):
        # 担当が別の機械の一覧から外れて数えられないときも、窓口のモデルで埋めない
        item = {'id': 'w-2', 'child': 'gone-kid', 'drafted_at': '2031-05-14 10:07:43', 'from_child': ROOT + '/copies/gone-kid/points/w-2.json'}
        self.assertEqual(self.models(item)['label'], '不明')

    def test_item_written_by_the_coordinator_is_counted_from_the_coordinator(self):
        for item in ({'id': 'q-1', 'task': 'coord'}, {'id': 'q-2', 'task': 'F-task-3'}, {'id': 'q-3', 'child': 'idle-kid'}):
            got = self.models({**item, 'drafted_at': '2031-05-14 10:07:43', 'from_child': '/tmp/spec/q.json'})
            self.assertEqual((got['label'], got['worktree']), ('Big 2 / 下請けなし', 'coord-main'), item)
            self.assertEqual(got['until'] - got['since'], cm.MIN_WINDOW_S)

    def test_coordinator_window_widens_only_when_the_last_half_hour_is_empty(self):
        item = {'id': 'q-4', 'task': 'coord', 'drafted_at': '2031-05-14 10:07:43', 'from_child': '/tmp/spec/q.json'}
        got = self.models(item, QUIET_AGENT.replace('WIDE = 0', 'WIDE = 7200'))
        self.assertEqual((got['label'], got['until'] - got['since']), ('Big 2 / 下請けなし', cm.MAX_WINDOW_S))

    def test_draft_in_a_child_worktree_is_not_filled_from_the_coordinator(self):
        item = {'id': 'q-5', 'child': 'kid-a', 'drafted_at': '2031-05-14 10:07:43', 'from_child': '/home/u/.places/repo/kid-a/points/q.json'}
        self.assertEqual(self.models(item)['label'], '不明')

    def test_wrongly_labelled_copy_is_counted_again_once(self):
        with FakeLayers(runtime={'impl': SENDER_RUNTIME}):
            item = {'id': 'w-1', 'drafted_at': '2031-05-14 10:07:43', 'from_child': ROOT + '/copies/far-kid/points/w-1.json',
                    'models': {'label': 'Big 2 / 下請けなし', 'until': at('2031-05-14 10:07:43'), 'ver': cm.MODELS_VER - 1}}
            self.assertTrue(cm.needs_models(item, config=FAR_CONFIG))
            item['models']['ver'] = cm.MODELS_VER
            self.assertFalse(cm.needs_models(item, config=FAR_CONFIG))
            near = {**item, 'from_child': '/home/u/.places/repo/kid-a/points/q.json', 'models': {**item['models'], 'ver': cm.MODELS_VER - 1}}
            self.assertFalse(cm.needs_models(near, config=FAR_CONFIG))
            self.assertIsNone(cm.draft_place(item, FAR_CONFIG))
            self.assertEqual(cm.draft_place(near, FAR_CONFIG), ('/home/u/.places/repo/kid-a', None))


if __name__ == '__main__':
    unittest.main()
