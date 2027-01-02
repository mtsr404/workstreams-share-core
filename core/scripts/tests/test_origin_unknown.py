"""出所を引けないチケットは、一覧に出す前に止める。元の言葉か見つけた経緯が本文の頭か作業の記録にあれば通る"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'coord-template'))
import coord_item_checks as ic  # noqa: E402
import coord_origin  # noqa: E402

WORD = {'id': 'w-0123456789', 'at': '2015-03-27 09:10:00', 'text': '棚のラベルが読めない', 'place': ''}


class OriginUnknown(unittest.TestCase):
    def errors(self, why, state=None, **kw):
        with mock.patch.object(coord_origin, 'read_words', return_value=[WORD]), mock.patch.object(ic._coord_common, 'read_json', return_value=[]), \
                mock.patch.object(coord_origin, 'window_key', return_value=''):
            return ic.origin_unknown_errors({'id': 'shelf', 'task': 'F-shelf', 'child': 'worker-a', 'why': why, **kw}, state or {})

    def test_found_when_nothing_tells_where_it_came_from(self):
        got = self.errors('棚のラベルを貼り替えるか決めてほしい')
        self.assertIn(coord_origin.NONE, got[0])

    def test_written_origin_passes(self):
        for why in ('あなたの 3/27 09:10 の「棚のラベルが読めない」から。今出す理由: 棚卸しの前のため',
                    '3/27 の担当の点検で見つけた、はがれたラベルから。今出す理由: 棚卸しの前のため',
                    '3/27 10:20 の倉庫の係の人の投稿「字が小さい」から。今出す理由: 棚卸しの前のため'):
            self.assertEqual(self.errors(why), [], why)

    def test_the_label_names_a_person_who_is_not_the_owner(self):
        rec = coord_origin.Records({}, [], [], {})
        self.assertEqual(rec.origin({'id': 'shelf', 'why': '3/27 10:20 の倉庫の係の人の投稿「字が小さい」から。今出す理由: 棚卸し'}), '3/27 倉庫の係の人の投稿から')

    def test_origin_in_the_task_passes(self):
        state = {'ledger': {'found': [{'id': 'F-shelf', 'from': '棚の見回りの報告'}]}}
        self.assertEqual(self.errors('棚のラベルを貼り替えるか', state), [])

    def test_checked_when_shown_and_when_the_body_changes(self):
        self.assertIn('origin_unknown_errors', ic.PUBLISH_ERRORS)
        self.assertIn('why', ic.EDIT_RULES['origin_unknown_errors'][0])


if __name__ == '__main__':
    unittest.main()
