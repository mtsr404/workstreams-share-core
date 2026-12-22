"""coord_events の出来事の記録を確認する: 行を足して畳む読み方と、届いたことの記録の書き足し"""
import json
import os
import sys
import tempfile
import unittest

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template')
sys.path.insert(0, TEMPLATE)
import coord_events as ev  # noqa: E402

T0 = 1_431_500_000.0  # 作り物の固定の時刻 (秒)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'events.jsonl')

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, kind='answer', **kw):
        kw.setdefault('now_s', T0)
        return ev.add(kind, path=self.path, **kw)

    def view(self):
        return ev.load(self.path)


class AddAndFold(Base):
    def test_ids_are_sequential_and_state_is_kept(self):
        a = self.add(child='child-c')
        b = self.add('child_ask')
        self.assertEqual((a, b), ('ev-000001', 'ev-000002'))
        self.assertEqual(self.view()[a]['child'], 'child-c')

    def test_same_key_is_added_once(self):
        a = self.add(key='answer:item-d')
        b = self.add(key='answer:item-d')
        self.assertEqual(a, b)
        self.assertEqual(len(self.view()), 1)

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            self.add('typo')

    def test_broken_line_does_not_lose_earlier_rows(self):
        a = self.add()
        with open(self.path, 'a', encoding='utf-8') as f:
            f.write('{"op": "add", "id": "ev-half')  # 閉じ括弧の無い、途中で切れた行
        self.assertIn(a, self.view())


class Ack(Base):
    """届いたことの記録は 1 回だけ付き、前の行を書き換えずに後ろへ足す"""
    def test_acked_once_and_appended_not_rewritten(self):
        a = self.add(child='child-c')
        self.assertTrue(ev.ack(a, 'child-c', path=self.path))
        self.assertFalse(ev.ack(a, 'child-c', path=self.path))
        with open(self.path, encoding='utf-8') as f:
            self.assertEqual([json.loads(x)['op'] for x in f], ['add', 'set'])
        self.assertEqual(self.view()[a]['deliver'], 'acked')
        self.assertEqual(len(self.view()[a]['history']), 1)

    def test_unknown_ack_is_ignored(self):
        self.assertFalse(ev.ack('ev-unknown', path=self.path))


if __name__ == '__main__':
    unittest.main()
