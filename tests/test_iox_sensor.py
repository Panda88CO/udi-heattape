import importlib.util
import os
import sys
import types
import unittest
from iox_sensor import (
    build_iox_status_path,
    parse_iox_node_spec,
    parse_iox_power_xml,
    parse_iox_temperature_xml,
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

        spec = importlib.util.spec_from_file_location("heat_tape_mod", path)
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


class _DummyISY:
    def __init__(self, valid=True, unauthorized=False, response=""):
        self.valid = valid
        self.unauthorized = unauthorized
        self.response = response
        self.requested_paths = []

    def cmd(self, path):
        self.requested_paths.append(path)
        return self.response


class TestIoxSensor(unittest.TestCase):
    def test_parse_iox_node_spec_formats(self):
        self.assertEqual(parse_iox_node_spec("n005_outside.CLITEMP"), ("n005_outside", "CLITEMP"))
        self.assertEqual(parse_iox_node_spec("ZW012_1:ST"), ("ZW012_1", "ST"))
        self.assertEqual(parse_iox_node_spec("n005_outside/clitemp"), ("n005_outside", "CLITEMP"))
        self.assertEqual(parse_iox_node_spec("1A 2B 3C 1.CLITEMP"), ("1A 2B 3C 1", "CLITEMP"))
        self.assertEqual(
            parse_iox_node_spec("${sys.node.n005_outside.CLITEMP}"),
            ("n005_outside", "CLITEMP"),
        )
        self.assertEqual(
            parse_iox_node_spec("n018_8b4c01000de723.ST}"),
            ("n018_8b4c01000de723", "ST"),
        )
        self.assertEqual(
            parse_iox_node_spec("/rest/status/1A 2B 3C 1/CLITEMP"),
            ("1A 2B 3C 1", "CLITEMP"),
        )
        self.assertEqual(parse_iox_node_spec("n005_outside"), ("n005_outside", None))
        self.assertEqual(parse_iox_node_spec("   "), ("", None))

    def test_build_iox_status_path_encodes_spaces(self):
        self.assertEqual(
            build_iox_status_path("1A 2B 3C 1", "CLITEMP"),
            "/rest/status/1A%202B%203C%201/CLITEMP",
        )
        self.assertEqual(build_iox_status_path("n005_outside"), "/rest/status/n005_outside")
        with self.assertRaises(ValueError):
            build_iox_status_path("")

    def test_parse_fahrenheit_formatted_and_unscaled_prec(self):
        xml_formatted = (
            '<nodeInfo><node><property id="CLITEMP" value="285" '
            'formatted="28.5°F" uom="17" prec="1"/></node></nodeInfo>'
        )
        self.assertEqual(parse_iox_temperature_xml(xml_formatted, driver="CLITEMP"), 28.5)

        xml_unscaled = '<property id="CLITEMP" value="285" uom="17" prec="1"/>'
        self.assertEqual(parse_iox_temperature_xml(xml_unscaled, driver="CLITEMP"), 28.5)

    def test_parse_celsius_and_kelvin_conversion(self):
        xml_c = '<property id="CLITEMP" value="0" formatted="0.0 C" uom="4" prec="1"/>'
        self.assertEqual(parse_iox_temperature_xml(xml_c, driver="CLITEMP"), 32.0)

        xml_c_neg = '<property id="ST" value="-100" uom="4" prec="1"/>'
        self.assertEqual(parse_iox_temperature_xml(xml_c_neg, driver="ST"), 14.0)

        xml_k = '<property id="CLITEMP" value="27315" uom="26" prec="2"/>'
        self.assertEqual(parse_iox_temperature_xml(xml_k, driver="CLITEMP"), 32.0)

    def test_parse_insteon_uom_101(self):
        xml_formatted = '<property id="CLITEMP" value="57" formatted="28.5°" uom="101"/>'
        self.assertEqual(parse_iox_temperature_xml(xml_formatted, driver="CLITEMP"), 28.5)

        xml_raw = '<property id="CLITEMP" value="57" uom="101"/>'
        self.assertEqual(parse_iox_temperature_xml(xml_raw, driver="CLITEMP"), 28.5)

    def test_auto_select_prefers_clitemp_over_non_numeric_st(self):
        xml_multi = (
            "<nodeInfo><node>"
            '<property id="ST" value="1" formatted="Online" uom="25"/>'
            '<property id="CLITEMP" value="264" formatted="26.4 F" uom="17" prec="1"/>'
            "</node></nodeInfo>"
        )
        self.assertEqual(parse_iox_temperature_xml(xml_multi), 26.4)

        xml_st_temp = (
            "<nodeInfo><node>"
            '<property id="ST" value="312" formatted="31.2°F" uom="17" prec="1"/>'
            "</node></nodeInfo>"
        )
        self.assertEqual(parse_iox_temperature_xml(xml_st_temp), 31.2)

    def test_error_cases(self):
        with self.assertRaises(ValueError):
            parse_iox_temperature_xml("")
        with self.assertRaises(ValueError):
            parse_iox_temperature_xml("<broken")
        with self.assertRaises(ValueError):
            parse_iox_temperature_xml(
                '<property id="ST" value="1" formatted="Online" uom="25"/>',
                driver="ST",
            )
        with self.assertRaises(ValueError):
            parse_iox_temperature_xml(
                '<property id="ST" value="30" formatted="30 F" uom="17"/>',
                driver="CLITEMP",
            )

    def test_heat_tape_node_read_external_temperature(self):
        mod = _load_heat_tape_module()
        poly = _DummyPoly()
        node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")

        node.isy = _DummyISY(
            valid=True,
            response='<property id="CLITEMP" value="-50" formatted="-5.0 C" uom="4" prec="1"/>',
        )
        temp_f = node._read_external_temperature("n005_outside.CLITEMP")
        self.assertEqual(temp_f, 23.0)
        self.assertEqual(node.isy.requested_paths, ["/rest/status/n005_outside/CLITEMP"])
        self.assertNotIn("isy_access", poly.Notices)

        node.isy = _DummyISY(valid=False, unauthorized=True)
        self.assertIsNone(node._read_external_temperature("n005_outside.CLITEMP"))
        self.assertIn("isy_access", poly.Notices)

        node.isy = _DummyISY(valid=True, response="<not-xml")
        self.assertIsNone(node._read_external_temperature("n005_outside.CLITEMP"))
        self.assertNotIn("isy_access", poly.Notices)

    def test_heat_tape_node_resolve_coordinates_and_caching(self):
        mod = _load_heat_tape_module()
        poly = _DummyPoly()
        node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")
        from snow_balance import HeatTapeConfig

        resolve_calls = []

        def fake_resolve(zipcode="", city=""):
            resolve_calls.append((zipcode, city))
            if zipcode == "80424":
                return {
                    "latitude": 39.4817,
                    "longitude": -106.0384,
                    "label": "Breckenridge, Colorado, US",
                }
            return {
                "latitude": 38.9399,
                "longitude": -119.9772,
                "label": "South Lake Tahoe, California, US",
            }

        orig_resolve = mod.resolve_location
        mod.resolve_location = fake_resolve
        try:
            # Explicit lat/lon bypasses resolve_location
            cfg_explicit = HeatTapeConfig.from_params(
                {"zipcode": "96150", "latitude": "40.0", "longitude": "-120.0"}
            )
            self.assertEqual(node._resolve_coordinates(cfg_explicit), (40.0, -120.0))
            self.assertEqual(resolve_calls, [])

            # First zipcode/city call resolves and caches
            cfg_zip = HeatTapeConfig.from_params({"zipcode": "96150", "city": "South Lake Tahoe, CA"})
            self.assertEqual(node._resolve_coordinates(cfg_zip), (38.9399, -119.9772))
            self.assertEqual(len(resolve_calls), 1)

            # Second call with same zipcode/city uses cache
            self.assertEqual(node._resolve_coordinates(cfg_zip), (38.9399, -119.9772))
            self.assertEqual(len(resolve_calls), 1)

            # Changing zipcode triggers new lookup
            cfg_new = HeatTapeConfig.from_params({"zipcode": "80424", "city": "Breckenridge, CO"})
            self.assertEqual(node._resolve_coordinates(cfg_new), (39.4817, -106.0384))
            self.assertEqual(len(resolve_calls), 2)

            # Missing all location parameters sets notice and returns None
            cfg_empty = HeatTapeConfig.from_params({})
            self.assertIsNone(node._resolve_coordinates(cfg_empty))
            self.assertIn("location", poly.Notices)
        finally:
            mod.resolve_location = orig_resolve

    def test_parse_iox_power_xml_formats(self):
        xml_watts = '<property id="CPW" value="6425" formatted="642.5 W" uom="73" prec="1"/>'
        self.assertEqual(parse_iox_power_xml(xml_watts, driver="CPW"), 642.5)

        xml_kw = '<property id="CPW" value="125" formatted="1.25 kW" uom="30" prec="2"/>'
        self.assertEqual(parse_iox_power_xml(xml_kw, driver="CPW"), 1250.0)

        xml_kw_raw = '<property id="ST" value="15" uom="30" prec="1"/>'
        self.assertEqual(parse_iox_power_xml(xml_kw_raw, driver="ST"), 1500.0)

        xml_multi = (
            "<nodeInfo><node>"
            '<property id="ST" value="100" formatted="On" uom="78"/>'
            '<property id="CPW" value="480" formatted="480 W" uom="73"/>'
            "</node></nodeInfo>"
        )
        self.assertEqual(parse_iox_power_xml(xml_multi), 480.0)

        xml_st_watts = '<property id="ST" value="520" formatted="520 W" uom="73"/>'
        self.assertEqual(parse_iox_power_xml(xml_st_watts), 520.0)

        xml_neg = '<property id="CPW" value="-5" uom="73"/>'
        self.assertEqual(parse_iox_power_xml(xml_neg, driver="CPW"), 0.0)

        with self.assertRaises(ValueError):
            parse_iox_power_xml(
                '<property id="ST" value="100" formatted="On" uom="78"/>'
            )

    def test_heat_tape_node_read_external_power(self):
        mod = _load_heat_tape_module()
        poly = _DummyPoly()
        node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")

        node.isy = _DummyISY(
            valid=True,
            response='<property id="CPW" value="75" formatted="0.75 kW" uom="30" prec="2"/>',
        )
        watts = node._read_external_power("ZW015_1.CPW")
        self.assertEqual(watts, 750.0)
        self.assertEqual(node.isy.requested_paths, ["/rest/status/ZW015_1/CPW"])
        self.assertNotIn("isy_access", poly.Notices)

        node.isy = _DummyISY(valid=False, unauthorized=True)
        self.assertIsNone(node._read_external_power("ZW015_1.CPW"))
        self.assertIn("isy_access", poly.Notices)

        node.isy = _DummyISY(valid=True, response="<broken-xml")
        self.assertIsNone(node._read_external_power("ZW015_1.CPW"))
        self.assertNotIn("isy_access", poly.Notices)

    def test_heat_tape_node_fallback_to_bare_node_when_driver_missing(self):
        mod = _load_heat_tape_module()
        poly = _DummyPoly()
        node = mod.HeatTapeNode(poly, "heattape", "heattape", "Roof Heat Tape Controller")

        class _RoutingISY:
            def __init__(self, responses):
                self.valid = True
                self.unauthorized = False
                self.requested_paths = []
                self._responses = responses

            def cmd(self, path):
                self.requested_paths.append(path)
                return self._responses.get(path, "")

        # Power: explicit .CPW returns 404 XML with no <property>, bare node returns VUE kW on ST
        node.isy = _RoutingISY(
            {
                "/rest/status/n016_413964_1/CPW": (
                    '<RestResponse succeeded="false"><status>404</status></RestResponse>'
                ),
                "/rest/status/n016_413964_1": (
                    '<properties>'
                    '<property id="ST" value="1020" formatted="1.02 kW" uom="30" prec="3"/>'
                    '</properties>'
                ),
            }
        )
        self.assertEqual(node._read_external_power("n016_413964_1.CPW"), 1020.0)
        self.assertEqual(
            node.isy.requested_paths,
            ["/rest/status/n016_413964_1/CPW", "/rest/status/n016_413964_1"],
        )

        # Temperature: explicit .CLITEMP returns 404 XML with no <property>, bare node returns F on ST
        node.isy = _RoutingISY(
            {
                "/rest/status/n012_sensor/CLITEMP": (
                    '<RestResponse succeeded="false"><status>404</status></RestResponse>'
                ),
                "/rest/status/n012_sensor": (
                    '<properties>'
                    '<property id="ST" value="324" formatted="32.4 F" uom="17" prec="1"/>'
                    '</properties>'
                ),
            }
        )
        self.assertEqual(node._read_external_temperature("n012_sensor.CLITEMP"), 32.4)
        self.assertEqual(
            node.isy.requested_paths,
            ["/rest/status/n012_sensor/CLITEMP", "/rest/status/n012_sensor"],
        )


if __name__ == "__main__":
    unittest.main()
