import unittest
from transcription_recovery import recognize_with_recovery, TranscriptUnavailable


class RecoveryTests(unittest.TestCase):
    def test_auto_detected_danish_still_retries_unexpected_script(self):
        from types import SimpleNamespace
        def recognize(source,vad):
            return [{'text':'물선' if source=='stem' else 'Jeg elsker dig'}],SimpleNamespace(language='da')
        rows,_,attempts=recognize_with_recovery(recognize,'stem','mix',None)
        self.assertEqual(rows,[{'text':'Jeg elsker dig'}])
        self.assertEqual(attempts[0]['issue'],'unexpected_script')
    def test_empty_stem_uses_original_mix(self):
        calls=[]
        def recognize(source, vad):
            calls.append((source,vad))
            return ([] if source=='stem' else [{'text':'Blå himmel'}]), None
        rows,info,audit=recognize_with_recovery(recognize,'stem','mix','da')
        self.assertEqual(rows[0]['text'],'Blå himmel')
        self.assertEqual(calls,[('stem',True),('mix',True)])

    def test_foreign_script_is_retried_not_silently_deleted(self):
        def recognize(source,vad):
            return [{'text':'실패' if source=='stem' else 'Jeg elsker dig'}],None
        rows,_,audit=recognize_with_recovery(recognize,'stem','mix','da')
        self.assertEqual(rows,[{'text':'Jeg elsker dig'}])
        self.assertEqual(audit[0]['issue'],'unexpected_script')

    def test_no_words_is_bounded_and_never_success(self):
        calls=[]
        def recognize(source,vad):calls.append((source,vad));return [],None
        with self.assertRaises(TranscriptUnavailable) as caught:
            recognize_with_recovery(recognize,'stem','mix','da')
        self.assertEqual(len(calls),3)
        self.assertEqual(len(caught.exception.attempts),3)

    def test_other_languages_not_filtered(self):
        rows,_,_=recognize_with_recovery(lambda s,v:([{'text':'안녕하세요'}],None),'stem','mix','ko')
        self.assertEqual(rows[0]['text'],'안녕하세요')

    def test_valid_danish_kept_without_retry(self):
        calls=[]
        def recognize(source,vad):calls.append(source);return [{'text':'Æ Ø Å – kærlighed'}],None
        rows,_,_=recognize_with_recovery(recognize,'stem','mix','da')
        self.assertEqual(calls,['stem'])


if __name__=='__main__':unittest.main()
