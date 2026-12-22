"""同じ worktree に会話が 2 つあって片方だけが止まった場合と、担当が窓口への依頼を報告に書いて止まった場合のテスト。
どちらも 30 分たてば通知が出る。手の空いた担当の監視は worktree の会話記録を全部読み、詰まりの数には報告に書いた依頼も入る"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import layers  # noqa: E402
import coord_busy  # noqa: E402
import coord_common  # noqa: E402
import coord_report  # noqa: E402
import sync_live  # noqa: E402
from fakes import FakeLayers  # noqa: E402

ASK = '窓口に頼むこと: 地図の凡例の色見本を並べたいので、空の worktree を一つ用意してほしい。'


# 試しのエージェント: 会話記録は <フォルダ>/< worktree の名前>/<セッション>.jsonl、1 行は {"role", "text", "at"} (付帯の行は {"meta": true})。
# 本物のエージェントの記録の形とフォルダの読み方は、エージェントのアダプターのテスト
FAKE_AGENT = """
import glob, json, os
def transcript_files(worktree_name, roots=None):
    return [p for r in roots or () for p in sorted(glob.glob(os.path.join(r, worktree_name, '*.jsonl')))]
def transcript_row(line):
    try:
        d = json.loads(line)
    except ValueError:
        return None
    if d.get('meta'):
        return {'id': None, 'at': 0, 'role': None, 'side': False, 'meta': True, 'summary': False, 'blocks': [], 'finished': []}
    return {'id': None, 'at': d.get('at') or 0, 'role': d.get('role'), 'side': False, 'meta': False, 'summary': False,
            'blocks': [{'type': 'text', 'text': d.get('text') or ''}], 'finished': []}
