import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from dynamic_profile import (
    DEFAULT_DRIVERS,
    build_dynamic_profile,
    validate_dynamic_profile,
)
from param_store import ParamStore


def _make_udi_stub_module():
    mod = types.ModuleType("udi_interface")

    class Custom:
        def __init__(self, poly, key):
            self.poly = poly
            self.key = key
            self.data = {}

        def load(self, data, save=False):
            self.data = dict(data or {})
            if save:
                self.poly.send(
                    {"set": [{"key": self.key, "value": self.data}]},
                    "custom",
                )

    class Node:
        def __init__(self, poly, primary, address, name):
            self.poly = poly
            self.primary = primary
            self.address = address
            self.name = name
            self.drivers = [dict(d) for d in getattr(type(self), "drivers", [])]

        def setDriver(self, driver, value, uom=None):
            pass

        def reportCmd(self, cmd):
            pass

    class ISY:
        def __init__(self, poly):
            self.valid = False
            self.unauthorized = False

        def cmd(self, path):
            return ""

    class Interface:
        def __init__(self, *args, **kwargs):
            pass

    class _Logger:
        def info(self, *args, **kwargs):
            pass

        def warning(self, *args, **kwargs):
            pass

        def error(self, *args, **kwargs):
            pass

        def debug(self, *args, **kwargs):
            pass

    mod.Custom = Custom
    mod.Node = Node
    mod.ISY = ISY
    mod.Interface = Interface
    mod.LOGGER = _Logger()
    return mod


