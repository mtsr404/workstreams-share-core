"""一覧のチケットの頭のテスト: 番号・高中低・本体のモデル・どこから来たか だけを出す。

- どこから来たか (coord_origin) は場所の種類と月日で言い、時刻を出さない。窓口のチャット・ワーカーのチャット・
  チケットへのコメントと答え・議事録・スマホ・AI が見つけた を取り違えない
- 頭から種類のラベル (選ぶ・あなたの作業)・分類と段階のラベル・仕事の題・返事の行を出さない。モデルは「モデル:」を付けない
"""
import json
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
sys.path.insert(0, HERE)
import coord_origin  # noqa: E402

WINDOW = 'front-desk'


def records(todo=(), ledger=None, words=(), decisions=(), requests=None, children=('worker-a',)):
    state = {'todo': list(todo), 'ledger': ledger or {}, 'children': [{'key': k, 'title': k} for k in children]}
    return coord_origin.Records(state, list(words), list(decisions), requests or {'rows': []}, WINDOW)


def row(id_, from_, section='working'):
    return {section: [{'id': id_, 'from': from_}]}


class Origin(unittest.TestCase):
    def test_body_quote_found_in_window_chat(self):
        w = {'id': 'w-0000000001', 'at': '2015-03-21 09:10', 'place': WINDOW, 'text': 'これを一覧に足したい。急ぎ'}
        t = {'id': 'a', 'why': '3/21 夕方のあなた「これを一覧に足したい」から。今出す理由: 図ができた'}
        self.assertEqual(records(words=[w]).origin(t), '3/21 窓口のチャットから')

    def test_body_answer_to_ticket(self):
        t = {'id': 'a', 'why': '3/18 にあなたの答えで決まった形から。今出す理由: 作り終えた'}
        self.assertEqual(records().origin(t), '3/18 チケットへのあなたの答えから')

    def test_phone_relay(self):
        t = {'id': 'a', 'task': 'F-x'}
        self.assertEqual(records(ledger=row('F-x', '本人 3/22 スマホから「直して」')).origin(t), '3/22 スマホから窓口へ送った言葉から')

    def test_window_chat_wins_over_meeting_words(self):
        # 本人の言葉に相談の語があり、後ろに会議が書いてあっても、本人が窓口のタブで言ったのが元
        fr = '本人 3/21 窓口のタブで直接「この件を相談したい」、3/21 の会議で別の人「足りない」'
        self.assertEqual(records(ledger=row('F-x', fr)).origin({'id': 'a', 'task': 'F-x'}), '3/21 窓口のチャットから')

    def test_meeting_minutes(self):
        self.assertEqual(records(ledger=row('F-x', '2/5 棚の定例 議事録 ')).origin({'id': 'a', 'task': 'F-x'}), '2/5 棚の定例の議事録から')
        self.assertEqual(records(ledger=row('F-x', '3/7 棚卸し mtg の文字起こし')).origin({'id': 'a', 'task': 'F-x'}), '3/7 棚卸し mtg の議事録から')

    def test_owner_word_on_ticket_comment_or_answer(self):
        comment = {'id': 'w-00000000aa', 'at': '2015-03-12 09:10', 'place': 'ダッシュボード', 'item': 'other', 'text': '選択: どれも合わない / ここを直して'}
        answer = {'id': 'w-00000000bb', 'at': '2015-03-13 09:10', 'place': 'ダッシュボード', 'item': 'other', 'text': '選択: この形にする'}
        rec = records(ledger={'working': [{'id': 'F-x', 'from': 'w-00000000aa'}, {'id': 'F-y', 'from': 'w-00000000bb'}]}, words=[comment, answer])
        self.assertEqual(rec.origin({'id': 'a', 'task': 'F-x'}), '3/12 チケットへのあなたのコメントから')
        self.assertEqual(rec.origin({'id': 'b', 'task': 'F-y'}), '3/13 チケットへのあなたの答えから')

    def test_first_owner_word_from_requests_in_worker_chat(self):
        old = {'id': 'w-00000000c1', 'at': '2015-03-22 09:10', 'place': 'worker-a', 'text': '直して'}
        new = {'id': 'w-00000000c2', 'at': '2015-03-22 11:20', 'place': WINDOW, 'text': 'まだ?'}
        req = {'rows': [{'tasks': ['item:a'], 'words': ['w-00000000c2', 'w-00000000c1']}]}
        self.assertEqual(records(words=[old, new], requests=req).origin({'id': 'a'}), '3/22 ワーカー (担当の AI) のチャットから')

    def test_found_by_ai(self):
        self.assertEqual(records(ledger=row('F-x', '担当 x の作業中', section='found')).origin({'id': 'a', 'task': 'F-x'}), coord_origin.FOUND)

    def test_nothing_recorded(self):
        st = {'todo': [{'id': 'lonely', 'title': '元の無いチケット'}]}
        with mock.patch.object(coord_origin, 'window_key', return_value=WINDOW):
            self.assertEqual(coord_origin.origins(st), {'lonely': coord_origin.NONE})

    def test_one_rebuild_at_a_time_and_others_get_the_previous_result(self):
        """窓口が state.json を続けて書くと控えが外れる。組み立て直しは 1 本だけにし、その間の要求は前の結果を待たずに返す
        (要求ごとに組み立て直してサーバーが詰まり、監視がハングとみなしたことがある)"""
        st = {'todo': [{'id': 'lonely', 'title': '元の無いチケット'}]}
        with mock.patch.object(coord_origin, 'window_key', return_value=WINDOW), mock.patch.dict(coord_origin._CACHE, {}, clear=True):
            first = coord_origin.origins(st)
            st2 = {'todo': [{'id': 'lonely', 'title': '元の無いチケット'}, {'id': 'new-one', 'title': '新しいチケット'}]}
            built = []
            with mock.patch.object(coord_origin, '_build', side_effect=lambda *a: built.append(a) or {}):
                self.assertTrue(coord_origin._BUILDING.acquire())  # ほかの要求が組み立て直している最中
                try:
                    self.assertIs(coord_origin.origins(st2), first)  # 待たずに前の結果
                finally:
                    coord_origin._BUILDING.release()
                self.assertEqual(built, [])
                coord_origin.origins(st2)  # 組み立てが空いていれば、今の一覧で組み立て直す
                self.assertEqual(len(built), 1)

    def test_no_clock_time_in_any_phrase(self):
        w = {'id': 'w-0000000001', 'at': '2015-03-21 09:10', 'place': WINDOW, 'text': 'x'}
        rec = records(words=[w])
        for f in (w, dict(w, place='worker-a'), dict(w, place='会議', meeting='棚の定例'), dict(w, item='q', text='選択: A')):
            self.assertNotRegex(rec.say(f), r'\d{1,2}:\d\d', f)