"""


def write_transcript(folder, name, rows):
    with open(os.path.join(folder, f'{name}.jsonl'), 'w', encoding='utf-8') as f:
        for role, text, t in rows:
            f.write(json.dumps({'role': role, 'text': text, 'at': t}, ensure_ascii=False) + '\n')


class TwoSessionsInOneWorkplace(unittest.TestCase):
    def setUp(self):
        fl = FakeLayers(agent={'impl': FAKE_AGENT})
        fl.__enter__()
        self.addCleanup(fl.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.folder = os.path.join(self.root, 'child-a')
        os.makedirs(self.folder)
        self.now = time.time()
        # sess-a は 31 分前に依頼を書いて黙り、sess-b は 2 分前にも書いている
        write_transcript(self.folder, 'sess-a', [('user', '凡例を描いて', self.now - 2700), ('assistant', ASK + 'フォルダができたら色見本を並べる。', self.now - 31 * 60)])
        write_transcript(self.folder, 'sess-b', [('user', '線の太さを変えて', self.now - 900), ('assistant', '線の太さを 2 段階にしている', self.now - 120)])
        write_transcript(self.folder, 'sess-c', [('assistant', '先週の下書き', self.now - 40 * 3600)])
        os.utime(os.path.join(self.folder, 'sess-c.jsonl'), (self.now - 40 * 3600, self.now - 40 * 3600))

    def test_the_last_talking_session_is_read_not_the_last_written_file(self):
        # 古い会話に付帯の行だけが足されて更新時刻が新しくなっても、話した時刻がいちばん新しい会話を選ぶ
        old = os.path.join(self.folder, 'sess-b.jsonl')
        write_transcript(self.folder, 'sess-b', [('assistant', '下書きの読み返し', self.now - 28 * 3600)])
        with open(old, 'a') as f:
            f.write(json.dumps({'meta': True}) + '\n')
        os.utime(old, (self.now, self.now))
        role, text, _ = coord_common.transcript_tail_state('child-a', roots=(self.root,), now_s=self.now)
        self.assertIn('用意してほしい', text)

    def test_the_newest_talk_wins_across_sessions(self):
        role, text, at = coord_common.transcript_tail_state('child-a', roots=(self.root,), now_s=self.now)
        self.assertEqual((role, text, at), ('assistant', '線の太さを 2 段階にしている', self.now - 120))

    def test_no_agent_layer_reads_nothing(self):
        with FakeLayers():
            self.assertIsNone(coord_common.transcript_tail_state('child-a', roots=(self.root,), now_s=self.now))


class NoLeftMainLine(unittest.TestCase):
    """担当が手すきになったときの通知 CHILD-IDLE には、やりかけの本筋の行を付けない (段階の記録が古いだけの誤りが多いため)。
    やりかけのまま止まる担当は、止まる前の処理と外から再開させる判定 (coord_wake.py) が拾う"""

    def test_idle_children_are_told_after_30_minutes_without_a_main_line(self):
        now = time.mktime(time.strptime('2015-03-27 10:00:01', '%Y-%m-%d %H:%M:%S'))
        states = lambda idle_s: coord_common.child_states({'children': {'child-a': 's'}}, {}, now,  # noqa: E731
                                                          tail_of=lambda k: ('assistant', '凡例の色を三つにそろえた。', now - idle_s))
        self.assertIsNone(sync_live.child_idle_notification(states(5 * 60), [], {}, now))
        subject, body = sync_live.child_idle_notification(states(33 * 60), [], {}, now)
        self.assertEqual(subject, 'CHILD-IDLE-DUE 1 人')
        self.assertNotIn('本筋', body)
        self.assertFalse(hasattr(coord_common, 'left_main_line') or hasattr(sync_live, 'left_main_lines'))


class ReportsCountAsWaiting(unittest.TestCase):
    NOW = time.mktime(time.strptime('2015-03-27 10:40', '%Y-%m-%d %H:%M'))

    def unread(self):
        return {'child-a': [{'at': '2015-03-27 10:10', 'text': ASK}],
                'child-b': [{'at': '2015-03-27 10:32', 'text': '色見本の一段目を描き終えた'}, {'at': '2015-03-27 10:02', 'text': '線の太さを測った'}]}

    def test_asking_report_counts_at_once_and_others_after_30_minutes(self):
        p = coord_busy.point(self.NOW, 'r', [], [], state={}, unread_reports=self.unread())
        # 数に入るのは依頼を含む報告だけ。ほかの報告はカードの側で扱う
        self.assertEqual((p['reports'], p['waiting'], p['oldest_min']), (1, 1, 30))
        p = coord_busy.point(self.NOW + 6 * 3600, 'r', [], [], state={}, unread_reports=self.unread())
        self.assertEqual(p['reports'], 1)  # 時間がたっても、依頼を含まない報告は数に入らない
        p = coord_busy.point(self.NOW - 29 * 60, 'r', [], [], state={}, unread_reports={'child-a': [{'at': '2015-03-27 10:10', 'text': ASK}]})
        self.assertEqual(p['reports'], 1)  # 依頼は書かれてすぐに数に入る
        rows = coord_busy.waiting_rows(self.NOW, 'r', [], [], state={}, unread_reports=self.unread())
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].startswith(f'30 分 {layers.child_word()}の依頼 (報告に書いた) child-a [2015-03-27 10:10]'))
        subject, body = coord_busy.busy_notification(p := coord_busy.point(self.NOW, 'r', [], [], state={}, unread_reports=self.unread()), rows, {}, self.NOW)
        self.assertEqual(subject, 'BUSY-DUE 最古 30 分・待ち 1 件')
        self.assertIn(f'{layers.child_word()}の依頼 (報告に書いた) child-a', body)

    def test_page_shows_reports_in_the_breakdown(self):
        with open(os.path.join(HERE, '..', 'coord-template', 'dashboard', 'index.html'), encoding='utf-8') as f:
            self.assertIn('うち読んでいない報告', f.read())


class ReportToolReturnsAsks(unittest.TestCase):
    def test_asking_report_is_kept_and_told_to_resend_as_question(self):
        with tempfile.TemporaryDirectory() as root:
            coord_dir = os.path.join(root, 'coord')
            os.makedirs(os.path.join(coord_dir, 'dashboard'))
            with open(os.path.join(coord_dir, 'config.json'), 'w') as f:
                json.dump({'children': {'child-b': 'sess-b'}, 'child_reports': True, 'run_id': 'r'}, f)
            reg = os.path.join(root, 'run_a.json')
            with open(reg, 'w') as f:
                json.dump({'coord_dir': coord_dir}, f)
            fake = "def cmd(key, **kw):\n    return 'ask-the-coordinator' if key == 'ask' else None\n"
            for text, code in ((ASK, 3), ('色見本の一段目を描き終えた', 0)):
                with FakeLayers(runtime={'impl': fake}), mock.patch.object(sys, 'argv', ['coord-report', text]), \
                        mock.patch.dict(os.environ, {coord_report.runtime.session_env(): 'sess-b'}), \
                        mock.patch.object(coord_report.layers, 'registry_files', return_value=[reg]), contextlib.redirect_stdout(io.StringIO()), \
                        contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(coord_report.main(), code)
                # 窓口に頼むことが要る報告は、実行環境の質問の送り方 (runtime.cmd('ask')) で送り直すよう返す
                self.assertEqual('ask-the-coordinator' in err.getvalue(), code == 3)
            with open(os.path.join(coord_dir, 'dashboard', 'reports', 'child-b.jsonl')) as f:
                self.assertEqual(len(f.readlines()), 2)  # 依頼を含む報告も記録には残る

    def test_both_copies_of_the_pattern_are_the_same(self):
        self.assertEqual(coord_report.REPORT_ASKS.pattern, coord_common.REPORT_ASKS.pattern)
        self.assertEqual(coord_report.REPORT_WAITS.pattern, coord_common.REPORT_WAITS.pattern)

    def test_waiting_counts_only_with_the_coordinator_or_the_owner(self):
        # 窓口や本人に関わらない待ち (外の結果を待つだけなど) では通知しない
        for text, asking in ((ASK, True), ('窓口に頼むこと: 凡例の並びを決める', True), ('凡例の色は本人が選ぶのを待っています。', True),
                             ('線の太さは窓口の判断まで止まっています', True), ('色見本の書き出しを待っています。窓口へは夕方に一度書く', False),
                             ('凡例の差し替えは止まっている', False), ('線の色はもう頼んであるので描かない', False), ('凡例の印刷は頼んでいない', False),
                             ('下書きの「窓口に頼むこと」の欄を空にした', False), ('窓口の判断を待っている間は色を塗らない', False)):
            self.assertEqual(coord_common.report_asks(text), asking, text)
            self.assertEqual(coord_report.report_asks(text), asking, text)


if __name__ == '__main__':
    unittest.main()
