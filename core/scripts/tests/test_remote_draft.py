"""別の PC の担当の下書きを取り寄せて振り分ける (coord_route.local_draft) と、振り分ける前に窓口が手を出すのを止める (early_touch)"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import coord_route as r  # noqa: E402

FAR = '/far/work/child-a'
DRAFT = FAR + '/.scratch/coord-points/legend.json'
CONFIG = {'route': 'live', 'children': {'child-a': 'a'}, 'child_hosts': {'child-a': {'host': 'srv', 'path': FAR}}}


class Remote(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        for name, value in (('REMOTE_DRAFTS', os.path.join(t.name, 'wt', '.scratch', 'remote')), ('HOLDS', os.path.join(t.name, 'holds.json')), ('SHADOW', os.path.join(t.name, 'shadow.jsonl'))):
            p = mock.patch.object(r, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.far = {DRAFT: json.dumps({'title': '凡例', 'images': [{'path': FAR + '/fig/a.png'}, {'path': 'fig/b.png'}, {'path': '/etc/hosts'}], 'why': FAR + '/fig/a.png を見る'}),
                    FAR + '/fig/a.png': 'A', FAR + '/fig/b.png': 'B'}
        self.asked = []

    def fetch(self, child, paths, dest):
        self.asked += paths
        got = [p for p in paths if p in self.far]
        for p in got:
            out = os.path.join(dest, p.lstrip('/'))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, 'w', encoding='utf-8') as f:
                f.write(self.far[p])
            os.utime(out, (1000, 1000))
        return bool(got)

    def test_draft_and_its_files_are_copied_and_repointed(self):
        path = r.local_draft(DRAFT, 'child-a', CONFIG, self.fetch)
        with open(path, encoding='utf-8') as f:
            item = json.load(f)['item']  # 包まずに書いた下書きも同じ形にする
        images = [i['path'] for i in r.absolute_paths(item, path)['images']]
        self.assertTrue(all(os.path.isfile(p) for p in images[:2]))
        self.assertEqual(images[2], '/etc/hosts')  # worktree の外は取り寄せず、書き換えない
        self.assertNotIn('/etc/hosts', self.asked)
        self.assertEqual(item['why'], FAR + '/fig/a.png を見る')
        self.assertEqual(os.path.getmtime(path), 1000)
        self.assertEqual(os.path.basename(path), 'legend.json')

    def test_unreadable_drafts(self):
        self.assertIsNone(r.local_draft(FAR + '/none.json', 'child-a', CONFIG, self.fetch))
        self.assertIsNone(r.local_draft('/far/work/child-b/x.json', 'child-a', CONFIG, self.fetch))
        self.assertIsNone(r.local_draft(FAR + '/../child-b/x.json', 'child-a', CONFIG, self.fetch))
        self.assertIsNone(r.local_draft(DRAFT, 'child-b', CONFIG, self.fetch))
        with mock.patch.object(r.layers, 'impl_value', return_value=None):
            self.assertIsNone(r.local_draft(DRAFT, 'child-a', CONFIG))  # 取り寄せる関数の無いレイヤー
            self.assertEqual(r.route({'kind': 'child_ask', 'child': 'child-a', 'body': f'チケット: {DRAFT}'}, {}, CONFIG)[0], 'coord')

    def touch(self, age_s=30, rows=(), config=CONFIG, **msg):
        now = time.time()
        m = {'id': 'm-1', 'type': 'question', 'from_handle': 'h', 'body': f'チケット: {DRAFT}', 'created_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - age_s)), **msg}
        with mock.patch.object(cc, 'child_handles', return_value={'h': 'child-a'}):
            return r.early_touch(ids=['m-1'], config=config, messages=[m], rows=list(rows), now_s=now)

    def test_coordinator_waits_only_while_the_script_has_not_routed(self):
        self.assertIn('route hold', self.touch())
        self.assertEqual(self.touch(age_s=r.DRAFT_WAIT_S + 5), '')
        self.assertEqual(self.touch(rows=[{'msg_id': 'm-1'}]), '')
        self.assertEqual(self.touch(body='下書きは無い'), '')
        self.assertEqual(self.touch(type='status'), '')
        self.assertEqual(self.touch(config={**CONFIG, 'route': 'shadow'}), '')
        with mock.patch.dict(os.environ, {'COORD_ROUTE_SEND': '1'}):
            self.assertEqual(self.touch(), '')
        cc.write_json_atomic(r.HOLDS, {'child-a': {'reason': '色を決め直す'}})
        self.assertEqual(self.touch(), '')


if __name__ == '__main__':
    unittest.main()
