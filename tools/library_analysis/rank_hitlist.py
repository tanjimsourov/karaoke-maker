"""Proposed Local Hero export demo; no Local Hero API or network integration.

Usage rows must cover the same reporting period, venue scope and counting rules.
Example score = 0.70 * normalized log1p(requests) + 0.30 * (1 - skips/plays).
The second term exists only when plays > 0; it is not a completion measurement.
Missing usage remains unknown. Genre/mood filters use unreviewed tag candidates.
"""

import argparse
import csv
import json
import math
import re
from pathlib import Path


def asset_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        raise ValueError("asset_id must be the complete SHA-256 hexadecimal value")
    return value.lower()


def read_usage(path):
    result = {}
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"asset_id", "requests", "plays", "skips"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Usage CSV needs asset_id, requests, plays and skips")
        for line, row in enumerate(reader, 2):
            try:
                key = asset_key(row["asset_id"])
                counts = {}
                for field in ("requests", "plays", "skips"):
                    raw = (row[field] or "").strip()
                    if not re.fullmatch(r"[0-9]+", raw):
                        raise ValueError(f"{field} must be a nonnegative integer")
                    counts[field] = int(raw)
                if counts["skips"] > counts["plays"]:
                    raise ValueError("skips cannot exceed plays")
                if key in result:
                    raise ValueError("duplicate asset_id in usage CSV")
                result[key] = counts
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Usage CSV line {line}: {exc}") from exc
    return result


def read_catalog(path):
    records = {}
    with Path(path).open(encoding="utf-8-sig") as handle:
        for line, text in enumerate(handle, 1):
            if not text.strip():
                continue
            record = json.loads(text)
            key = asset_key(record.get("asset_id"))
            if key in records:
                # Identical bytes may occur at several paths. An inconsistent
                # eligibility decision requires correction, not arbitrary choice.
                if records[key].get("playback_eligible") != record.get("playback_eligible"):
                    raise ValueError(f"Conflicting eligibility for {key}, line {line}")
                continue
            record["asset_id"] = key
            records[key] = record
    return list(records.values())


def candidate_ids(music, group):
    return {item.get("id") for item in music.get("suggestions", {}).get(group, [])}


def rank(records, usage, limit=50, genre=None, mood=None, min_bpm=None, max_bpm=None):
    eligible = []
    for record in records:
        # Eligibility is authoritative and evaluated before all musical scoring.
        if record.get("playback_eligible") is not True:
            continue
        music = record.get("analysis", {}).get("music", {})
        if music.get("status") != "complete":
            continue
        if genre and genre not in candidate_ids(music, "genres"):
            continue
        if mood and mood not in candidate_ids(music, "moods"):
            continue
        if min_bpm is not None or max_bpm is not None:
            bpm = music.get("measurements", {}).get("estimated_bpm")
            if not isinstance(bpm, (int, float)) or isinstance(bpm, bool) or not math.isfinite(bpm):
                continue
            if min_bpm is not None and bpm < min_bpm:
                continue
            if max_bpm is not None and bpm > max_bpm:
                continue
        eligible.append(record)
    max_requests_log = max(
        (math.log1p(usage[r["asset_id"]]["requests"])
         for r in eligible if r["asset_id"] in usage), default=0.0
    )
    ranked = []
    for record in eligible:
        stats = usage.get(record["asset_id"])
        score = 0.0
        reason = "Eligible; no usage record; metadata-only fallback"
        if stats is not None:
            requests = math.log1p(stats["requests"]) / max_requests_log if max_requests_log else 0.0
            non_skip_fraction = 1 - stats["skips"] / stats["plays"] if stats["plays"] else 0.0
            score = 0.70 * requests + 0.30 * non_skip_fraction
            reason = "Eligible; illustrative request and non-skip score"
            if not stats["plays"]:
                reason += "; no observed plays"
        if genre or mood:
            reason += "; genre/mood matched model candidates, not confirmed tags"
        ranked.append({
            "asset_id": record["asset_id"], "path": record.get("path", ""),
            "score": score, "request_count": stats["requests"] if stats else None,
            "plays": stats["plays"] if stats else None,
            "skips": stats["skips"] if stats else None,
            "popularity_available": stats is not None, "reason": reason,
        })
    ranked.sort(key=lambda row: (-row["score"], not row["popularity_available"], row["asset_id"]))
    return [{"rank": index, **row} for index, row in enumerate(ranked[:limit], 1)]


def spreadsheet_safe(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("catalog", "usage", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--genre", help="Exact proposed genre candidate ID")
    parser.add_argument("--mood", help="Exact proposed mood candidate ID")
    parser.add_argument("--min-bpm", type=float)
    parser.add_argument("--max-bpm", type=float)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    for value in (args.min_bpm, args.max_bpm):
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error("BPM bounds must be finite and positive")
    if args.min_bpm is not None and args.max_bpm is not None and args.min_bpm > args.max_bpm:
        parser.error("--min-bpm cannot exceed --max-bpm")
    if args.out.resolve() in {args.catalog.resolve(), args.usage.resolve()}:
        parser.error("Output must not overwrite an input file")
    try:
        rows = rank(read_catalog(args.catalog), read_usage(args.usage), args.limit,
                    args.genre, args.mood, args.min_bpm, args.max_bpm)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8-sig", newline="") as handle:
            fields = ["rank", "asset_id", "path", "score", "request_count", "plays",
                      "skips", "popularity_available", "reason"]
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                row["score"] = round(row["score"], 6)
                writer.writerow({key: spreadsheet_safe(value) for key, value in row.items()})
    except (OSError, ValueError, TypeError) as exc:
        parser.exit(2, f"Ranking failed: {exc}\n")
    print(f"Exported {len(rows)} eligible records to {args.out}")


if __name__ == "__main__":
    main()
