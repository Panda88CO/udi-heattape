import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone

from param_logger import (
    ParameterLogger,
    build_config_record,
    build_error_record,
    build_evaluation_record,
    config_to_dict,
)
from param_store import ParamStore
from snow_balance import (
    DEFAULT_PARAM_LOG_FILE,
    POWER_STATUS_HEATING,
    POWER_STATUS_UNMONITORED,
    HeatTapeConfig,
    default_state,
    parse_bool,
    step_snow_balance,
)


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
            self.driver_values = {}
            self.reported_cmds = []

        def setDriver(self, driver, value, uom=None):
            self.driver_values[driver] = (value, uom)

        def reportCmd(self, cmd):
            self.reported_cmds.append(cmd)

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

        spec = importlib.util.spec_from_file_location("heat_tape_param_log_mod", path)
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


class _DummyPoly:
    START = "START"
    ADDNODEDONE = "ADDNODEDONE"
    CONFIGDONE = "CONFIGDONE"
    CUSTOMPARAMS = "CUSTOMPARAMS"
    CUSTOMDATA = "CUSTOMDATA"
    POLL = "POLL"

    def __init__(self):
        self.Notices = _DummyNotices()
        self.sent = []

    def db_getNodeDrivers(self, address):
        return []

    def subscribe(self, topic, callback, address=None):
        pass

    def send(self, message, msg_type):
        self.sent.append((msg_type, message))

    def updateJsonProfile(self, profile, options=None):
        return {"success": True}


