import importlib.util
import json
import os
import threading
import unittest
from dynamic_profile import (
    DEFAULT_DRIVERS,
    build_dynamic_profile,
    validate_dynamic_profile,
)


def _load_heat_tape_module():
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "heat-tape.py")
    spec = importlib.util.spec_from_file_location("heat_tape_dyn_mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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

    def addNode(self, node):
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
            [{"id": "", "editor": "HT_INCHES", "property": "GV0", "optional": False}],
        )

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


if __name__ == "__main__":
    unittest.main()
