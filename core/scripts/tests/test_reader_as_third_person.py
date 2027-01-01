"""一覧のチケットが、読む人を「本人」と呼んでいるときの注意"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'coord-template'))
import coord_item_checks  # noqa: E402


def warn(**item):
    return coord_item_checks.reader_as_third_person_warnings(item)


class ReaderAsThirdPerson(unittest.TestCase):
    def test_warns_when_reader_is_called_third_person(self):
        self.assertTrue(warn(why='3/14 の本人の答えから'))
        self.assertTrue(warn(why_owner='倉庫の棚を替えるのは本人が決めるため'))
        self.assertTrue(warn(options=[{'label': '進める', 'description': '本人が決める'}]))

    def test_passes_when_it_means_someone_else(self):
        self.assertEqual(warn(why='指標を足した本人も直せる。部署や本人の範囲は変わらない'), [])
        self.assertEqual(warn(why='パスワード設定のメールが本人に届く'), [])
        self.assertEqual(warn(why='あなたの 3/14 の答えから'), [])

    def test_registered_as_warning(self):
        self.assertIn('reader_as_third_person_warnings', coord_item_checks.ITEM_WARNINGS)


if __name__ == '__main__':
    unittest.main()