class TestParamLogger(unittest.TestCase):
    def test_parse_bool_and_config_from_params(self):
        self.assertTrue(parse_bool(True, default=False))
        self.assertFalse(parse_bool(False, default=True))
        self.assertTrue(parse_bool(None, default=True))
        self.assertFalse(parse_bool(None, default=False))
        for truthy in ("true", "TRUE", "1", "yes", "on", " Y "):
            self.assertTrue(parse_bool(truthy, default=False))
        for falsy in ("false", "FALSE", "0", "no", "off", " N "):
            self.assertFalse(parse_bool(falsy, default=True))
        self.assertTrue(parse_bool("unknown", default=True))

        cfg_default = HeatTapeConfig.from_params({})
        self.assertTrue(cfg_default.param_log_enabled)
        self.assertEqual(cfg_default.param_log_file, DEFAULT_PARAM_LOG_FILE)

        cfg_custom = HeatTapeConfig.from_params(
            {"param_log_enabled": "false", "param_log_file": "  /tmp/my_heat.jsonl  "}
        )
        self.assertFalse(cfg_custom.param_log_enabled)
        self.assertEqual(cfg_custom.param_log_file, "/tmp/my_heat.jsonl")

        cfg_blank = HeatTapeConfig.from_params({"param_log_file": "   "})
        self.assertEqual(cfg_blank.param_log_file, DEFAULT_PARAM_LOG_FILE)

    def test_build_records_schema(self):
        now = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)
        hourly = {
            "time": ["2026-12-06T13:00", "2026-12-06T14:00"],
            "temperature_2m": [28.0, 27.0],
            "snowfall_water_equivalent": [0.0, 5.08],
            "snow_depth": [0.1, 0.2],
        }

        # Unmonitored with Open-Meteo temp
        cfg = HeatTapeConfig.from_params({"latitude": "38.94", "longitude": "-119.98"})
        metrics = step_snow_balance(default_state(), hourly, cfg, now_utc=now)
        rec = build_evaluation_record(
            metrics=metrics,
            cfg=cfg,
            trigger="long_poll",
            coords=(38.94, -119.98),
            location_label="South Lake Tahoe, CA",
            now_utc=now,
        )
        self.assertEqual(rec["timestamp"], "2026-12-06T14:00:00+00:00")
        self.assertEqual(rec["event"], "evaluation")
        self.assertEqual(rec["trigger"], "long_poll")
        self.assertEqual(rec["location"]["label"], "South Lake Tahoe, CA")
        self.assertEqual(rec["temperature"]["source"], "Open-Meteo")
        self.assertIsNone(rec["temperature"]["external_f"])
        self.assertEqual(rec["temperature"]["open_meteo_f"], 27.0)
        self.assertEqual(rec["power"]["status_code"], POWER_STATUS_UNMONITORED)
        self.assertIsNone(rec["power"]["measured_w"])
        self.assertEqual(set(rec["drivers"].keys()), {"ST", "GV0", "GV1", "GV2", "GV3", "GV4", "GV5", "GV6", "GV7"})
        self.assertEqual(rec["config"], config_to_dict(cfg))

        # Monitored power + external IoX temp
        cfg_mon = HeatTapeConfig.from_params(
            {
                "temp_sensor_node": "n005_outside.CLITEMP",
                "power_sensor_node": "ZW015_1.CPW",
                "cable_length_ft": "100",
            }
        )
        metrics_mon = step_snow_balance(
            default_state(),
            hourly,
            cfg_mon,
            now_utc=now,
            external_temp_f=25.5,
            measured_power_w=750.0,
        )
        rec_mon = build_evaluation_record(
            metrics=metrics_mon,
            cfg=cfg_mon,
            trigger="query",
            external_temp_f=25.5,
            measured_power_w=750.0,
            now_utc=now,
        )
        self.assertEqual(rec_mon["temperature"]["source"], "IoX:n005_outside.CLITEMP")
        self.assertEqual(rec_mon["temperature"]["external_f"], 25.5)
        self.assertEqual(rec_mon["temperature"]["open_meteo_f"], 27.0)
        self.assertEqual(rec_mon["power"]["measured_w"], 750.0)
        self.assertEqual(rec_mon["power"]["status_code"], POWER_STATUS_HEATING)

        cfg_rec = build_config_record(cfg_mon, trigger="config_change", now_utc=now)
        self.assertEqual(cfg_rec["event"], "config")
        self.assertEqual(cfg_rec["trigger"], "config_change")
        self.assertEqual(cfg_rec["config"], config_to_dict(cfg_mon))

        err_rec = build_error_record(
            stage="weather_fetch",
            message="timeout",
            trigger="long_poll",
            cfg=cfg_mon,
            now_utc=now,
        )
        self.assertEqual(err_rec["event"], "error")
        self.assertEqual(err_rec["stage"], "weather_fetch")
        self.assertEqual(err_rec["message"], "timeout")

    def test_parameter_logger_appends_and_respects_enabled_and_paths(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            logger = ParameterLogger(base_dir=tmpdir, max_bytes=1024 * 1024, backup_count=2)

            # Disabled writes nothing
            res_disabled = logger.write_record({"event": "evaluation", "i": 0}, "logs/parameters.jsonl", enabled=False)
            self.assertIsNone(res_disabled)
            self.assertFalse(os.path.exists(os.path.join(tmpdir, "logs", "parameters.jsonl")))

            # Relative path resolves under base_dir and creates parent directory
            p1 = logger.write_record({"event": "evaluation", "i": 1}, "logs/parameters.jsonl", enabled=True)
            p2 = logger.write_record({"event": "evaluation", "i": 2}, "logs/parameters.jsonl", enabled=True)
            expected_rel = os.path.normpath(os.path.join(tmpdir, "logs", "parameters.jsonl"))
            self.assertEqual(p1, expected_rel)
            self.assertEqual(p2, expected_rel)
            with open(expected_rel, encoding="utf-8") as fh:
                lines = [json.loads(line) for line in fh]
            self.assertEqual([r["i"] for r in lines], [1, 2])

            # Absolute path is used directly
            abs_path = os.path.join(tmpdir, "custom", "abs.jsonl")
            p_abs = logger.write_record({"event": "config", "ok": True}, abs_path, enabled=True)
            self.assertEqual(p_abs, os.path.normpath(abs_path))
            self.assertTrue(os.path.exists(abs_path))

    def test_parameter_logger_size_rotation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            logger = ParameterLogger(base_dir=tmpdir, max_bytes=120, backup_count=2)
            log_rel = "logs/parameters.jsonl"
            for i in range(12):
                logger.write_record({"event": "evaluation", "seq": i, "payload": "x" * 30}, log_rel, enabled=True)

            base_path = os.path.join(tmpdir, "logs", "parameters.jsonl")
            self.assertTrue(os.path.exists(base_path))
            self.assertTrue(os.path.exists(f"{base_path}.1"))
            self.assertTrue(os.path.exists(f"{base_path}.2"))
            self.assertFalse(os.path.exists(f"{base_path}.3"))

            parsed_seqs = []
            for p in (f"{base_path}.2", f"{base_path}.1", base_path):
                with open(p, encoding="utf-8") as fh:
                    for line in fh:
                        parsed_seqs.append(json.loads(line)["seq"])
            self.assertTrue(len(parsed_seqs) >= 3)
            self.assertEqual(parsed_seqs[-1], 11)

            # backup_count=0 drops prior file cleanly on rollover
            logger_no_bak = ParameterLogger(base_dir=tmpdir, max_bytes=80, backup_count=0)
            no_bak_rel = "logs/single.jsonl"
            for i in range(5):
                logger_no_bak.write_record({"seq": i, "payload": "y" * 30}, no_bak_rel, enabled=True)
            single_path = os.path.join(tmpdir, "logs", "single.jsonl")
            self.assertTrue(os.path.exists(single_path))
            self.assertFalse(os.path.exists(f"{single_path}.1"))

    def test_heat_tape_node_logs_evaluations_config_and_errors(self):
        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "params.jsonl")
            poly = _DummyPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(
                backup_path=os.path.join(tmpdir, "params_backup.json")
            )

            hourly_payload = {
                "hourly": {
                    "time": [
                        datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:00")
                    ],
                    "temperature_2m": [26.0],
                    "snowfall_water_equivalent": [5.08],
                    "snow_depth": [0.2],
                }
            }

            orig_fetch = mod.fetch_open_meteo
            fetch_should_fail = {"flag": False}

            def fake_fetch(lat, lon):
                if fetch_should_fail["flag"]:
                    raise RuntimeError("network down")
                return hourly_payload

            mod.fetch_open_meteo = fake_fetch
            try:
                node.start()
                node.data_handler({})
                node.parameter_handler(
                    {
                        "latitude": "38.9399",
                        "longitude": "-119.9772",
                        "param_log_enabled": "true",
                        "param_log_file": log_path,
                    }
                )
                # Initial sync runs on parameter_handler after missing keys are seeded? No, wait:
                # missing_keys is True on partial dict so _maybe_initial_sync runs evaluate_snow_balance.
                with open(log_path, encoding="utf-8") as fh:
                    records = [json.loads(line) for line in fh]
                self.assertEqual(len(records), 1)
                self.assertEqual(records[0]["event"], "evaluation")
                self.assertEqual(records[0]["trigger"], "startup")
                self.assertEqual(records[0]["temperature"]["effective_f"], 26.0)

                # Full merged params update with changed cable_watts_per_ft writes a 'config' + 'evaluation' record
                updated_params = dict(node.params)
                updated_params["cable_watts_per_ft"] = "8.0"
                node.parameter_handler(updated_params)
                with open(log_path, encoding="utf-8") as fh:
                    records = [json.loads(line) for line in fh]
                self.assertEqual([r["event"] for r in records], ["evaluation", "config", "evaluation"])
                self.assertEqual(records[1]["config"]["cable_watts_per_ft"], 8.0)
                self.assertEqual(records[2]["trigger"], "config_change")

                # Fetch error writes an 'error' record
                fetch_should_fail["flag"] = True
                node.evaluate_snow_balance(force_report=False, trigger="long_poll")
                with open(log_path, encoding="utf-8") as fh:
                    records = [json.loads(line) for line in fh]
                self.assertEqual(records[-1]["event"], "error")
                self.assertEqual(records[-1]["stage"], "weather_fetch")
                self.assertIn("network down", records[-1]["message"])

                # Disabling param_log_enabled prevents further writes
                count_before = len(records)
                fetch_should_fail["flag"] = False
                disabled_params = dict(node.params)
                disabled_params["param_log_enabled"] = "false"
                node.parameter_handler(disabled_params)
                node.evaluate_snow_balance(force_report=False, trigger="long_poll")
                with open(log_path, encoding="utf-8") as fh:
                    records_after = [json.loads(line) for line in fh]
                self.assertEqual(len(records_after), count_before)
            finally:
                mod.fetch_open_meteo = orig_fetch


if __name__ == "__main__":
    unittest.main()
