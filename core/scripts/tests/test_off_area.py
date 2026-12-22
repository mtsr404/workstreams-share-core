"""担当の範囲の外の件を振る送りの検査のテスト: 範囲か理由の無い振り方を止め、範囲の外の件は記録して段階を見る"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord  # noqa: E402
import coord_common  # noqa: E402

AREAS = {'child-a': ['帳票の印刷'], 'child-b': ['集計の画面', '設定の画面']}


class SendAreaErrors(unittest.TestCase):
    def test_idle_assignment_needs_area_or_reason(self):
        # 手の空きを理由に振る言い方 (検出の語ごとに 1 つ)
        for text in ('会議の合間に、ログの読み比べを 1 つ依頼したい', '見積りの返事を待っている間に、文言の確認をお願い',
                     'テストが通って空いたので、帳票の件も持ってほしい', '集計の担当は重い作業中なので、こちらで引き取って'):
            errs = coord_common.send_area_errors(text, 'child-a', AREAS, None, '')
            self.assertTrue(errs and '手が空いていることは振る理由にしない' in errs[0], text)
        self.assertEqual(coord_common.send_area_errors('合間に索引を作って', 'child-a', AREAS, '帳票の印刷', ''), [])
        self.assertEqual(coord_common.send_area_errors('合間に索引を作って', 'child-a', AREAS, None, '本人が選んだ担当'), [])

    def test_area_must_be_the_childs(self):
        errs = coord_common.send_area_errors('月次の数を出す', 'child-a', AREAS, '集計の画面', '')
        self.assertTrue(errs and 'child-a の担当の範囲に無い' in errs[0])

    def test_idle_is_not_a_reason(self):
        errs = coord_common.send_area_errors('印刷の余白', 'child-a', AREAS, None, '空いているので')
        self.assertTrue(any('理由にしない' in e for e in errs))

    def test_plain_messages_pass(self):
        self.assertEqual(coord_common.send_area_errors('本人の答えを届ける。続けて', 'child-a', AREAS, None, ''), [])


class OffAreaStage(unittest.TestCase):
    ROWS = [{'id': 'off-9', 'child': 'child-a', 'reason': '本人が選んだ担当', 'status': 'open'}]

    def test_design_stage_of_off_area_child_is_refused(self):
        errs = coord_common.off_area_stage_errors({'id': 'q', 'child': 'child-a', 'work_stage': '設計'}, self.ROWS)
        self.assertTrue(errs and 'off-9' in errs[0] and '移し' in errs[0])

    def test_item_without_stage_is_refused(self):
        # 段階の無いチケットも素通りさせない
        errs = coord_common.off_area_stage_errors({'id': 'q', 'child': 'child-a'}, self.ROWS)
        self.assertTrue(errs and '調査' in errs[0])

    def test_kept_row_does_not_stop(self):
        rows = [{**self.ROWS[0], 'keep': '版の番号の付け直しが残るだけ'}]
        self.assertEqual(coord_common.off_area_stage_errors({'id': 'q', 'child': 'child-a', 'work_stage': 'PR'}, rows), [])

    def test_research_other_child_or_kept_pass(self):
        self.assertEqual(coord_common.off_area_stage_errors({'id': 'q', 'child': 'child-a', 'work_stage': '調査'}, self.ROWS), [])
        self.assertEqual(coord_common.off_area_stage_errors({'id': 'q', 'child': 'child-b', 'work_stage': 'PR'}, self.ROWS), [])
        self.assertEqual(coord_common.off_area_stage_errors({'id': 'q', 'child': 'child-a', 'work_stage': 'PR', 'keep_off_area': '本人が引き続きを選択'}, self.ROWS), [])


class SendAndList(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dash = tmp.name
        for p in (mock.patch.object(coord, 'DASH', tmp.name), mock.patch.object(coord, 'load_config', return_value={'child_areas': AREAS, 'children': {'child-a': 'sess-a'}})):
            p.start()
            self.addCleanup(p.stop)

    def send(self, text, **kw):
        args = argparse.Namespace(child='child-a', text=text, file=None, owner_words=None, added=None, answer=None, re=None, queue=False,
                                  area=kw.get('area'), off_area=kw.get('off_area'))
        out = io.StringIO()
        with mock.patch.object(coord, 'deliver', return_value=0) as d, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                self.assertRaises(SystemExit) as cm:
            coord.send(args)
        return cm.exception.code, d, out.getvalue()

    def test_idle_send_is_stopped_and_off_area_is_logged_and_closed(self):
        code, d, out = self.send('合間に、印刷の余白を測って')
        self.assertNotEqual(code, 0)
        d.assert_not_called()
        code, d, out = self.send('合間に、印刷の余白を測って', off_area='本人が名前を挙げた')
        self.assertEqual(code, 0, out)
        rows = coord.open_off_area_rows()
        self.assertEqual([r['child'] for r in rows], ['child-a'])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            coord.off_area_cmd(argparse.Namespace(sub='done', id=rows[0]['id'], note='child-c へ引き継いだ', child=None, what=None))
        self.assertEqual(coord.open_off_area_rows(), [])
        with contextlib.redirect_stdout(io.StringIO()):
            coord.off_area_cmd(argparse.Namespace(sub='add', id=None, child='child-a', what='帳票の書き出し', note='本人が名前を挙げた'))
            rid = coord.open_off_area_rows()[0]['id']
            coord.off_area_cmd(argparse.Namespace(sub='keep', id=rid, note='表の確認が残るだけ', child=None, what=None))
        self.assertEqual(coord.open_off_area_rows()[0]['keep'], '表の確認が残るだけ')
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            coord.off_area_cmd(argparse.Namespace(sub='add', id=None, child='child-a', what='x', note='手が空いたので'))

    def test_auto_send_from_the_watcher_is_not_checked(self):
        """監視が自動で送る文は範囲の検査にかけない。文に「手が空い」が入っていても、窓口が件を振る言い方ではないため"""
        relay = '窓口からです。作業中に届いた連絡 2 件をまとめて送る (古い順。後の文が前の文を言い直していれば後を取る)\n1. 印刷の余白の点検が期限を過ぎた。手が空いたら見て'
        code, d, out = self.send(relay)
        self.assertNotEqual(code, 0)  # 自動の送りでなければ止まる
        d.assert_not_called()
        with mock.patch.dict(os.environ, {'COORD_AUTO_SEND': '1'}):
            code, d, out = self.send(relay)
        self.assertEqual(code, 0, out)
        d.assert_called_once()


# レイヤーが足す検査そのものは、そのレイヤーの側のテストで確認する


if __name__ == '__main__':
    unittest.main()
