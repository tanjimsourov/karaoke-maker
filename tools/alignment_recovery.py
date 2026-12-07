"""Recover failed forced alignment only from matching measured ASR words."""
import math


def recover(rows, segment, originals):
    def valid(row):
        words = row.get('words') or []
        previous = -1.0
        for word in words:
            start, end = word.get('start'), word.get('end')
            if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
                return False
            if not math.isfinite(start + end) or start < previous or end <= start:
                return False
            previous = end
        return bool(words)

    if rows and all(valid(row) for row in rows):
        return rows
    compact = lambda text: ''.join(text.split())
    for original in originals:
        if (original.get('text') != segment.get('text') or
                original.get('start') != segment.get('start') or
                original.get('end') != segment.get('end') or not valid(original)):
            continue
        words = original['words']
        if compact(''.join(word['word'] for word in words)) != compact(segment['text']):
            continue
        if words[0]['start'] < segment['start'] - .05 or words[-1]['end'] > segment['end'] + .05:
            continue
        print('[ALIGNMENT RECOVERY] Matching ASR word timestamps reused', flush=True)
        return [{**segment, 'words': words, 'timing_source': 'matching_asr_words'}]
    raise ValueError(
        'Alignment missing valid word timings; no matching measured ASR fallback '
        f"at {segment.get('start')}..{segment.get('end')}s; "
        f"text={str(segment.get('text', ''))[:160]!r}; "
        f"forced_rows={len(rows or [])}")
