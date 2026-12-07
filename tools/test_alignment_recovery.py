import unittest
from alignment_recovery import recover


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.segment = {'text': ' Hello world', 'start': 1., 'end': 3.}
        self.original = {**self.segment, 'words': [
            {'word': ' Hello', 'start': 1.1, 'end': 1.8},
            {'word': ' world', 'start': 2., 'end': 2.9}]}

    def test_exact_measured_words_recovered(self):
        result = recover([{**self.segment, 'words': []}], self.segment, [self.original])
        self.assertEqual(result[0]['words'], self.original['words'])
        self.assertEqual(result[0]['timing_source'], 'matching_asr_words')

    def test_good_forced_alignment_preserved(self):
        rows = [self.original]
        self.assertIs(recover(rows, self.segment, []), rows)

    def test_changed_lyrics_or_window_rejected(self):
        for change in ({'text': 'Hello there'}, {'start': 2.}, {'end': 4.}):
            with self.assertRaises(ValueError):
                recover([], {**self.segment, **change}, [self.original])

    def test_bad_words_rejected(self):
        for change in ({'end': None}, {'start': float('nan')}, {'end': 1.}, {'word': 'Wrong'}):
            original = {**self.original, 'words': [{**self.original['words'][0], **change}, self.original['words'][1]]}
            with self.assertRaises(ValueError):
                recover([], self.segment, [original])

    def test_failure_identifies_segment_for_repair(self):
        with self.assertRaisesRegex(ValueError, r'at 1.0\.\.3.0s; text='):
            recover([], self.segment, [])

if __name__ == '__main__':
    unittest.main()
