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


if __name__ == "__main__":
    unittest.main()
