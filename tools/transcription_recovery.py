"""Bounded ASR recovery; never manufacture text or strip unsupported letters."""
import unicodedata


class TranscriptUnavailable(ValueError):
    def __init__(self, attempts):
        self.attempts=attempts
        super().__init__('No usable transcript after bounded recovery: '+
                         ', '.join(x['issue'] for x in attempts)+
                         '. Source may lack singing; do not retry unchanged indefinitely.')


def transcript_issue(rows, language):
    text=' '.join(r.get('text','') for r in rows)
    if not any(c.isalpha() for c in text):return 'no_words'
    # A Danish/English recognition result with Hangul/Arabic is not repaired by
    # adding fonts. Retry the audio instead. Other language jobs remain untouched.
    if language in ('da','en'):
        if any(c.isalpha() and 'LATIN' not in unicodedata.name(c,'') for c in text):
            return 'unexpected_script'
    return None


def recognize_with_recovery(recognize, stem, original, language, report=None):
    attempts=[]
    candidates=[(stem,True),(original,True),(stem,False)]
    for index,(source,vad) in enumerate(candidates):
        rows,info=recognize(source,vad)
        detected=getattr(info,'language',None)
        issue=transcript_issue(rows,language or detected)
        attempts.append({'input':'vocal_stem' if index!=1 else 'original_mix',
                         'vad':vad,'issue':issue,'segments':len(rows)})
        if report:report(attempts)
        if issue is None:return rows,info,attempts
    raise TranscriptUnavailable(attempts)
