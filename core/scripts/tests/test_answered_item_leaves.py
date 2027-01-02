"""本人が答えたチケットを一覧に残さない。
- 同じ質問のチケットが 2 枚あるとき、片方に答えたらもう片方も閉じる (答えた 1 枚だけが消えて複製が残った)
- 画面: 答えを送る前に始めた読み直しの返事が後から届いても、答えたチケットを一覧に戻さない
- チケットの置き換えで、新しいチケットに担当の欄が無くても、待っている担当のカードの古い id を書き換える"""
import copy
import http.client
import json
import os
import re
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
sys.path.insert(0, HERE)
import coord_common as cc  # noqa: E402
import layers  # noqa: E402
import server_harness  # noqa: E402  ローカルの server と試しの実行環境の土台
from test_publish import ItemCommands  # noqa: E402

INDEX = os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html')
AT = '2015-03-09 14:20:31'


def ticket(iid, **kw):
    return dict({'id': iid, 'kind': 'question', 'status': 'open', 'title': '地図の凡例を足すか', 'decide': '凡例を右下に置くか',
                 'why': '色の意味が読めない', 'options': [{'label': '置く'}, {'label': '置かない'}]}, **kw)


class Twins(unittest.TestCase):
    def test_answering_one_closes_the_copy_and_hands_over_the_child(self):
        s = {'todo': [ticket('map-legend', task='T-map'), ticket('map-legend-2', child='map-kid', task='map-kid'), ticket('other', title='別の話')],
             'children': [{'key': 'map-kid', 'wait_until': '2015-03-10 09:00 map-legend-2 の答え'}],
             'ledger': {'found': [{'id': 'T-map', 'mover': {'kind': 'owner', 'name': 'map-legend-2'}}]}}
        self.assertEqual(cc.close_answered_twins(s, 'map-legend', AT), ['map-legend-2'])
        self.assertEqual([t['id'] for t in s['todo']], ['map-legend', 'other'])
        self.assertEqual(s['todo'][0]['child'], 'map-kid', '担当の欄が無いと答えを自動で渡せない')
        self.assertEqual((s['questions'][0]['status'], s['questions'][0]['closed_note']),
                         ('closed', 'map-legend と同じチケットの複製。本人が 2015-03-09 14:20 に map-legend で答えた'))
        self.assertEqual(s['ledger']['found'][0]['mover']['name'], 'map-legend')
        self.assertEqual(s['children'][0]['wait_until'], '2015-03-10 09:00 map-legend の答え')

    def test_answering_the_copy_closes_the_first_one(self):
        s = {'todo': [ticket('map-legend', why='窓口が説明を直した'), ticket('map-legend-2', child='map-kid')]}
        self.assertEqual(cc.close_answered_twins(s, 'map-legend-2', AT), ['map-legend'])

    def test_other_questions_stay(self):
        for other in (ticket('map-legend-b', why='説明を直した別の案'), ticket('map-legend-2', decide='凡例を左上に置くか'),
                      ticket('map-legend-2', options=[{'label': '置く'}]), ticket('map-legend-2', kind='action')):
            s = {'todo': [ticket('map-legend'), other]}
            self.assertEqual(cc.close_answered_twins(s, 'map-legend', AT), [])
            self.assertEqual(len(s['todo']), 2)

    def test_items_without_title_or_decide_are_never_twins(self):
        for blank in ({'title': ''}, {'decide': ''}):
            self.assertFalse(cc.same_question(ticket('a', **blank), ticket('b', **blank)))

    def test_unknown_item_changes_nothing(self):
        s = {'todo': [ticket('map-legend'), ticket('map-legend-2')]}
        before = copy.deepcopy(s)
        self.assertEqual(cc.close_answered_twins(s, 'gone', AT), [])
        self.assertEqual(s, before)

    def test_publishing_a_copy_replaces_the_first_even_when_the_child_differs(self):
        s = {'todo': [ticket('map-legend', child='map-kid')]}
        self.assertEqual([t['id'] for t in cc.near_same_open_items(s, ticket('legend-hand', task='T-map'))], ['map-legend'])
        self.assertEqual(cc.near_same_open_items(s, ticket('legend-hand', task='T-map'), skip=['map-legend']), [])
        self.assertEqual(cc.near_same_open_items(s, ticket('legend-hand', task='T-map', why='別の説明')), [])