def _load_heat_tape_module():
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "heat-tape.py")
    had_udi = "udi_interface" in sys.modules
    orig_udi = sys.modules.get("udi_interface")
    inserted_stub = False
    try:
        if not had_udi:
            try:
                import udi_interface  # noqa: F401
            except ImportError:
                sys.modules["udi_interface"] = _make_udi_stub_module()
                inserted_stub = True

        spec = importlib.util.spec_from_file_location("heat_tape_dyn_mod", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if inserted_stub:
            sys.modules.pop("udi_interface", None)
        elif had_udi:
            sys.modules["udi_interface"] = orig_udi


class _DummyNotices(dict):
    def delete(self, key):
        self.pop(key, None)


class _RecordingPoly:
    START = "START"
    ADDNODEDONE = "ADDNODEDONE"
    CONFIGDONE = "CONFIGDONE"
    CUSTOMPARAMS = "CUSTOMPARAMS"
    CUSTOMDATA = "CUSTOMDATA"
    POLL = "POLL"

    def __init__(self):
        self.Notices = _DummyNotices()
        self.calls = []
        self.done_event = threading.Event()
        self.custom_docs_called = False

    def db_getNodeDrivers(self, address):
        return []

    def subscribe(self, topic, callback, address=None):
        pass

    def send(self, message, msg_type):
        self.calls.append(("send", msg_type, message))

    def setCustomParamsDoc(self, doc=None):
        self.custom_docs_called = True

    def updateProfile(self):
        self.calls.append(("updateProfile",))
        raise AssertionError("Static updateProfile() must not be called with dynamic profiles.")

    def updateJsonProfile(self, profile, options=None):
        self.calls.append(("updateJsonProfile", profile, options))
        return {"success": True}

    def ready(self):
        self.calls.append(("ready",))

    def addNode(self, node, rename=False):
        self.calls.append(("addNode", node.address))
        self.done_event.set()


class TestDynamicProfile(unittest.TestCase):
    def test_node_drivers_have_names_and_match_defaults(self):
        mod = _load_heat_tape_module()
        node_drivers = mod.HeatTapeNode.drivers
        self.assertEqual(len(node_drivers), 9)
        self.assertEqual(node_drivers, DEFAULT_DRIVERS)
        for drv in node_drivers:
            self.assertTrue(drv.get("driver"))
            self.assertIn("uom", drv)
            self.assertTrue(str(drv.get("name") or "").strip())

    def test_build_and_validate_dynamic_profile(self):
        mod = _load_heat_tape_module()
        node_cls = mod.HeatTapeNode
        profile = build_dynamic_profile(node_cls.drivers)

        validate_dynamic_profile(profile, node_cls.drivers)
        self.assertEqual(
            profile.get("delete"),
            {"editors": ["*"], "nodedefs": ["*"], "linkdefs": ["*"]},
        )
        serialized = json.dumps(profile)
        self.assertTrue(serialized)

        editor_ids = {ed["id"] for ed in profile["editors"]}
        self.assertEqual(
            editor_ids,
            {
                "HT_STATE",
                "HT_INCHES",
                "HT_TEMP_F",
                "HT_HOURS",
                "HT_POWER_ENABLE",
                "HT_WATTS",
                "HT_POWER_STATUS",
            },
        )

        self.assertEqual(len(profile["nodedefs"]), 1)
        nodedef = profile["nodedefs"][0]
        self.assertEqual(nodedef["id"], "HEATTAPE")
        self.assertEqual(nodedef["name"], "Roof Heat Tape Controller")
        self.assertEqual(nodedef["icon"], "Weather")

        prop_names = {p["id"]: p["name"] for p in nodedef["properties"]}
        self.assertEqual(
            prop_names,
            {d["driver"]: d["name"] for d in node_cls.drivers},
        )

        sends_ids = [c["id"] for c in nodedef["cmds"]["sends"]]
        self.assertEqual(sends_ids, ["DON", "DOF"])

        accepts = {c["id"]: c for c in nodedef["cmds"]["accepts"]}
        self.assertEqual(set(accepts.keys()), set(node_cls.commands.keys()))
        self.assertEqual(
            accepts["SEED_SNOW"]["parameters"],
            [{"id": "", "editor": "HT_INCHES", "init": "GV0", "optional": False}],
        )

        temp_ed = next(ed for ed in profile["editors"] if ed["id"] == "HT_TEMP_F")
        self.assertEqual([r["uom"] for r in temp_ed["ranges"]], ["17", "4"])

        profile_c = build_dynamic_profile(node_cls.drivers, temp_unit="C")
        temp_ed_c = next(ed for ed in profile_c["editors"] if ed["id"] == "HT_TEMP_F")
        self.assertEqual([r["uom"] for r in temp_ed_c["ranges"]], ["4", "17"])

    def test_validation_rejects_missing_driver_names_and_bad_editors(self):
        bad_drivers = [{"driver": "ST", "value": 0, "uom": 25}]
        with self.assertRaises(ValueError):
            build_dynamic_profile(bad_drivers)

        profile = build_dynamic_profile()
        profile["nodedefs"][0]["properties"][0]["editor"] = "NONEXISTENT"
        with self.assertRaises(ValueError):
            validate_dynamic_profile(profile)

        profile2 = build_dynamic_profile()
        with self.assertRaises(ValueError):
            validate_dynamic_profile(profile2, drivers=bad_drivers)

    def test_bootstrap_updates_json_profile_once_across_start_and_addnode_done(self):
        mod = _load_heat_tape_module()
        poly = _RecordingPoly()
        node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")

        # START loads the dynamic JSON profile once
        node.start()
        node.handle_addnode_done({"address": "heattape"})

        call_names = [c[0] for c in poly.calls]
        self.assertEqual(call_names, ["updateJsonProfile"])
        self.assertEqual(poly.calls[0][2], {"waitResponse": True})
        self.assertNotIn("profile", poly.Notices)

        # If ADDNODEDONE arrives first (or start had not loaded yet), it loads once
        poly2 = _RecordingPoly()
        node2 = mod.HeatTapeNode(poly2, "heattape", "heattape", "Roof Heat Tape Controller")
        node2.handle_addnode_done({"address": "heattape"})
        node2.start()
        self.assertEqual([c[0] for c in poly2.calls], ["updateJsonProfile"])

        # Error response from PG3x sets 'profile' notice and allows retry
        poly3 = _RecordingPoly()
        poly3.updateJsonProfile = lambda profile, options=None: {
            "error": True,
            "message": "Validation failed",
        }
        node3 = mod.HeatTapeNode(poly3, "heattape", "heattape", "Roof Heat Tape Controller")
        node3.start()
        self.assertIn("profile", poly3.Notices)
        self.assertIn("Validation failed", poly3.Notices["profile"])
        self.assertFalse(node3._profile_loaded)

    def test_parameter_handler_seeds_default_custom_params_without_loop(self):
        from snow_balance import DEFAULT_CUSTOM_PARAMS

        server_json_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "server.json"
        )
        with open(server_json_path, encoding="utf-8") as f:
            server_cfg = json.load(f)
        self.assertNotIn("customParams", server_cfg)

        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            poly = _RecordingPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=os.path.join(tmpdir, "b1.json"))

            # Empty/None params seeds all defaults and sends customparams once
            node.parameter_handler(None)
            custom_sends = [c for c in poly.calls if c[0] == "send" and c[1] == "custom"]
            self.assertEqual(len(custom_sends), 1)
            saved = custom_sends[0][2]["set"][0]
            self.assertEqual(saved["key"], "customparams")
            self.assertEqual(saved["value"], DEFAULT_CUSTOM_PARAMS)

            # Partial params preserves user values, fills missing defaults, and saves once
            poly2 = _RecordingPoly()
            node2 = mod.HeatTapeNode(poly2, "heattape", "heattape", "Roof Heat Tape Controller")
            node2.param_store = ParamStore(backup_path=os.path.join(tmpdir, "b2.json"))
            node2.parameter_handler({"zipcode": "96150", "city": "South Lake Tahoe, CA"})
            custom_sends2 = [c for c in poly2.calls if c[0] == "send" and c[1] == "custom"]
            self.assertEqual(len(custom_sends2), 1)
            merged_saved = custom_sends2[0][2]["set"][0]["value"]
            self.assertEqual(merged_saved["zipcode"], "96150")
            self.assertEqual(merged_saved["city"], "South Lake Tahoe, CA")
            self.assertEqual(merged_saved["cable_watts_per_ft"], "6.0")

            # Re-delivering the full merged dict must NOT trigger another save (no loop)
            node2.parameter_handler(merged_saved)
            custom_sends2_after = [c for c in poly2.calls if c[0] == "send" and c[1] == "custom"]
            self.assertEqual(len(custom_sends2_after), 1)

            # Deprecated param_log_* keys are absent from defaults and stripped once without looping
            self.assertNotIn("param_log_enabled", DEFAULT_CUSTOM_PARAMS)
            self.assertNotIn("param_log_file", DEFAULT_CUSTOM_PARAMS)
            poly3 = _RecordingPoly()
            node3 = mod.HeatTapeNode(poly3, "heattape", "heattape", "Roof Heat Tape Controller")
            node3.param_store = ParamStore(backup_path=os.path.join(tmpdir, "b3.json"))
            legacy_params = dict(DEFAULT_CUSTOM_PARAMS)
            legacy_params["param_log_enabled"] = "true"
            legacy_params["param_log_file"] = "logs/parameters.jsonl"
            node3.parameter_handler(legacy_params)
            custom_sends3 = [c for c in poly3.calls if c[0] == "send" and c[1] == "custom"]
            self.assertEqual(len(custom_sends3), 1)
            cleaned_saved = custom_sends3[0][2]["set"][0]["value"]
            self.assertNotIn("param_log_enabled", cleaned_saved)
            self.assertNotIn("param_log_file", cleaned_saved)
            node3.parameter_handler(cleaned_saved)
            custom_sends3_after = [c for c in poly3.calls if c[0] == "send" and c[1] == "custom"]
            self.assertEqual(len(custom_sends3_after), 1)

    def test_profile_load_ignores_pg3x_db_driver_name_none(self):
        mod = _load_heat_tape_module()
        poly = _RecordingPoly()
        poly.db_getNodeDrivers = lambda addr: [
            {"driver": "GV0", "value": "0", "uom": 105, "name": None},
            {"driver": "ST", "value": "0", "uom": 25, "name": None},
        ]
        node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
        # Even if PG3x later overwrites instance drivers with name=None from getNsInfo
        node.drivers = [
            {"driver": d["driver"], "value": "0", "uom": d["uom"], "name": None}
            for d in DEFAULT_DRIVERS
        ]
        poly.Notices["profile"] = "stale error"
        node.start()

        update_calls = [c for c in poly.calls if c[0] == "updateJsonProfile"]
        self.assertEqual(len(update_calls), 1)
        sent_props = update_calls[0][1]["nodedefs"][0]["properties"]
        self.assertEqual(len(sent_props), 9)
        self.assertTrue(all(str(p.get("name") or "").strip() for p in sent_props))
        self.assertNotIn("profile", poly.Notices)

    def test_bootstrap_node_updates_profile_before_ready_and_addnode(self):
        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            poly = _RecordingPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=os.path.join(tmpdir, "backup.json"))

            mod.bootstrap_node(poly, node)
            self.assertEqual(
                [c[0] for c in poly.calls],
                ["updateJsonProfile", "ready", "addNode"],
            )

            # Subsequent START and ADDNODEDONE do not reload the profile with the same temp_unit
            node.start()
            node.handle_addnode_done({"address": "heattape"})
            update_calls = [c for c in poly.calls if c[0] == "updateJsonProfile"]
            self.assertEqual(len(update_calls), 1)

            # Changing temp_unit reloads the dynamic profile with Celsius first
            node.parameter_handler({"temp_unit": "C"})
            update_calls = [c for c in poly.calls if c[0] == "updateJsonProfile"]
            self.assertEqual(len(update_calls), 2)
            temp_ed = next(
                ed for ed in update_calls[1][1]["editors"] if ed["id"] == "HT_TEMP_F"
            )
            self.assertEqual([r["uom"] for r in temp_ed["ranges"]], ["4", "17"])

    def test_evaluate_snow_balance_publishes_metrics_before_st_and_cmd(self):
        from datetime import datetime, timezone
        from unittest import mock

        mod = _load_heat_tape_module()
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        weather_payload = {
            "hourly": {
                "time": [
                    now.strftime("%Y-%m-%dT%H:00"),
                ],
                "temperature_2m": [27.0],
                "snowfall_water_equivalent": [5.08],  # 0.20 in SWE
                "snow_depth": [0.2],
            }
        }
        orig_dt = mod.step_snow_balance.__globals__["datetime"]

        class _FixedDateTime(orig_dt):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)

        with tempfile.TemporaryDirectory() as tmpdir:
            poly = _RecordingPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=os.path.join(tmpdir, "backup.json"))
            node.params = {
                "latitude": "38.9365",
                "longitude": "-119.9571",
            }
            node.drivers = [dict(d) for d in DEFAULT_DRIVERS]
            events = []

            def fake_get_driver(driver):
                for d in node.drivers:
                    if d["driver"] == driver:
                        return d["value"]
                return None

            def fake_set_driver(driver, value, report=True, force=False, uom=None, text=None):
                changed = False
                for d in node.drivers:
                    if d["driver"] == driver:
                        if uom is not None and d["uom"] != uom:
                            d["uom"] = uom
                            changed = True
                        if d["value"] != value:
                            d["value"] = value
                            changed = True
                        break
                events.append(("setDriver", driver, force, changed, uom))
                return changed

            def fake_report_cmd(cmd):
                events.append(("reportCmd", cmd))

            def fake_sleep(seconds):
                events.append(("sleep", seconds))

            node.getDriver = fake_get_driver
            node.setDriver = fake_set_driver
            node.reportCmd = fake_report_cmd

            with (
                mock.patch.object(mod, "fetch_open_meteo", return_value=weather_payload),
                mock.patch.object(mod.time, "sleep", side_effect=fake_sleep),
                mock.patch.dict(mod.step_snow_balance.__globals__, {"datetime": _FixedDateTime}),
            ):
                # 1. Force report (e.g. startup/query) publishes GV0-GV7 with force=True, sleeps, then ST & DON
                node.evaluate_snow_balance(force_report=True, trigger="startup")
                expected_gv = [f"GV{i}" for i in range(8)]
                self.assertEqual(
                    events[:8],
                    [
                        ("setDriver", "GV0", True, True, None),
                        ("setDriver", "GV1", True, True, 17),
                        ("setDriver", "GV2", True, True, None),
                        ("setDriver", "GV3", True, True, None),
                        ("setDriver", "GV4", True, True, None),
                        ("setDriver", "GV5", True, True, None),
                        ("setDriver", "GV6", True, False, None),
                        ("setDriver", "GV7", True, False, None),
                    ],
                )
                self.assertEqual(events[8], ("sleep", node._st_publish_delay_sec))
                self.assertEqual(events[9], ("setDriver", "ST", True, True, None))
                self.assertEqual(events[10], ("reportCmd", "DON"))
                self.assertEqual([e[1] for e in events[:8]], expected_gv)

                # 2. Subsequent poll where ST does not change must NOT sleep
                events.clear()
                node.evaluate_snow_balance(force_report=False, trigger="long_poll")
                self.assertFalse(any(e[0] == "sleep" for e in events))
                self.assertEqual([e[1] for e in events[:8]], expected_gv)
                self.assertEqual(events[8][1], "ST")
                self.assertEqual(events[8][2], False)
                self.assertFalse(any(e[0] == "reportCmd" for e in events))

    def test_delayed_power_refresh_after_demand_transition(self):
        from datetime import datetime, timezone
        from unittest import mock

        mod = _load_heat_tape_module()
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        weather_payload = {
            "hourly": {
                "time": [now.strftime("%Y-%m-%dT%H:00")],
                "temperature_2m": [27.0],
                "snowfall_water_equivalent": [5.08],  # 0.20 in SWE
                "snow_depth": [0.2],
            }
        }
        orig_dt = mod.step_snow_balance.__globals__["datetime"]

        class _FixedDateTime(orig_dt):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)

        class _FakeTimer:
            def __init__(self, interval, function):
                self.interval = interval
                self.function = function
                self.daemon = False
                self.started = False
                self.cancelled = False

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

        created_timers = []

        def fake_timer(interval, function):
            t = _FakeTimer(interval, function)
            created_timers.append(t)
            return t

        with tempfile.TemporaryDirectory() as tmpdir:
            poly = _RecordingPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=os.path.join(tmpdir, "backup.json"))
            node.params = {
                "latitude": "38.9365",
                "longitude": "-119.9571",
                "power_sensor_node": "ZW015_1.CPW",
                "power_on_threshold_w": "10",
                "power_report_delay_sec": "30",
            }
            node.drivers = [dict(d) for d in DEFAULT_DRIVERS]
            driver_calls = []

            def fake_get_driver(driver):
                for d in node.drivers:
                    if d["driver"] == driver:
                        return d["value"]
                return None

            def fake_set_driver(driver, value, report=True, force=False, uom=None, text=None):
                changed = False
                for d in node.drivers:
                    if d["driver"] == driver:
                        if uom is not None and d["uom"] != uom:
                            d["uom"] = uom
                            changed = True
                        if d["value"] != value:
                            d["value"] = value
                            changed = True
                        break
                driver_calls.append((driver, value, force))
                return changed

            node.getDriver = fake_get_driver
            node.setDriver = fake_set_driver
            node.reportCmd = lambda cmd: None

            with (
                mock.patch.object(mod, "fetch_open_meteo", return_value=weather_payload),
                mock.patch.object(mod.time, "sleep"),
                mock.patch.object(mod.threading, "Timer", side_effect=fake_timer),
                mock.patch.dict(mod.step_snow_balance.__globals__, {"datetime": _FixedDateTime}),
            ):
                # 1. Demand Off -> On schedules daemon timer for 30s
                with mock.patch.object(node, "_read_external_power", return_value=0.0):
                    node.evaluate_snow_balance(force_report=False, trigger="long_poll")
                self.assertEqual(len(created_timers), 1)
                timer1 = created_timers[0]
                self.assertEqual(timer1.interval, 30.0)
                self.assertTrue(timer1.daemon)
                self.assertTrue(timer1.started)

                # 2. Subsequent poll with unchanged ST does not schedule another timer
                with mock.patch.object(node, "_read_external_power", return_value=800.0):
                    node.evaluate_snow_balance(force_report=False, trigger="long_poll")
                self.assertEqual(len(created_timers), 1)

                # 3. Timer callback with live load updates only GV6/GV7 and clears power_fault
                poly.Notices["power_fault"] = "old fault"
                driver_calls.clear()
                with mock.patch.object(node, "_read_external_power", return_value=825.4):
                    timer1.function()
                self.assertEqual(driver_calls, [("GV6", 825.4, True), ("GV7", 2, True)])
                self.assertNotIn("power_fault", poly.Notices)

                # 4. Timer callback with 0W while demand is ON sets Fault (No Load) and notice
                driver_calls.clear()
                with mock.patch.object(node, "_read_external_power", return_value=0.0):
                    timer1.function()
                self.assertEqual(driver_calls, [("GV6", 0.0, True), ("GV7", 3, True)])
                self.assertIn("power_fault", poly.Notices)

                # 5. Disabled delay (0) does not schedule and cancels any existing timer
                node._power_refresh_timer = timer1
                node.params["power_report_delay_sec"] = "0"
                node.state["tape_on"] = False
                node.drivers[0]["value"] = 0
                with mock.patch.object(node, "_read_external_power", return_value=0.0):
                    node.evaluate_snow_balance(force_report=False, trigger="long_poll")
                self.assertTrue(timer1.cancelled)
                self.assertEqual(len(created_timers), 1)

    def test_initial_sync_does_not_block_callback_thread_waiting_for_isy(self):
        import time as _time
        from datetime import datetime, timezone
        from unittest import mock

        mod = _load_heat_tape_module()
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        weather_payload = {
            "hourly": {
                "time": [now.strftime("%Y-%m-%dT%H:00")],
                "temperature_2m": [27.0],
                "snowfall_water_equivalent": [5.08],  # 0.20 in SWE
                "snow_depth": [0.2],
            }
        }
        orig_dt = mod.step_snow_balance.__globals__["datetime"]

        class _FixedDateTime(orig_dt):
            @classmethod
            def now(cls, tz=None):
                return now if tz is None else now.astimezone(tz)

        class _DeferredISY:
            def __init__(self, poly):
                self.valid = False
                self.unauthorized = False

            def cmd(self, path):
                return (
                    '<properties>'
                    '<property id="CPW" value="850" uom="73" prec="0" formatted="850 Watts"/>'
                    '</properties>'
                )

        with tempfile.TemporaryDirectory() as tmpdir:
            poly = _RecordingPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=os.path.join(tmpdir, "backup.json"))
            node.drivers = [dict(d) for d in DEFAULT_DRIVERS]
            driver_map = {d["driver"]: d["value"] for d in node.drivers}

            def fake_get_driver(driver):
                return driver_map.get(driver)

            def fake_set_driver(driver, value, report=True, force=False, uom=None, text=None):
                changed = driver_map.get(driver) != value
                driver_map[driver] = value
                for d in node.drivers:
                    if d["driver"] == driver:
                        if uom is not None:
                            d["uom"] = uom
                        d["value"] = value
                        break
                return changed

            node.getDriver = fake_get_driver
            node.setDriver = fake_set_driver
            node.reportCmd = lambda cmd: None
            node._st_publish_delay_sec = 0.0

            with (
                mock.patch.object(mod, "ISY", _DeferredISY),
                mock.patch.object(mod, "fetch_open_meteo", return_value=weather_payload),
                mock.patch.dict(mod.step_snow_balance.__globals__, {"datetime": _FixedDateTime}),
            ):
                node.start()
                node.data_handler({})
                t0 = _time.monotonic()
                node.parameter_handler(
                    {
                        "latitude": "38.9365",
                        "longitude": "-119.9571",
                        "power_sensor_node": "ZW015_1.CPW",
                        "power_report_delay_sec": "0",
                    }
                )
                elapsed = _time.monotonic() - t0
                # Must return immediately instead of blocking _parseInput waiting for getIsyInfo
                self.assertLess(elapsed, 0.5)
                self.assertIsNotNone(node._initial_sync_thread)
                self.assertIsNotNone(node.isy)
                self.assertFalse(node.isy.valid)

                # Simulate _parseInput subsequently delivering getIsyInfo
                node.isy.valid = True
                node._initial_sync_thread.join(timeout=5.0)
                self.assertFalse(node._initial_sync_thread.is_alive())
                self.assertEqual(driver_map["GV6"], 850.0)
                self.assertEqual(driver_map["GV7"], 2)  # Heating (not Not Monitored / 0)


if __name__ == "__main__":
    unittest.main()
