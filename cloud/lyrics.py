"""Character-timed linguistic syllable cues; no invented even-duration timings."""
import re


def syllables(row, word, language, offset):
    text = word.get('word', word.get('text', ''))
    base = {'text':text, 'start_ms':round((word['start']+offset)*1000),
            'end_ms':round((word['end']+offset)*1000), 'timing_basis':'word-fallback'}
    chars = row.get('chars', [])
    if not chars:
        return [base]
    import pyphen
    try:
        dictionary = pyphen.Pyphen(lang=language)
    except KeyError:
        return [base]
    # Find this occurrence by its aligned time, not just the first repeated word.
    full = ''.join(c.get('char','') for c in chars)
    candidates = []
    for match in re.finditer(re.escape(text), full, flags=re.I):
        selected = chars[match.start():match.end()]
        timed = [c for c in selected if c.get('start') is not None and c.get('end') is not None]
        if timed:
            candidates.append((abs(timed[0]['start']-word['start']), selected))
    if not candidates:
        return [base]
    selected = min(candidates,key=lambda x:x[0])[1]
    cuts = [0, *dictionary.positions(text), len(text)]
    result = []
    for left,right in zip(cuts,cuts[1:]):
        timed = [c for c in selected[left:right] if c.get('start') is not None and c.get('end') is not None]
        if not timed or timed[-1]['end'] <= timed[0]['start']:
            return [base]
        result.append({'text':text[left:right], 'start_ms':round((timed[0]['start']+offset)*1000),
                       'end_ms':round((timed[-1]['end']+offset)*1000),
                       'timing_basis':'character-alignment-dictionary-syllabification'})
    return result
