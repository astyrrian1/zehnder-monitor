"""The passive live check serves both a fresh installation and an existing one."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).parent / 'e2e' / 'verify_live_v2.py'


class LiveAcceptanceTests(unittest.TestCase):
    def verify(self, calibration, expected=None):
        timestamp = datetime.now(timezone.utc).isoformat()
        inputs = {key: {'value': value, 'reported_at': timestamp}
                  for key, value in (('power', 72), ('supply_flow', 350), ('exhaust_flow', 350))}
        states = {
            'sensor.zehnder_corrected_sfp_quality': {'state': 'current'},
            'sensor.zehnder_corrected_sfp': {
                'state': '0.7406', 'attributes': {'inputs': inputs,
                    'unit_of_measurement': 'kW/(m³/s)', 'calculated_at': timestamp}},
            'sensor.zehnder_corrected_calibration': {'state': calibration},
        }

        def respond(request, timeout):
            self.assertEqual(request.get_method(), 'GET')
            entity = request.full_url.rsplit('/', 1)[-1]
            return BytesIO(json.dumps(states[entity]).encode())

        env = {'ZMON_OBSERVE_HA_URL': 'http://example.invalid', 'ZMON_OBSERVE_HA_TOKEN': 'fixture'}
        if expected:
            env['ZMON_EXPECT_CALIBRATION'] = expected
        output = StringIO()
        with patch.dict(os.environ, env, clear=True), patch('urllib.request.urlopen', respond), redirect_stdout(output):
            runpy.run_path(str(SCRIPT), run_name='__main__')
        self.assertEqual(json.loads(output.getvalue())['calibration'], calibration)

    def test_current_measurements_pass_in_each_real_calibration_phase(self):
        for state in ('awaiting_confirmation', 'settling', 'learning', 'partial', 'qualified'):
            with self.subTest(state=state):
                self.verify(state)

    def test_expires_or_unrecognized_calibration_does_not_pass(self):
        for state in ('unknown', 'unavailable', 'unexpected'):
            with self.subTest(state=state), self.assertRaises(AssertionError):
                self.verify(state)

    def test_first_install_can_still_require_awaiting_confirmation(self):
        self.verify('awaiting_confirmation', expected='awaiting_confirmation')
        with self.assertRaises(AssertionError):
            self.verify('qualified', expected='awaiting_confirmation')
