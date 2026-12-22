"""待ちと急ぎは欄 (waiting:・urgent:) で読み、言い回しは言語ごとの表で読む"""
import os
import sys
import unittest

TESTS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS, '..', 'coord-template'))
sys.path.insert(0, os.path.join(TESTS, '..'))
import coord_lang  # noqa: E402
import coord_send_guard  # noqa: E402
import coord_wake  # noqa: E402
from fakes import FakeLayers  # noqa: E402


def tail(text):
    return {'role': 'assistant', 'at': 2, 'heard': 1, 'heard_text': '', 'asked': 0, 'background': 0, 'text': text}


class Fields(unittest.TestCase):
    def test_waiting_field_lets_a_child_stop_unless_it_waits_for_us(self):
        with FakeLayers():
            self.assertEqual(coord_wake.may_stop({}, [], 'kid', tail('Pushed.\nwaiting: the print shop to send proofs')), ('named', 'the print shop to send proofs'))
            self.assertIsNone(coord_wake.may_stop({}, [], 'kid', tail('waiting: the owner to pick a colour')))
            self.assertIsNone(coord_wake.may_stop({}, [], 'kid', tail('Pushed.')))

    def test_a_listed_reply_to_my_question_lets_me_stop(self):
        # 窓口が「一覧に出した」と返した後は、質問が一覧に出ていないと言って起こさない
        with FakeLayers(personal={'layer.json': {'language': 'en'}}):
            t = {**tail('Sent the question.'), 'asked': 1, 'heard': 3, 'at': 4, 'heard_text': 'Listed it for the owner.'}
            self.assertEqual(coord_wake.may_stop({}, [], 'kid', t)[0], 'listed')
            self.assertNotEqual((coord_wake.may_stop({}, [], 'kid', {**t, 'heard_text': 'Please redo the chart.'}) or ('',))[0], 'listed')

    def test_approval_by_someone_else_is_not_a_wait_on_us(self):
        # 承認の語があっても、ほかの人を待つなら止まってよい。名の無い承認・窓口の承認は窓口待ち
        with FakeLayers(personal={'layer.json': {'language': 'en'}}):
            self.assertEqual(coord_wake.may_stop({}, [], 'kid', tail('waiting: Ms A to finish the vendor approval')), ('named', 'Ms A to finish the vendor approval'))
            self.assertIsNone(coord_wake.may_stop({}, [], 'kid', tail('waiting: approval')))
            self.assertIsNone(coord_wake.may_stop({}, [], 'kid', tail('waiting: the coordinator approval of the plan')))

    def test_urgent_field_is_urgent_in_any_language(self):
        with FakeLayers(personal={'layer.json': {'language': 'xx'}}):
            self.assertTrue(coord_send_guard.urgent_anyway().search('shelf: fell down\nurgent: yes'))
            self.assertFalse(coord_send_guard.urgent_anyway().search('not urgent: yesterday it was fine'))


class Language(unittest.TestCase):
    def test_the_table_follows_the_value(self):
        with FakeLayers():
            self.assertTrue(coord_lang.pattern('stop_order', CHILD='係').search('係を閉じてください'))
        with FakeLayers(personal={'layer.json': {'language': 'en'}}):
            self.assertTrue(coord_lang.pattern('stop_order', CHILD='worker').search('Please close worker now'))
            self.assertFalse(coord_lang.pattern('stop_order', CHILD='worker').search('ここでやめる'))
        with FakeLayers(personal={'layer.json': {'language': 'xx'}}):
            self.assertFalse(coord_lang.pattern('stop_order').search(''))

    def test_every_language_has_the_same_keys(self):
        keys = []
        for lang in ('ja', 'en'):
            with FakeLayers(personal={'layer.json': {'language': lang}}):
                keys.append(set(coord_lang.phrases()))
                for k in coord_lang.phrases():
                    coord_lang.pattern(k)
        self.assertEqual(*keys)


if __name__ == '__main__':
    unittest.main()