class Cards(unittest.TestCase):
    def test_cards_are_rewritten_when_the_new_item_has_no_child(self):
        s = {'children': [{'key': 'map-kid', 'wait_until': 'zoom の答え'}, {'key': 'b', 'now': '別の作業'}]}
        self.assertEqual(cc.retarget_all_cards(s, None, ['zoom'], 'zoom-b'), [('map-kid', ['wait_until'])])
        self.assertEqual(s['children'][0]['wait_until'], 'zoom-b の答え')

    def test_an_id_that_is_also_a_childs_name_is_kept_on_other_cards(self):
        s = {'children': [{'key': 'zoom', 'now': 'zoom の答え待ち'}, {'key': 'b', 'now': '担当 zoom の結果を待つ'}]}
        self.assertEqual(cc.retarget_all_cards(s, 'zoom', ['zoom'], 'zoom-b'), [('zoom', ['now'])])
        self.assertEqual(s['children'][1]['now'], '担当 zoom の結果を待つ')


class PublishWithoutChild(ItemCommands, unittest.TestCase):
    def test_replacing_with_an_item_without_a_child_sends_nothing_and_rewrites_the_card(self):
        import coord
        self.assertEqual(self.add(id='zoom')[0], 0)
        self.assertEqual(self.publish('zoom')[0], 0)
        self.assertEqual(self.add(id='zoom-2')[0], 0)
        s = self.read()
        s['children'][0]['wait_until'] = '2015-03-10 09:00 zoom の答え'
        draft = s['todo_drafts'][0]
        draft.pop('child', None)
        draft['task'] = 'T-zoom'
        with open(self.state, 'w') as f:
            json.dump(s, f)
        with mock.patch.object(coord, 'load_config', return_value={'children': {'kid': 'sid-kid'}}), \
                mock.patch.object(coord, 'chat_send', side_effect=AssertionError('担当へ送った')) as chat, \
                mock.patch.object(coord, 'deliver', side_effect=AssertionError('担当へ送った')) as sent:
            code, out = self.publish('zoom-2', closes=['zoom'])
        self.assertEqual(code, 0, out)
        sent.assert_not_called()
        chat.assert_not_called()
        self.assertEqual([x['id'] for x in self.read()['todo']], ['zoom-2'])
        self.assertEqual(self.read()['children'][0]['wait_until'], '2015-03-10 09:00 zoom-2 の答え')


class AnswerEndpoint(server_harness.LocalServer):
    """server の /api/answer を通る道で、選択・コメントのどちらでも複製が一覧に残らない"""

    def answer(self, **kw):
        with open(os.path.join(self.dash, 'state.json'), 'w') as f:
            json.dump({'todo': [ticket('map-legend'), ticket('map-legend-2', child='child-a'), ticket('other', title='別の話')], 'children': [{'key': 'child-a'}]}, f)
        self.post(dict({'question_id': 'map-legend', 'choices': [], 'note': ''}, **kw))
        with open(os.path.join(self.dash, 'state.json')) as f:
            return json.load(f)

    def test_choice(self):
        s = self.answer(choices=['置く'])
        self.assertNotIn('map-legend-2', [t['id'] for t in s['todo']])
        self.assertIn('other', [t['id'] for t in s['todo']])

    def test_answer_to_a_replaced_ticket_is_taken_apart(self):
        """差し替えの前の内容を見て押した答えも受け取る。選んだ物は、本人が見ていない内容への答えにならないよう分けて残す"""
        at = '2015-04-13 06:00:01'

        def send(replaced, **kw):
            with open(os.path.join(self.dash, 'state.json'), 'w') as f:
                json.dump({'todo': [{**ticket('map-legend'), **({'replaced_at': replaced} if replaced else {})}], 'children': []}, f)
            self.post({'question_id': 'map-legend', 'choices': ['置く'], 'note': '', **kw})
            with open(os.path.join(self.dash, 'answers.json')) as f:
                row = json.load(f)[-1]
            return row['choices'], (row.get('late') or {}).get('choices')
        taken, apart = (['置く'], None), (['コメント'], ['置く'])
        self.assertEqual(send(at, seen=''), apart)
        self.assertEqual(send(at, seen=at), taken)
        self.assertEqual(send('', seen=''), taken)
        self.assertEqual(send('', question_id='gone', seen=at), taken)
        self.assertEqual(send(at), apart)  # 見ていた時刻を送らない画面 (前から開いたままの物) は、差し替えを知らずに押している
        self.assertEqual(send(''), taken)

    def test_an_accepted_answer_survives_a_restart(self):
        """スクリプトを入れ替える間に押した答え。受け取ったと返した物は全部残り、返せなかった物は画面が送れなかったと出す"""
        with open(os.path.join(self.dash, 'state.json'), 'w') as f:
            json.dump({'todo': [], 'children': []}, f)
        path, kept, stopped = os.path.join(self.dash, 'answers.json'), [], threading.Event()
        with open(path, 'w') as f:
            json.dump([], f)

        def press(name):
            n = 0
            while not stopped.is_set():
                n += 1
                try:
                    self.post({'question_id': f'{name}-{n}', 'choices': ['置く'], 'note': ''})
                    kept.append(f'{name}-{n}')
                except (OSError, http.client.HTTPException):  # 止まっている間 (起こし直す途中は番号も無い)
                    stopped.wait(0.02)
        hands = [threading.Thread(target=press, args=(f'p{i}',)) for i in range(4)]
        for h in hands:
            h.start()
        try:
            for _ in range(2):
                before, end = len(kept), time.monotonic() + 20
                while len(kept) < before + 5 and time.monotonic() < end:
                    time.sleep(0.02)
                server_harness.stop(self.server)
                type(self).start_server()
        finally:
            stopped.set()
            for h in hands:
                h.join()
        with open(path, encoding='utf-8') as f:
            got = [a['question_id'] for a in json.load(f)]
        self.assertGreaterEqual(len(kept), 10)
        self.assertEqual(set(kept) - set(got), set())

    def test_comment(self):
        s = self.answer(note='左上のほうが見やすい')
        self.assertEqual([t['id'] for t in s['todo']], ['other'])
        self.assertEqual([t['id'] for t in s['todo_waiting']], ['map-legend'])


