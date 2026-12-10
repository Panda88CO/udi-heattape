import unittest
from datetime import datetime, timezone
from snow_balance import (
    HeatTapeConfig,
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


if __name__ == "__main__":
    unittest.main()
