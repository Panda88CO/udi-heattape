import unittest
from datetime import datetime, timezone
from snow_balance import HeatTapeConfig, default_state, step_snow_balance


class TestSnowBalance(unittest.TestCase):
    def test_heavy_snow_turns_tape_on(self):
        cfg = HeatTapeConfig()
        state = default_state()
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [28.0, 27.0],
            "snowfall_water_equivalent": [0.0, 5.08],  # 0.20 inches SWE
            "snow_depth": [0.1, 0.2],
        }
        res = step_snow_balance(state, hourly, cfg, now_utc=now)
        self.assertTrue(res["desired_on"])
        self.assertAlmostEqual(res["channel_swe_in"], 0.2, places=3)

    def test_deep_freeze_below_min_temp_keeps_tape_off(self):
        cfg = HeatTapeConfig(temp_min_f=15.0)
        state = default_state()
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [8.0, 6.0],
            "snowfall_water_equivalent": [0.0, 5.08],
            "snow_depth": [0.2, 0.3],
        }
        res = step_snow_balance(state, hourly, cfg, now_utc=now)
        self.assertFalse(res["desired_on"])

    def test_drain_buffer_holds_on_after_swe_hits_zero(self):
        cfg = HeatTapeConfig(drain_buffer_hours=1.5)
        state = default_state()
        state["channel_swe_in"] = 0.01
        state["tape_on"] = True
        state["drain_buffer_remaining_hrs"] = 1.5
        state["last_processed_hour"] = "2026-12-06T13:00:00+00:00"
        state["last_run_utc"] = "2026-12-06T13:30:00+00:00"

        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T14:00"],
            "temperature_2m": [30.0],
            "snowfall_water_equivalent": [0.0],
            "snow_depth": [0.1],
        }
        res = step_snow_balance(state, hourly, cfg, now_utc=now)
        self.assertEqual(res["channel_swe_in"], 0.0)
        self.assertTrue(res["desired_on"])
        self.assertEqual(res["drain_buffer_left"], 1.0)

    def test_midnight_utc_initial_run_processes_current_hour(self):
        cfg = HeatTapeConfig()
        state = default_state()
        now = datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T23:00", "2026-12-07T00:00"],
            "temperature_2m": [28.0, 27.0],
            "snowfall_water_equivalent": [0.0, 5.08],  # 0.20 inches SWE
            "snow_depth": [0.1, 0.2],
        }
        res = step_snow_balance(state, hourly, cfg, now_utc=now)
        self.assertTrue(res["desired_on"])
        self.assertAlmostEqual(res["channel_swe_in"], 0.2, places=3)


if __name__ == "__main__":
    unittest.main()
