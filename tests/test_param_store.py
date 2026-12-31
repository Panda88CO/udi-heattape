import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest

from param_store import (
    ENV_BACKUP_FILE,
    ParamStore,
    default_backup_path,
    is_default_or_empty_params,
    sanitize_saved_params,
    sanitize_slot_id,
)
from snow_balance import DEFAULT_CUSTOM_PARAMS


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

        spec = importlib.util.spec_from_file_location("heat_tape_param_store_mod", path)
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
    ISY = "ISY"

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


def _custom_sends(poly, key):
    return [
        entry["value"]
        for msg_type, payload in poly.sent
        if msg_type == "custom"
        for entry in payload.get("set", [])
        if entry.get("key") == key
    ]


class TestParamStore(unittest.TestCase):
    def test_helpers_slot_id_paths_and_sanitization(self):
        self.assertEqual(sanitize_slot_id("/var/polyglot/pg3/ns/0021b9012345_2"), "0021b9012345_2")
        self.assertEqual(sanitize_slot_id(""), "default")

        p1 = default_backup_path("/var/polyglot/pg3/ns/slot_2", home_dir="/home/poly")
        p2 = default_backup_path("/var/polyglot/pg3/ns/slot_3", home_dir="/home/poly")
        self.assertNotEqual(p1, p2)
        self.assertTrue(p1.endswith(os.path.join(".udi-heattape", "slot_2_params.json")))

        orig_env = os.environ.get(ENV_BACKUP_FILE)
        try:
            os.environ[ENV_BACKUP_FILE] = "/tmp/override_params.json"
            self.assertEqual(
                default_backup_path("/var/polyglot/pg3/ns/slot_2", home_dir="/home/poly"),
                os.path.normpath("/tmp/override_params.json"),
            )
        finally:
            if orig_env is None:
                os.environ.pop(ENV_BACKUP_FILE, None)
            else:
                os.environ[ENV_BACKUP_FILE] = orig_env

        self.assertIsNone(sanitize_saved_params(None))
        self.assertIsNone(sanitize_saved_params({}))
        self.assertIsNone(sanitize_saved_params({"   ": "val"}))
        self.assertEqual(
            sanitize_saved_params(
                {
                    "zipcode": 96150,
                    "city": None,
                    "  ": "drop",
                    "param_log_enabled": "true",
                    "param_log_file": "logs/parameters.jsonl",
                }
            ),
            {"zipcode": "96150", "city": ""},
        )

        self.assertTrue(is_default_or_empty_params(None))
        self.assertTrue(is_default_or_empty_params({}))
        self.assertTrue(is_default_or_empty_params(dict(DEFAULT_CUSTOM_PARAMS)))
        legacy_defaults = dict(DEFAULT_CUSTOM_PARAMS)
        legacy_defaults["param_log_enabled"] = "true"
        legacy_defaults["param_log_file"] = "logs/parameters.jsonl"
        self.assertTrue(is_default_or_empty_params(legacy_defaults))
        self.assertFalse(is_default_or_empty_params({"zipcode": "96150"}))
        self.assertFalse(is_default_or_empty_params({"custom_extra": "yes"}))
        self.assertTrue(is_default_or_empty_params({"custom_extra": "   "}))

    def test_param_store_save_load_atomic_and_errors(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_path = os.path.join(tmpdir, "nested", "slot_params.json")
            store = ParamStore(backup_path=backup_path)
            self.assertIsNone(store.load())

            saved_path = store.save({"zipcode": "96150", "cable_watts_per_ft": "8.0"})
            self.assertEqual(saved_path, os.path.normpath(backup_path))
            self.assertTrue(os.path.exists(backup_path))
            self.assertFalse(os.path.exists(f"{backup_path}.tmp"))
            self.assertEqual(
                store.load(),
                {"zipcode": "96150", "cable_watts_per_ft": "8.0"},
            )

            with open(backup_path, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            self.assertIsNone(store.load())

            with open(backup_path, "w", encoding="utf-8") as fh:
                json.dump(["not", "a", "dict"], fh)
            self.assertIsNone(store.load())

    def test_reinstall_restores_saved_params_without_loop(self):
        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_path = os.path.join(tmpdir, "backup.json")

            # Node 1: user configures params
            poly1 = _DummyPoly()
            node1 = mod.HeatTapeNode(poly1, "heattape", "heattape", "Roof Heat Tape Controller")
            node1.param_store = ParamStore(backup_path=backup_path)
            user_params = dict(DEFAULT_CUSTOM_PARAMS)
            user_params.update(
                {
                    "zipcode": "96150",
                    "city": "South Lake Tahoe, CA",
                    "cable_watts_per_ft": "8.0",
                    "temp_sensor_node": "n005_outside.CLITEMP",
                }
            )
            node1.parameter_handler(user_params)
            self.assertEqual(ParamStore(backup_path=backup_path).load(), user_params)

            # Node 2: simulated reinstall receiving empty params restores backup once
            poly2 = _DummyPoly()
            node2 = mod.HeatTapeNode(poly2, "heattape", "heattape", "Roof Heat Tape Controller")
            node2.param_store = ParamStore(backup_path=backup_path)
            node2.parameter_handler(None)
            self.assertEqual(node2.params, user_params)
            sent_params2 = _custom_sends(poly2, "customparams")
            self.assertEqual(len(sent_params2), 1)
            self.assertEqual(sent_params2[0], user_params)

            # Echoing restored params back must not trigger another save loop
            node2.parameter_handler(sent_params2[0])
            self.assertEqual(len(_custom_sends(poly2, "customparams")), 1)

            # Node 3: simulated reinstall receiving all-default dict also restores backup
            poly3 = _DummyPoly()
            node3 = mod.HeatTapeNode(poly3, "heattape", "heattape", "Roof Heat Tape Controller")
            node3.param_store = ParamStore(backup_path=backup_path)
            node3.parameter_handler(dict(DEFAULT_CUSTOM_PARAMS))
            self.assertEqual(node3.params, user_params)
            self.assertEqual(len(_custom_sends(poly3, "customparams")), 1)

    def test_restored_params_merge_with_new_default_keys(self):
        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_path = os.path.join(tmpdir, "backup.json")
            ParamStore(backup_path=backup_path).save({"zipcode": "80424", "city": "Breckenridge, CO"})

            poly = _DummyPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=backup_path)
            node.parameter_handler({})

            self.assertEqual(node.params["zipcode"], "80424")
            self.assertEqual(node.params["city"], "Breckenridge, CO")
            self.assertEqual(node.params["cable_watts_per_ft"], DEFAULT_CUSTOM_PARAMS["cable_watts_per_ft"])
            self.assertEqual(set(node.params.keys()), set(DEFAULT_CUSTOM_PARAMS.keys()))

    def test_reverse_callback_order_restores_from_customdata_and_preserves_state(self):
        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_path = os.path.join(tmpdir, "backup.json")

            # 1. parameter_handler before data_handler must NOT save customdata (preserves SWE)
            poly1 = _DummyPoly()
            node1 = mod.HeatTapeNode(poly1, "heattape", "heattape", "Roof Heat Tape Controller")
            node1.param_store = ParamStore(backup_path=backup_path)
            configured = dict(DEFAULT_CUSTOM_PARAMS)
            configured["zipcode"] = "96150"
            node1.parameter_handler(configured)
            self.assertEqual(_custom_sends(poly1, "customdata"), [])

            # 2. Reverse order: empty parameter_handler arrives first, then data_handler has backup
            poly2 = _DummyPoly()
            node2 = mod.HeatTapeNode(poly2, "heattape", "heattape", "Roof Heat Tape Controller")
            node2.param_store = ParamStore(backup_path=os.path.join(tmpdir, "empty_disk.json"))
            node2.parameter_handler({})
            saved_in_data = dict(DEFAULT_CUSTOM_PARAMS)
            saved_in_data.update({"zipcode": "96150", "city": "South Lake Tahoe, CA"})
            node2.data_handler({"channel_swe_in": 0.25, "saved_custom_params": saved_in_data})

            self.assertEqual(node2.state["channel_swe_in"], 0.25)
            self.assertEqual(node2.params, saved_in_data)
            self.assertEqual(_custom_sends(poly2, "customparams")[-1], saved_in_data)
            self.assertEqual(node2.param_store.load(), saved_in_data)

    def test_intentional_clear_updates_backup_and_does_not_resurrect(self):
        mod = _load_heat_tape_module()
        with tempfile.TemporaryDirectory() as tmpdir:
            backup_path = os.path.join(tmpdir, "backup.json")
            poly = _DummyPoly()
            node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
            node.param_store = ParamStore(backup_path=backup_path)
            node.data_handler({})

            initial = dict(DEFAULT_CUSTOM_PARAMS)
            initial["temp_sensor_node"] = "n005_outside.CLITEMP"
            node.parameter_handler(initial)
            self.assertEqual(ParamStore(backup_path=backup_path).load()["temp_sensor_node"], "n005_outside.CLITEMP")

            cleared = dict(initial)
            cleared["temp_sensor_node"] = ""
            node.parameter_handler(cleared)
            self.assertEqual(ParamStore(backup_path=backup_path).load()["temp_sensor_node"], "")
            self.assertEqual(node.state["saved_custom_params"]["temp_sensor_node"], "")

            # Fresh node after clearing back to defaults must not resurrect old temp_sensor_node
            poly2 = _DummyPoly()
            node2 = mod.HeatTapeNode(poly2, "heattape", "heattape", "Roof Heat Tape Controller")
            node2.param_store = ParamStore(backup_path=backup_path)
            node2.parameter_handler(None)
            self.assertEqual(node2.params["temp_sensor_node"], "")


if __name__ == "__main__":
    unittest.main()