def item_card_source():
    src = open(os.path.join(TEMPLATE, 'dashboard', 'index.html'), encoding='utf-8').read()
    i = src.index('function itemCard(')
    return src, src[i:src.index('\n}\n', i)]


class CardHead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src, cls.card = item_card_source()
        cls.head = cls.card[cls.card.index('<div>'):cls.card.index('<h3>')]

    def test_head_drops_kind_tags_task_and_reply_line(self):
        for gone in ('class="kind', 'class="task"', 'data-priority=', 'data-stage=', 'replyMark', 'reply-line', 'あなたの作業', "'選ぶ'"):
            self.assertNotIn(gone, self.head, gone)
        self.assertNotIn('function replyMark', self.src)

    def test_callout_is_right_under_the_title_and_outside_the_fold(self):
        order = [self.card.index(x) for x in ('<h3>', 'calloutBlock(t)', 'class="reply"', 'class="more-body folded"', 'class="more"', 'linesBlock(t)')]
        self.assertEqual(order, sorted(order))
        i = self.src.index('function calloutBlock(')
        block = self.src[i:self.src.index('\n}\n', i)]
        self.assertIn('rows.length ?', block, '空の枠を描かない')
        self.assertIn('esc(r)', block)

    def test_head_keeps_priority_model_and_origin(self):
        self.assertIn('priorityBar(t)', self.head)
        self.assertIn('modelTag(t)', self.head)
        self.assertIn('class="item-origin"', self.head)
        self.assertLess(self.head.index('modelTag(t)'), self.head.index('item-origin'), 'どこからはモデルの右')

    def test_model_tag_shows_only_the_name(self):
        i = self.src.index('function modelTag(')
        body = self.src[i:self.src.index('\n}\n', i)]
        self.assertNotIn('モデル: ', body)

    def test_origin_is_as_dark_as_the_body(self):
        rule = re.search(r'(?m)^  \.todo \.item-origin \{([^}]*)\}', self.src)
        self.assertIsNotNone(rule)
        self.assertIn('color:var(--ink)', rule.group(1))
        self.assertIn('text-overflow:ellipsis', rule.group(1))

    def test_lowered_and_held_dates_are_month_slash_day(self):
        self.assertIn('mdhm(low.at)', self.head)
        self.assertNotIn('.slice(5, 16)', self.head)


class StateApiOrigin(unittest.TestCase):
    def test_state_api_puts_origin_on_each_open_item(self):
        import test_state_view as tsv
        case = tsv.StateApi('test_state_api_sends_counts_instead_of_closed_items')
        case.setUp()
        try:
            with mock.patch.object(tsv.server.coord_origin, 'origins', return_value={'item-open': '3/21 窓口のチャットから'}):
                body = case.get('/api/state')
        finally:
            case.doCleanups()
        self.assertEqual(body['state']['todo'][0]['origin'], '3/21 窓口のチャットから')


if __name__ == '__main__':
    unittest.main()
