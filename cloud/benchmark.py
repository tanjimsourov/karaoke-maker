"""Summarize recorded timings without treating partial-stage times as full jobs."""
import math
import statistics


def timing_summary(results):
    elapsed = []
    full_job_count = 0
    for result in results:
        metrics = (result or {}).get('metrics') or {}
        value = metrics.get('job_latency_seconds')
        full_job = value is not None
        if value is None:
            value = metrics.get('elapsed_seconds')
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if not math.isfinite(value) or value <= 0:
            continue
        elapsed.append(value)
        full_job_count += int(full_job)
    elapsed.sort()
    report = {'completed': len(results), 'measured': len(elapsed),
              'full_job_measured': full_job_count,
              'full_file_3_to_4_seconds_proven': False}
    if elapsed:
        report.update(
            median_seconds=statistics.median(elapsed),
            p95_seconds=elapsed[math.ceil(len(elapsed) * .95) - 1],
            minimum_seconds=elapsed[0], maximum_seconds=elapsed[-1],
            full_file_3_to_4_seconds_proven=(full_job_count == len(results)
                                           and all(t <= 4 for t in elapsed)))
    return report
