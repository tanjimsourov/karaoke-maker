import unittest
from cloud.benchmark import timing_summary


class BenchmarkTests(unittest.TestCase):
    def test_latency_only_results_do_not_require_legacy_field(self):
        report = timing_summary([{'metrics': {'job_latency_seconds': 3}}])
        self.assertEqual(report['median_seconds'], 3)
        self.assertTrue(report['full_file_3_to_4_seconds_proven'])

    def test_partial_or_legacy_timings_cannot_prove_full_job_target(self):
        for rows in ([{'metrics': {'elapsed_seconds': 2}}],
                     [{'metrics': {'job_latency_seconds': 3}}, None]):
            self.assertFalse(timing_summary(rows)['full_file_3_to_4_seconds_proven'])

    def test_invalid_measurements_are_not_counted(self):
        rows = [{'metrics': {'job_latency_seconds': n}}
                for n in (0, -1, float('nan'), float('inf'), True, '3')]
        report = timing_summary(rows)
        self.assertEqual(report['measured'], 0)
        self.assertFalse(report['full_file_3_to_4_seconds_proven'])

    def test_median_and_nearest_rank_percentile(self):
        rows = [{'metrics': {'job_latency_seconds': n}} for n in range(1, 21)]
        report = timing_summary(rows)
        self.assertEqual(report['median_seconds'], 10.5)
        self.assertEqual(report['p95_seconds'], 19)
        self.assertFalse(report['full_file_3_to_4_seconds_proven'])