class Page(unittest.TestCase):
    """index.html の load・renderTodo・deferAnswer をそのまま node で動かし、読み直しの返事の順を入れ替える"""

    def run_page(self, scenario):
        with open(os.environ.get('INDEX_HTML') or INDEX, encoding='utf-8') as f:
            html = f.read()
        part = html[html.index('const UNDO_MS'):html.index("window.addEventListener('pagehide'")] \
            + html[html.index('function renderTodo('):html.index('// どこから来たかを、広い画面では')]
        head = html[html.index('let loadSeq') if 'let loadSeq' in html else html.index('async function load(force)'):]
        load = head[:head.index('  window.__liveAge')] + '\n  renderTodo(state, answers, {});\n}\n'
        js = """
const window = { addEventListener() {} }, prioLocal = {}; let lastStamp = null, shownIds = [];
const created = []; const el = () => { const e = ({ setAttribute() {}, querySelector: () => ({}), classList: { toggle() {} } }); created.push(e); return e; }, els = {};
const document = { getElementById: id => els[id] = els[id] || el(), createElement: el, body: { appendChild() {} }, addEventListener() {}, querySelectorAll: () => [], querySelector: () => null };
const alerts = [], alert = t => alerts.push(t), drawn = [], itemOpen = new Map(), ses = {}, sessionStorage = { getItem: k => ses[k] ?? null, setItem: (k, v) => { ses[k] = v; } }, location = { port: '' }, itemCard = t => { drawn.push(t); return ''; }, emptyArt = () => '', bindItems = () => {}, fitOrigins = () => {};
const patchKeyed = (_, rows) => { shownIds = rows.map(r => r[0]); return true; };
const server = { todo: [{ id: 'q1' }, { id: 'q2' }], answers: [] }, waiting = [];
const reply = () => { const body = JSON.parse(JSON.stringify({ state: { todo: server.todo }, answers: server.answers, answered_at: server.answered_at })); return { json: async () => body }; };
let post = null; const fetch = (u, o) => o && o.method === 'POST' ? post(u, o) : new Promise(res => { const r = reply(); waiting.push(() => res(r)); });
const tick = () => new Promise(r => setImmediate(r));
const settle = async i => { waiting.splice(i, 1)[0](); await tick(); await tick(); };
const accept = at => { server.answers.push({ question_id: 'q1', at, choices: ['A'] }); return { ok: true }; };
const drain = async () => { while (waiting.length) await settle(0); };
""" + part + load + f"""
if (!globalThis.readDrafts) globalThis.readDrafts = () => ({{}});
(async () => {{ const out = {{}}; load(true); await drain(); {scenario}; out.alerts = alerts; console.log(JSON.stringify(out)); process.exit(0); }})();"""
        node = os.environ.get('COORD_TOOL_NODE') or layers.tool('node')
        r = subprocess.run([node, '-'], input=js, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_reload_started_before_the_answer_does_not_bring_it_back(self):
        out = self.run_page("""
          let done; const p = deferAnswer('q1', () => new Promise(r => { done = r; })); await drain(); out.pressed = shownIds;
          pendingSend.get('q1').send(); load(false); await settle(0); out.sending = shownIds;   // 送っている間の 10 秒ごとの読み直し
          load(false); done(accept('2015-03-09 14:20:31')); await p; load(true);                // 古い読み直しが残ったまま、送った後の読み直し
          await settle(1); out.after = shownIds; await settle(0); out.late = shownIds;""")
        self.assertEqual(out, {'pressed': ['q2'], 'sending': ['q2'], 'after': ['q2'], 'late': ['q2'], 'alerts': []})

    def test_item_comes_back_when_the_coordinator_revises_it(self):
        out = self.run_page("""
          const p = deferAnswer('q1', async () => accept('2015-03-09 14:20:31')); pendingSend.get('q1').send(); await p;
          server.todo[0].revised_at = '2015-03-09 14:25:00'; load(true); await drain(); out.revised = shownIds;""")
        self.assertEqual(out['revised'], ['q1', 'q2'])

    def test_failed_send_puts_the_item_back(self):
        for send, alerts in (("async () => ({ ok: false })", 0), ("async () => { throw new Error('net'); }", 1)):
            out = self.run_page(f"""
              const p = deferAnswer('q1', {send}); pendingSend.get('q1').send(); const r = await p; out.r = r && r.ok;
              load(true); await drain(); out.back = shownIds;""")
            self.assertEqual((out['back'], len(out['alerts'])), (['q1', 'q2'], alerts))

    def test_flagged_item_is_replaced_by_a_slim_card_until_it_is_answered_again(self):
        """返事を差し戻したチケット: 同じ場所に「答え直すまで下げました」のカードが出る。下げる前の一覧が後から届いても戻さず、
        カードは時間が来れば消える (書きかけの一言があれば残す)。答え直したチケットが届けば、すぐチケットに替わる"""
        out = self.run_page("""
          const FLAG_LOCAL_MS = 180000, FLAG_KINDS = { not_answer: '答えになっていない' }, esc = x => String(x);
          Object.assign(globalThis, { FLAG_LOCAL_MS, FLAG_KINDS, esc });
          let typed = ''; document.querySelectorAll = () => [{ dataset: { cfNote: 'item|q1' }, value: typed }];
          const d = flagDown.q1 = { title: '題 1', kind: 'not_answer', at: '2015-03-09 14:20:31', t: Date.now(), idx: 0, until: Date.now() + 1000 };
          out.card = flagDownCard('q1', d); out.sentCard = flagDownCard('q1', { ...d, sent: true });
          load(true); await drain(); out.pressed = shownIds;
          d.until = 0; typed = '書きかけ'; load(true); await drain(); out.typing = shownIds;
          typed = ''; load(true); await drain(); out.gone = shownIds;
          server.todo[0].revised_at = '2015-03-09 14:25:00'; load(true); await drain(); out.back = shownIds; out.left = Object.keys(flagDown);""")
        self.assertEqual((out['pressed'], out['typing'], out['gone'], out['back'], out['left']), (['flag:q1', 'q2'], ['flag:q1', 'q2'], ['q2'], ['q1', 'q2'], []))
        for text in ('答え直すまで下げました', '題 1', '「答えになっていない」は窓口に届いています', '答え直したら、この一覧に戻ります', 'data-cf-note="item|q1"'):
            self.assertIn(text, out['card'])
        self.assertIn('一言も窓口に届きました', out['sentCard'])
        self.assertNotIn('textarea', out['sentCard'])


class Unsent(Page):
    """送れなかった答えを画面が控え、同じ番号で送り直す。開き直しても残り、取り消せる"""
    PRE = """
          const store = {}; globalThis.localStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } }; globalThis.CSS = { escape: x => x };
          globalThis.DRAFT_KEY = 'drafts'; globalThis.readDrafts = () => JSON.parse(store.drafts || '{}'); globalThis.clearDraft = id => { const d = readDrafts(); delete d[id]; store.drafts = JSON.stringify(d); };
          globalThis.esc = x => String(x);
          let net = 'cut'; const sent = [];
          post = async (u, o) => { const b = JSON.parse(o.body); if (net === 'cut') throw new Error('net'); sent.push(b.press); if (net === 'lost') { net = 'ok'; throw new Error('reset'); }
            return { ok: true, status: 200, json: async () => ({ ok: true }) }; };
          store.drafts = JSON.stringify({ q1: { note: '書いた文', checked: ['A'] } });
          const press = async () => { const p = deferAnswer('q1', answerPost('q1', { choices: ['A'], note: '書いた文' })); await drain(); pendingSend.get('q1').send(); const r = await p; clearDraft('q1'); load(true); await drain(); return r; };
    """

    def run_page(self, scenario):
        return super().run_page(self.PRE + scenario)

    test_reload_started_before_the_answer_does_not_bring_it_back = test_item_comes_back_when_the_coordinator_revises_it = None
    test_failed_send_puts_the_item_back = test_flagged_item_is_replaced_by_a_slim_card_until_it_is_answered_again = None

    def test_kept_and_sent_again_with_the_same_number(self):
        out = self.run_page("""
          const r = await press(); out.queued = r.queued; out.hidden = shownIds; const kept = readOut(); out.kept = kept.map(e => [e.id, e.label, e.tries]);
          out.html = outHtml(kept);
          net = 'lost'; const f1 = outFlush(true); await drain(); await f1; out.stillKept = readOut().length;
          const f2 = outFlush(true); await tick(); await drain(); await f2; out.left = readOut().length; out.same = sent.length === 2 && sent[0] === sent[1] && sent[0] === kept[0].press; load(true); await drain(); out.after = shownIds;""")
        self.assertEqual((out['queued'], out['hidden'], out['kept'], out['stillKept'], out['left'], out['same'], out['after']),
                         (True, ['q2'], [['q1', 'A / 書いた文', 1]], 1, 0, True, ['q2']))
        for text in ('まだ届いていない答えが 1 件あります', 'つながったら送ります', '取り消す'):
            self.assertIn(text, out['html'])

    def test_cancel_puts_back_the_item_and_the_draft(self):
        out = self.run_page("""
          await press(); outBack(readOut()[0]); load(true); await drain(); out.back = shownIds; out.draft = readDrafts().q1; net = 'ok'; await outFlush(true); out.sent = sent.length;""")
        self.assertEqual((out['back'], out['draft'], out['sent']), (['q1', 'q2'], {'note': '書いた文', 'checked': ['A']}, 0))

    def test_only_received_is_shown_after_sending(self):
        out = self.run_page("""net = 'ok'; await press(); out.toast = els['got-toast'] ? els['got-toast'].textContent : created.map(e => e.textContent).filter(Boolean); out.left = readOut().length;""")
        self.assertIn('受け取りました', out['toast'])
        self.assertEqual((out['left'], out['alerts']), (0, []))


class Held(Unsent):
    """書きかけか、開いているカードは、読んでいる途中で内容を差し替えない"""
    test_kept_and_sent_again_with_the_same_number = test_cancel_puts_back_the_item_and_the_draft = test_only_received_is_shown_after_sending = None
    LOOK = """
          const look = () => drawn.map(t => [t.id, t.why, t.press_seen]); const draw = async () => { drawn.length = 0; load(true); await drain(); return look(); };
          server.todo = [{ id: 'q1', why: '前', press_seen: 's1' }, { id: 'q2', why: '前' }]; store.drafts = '{}'; await draw();
          const swap = () => { server.todo = [{ id: 'q1', why: '後', press_seen: 's2' }, { id: 'q2', why: '後' }]; };
    """

    def test_a_card_with_a_draft_keeps_what_was_read_until_the_draft_is_gone(self):
        out = self.run_page(self.LOOK + """
          store.drafts = JSON.stringify({ q1: { note: '書きかけ', checked: [] } }); swap(); out.held = await draw(); out.seen = pressSeen.q1;
          server.todo = server.todo.slice(1); out.gone = await draw();
          const kept = JSON.parse(ses['coord.held:']); out.kept = Object.keys(kept); drawnItems = kept; out.reloaded = await draw();
          store.drafts = '{}'; out.cleared = await draw();""")
        self.assertEqual(out['held'], [['q1', '前', 's1'], ['q2', '後', None]])
        self.assertEqual(out['seen'], 's1')  # 答えには、見ていた内容の指紋が付く
        self.assertEqual((out['gone'], out['kept'], out['reloaded']), (out['held'], ['q1'], out['held']))
        self.assertEqual(out['cleared'], [['q2', '後', None]])

    def test_an_opened_card_is_kept_until_it_is_closed(self):
        out = self.run_page(self.LOOK + """
          itemOpen.set('q1', true); swap(); out.open = await draw(); itemOpen.set('q1', false); out.closed = await draw();""")
        self.assertEqual(([r[1] for r in out['open']], [r[1] for r in out['closed']]), (['前', '後'], ['後', '後']))

    def test_answering_anywhere_lets_the_new_content_in(self):
        out = self.run_page(self.LOOK + """
          store.drafts = JSON.stringify({ q1: { note: '書きかけ', checked: [] } }); await draw(); server.todo = server.todo.slice(1); server.answered_at = { q1: '2015-03-09 14:20:31' }; out.phone = await draw();""")
        self.assertEqual([r[0] for r in out['phone']], ['q2'])


if __name__ == '__main__':
    unittest.main()
