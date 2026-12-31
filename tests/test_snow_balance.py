import unittest
from datetime import datetime, timezone
from snow_balance import (
    POWER_STATUS_ACTIVE_NO_DEMAND,
    POWER_STATUS_FAULT_NO_LOAD,
    POWER_STATUS_HEATING,
    POWER_STATUS_OFF,
    POWER_STATUS_UNMONITORED,
    HeatTapeConfig,
    classify_power_status,
    default_state,
    resolve_location,
    step_snow_balance,
)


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

    def test_external_temp_overrides_open_meteo_for_current_hour(self):
        cfg = HeatTapeConfig.from_params({"temp_sensor_node": "  n005_outside.CLITEMP  "})
        self.assertEqual(cfg.temp_sensor_node, "n005_outside.CLITEMP")

        # Open-Meteo says 8 F (below temp_min_f), but local IoX sensor reads 26 F -> turns ON
        state = default_state()
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [8.0, 8.0],
            "snowfall_water_equivalent": [0.0, 5.08],
            "snow_depth": [0.2, 0.3],
        }
        res = step_snow_balance(state, hourly, cfg, now_utc=now, external_temp_f=26.0)
        self.assertTrue(res["desired_on"])
        self.assertEqual(res["current_temp_f"], 26.0)

        # Open-Meteo says 28 F, but local IoX sensor reads 40 F -> stays OFF and applies natural melt
        state2 = default_state()
        hourly2 = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [28.0, 28.0],
            "snowfall_water_equivalent": [0.0, 2.54],  # 0.10 in SWE
            "snow_depth": [0.1, 0.1],
        }
        res2 = step_snow_balance(state2, hourly2, cfg, now_utc=now, external_temp_f=40.0)
        self.assertFalse(res2["desired_on"])
        self.assertEqual(res2["current_temp_f"], 40.0)
        self.assertAlmostEqual(res2["channel_swe_in"], 0.065, places=3)

    def test_from_params_location_parsing(self):
        cfg_zip = HeatTapeConfig.from_params({"zipcode": " 96150 ", "city": " South Lake Tahoe, CA "})
        self.assertEqual(cfg_zip.zipcode, "96150")
        self.assertEqual(cfg_zip.city, "South Lake Tahoe, CA")
        self.assertIsNone(cfg_zip.latitude)
        self.assertIsNone(cfg_zip.longitude)

        cfg_coords = HeatTapeConfig.from_params(
            {"zipcode": "96150", "latitude": "38.9399", "longitude": "-119.9772"}
        )
        self.assertEqual(cfg_coords.latitude, 38.9399)
        self.assertEqual(cfg_coords.longitude, -119.9772)

    def test_resolve_location_zipcode_and_city_variants(self):
        # 1. Postcode matches multiple countries; city narrows to South Lake Tahoe
        calls = []

        def fake_fetcher_multi(query, count=10):
            calls.append(query)
            if query == "96150":
                return [
                    {
                        "name": "OtherTown",
                        "admin1": "Bavaria",
                        "country_code": "DE",
                        "latitude": 48.0,
                        "longitude": 11.0,
                        "postcodes": ["96150"],
                    },
                    {
                        "name": "South Lake Tahoe",
                        "admin1": "California",
                        "country_code": "US",
                        "latitude": 38.9399,
                        "longitude": -119.9772,
                        "postcodes": ["96150"],
                    },
                ]
            return []

        res = resolve_location(zipcode="96150", city="South Lake Tahoe, CA", fetcher=fake_fetcher_multi)
        self.assertEqual(calls, ["96150"])
        self.assertEqual(res["latitude"], 38.9399)
        self.assertEqual(res["longitude"], -119.9772)
        self.assertIn("South Lake Tahoe", res["label"])

        # 2. Zipcode query misses; falls back to city (stripped of ', State') and prefers postcode match
        calls2 = []

        def fake_fetcher_fallback(query, count=10):
            calls2.append(query)
            if query == "96150":
                return []
            if query == "South Lake Tahoe":
                return [
                    {
                        "name": "South Lake Tahoe",
                        "admin1": "California",
                        "country_code": "US",
                        "latitude": 38.9300,
                        "longitude": -119.9800,
                        "postcodes": ["96151"],
                    },
                    {
                        "name": "South Lake Tahoe",
                        "admin1": "California",
                        "country_code": "US",
                        "latitude": 38.9399,
                        "longitude": -119.9772,
                        "postcodes": ["96150"],
                    },
                ]
            return []

        res2 = resolve_location(zipcode="96150", city="South Lake Tahoe, CA", fetcher=fake_fetcher_fallback)
        self.assertEqual(calls2, ["96150", "South Lake Tahoe"])
        self.assertEqual(res2["latitude"], 38.9399)

        # 3. City with state abbreviation disambiguates CO vs TX
        def fake_fetcher_state(query, count=10):
            self.assertEqual(query, "Breckenridge")
            return [
                {
                    "name": "Breckenridge",
                    "admin1": "Texas",
                    "country_code": "US",
                    "latitude": 32.7557,
                    "longitude": -98.9023,
                },
                {
                    "name": "Breckenridge",
                    "admin1": "Colorado",
                    "country_code": "US",
                    "latitude": 39.4817,
                    "longitude": -106.0384,
                },
            ]

        res3 = resolve_location(city="Breckenridge, CO", fetcher=fake_fetcher_state)
        self.assertEqual(res3["latitude"], 39.4817)

        # 4. Zipcode-only and city-only
        res4 = resolve_location(zipcode="96150", fetcher=fake_fetcher_multi)
        self.assertEqual(res4["latitude"], 48.0)

        res5 = resolve_location(city="Breckenridge", fetcher=fake_fetcher_state)
        self.assertEqual(res5["latitude"], 32.7557)

        # 5. Error cases
        with self.assertRaises(ValueError):
            resolve_location(fetcher=fake_fetcher_multi)
        with self.assertRaises(ValueError):
            resolve_location(zipcode="00000", city="Nowhere", fetcher=lambda q, c=10: [])

    def test_from_params_power_options(self):
        cfg = HeatTapeConfig.from_params(
            {
                "power_sensor_node": "ZW015_1.CPW",
                "cable_length_ft": "100",
                "power_on_threshold_w": "15.5",
                "power_report_delay_sec": "45",
            }
        )
        self.assertEqual(cfg.power_sensor_node, "ZW015_1.CPW")
        self.assertEqual(cfg.cable_length_ft, 100.0)
        self.assertEqual(cfg.power_on_threshold_w, 15.5)
        self.assertEqual(cfg.power_report_delay_sec, 45.0)

        self.assertEqual(HeatTapeConfig.from_params({}).power_report_delay_sec, 30.0)
        self.assertEqual(
            HeatTapeConfig.from_params({"power_report_delay_sec": "-5"}).power_report_delay_sec,
            0.0,
        )

        self.assertEqual(
            classify_power_status(None, True, 10.0, expect_load_now=True),
            POWER_STATUS_UNMONITORED,
        )
        self.assertEqual(
            classify_power_status(500.0, True, 10.0, expect_load_now=False),
            POWER_STATUS_HEATING,
        )
        self.assertEqual(
            classify_power_status(500.0, False, 10.0, expect_load_now=True),
            POWER_STATUS_ACTIVE_NO_DEMAND,
        )
        self.assertEqual(
            classify_power_status(0.0, True, 10.0, expect_load_now=False),
            POWER_STATUS_OFF,
        )
        self.assertEqual(
            classify_power_status(0.0, True, 10.0, expect_load_now=True),
            POWER_STATUS_FAULT_NO_LOAD,
        )

        cfg_blank = HeatTapeConfig.from_params({"cable_length_ft": ""})
        self.assertIsNone(cfg_blank.cable_length_ft)

        cfg_zero = HeatTapeConfig.from_params({"cable_length_ft": "0"})
        self.assertIsNone(cfg_zero.cable_length_ft)

    def test_power_enable_and_closed_loop_power_monitoring(self):
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        cfg = HeatTapeConfig.from_params(
            {
                "power_sensor_node": "ZW015_1.CPW",
                "cable_length_ft": "100",
                "power_on_threshold_w": "10",
            }
        )

        # 1. No snow -> Power Enable is False, Power Status is OFF when 0W
        state_dry = default_state()
        hourly_dry = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [28.0, 28.0],
            "snowfall_water_equivalent": [0.0, 0.0],
            "snow_depth": [0.0, 0.0],
        }
        res_dry = step_snow_balance(state_dry, hourly_dry, cfg, now_utc=now, measured_power_w=0.0)
        self.assertFalse(res_dry["desired_on"])
        self.assertFalse(res_dry["power_enable"])
        self.assertEqual(res_dry["power_status"], POWER_STATUS_OFF)

        # Unmonitored returns POWER_STATUS_UNMONITORED
        res_unmon = step_snow_balance(default_state(), hourly_dry, cfg, now_utc=now)
        self.assertEqual(res_unmon["power_status"], POWER_STATUS_UNMONITORED)

        # 2. Initial snowfall: prev_tape_on=False and 0W does NOT raise false GFCI fault
        state_init = default_state()
        hourly_snow = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [28.0, 28.0],
            "snowfall_water_equivalent": [0.0, 5.08],  # 0.20 in SWE
            "snow_depth": [0.1, 0.2],
        }
        res_init = step_snow_balance(state_init, hourly_snow, cfg, now_utc=now, measured_power_w=0.0)
        self.assertTrue(res_init["desired_on"])
        self.assertTrue(res_init["power_enable"])
        self.assertEqual(res_init["power_status"], POWER_STATUS_OFF)

        # 3. Active heating with 800W across 100ft (8 W/ft) melts faster than 6 W/ft nominal
        state_heat = default_state()
        state_heat["channel_swe_in"] = 0.20
        state_heat["tape_on"] = True
        state_heat["last_processed_hour"] = "2026-12-06T13:00:00+00:00"
        hourly_idle = {
            "time": ["2026-12-06T14:00"],
            "temperature_2m": [28.0],
            "snowfall_water_equivalent": [0.0],
            "snow_depth": [0.2],
        }
        res_heat = step_snow_balance(state_heat, hourly_idle, cfg, now_utc=now, measured_power_w=800.0)
        self.assertEqual(res_heat["power_status"], POWER_STATUS_HEATING)
        self.assertEqual(res_heat["effective_watts_per_ft"], 8.0)
        # 8 * 0.60 / (0.5 * 219) = 0.0438356 in/hr -> 0.20 - 0.0438 = 0.1562 in
        self.assertAlmostEqual(res_heat["channel_swe_in"], 0.156, places=3)

        # 4. GFCI trip while tape_on=True: 0W -> no phantom melt subtracted, FAULT_NO_LOAD
        state_trip = default_state()
        state_trip["channel_swe_in"] = 0.20
        state_trip["tape_on"] = True
        state_trip["last_processed_hour"] = "2026-12-06T13:00:00+00:00"
        res_trip = step_snow_balance(state_trip, hourly_idle, cfg, now_utc=now, measured_power_w=0.0)
        self.assertAlmostEqual(res_trip["channel_swe_in"], 0.2, places=3)
        self.assertTrue(res_trip["power_enable"])
        self.assertEqual(res_trip["power_status"], POWER_STATUS_FAULT_NO_LOAD)

        # 5. GFCI trip during drain buffer: drain buffer does NOT count down
        state_buf_trip = default_state()
        state_buf_trip["channel_swe_in"] = 0.0
        state_buf_trip["tape_on"] = True
        state_buf_trip["drain_buffer_remaining_hrs"] = 1.5
        state_buf_trip["last_processed_hour"] = "2026-12-06T13:00:00+00:00"
        state_buf_trip["last_run_utc"] = "2026-12-06T13:30:00+00:00"
        res_buf_trip = step_snow_balance(state_buf_trip, hourly_idle, cfg, now_utc=now, measured_power_w=0.0)
        self.assertEqual(res_buf_trip["drain_buffer_left"], 1.5)
        self.assertEqual(res_buf_trip["power_status"], POWER_STATUS_FAULT_NO_LOAD)

        # 6. Manual override while demand is OFF: melt IS credited, status = ACTIVE_NO_DEMAND
        state_manual = default_state()
        state_manual["channel_swe_in"] = 0.04
        state_manual["tape_on"] = False
        state_manual["last_processed_hour"] = "2026-12-06T13:00:00+00:00"
        res_manual = step_snow_balance(state_manual, hourly_idle, cfg, now_utc=now, measured_power_w=600.0)
        # 600W / 100ft = 6 W/ft -> 0.0329 in/hr -> 0.04 - 0.0329 = 0.0071 in
        self.assertAlmostEqual(res_manual["channel_swe_in"], 0.007, places=3)
        self.assertFalse(res_manual["power_enable"])
        self.assertEqual(res_manual["power_status"], POWER_STATUS_ACTIVE_NO_DEMAND)

    def test_temp_unit_display_fahrenheit_and_celsius(self):
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [23.0, 23.0],  # -5.0 C
            "snowfall_water_equivalent": [0.0, 5.08],  # 0.20 in SWE
            "snow_depth": [0.1, 0.2],
        }

        cfg_c = HeatTapeConfig.from_params({"temp_unit": "c"})
        self.assertEqual(cfg_c.temp_unit, "C")
        self.assertEqual(HeatTapeConfig.from_params({"temp_unit": "Celsius"}).temp_unit, "C")
        self.assertEqual(HeatTapeConfig.from_params({"temp_unit": ""}).temp_unit, "F")

        res_c = step_snow_balance(default_state(), hourly, cfg_c, now_utc=now)
        self.assertTrue(res_c["desired_on"])
        self.assertEqual(res_c["current_temp_f"], 23.0)
        self.assertEqual(res_c["current_temp_display"], -5.0)
        self.assertEqual(res_c["temp_uom"], 4)
        self.assertEqual(res_c["temp_unit"], "C")

        cfg_f = HeatTapeConfig.from_params({"temp_unit": "F"})
        res_f = step_snow_balance(default_state(), hourly, cfg_f, now_utc=now)
        self.assertEqual(res_f["current_temp_display"], 23.0)
        self.assertEqual(res_f["temp_uom"], 17)
        self.assertEqual(res_f["temp_unit"], "F")

    def test_step_snow_balance_observability_metrics(self):
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        cfg = HeatTapeConfig.from_params(
            {
                "power_sensor_node": "ZW015_1.CPW",
                "cable_length_ft": "100",
            }
        )
        state = default_state()
        state["channel_swe_in"] = 0.20
        state["tape_on"] = True
        state["last_processed_hour"] = "2026-12-06T13:00:00+00:00"
        state["last_run_utc"] = "2026-12-06T13:30:00+00:00"

        hourly = {
            "time": ["2026-12-06T14:00"],
            "temperature_2m": [35.0],
            "snowfall_water_equivalent": [2.54],  # 0.10 in SWE
            "snow_depth": [0.2],
        }
        res = step_snow_balance(
            state,
            hourly,
            cfg,
            now_utc=now,
            external_temp_f=34.0,
            measured_power_w=800.0,
        )
        self.assertEqual(res["open_meteo_temp_f"], 35.0)
        self.assertEqual(res["current_temp_f"], 34.0)
        self.assertTrue(res["in_temp_window"])
        self.assertTrue(res["heating_active"])
        self.assertAlmostEqual(res["incoming_swe_in"], 0.1, places=4)
        self.assertAlmostEqual(res["current_hour_swe_in"], 0.1, places=4)
        self.assertAlmostEqual(res["natural_melt_in"], 0.005, places=4)
        self.assertAlmostEqual(res["cable_melt_in"], res["melt_rate_in_hr"], places=4)
        self.assertGreater(res["melt_rate_in_hr"], 0.0)
        self.assertEqual(res["hours_processed"], 1)
        self.assertEqual(res["elapsed_hrs"], 0.5)
        self.assertEqual(res["power_status_label"], "Heating")


if __name__ == "__main__":
    unittest.main()
