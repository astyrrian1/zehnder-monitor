"""Current effort is comparable only to the same confirmed operating point."""
from datetime import datetime, timedelta, timezone
import unittest
import test_zehnder_monitor  # installs the app directory on the test path
from corrected import select_reference, calculate_reference_change, conditioned_comparison


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.calibration = {'cycle_id': 'cycle-a', 'references': {
            'Medium:350': {'sfp': {'sfp': .740571, 'supply_flow_m3h': 350, 'exhaust_flow_m3h': 350},
                           'duty': {'supply_duty': 45, 'exhaust_duty': 42, 'supply_flow_m3h': 350, 'exhaust_flow_m3h': 350},
                           'rpm_flow': {'supply_rpm': 1250, 'exhaust_rpm': 1250, 'supply_flow_m3h': 350, 'exhaust_flow_m3h': 350}}}}
        self.sample = {'sfp': .8146281, 'supply_flow_m3h': 350, 'exhaust_flow_m3h': 350,
                       'supply_duty': 47, 'exhaust_duty': 46, 'supply_rpm': 1375, 'exhaust_rpm': 1375,
                       'fan_level': 'Medium', 'fingerprint': 'a'}

    def test_same_level_and_both_flows_within_five_percent(self):
        selected = select_reference(self.calibration, 'Medium', 351, 349)
        self.assertEqual(selected['point'], 'Medium:350')
        self.assertIsNone(select_reference(self.calibration, 'Low', 350, 350))
        self.assertIsNotNone(select_reference(self.calibration, 'Medium', 367.5, 332.5))
        self.assertIsNone(select_reference(self.calibration, 'Medium', 367.51, 350))
        self.assertIsNone(select_reference(self.calibration, 'Medium', 350, 332.49))

    def test_index_boundary_does_not_hide_eligible_reference(self):
        self.assertEqual(select_reference(self.calibration, 'Medium', 362.6, 362.6)['point'], 'Medium:350')

    def test_signed_changes_are_directional(self):
        ref = select_reference(self.calibration, 'Medium', 350, 350)
        change = calculate_reference_change(self.sample, ref)
        self.assertAlmostEqual(change['sfp_change_pct'], 10, places=3)
        self.assertAlmostEqual(change['supply_duty_change_pp'], 2)
        self.assertAlmostEqual(change['exhaust_duty_change_pp'], 4)
        self.assertAlmostEqual(change['supply_rpm_flow_change_pct'], 10)
        self.assertAlmostEqual(change['exhaust_rpm_flow_change_pct'], 10)

    def test_window_requires_five_distinct_reports_and_recovers(self):
        ref = select_reference(self.calibration, 'Medium', 350, 350)
        t = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
        samples = []
        for i in range(4):
            report = {**self.sample, 'fingerprint': str(i), 'reported_at': (t + timedelta(minutes=i)).isoformat()}
            result, samples = conditioned_comparison(report, ref, samples, t + timedelta(minutes=i))
            self.assertIsNone(result)
        report = {**self.sample, 'fingerprint': '4', 'reported_at': (t + timedelta(minutes=4)).isoformat()}
        result, samples = conditioned_comparison(report, ref, samples, t + timedelta(minutes=4))
        self.assertAlmostEqual(result['sfp_change_pct'], 10, places=3)
        restored = {**self.sample, 'sfp': .740571, 'supply_duty': 45, 'exhaust_duty': 42,
                    'supply_rpm': 1250, 'exhaust_rpm': 1250}
        for i in range(20, 25):
            report = {**restored, 'fingerprint': str(i), 'reported_at': (t + timedelta(minutes=i)).isoformat()}
            result, samples = conditioned_comparison(report, ref, samples, t + timedelta(minutes=i))
        self.assertAlmostEqual(result['sfp_change_pct'], 0, places=2)

    def test_each_optional_metric_qualifies_after_five_usable_reports(self):
        ref = select_reference(self.calibration, 'Medium', 350, 350)
        start = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        for source, key, expected, independent in (
            ('supply_rpm', 'supply_rpm_flow_change_pct', 10, 'supply_duty_change_pp'),
            ('supply_duty', 'supply_duty_change_pp', 2, 'supply_rpm_flow_change_pct'),
        ):
            with self.subTest(source=source):
                history = []
                for minute in range(6):
                    at = start + timedelta(minutes=minute)
                    sample = {**self.sample, 'fingerprint': str(minute), 'reported_at': at.isoformat()}
                    if minute == 1:
                        sample[source] = None
                    result, history = conditioned_comparison(sample, ref, history, at)
                    if minute == 4:
                        self.assertNotIn(key, result)
                        self.assertIn(independent, result)
                        self.assertIn('sfp_change_pct', result)
                self.assertIn(key, result, 'Five usable observations remain in the same reference window')
                self.assertAlmostEqual(result[key], expected, places=3)

    def test_out_of_window_report_cannot_be_the_fifth_observation(self):
        ref = select_reference(self.calibration, 'Medium', 350, 350)
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        history = []
        for seconds in (4, 3, 2, 1):
            at = now - timedelta(seconds=seconds)
            sample = {**self.sample, 'reported_at': at.isoformat(), 'fingerprint': str(seconds)}
            _, history = conditioned_comparison(sample, ref, history, at)
        for seconds in (-901, 1):
            with self.subTest(offset_seconds=seconds):
                outside = now + timedelta(seconds=seconds)
                sample = {**self.sample, 'reported_at': outside.isoformat(), 'fingerprint': 'outside'}
                result, kept = conditioned_comparison(sample, ref, history, now)
                self.assertIsNone(result)
                self.assertEqual(len(kept), 4)

    def test_replays_and_other_reference_windows_cannot_qualify_a_comparison(self):
        ref = select_reference(self.calibration, 'Medium', 350, 350)
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        history = []
        for minute in range(4):
            at = now + timedelta(minutes=minute)
            sample = {**self.sample, 'fingerprint': str(minute), 'reported_at': at.isoformat()}
            _, history = conditioned_comparison(sample, ref, history, at)
        result, kept = conditioned_comparison(sample, ref, history, at)
        self.assertIsNone(result)
        self.assertEqual(len(kept), 4)
        for change in ({'cycle_id': 'cycle-b'}, {'point': 'Medium:375'}):
            with self.subTest(change=change):
                sample = {**sample, 'fingerprint': 'new'}
                result, kept = conditioned_comparison(sample, {**ref, **change}, history, at)
                self.assertIsNone(result)
                self.assertEqual(len(kept), 1)


if __name__ == '__main__':
    unittest.main()
