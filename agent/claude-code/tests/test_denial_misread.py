"""コアの coord_send_guard.denial_misread_refusal (割り込みで取り消されただけの実行を、利用者が断ったように書いた送りを返す) が、
Claude Code の会話の記録にある取り消しを示す値 (toolDenialKind・取り消しの文) を読めることを確認する。
送りのコマンドは、組み立てたフォルダの実行環境のアダプターの書き方 (インターフェース runtime.send_line)"""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_send_guard as guard  # noqa: E402
import runtime  # noqa: E402

COORD = tempfile.mkdtemp()
os.makedirs(os.path.join(COORD, 'dashboard'))


def tearDownModule():
    shutil.rmtree(COORD, ignore_errors=True)

CONFIG = {'child_reports': True, 'run_id': 'local-1', 'auditor': 'auditor'}
CHILDREN = {'sid-child': 'child-a'}


def find(session_id):
    return (COORD, CONFIG, CHILDREN[session_id]) if session_id in CHILDREN else None


def send_command(kind, body):
    """kind はインターフェース runtime.send_line の種類 (ask: 答えを待つ質問・status: 区切りの通知)"""
    return runtime.send_line(kind, runtime.run_handle('local-1'), 's', body)


class DenialMisread(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def transcript(self, kind):
        path = os.path.join(self.tmp, f'{kind}.jsonl')
        rows = [{'type': 'user', 'message': {'content': 'x'}},
                {'type': 'user', 'toolUseResult': "The user doesn't want to take this action right now.", 'toolDenialKind': kind, 'timestamp': '2015-03-03T10:00:01Z'},
                {'type': 'assistant', 'message': {'content': 'y'}}]
        with open(path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(json.dumps(r) for r in rows) + '\n')
        return path

    def refuse(self, body, kind='cancelled', qtype='ask'):
        return guard.denial_misread_refusal(send_command(qtype, body), self.transcript(kind), 'sid-child', find)

    def test_cancelled_tool_written_as_owner_refusal_is_stopped(self):
        for body in ('凡例の版の書き出しが利用者に取り消されたので保留', '縮尺の差分の反映は拒否されたまま', '地図の書き出しはあなたが断ったので保留'):
            reason = self.refuse(body)
            self.assertIn('取り消しの種類が cancelled', reason or '', body)
        self.assertIn('割り込み', self.refuse('色見本の生成が止められた', kind='interrupted', qtype='status'))

    def test_other_kinds_or_wording_pass(self):
        self.assertIsNone(self.refuse('凡例の書き出しを利用者に止められた', kind='rejected'))
        self.assertIsNone(self.refuse('凡例の版を書き出した'))
        self.assertIsNone(self.refuse('この決まりは「利用者に止められた」の言い方を見る'))  # かぎ括弧の中は言い方の引用なので見ない
        # 仕組みに断られた事実の説明は、割り込みの後でも本人の拒否と読まない
        self.assertIsNone(self.refuse('凡例の送信は間隔の決まりにより止められた。要点は報告に残した', kind='interrupted', qtype='status'))
        self.assertIsNone(self.refuse('書き出しは Hook に止められた', kind='interrupted', qtype='status'))
        self.assertIsNotNone(self.refuse('書き出しは Hook を通った。色見本の生成が止められた', kind='interrupted', qtype='status'))
        self.assertIsNone(guard.denial_misread_refusal(send_command('ask', '縮尺の書き出しを利用者に止められた'), os.path.join(self.tmp, 'none.jsonl'), 'sid-child', find))
        self.assertIsNone(guard.denial_misread_refusal('git push', self.transcript('cancelled'), 'sid-child', find))

    def test_item_draft_is_read(self):
        item = os.path.join(self.tmp, 'item.json')
        with open(item, 'w', encoding='utf-8') as f:
            json.dump({'why': '凡例の差し替えはあなたに止められた'}, f, ensure_ascii=False)
        self.assertIsNotNone(self.refuse(f'チケット: {item}'))


if __name__ == '__main__':
    unittest.main()
