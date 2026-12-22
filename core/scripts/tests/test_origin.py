"""質問の説明の頭に、その話がいつ・誰の言葉から出たかが書いてあるかを確認するテスト。
出どころが無いと、本人には文脈の無い話が急に出てきたように見える"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_common as cc  # noqa: E402
import layers  # noqa: E402


def h():
    """見出しの頭の文字列 (値 heading_mark。組み立てと試しのレイヤーで替わるので使う時に読む)"""
    return layers.heading_mark()


def item(why, stage='設計', checked=''):
    return {'kind': 'question', 'work_stage': stage, 'why': why, 'checked': checked}


class Origin(unittest.TestCase):
    def test_context_free_new_topic_is_stopped(self):
        errs = cc.origin_missing_errors(item(h() + ' 決めること: 在庫のラベルの書式をこの形で作り始めるか\n形: 品名と数の 2 行で、数は太字'))
        self.assertTrue(errs and cc.ORIGIN_MARK in errs[0])

    def test_date_or_source_or_answer_passes(self):
        # 日付だけ・選んだ答えへの言及・質問への答え・前回のチケットへの言及の、どれか 1 つがあれば通る
        for why in (h() + ' 決めること: x\n2月6日 に倉庫の係から箱の番号が見えないと届いた',
                    h() + ' 決めること: x\nあなたが「表の形で出す」と選んだ形で表を作った',
                    'あなたの「ラベルの大きさは誰が決めた?」に答えて: 倉庫の係の依頼の続き',
                    h() + ' 決めること: x\n前回の 6 本はどれも保留にした'):
            self.assertEqual(cc.origin_missing_errors(item(why)), [], why)

    def test_pr_stage_and_override_are_not_checked(self):
        self.assertEqual(cc.origin_missing_errors(item(h() + ' 決めること: ラベルの直しの PR #123 を受け入れるか\n検査はどれも緑', stage='PR')), [])
        self.assertEqual(cc.origin_missing_errors(item(h() + ' 決めること: x\n形だけ', checked='出どころは当たらない: 同じラベルの話の 2 本目')), [])
        self.assertEqual(cc.origin_missing_errors({'kind': 'action', 'why': '形だけ'}), [])


if __name__ == '__main__':
    unittest.main()
