"""本人の発言を集める (コアの coord_owner_words.collect) を、Claude Code の会話の記録 (jsonl) で確認する。
記録の行の読み方 (アダプターの transcript_row・transcript_files・NOT_OWNER_PREFIXES) に加え、組み立てたフォルダの実行環境が入れる文
(インターフェース runtime.not_owner_prefixes と受信箱の通知の行) と、中継を示す頭の文字列 (コアの OWNER_MARK。試しの文字列に差し替える) も外すことを、コアの見分けと合わせて流す"""
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..')  # 組み立てたフォルダ
sys.path.insert(0, os.path.join(ROOT, 'scripts', 'coord-template'))
import coord_owner_words as ow  # noqa: E402
import runtime  # noqa: E402

NOW = time.time()
RELAY = '【中継】'  # 本人の言葉を別の道から中継したときに頭に付ける試しの文字列


def stamp(ago):
    return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(NOW - ago))


def rec(uid, text, ago=7200, kind='user'):
    content = [{'type': 'text', 'text': text}]
    return {'type': kind, 'uuid': uid, 'timestamp': stamp(ago), 'message': {'content': content}}


class Collect(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.root = os.path.join(self.dir, 'projects')
        for name, value in (('WORDS', 'w.jsonl'), ('TRACE', 't.json'), ('OFFSETS', 'o.json'), ('ANSWERS', 'a.json'), ('DASH', ''), ('STATE', 's.json')):
            p = mock.patch.object(ow, name, os.path.join(self.dir, value))
            p.start()
            self.addCleanup(p.stop)
        self.config = {'children': {'child-a': 's'}, 'auditor': 'audit', 'run_id': 'r'}
        self.registry = {'coordinator_worktree': '/x/coord-main'}
        p = mock.patch.object(ow, 'owner_mark', lambda: re.compile(r'^(?:' + re.escape(RELAY) + r')\s*'))
        p.start()
        self.addCleanup(p.stop)

    def write_transcript(self, session, records, name='s.jsonl', mode='w'):
        d = os.path.join(self.root, f'-Users-x-{session}')
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), mode) as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + '\n')

    def collect(self):
        return ow.collect(self.config, roots=[self.root], now_s=NOW, registry=self.registry)

    def test_owner_words_from_every_session_once_and_only_new_lines(self):
        injected = [rec(f'r{i}', p + ' 報告') for i, p in enumerate(runtime.not_owner_prefixes())]
        self.write_transcript('coord-main', [rec('u1', RELAY + '\n' + '凡例の色はいくつ?')] + injected + [
                                              rec('u3', 'ダッシュボードからの自動通知です'), rec('u7', '窓口からです。\n目盛りを細かくして'), rec('u8', f'窓口の{ow.layers.scripts_word()}からの自動の通知です'),
                                              rec('u10', f'あなたは 在庫の棚卸し の窓口 ({ow.layers.parent_word()}) の{ow.layers.child_word()}です。x'),  # 担当を作る依頼の頭 (呼び名は値の語)
                                              rec('u11', 'CHECK-DUE 3 件 棚のチケット'), rec('u12', '本人の答え: 「二つ目で」'),
                                              rec('u13', '<command-name>/clear</command-name>'), rec('u14', 'Caveat: The messages below were generated'),
                                              rec('a1', '目盛りを見ます', kind='assistant')])
        self.write_transcript('child-a', [rec('u4', '凡例を右に寄せたい')])
        self.write_transcript('other-team', [rec('u5', '隣の取り組みの話')])
        self.assertEqual(self.collect(), 2)
        rows = ow.read_rows()
        self.assertEqual({r['text'] for r in rows}, {'凡例の色はいくつ?', '凡例を右に寄せたい'})
        self.assertEqual({r['place'] for r in rows}, {'coord-main', 'child-a'})
        self.assertEqual(self.collect(), 0)
        self.write_transcript('coord-main', [rec('u6', '目盛りも足して')], mode='a')
        self.assertEqual(self.collect(), 1)

    def test_reply_after_the_owner_words(self):
        self.write_transcript('coord-main', [rec('u1', '凡例の枠を細くして'), rec('b2', '枠を 1px にした', kind='assistant'), rec('u3', 'それで')])
        self.collect()
        w = next(r for r in ow.read_rows() if r['text'] == '凡例の枠を細くして')
        self.assertEqual(ow.after_text(w), '枠を 1px にした')
        self.assertEqual(w['at'], time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(int(NOW - 7200))))


if __name__ == '__main__':
    unittest.main()
