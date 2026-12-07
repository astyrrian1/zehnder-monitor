"""Recovery evidence must represent fresh temperature sets, not airflow ticks."""
import csv
import json
import unittest
from datetime import timedelta
from pathlib import Path
from test_zehnder_monitor import ZehnderMonitor
from test_v2_audit_regressions import T, inputs

TEMPS = ('supply_temp', 'outdoor_temp', 'extract_temp')

class RecoveryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.monitor = ZehnderMonitor.__new__(ZehnderMonitor)
        self.monitor.args = {}
        self.monitor.v2_state = self.monitor._corrected_defaults()
        self.monitor._save_corrected_state = lambda: None
        self.monitor.call_service = lambda service, **kw: setattr(self, 'payload', json.loads(kw['payload']))
        self.sources = inputs(T)

    def publish(self, seconds):
        now = T + timedelta(seconds=seconds)
        states = {self.monitor.E[k]: {'state': v['value'], 'attributes': {'unit_of_measurement': v['unit']},
                  'last_reported': v['reported_at']} for k, v in self.sources.items()}
        self.monitor.get_state = lambda eid, attribute=None: states.get(eid)
        self.monitor._corrected_now = lambda: now
        self.monitor._publish_corrected_sfp()
        return self.payload['recovery']

    def report(self, keys, seconds):
        for key in keys:
            self.sources[key]['reported_at'] = (T + timedelta(seconds=seconds)).isoformat()

    def test_age_uses_oldest_temperature_not_new_airflow(self):
        self.report(('supply_temp',), -300)
        result = self.publish(0)
        self.assertEqual(result['age_seconds'], 300)
        self.assertEqual(result['last_reported_at'], (T-timedelta(seconds=300)).isoformat())

    def test_airflow_only_reports_cannot_qualify_conditioned_recovery(self):
        for i in range(5):
            self.report(('power', 'supply_flow', 'exhaust_flow'), i*30)
            result = self.publish(i*30)
        self.assertEqual(result['conditioned_count'], 1)
        self.assertIsNone(result['conditioned_pct'])
        self.assertEqual(result['age_seconds'], 120)
        self.assertEqual(self.payload['sfp'], .7406)

    def test_async_temperatures_require_every_sensor_to_advance(self):
        self.publish(0)
        for i, key in enumerate(TEMPS, 1):
            self.report((key,), i*30)
            result = self.publish(i*30)
            self.assertEqual(result['conditioned_count'], 2 if i == 3 else 1)
        self.assertEqual(result['age_seconds'], 60)

    def test_unchanged_values_with_new_temperature_reports_qualify(self):
        for i in range(5):
            self.report(TEMPS, i*30)
            result = self.publish(i*30)
        self.assertEqual(result['conditioned_count'], 5)
        self.assertEqual(result['conditioned_pct'], 80)

    def test_historical_timestamp_does_not_follow_anomalous_reports(self):
        for i in range(5):
            self.report(TEMPS, i*30)
            self.publish(i*30)
        self.report(TEMPS, 150)
        self.sources['supply_temp']['value'] = 24
        result = self.publish(150)
        self.assertEqual(result['quality'], 'anomalous')
        self.assertEqual(result['conditioned_state'], 'historical')
        self.assertEqual(result['last_reported_at'], (T+timedelta(seconds=120)).isoformat())
        self.assertEqual(result['age_seconds'], 0)
        self.assertEqual(result['conditioned_age_seconds'], 30)

    def test_invalid_current_age_is_not_age_of_historical_median(self):
        for i in range(5):
            self.report(TEMPS, i*30)
            self.publish(i*30)
        self.sources['bypass']['value'] = 10
        result = self.publish(150)
        self.assertEqual(result['conditioned_state'], 'historical')
        self.assertIsNone(result['age_seconds'])
        self.assertEqual(result['conditioned_age_seconds'], 30)
        self.assertEqual(result['conditioned_last_reported_at'], (T+timedelta(seconds=120)).isoformat())
        result = self.publish(1100)
        self.assertEqual(result['conditioned_count'], 0)
        self.assertIsNone(result['conditioned_pct'])

    def test_last_known_only_for_thermal_age(self):
        initial = self.publish(0)['display']
        self.assertEqual(initial['state'], 'current')
        self.report(('bypass', 'supply_flow', 'exhaust_flow', 'outdoor_temp', 'supply_temp'), 601)
        held = self.publish(601)
        self.assertEqual(held['display'], {**initial, 'state':'last_known', 'age_seconds':601})
        self.assertIsNone(held['raw_pct'])
        self.assertEqual(held['reason'], 'stale_extract_temp')
        self.sources['fan_level']['value']='High'
        self.assertEqual(self.publish(602)['display']['state'], 'unavailable')
        self.sources['fan_level']['value']='Medium'
        self.sources['outdoor_temp']['value']='unknown'
        self.assertEqual(self.publish(603)['display']['state'], 'unavailable')

    def test_replay_recorded_32_minute_temperature_gap(self):
        path = Path(__file__).parent / 'fixtures' / 'thermal_report_gap.csv'
        last_current = None
        held_ticks = 0
        with path.open() as fixture:
            for row in csv.DictReader(fixture):
                tick = int(row['tick_s'])
                self.report(('bypass', 'supply_flow', 'exhaust_flow'), tick)
                for key in TEMPS:
                    self.sources[key].update(value=float(row[key + '_f']), unit='°F')
                    self.report((key,), int(row[key + '_report_s']))
                result = self.publish(tick)
                display = result['display']
                if 240 <= tick < 2160:
                    self.assertEqual(display['state'], 'last_known')
                    self.assertEqual(display['pct'], 82.8)
                    self.assertEqual(display['reported_at'], last_current['reported_at'])
                    self.assertEqual(display['calculated_at'], last_current['calculated_at'])
                    self.assertIsNone(result['raw_pct'])
                    held_ticks += 1
                else:
                    self.assertEqual(display['state'], 'current')
                    last_current = display
                    if tick == 2160:
                        self.assertEqual(result['raw_pct'], 83.9)
        self.assertEqual(held_ticks, 31)  # Recorder had no publication at minute 31.

    def test_cached_reconnect_requires_post_snapshot_temperature_observations(self):
        self.publish(0)
        self.sources['status']['value']='off'
        self.assertEqual(self.publish(1)['display']['state'], 'unavailable')
        self.sources['status']['value']='on'
        self.report(('status', 'bypass', *TEMPS), 2)
        self.assertIsNone(self.publish(2)['raw_pct'])
        self.report(TEMPS, 5)  # HA re-stamped a cached snapshot
        self.assertIsNone(self.publish(5)['raw_pct'])
        for i,key in enumerate(TEMPS,10):
            self.sources[key]['value']+=0.1
            self.report((key,),i)
            out=self.publish(i)
            self.assertEqual(out['display']['state'], 'current' if key == TEMPS[-1] else 'unavailable')
            self.assertEqual(out['conditioned_count'], int(key == TEMPS[-1]))

if __name__ == '__main__':
    unittest.main()
