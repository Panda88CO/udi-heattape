#!/usr/bin/env python3
"""
Universal Devices PG3x Node Server for Roof Heat Tape Snow-Balance Control.
"""

import sys
import threading
import time
from typing import Optional, Tuple
from udi_interface import Custom, Interface, ISY, LOGGER, Node
from iox_sensor import (
    build_iox_status_path,
    parse_iox_node_spec,
    parse_iox_temperature_xml,
)
from snow_balance import (
    HeatTapeConfig,
    default_state,
    fetch_open_meteo,
    resolve_location,
    step_snow_balance,
)


class HeatTapeNode(Node):
    id = "HEATTAPE"

    drivers = [
        {"driver": "ST", "value": 0, "uom": 25},     # 0=Off, 1=On
        {"driver": "GV0", "value": 0.0, "uom": 105},  # Virtual Channel SWE (in)
        {"driver": "GV1", "value": 32.0, "uom": 17},  # Outdoor Temp (°F)
        {"driver": "GV2", "value": 0.0, "uom": 20},   # Est. Melt Time Left (hrs)
        {"driver": "GV3", "value": 0.0, "uom": 20},   # Drain Buffer Left (hrs)
        {"driver": "GV4", "value": 0.0, "uom": 105},  # Model Ground Snow Depth (in)
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        self.poly = polyglot
        self.custom_data = Custom(polyglot, "customdata")
        self._lock = threading.Lock()
        self.isy = None
        self.params = {}
        self.state = default_state()
        self._data_loaded = False
        self._params_loaded = False
        self._initial_sync_done = False

        self.poly.subscribe(self.poly.START, self.start, address)
        self.poly.subscribe(self.poly.CUSTOMPARAMS, self.parameter_handler)
        self.poly.subscribe(self.poly.CUSTOMDATA, self.data_handler)
        self.poly.subscribe(self.poly.POLL, self.poll)

    def start(self):
        self.poly.updateProfile()
        self.poly.setCustomParamsDoc(
            "Configure zipcode and city (or explicit latitude/longitude overrides), "
            "cable_watts_per_ft, channel_width_ft, thermal_efficiency, swe_trigger_in, "
            "temp_min_f, temp_max_f, drain_buffer_hours, natural_melt_factor, and "
            "optional temp_sensor_node (e.g., n005_outside.CLITEMP or ZW012_1.ST; "
            "requires enabling 'Allow Unrestricted ISY Access by Node Server' in "
            "PG3x Configuration)."
        )
        self._maybe_initial_sync()

    def _ensure_isy(self):
        with self._lock:
            if self.isy is None:
                self.isy = ISY(self.poly)
            return self.isy

    def _set_notice(self, key: str, message: str):
        notices = getattr(self.poly, "Notices", None)
        if notices is not None:
            notices[key] = message

    def _clear_notice(self, key: str):
        notices = getattr(self.poly, "Notices", None)
        if notices is not None and key in notices:
            notices.delete(key)

    def parameter_handler(self, params):
        with self._lock:
            self.params = params or {}
            self._params_loaded = True
            sensor_spec = str(self.params.get("temp_sensor_node") or "").strip()
        if sensor_spec:
            self._ensure_isy()
        else:
            self._clear_notice("isy_access")
        self._maybe_initial_sync()

    def data_handler(self, data):
        with self._lock:
            if data:
                self.custom_data.load(data)
                self.state.update(data)
            self._data_loaded = True
        self._maybe_initial_sync()

    def _save_state(self):
        self.custom_data.load(dict(self.state), save=True)

    def _maybe_initial_sync(self):
        with self._lock:
            if not (self._params_loaded and self._data_loaded) or self._initial_sync_done:
                return
            self._initial_sync_done = True
        self.evaluate_snow_balance(force_report=True)

    def poll(self, pollflag):
        if pollflag == "longPoll":
            self.evaluate_snow_balance(force_report=False)

    def _read_external_temperature(self, sensor_spec: str) -> Optional[float]:
        if not sensor_spec:
            return None

        try:
            node_addr, driver = parse_iox_node_spec(sensor_spec)
            path = build_iox_status_path(node_addr, driver)
        except ValueError as exc:
            LOGGER.warning(
                f"Invalid temp_sensor_node '{sensor_spec}': {exc}; falling back to Open-Meteo."
            )
            return None

        isy = self._ensure_isy()
        deadline = time.monotonic() + 3.0
        while not isy.valid and not isy.unauthorized and time.monotonic() < deadline:
            time.sleep(0.1)

        if isy.unauthorized:
            msg = (
                "temp_sensor_node requires 'Allow Unrestricted ISY Access by Node Server' "
                "in PG3x Configuration; falling back to Open-Meteo temperature."
            )
            LOGGER.warning(msg)
            self._set_notice("isy_access", msg)
            return None

        if not isy.valid:
            LOGGER.warning(
                "ISY connection info not yet available; falling back to Open-Meteo temperature."
            )
            return None

        self._clear_notice("isy_access")

        try:
            xml_text = isy.cmd(path)
            if not xml_text:
                LOGGER.warning(
                    f"Empty response from IoX for '{sensor_spec}'; falling back to Open-Meteo."
                )
                return None
            return parse_iox_temperature_xml(xml_text, driver=driver)
        except Exception as exc:
            LOGGER.warning(
                f"Failed to read IoX sensor '{sensor_spec}': {exc}; falling back to Open-Meteo."
            )
            return None

    def _resolve_coordinates(self, cfg: HeatTapeConfig) -> Optional[Tuple[float, float]]:
        if cfg.latitude is not None and cfg.longitude is not None:
            self._clear_notice("location")
            return (cfg.latitude, cfg.longitude)

        if cfg.zipcode or cfg.city:
            loc_key = f"{cfg.zipcode.lower()}|{cfg.city.lower()}"
            with self._lock:
                cached_key = self.state.get("resolved_location_key")
                cached_lat = self.state.get("resolved_latitude")
                cached_lon = self.state.get("resolved_longitude")
                if cached_key == loc_key and cached_lat is not None and cached_lon is not None:
                    self._clear_notice("location")
                    return (float(cached_lat), float(cached_lon))

            try:
                resolved = resolve_location(zipcode=cfg.zipcode, city=cfg.city)
            except Exception as exc:
                msg = (
                    f"Failed to resolve location (zipcode='{cfg.zipcode}', city='{cfg.city}'): "
                    f"{exc}. Check Configuration or enter latitude/longitude."
                )
                LOGGER.error(msg)
                self._set_notice("location", msg)
                return None

            with self._lock:
                self.state["resolved_location_key"] = loc_key
                self.state["resolved_latitude"] = resolved["latitude"]
                self.state["resolved_longitude"] = resolved["longitude"]
                self.state["resolved_label"] = resolved["label"]
                self._save_state()

            self._clear_notice("location")
            LOGGER.info(
                f"Resolved location '{resolved['label']}' -> "
                f"({resolved['latitude']}, {resolved['longitude']})"
            )
            return (resolved["latitude"], resolved["longitude"])

        msg = (
            "No location configured. Set zipcode and city (or latitude and longitude) "
            "in PG3x Configuration."
        )
        LOGGER.error(msg)
        self._set_notice("location", msg)
        return None

    def evaluate_snow_balance(self, force_report: bool = False):
        with self._lock:
            cfg = HeatTapeConfig.from_params(self.params)

        coords = self._resolve_coordinates(cfg)
        if coords is None:
            return

        try:
            weather = fetch_open_meteo(coords[0], coords[1])
        except Exception as exc:
            LOGGER.error(f"Open-Meteo fetch failed: {exc}")
            return

        external_temp_f = None
        if cfg.temp_sensor_node:
            external_temp_f = self._read_external_temperature(cfg.temp_sensor_node)

        with self._lock:
            prev_on = bool(self.state.get("tape_on", False))
            try:
                metrics = step_snow_balance(
                    self.state,
                    weather["hourly"],
                    cfg,
                    external_temp_f=external_temp_f,
                )
            except Exception as exc:
                LOGGER.error(f"Snow balance calculation error: {exc}")
                return

            self._save_state()

            desired_on = metrics["desired_on"]
            self.setDriver("ST", 1 if desired_on else 0)
            self.setDriver("GV0", metrics["channel_swe_in"])
            self.setDriver("GV1", metrics["current_temp_f"])
            self.setDriver("GV2", metrics["est_hours_left"])
            self.setDriver("GV3", metrics["drain_buffer_left"])
            self.setDriver("GV4", metrics["ground_depth_in"])

            if desired_on != prev_on or force_report:
                self.reportCmd("DON" if desired_on else "DOF")

        temp_src = f"IoX:{cfg.temp_sensor_node}" if external_temp_f is not None else "Open-Meteo"
        LOGGER.info(
            f"Temp={metrics['current_temp_f']}F ({temp_src}) | SWE={metrics['channel_swe_in']}in | "
            f"MeltLeft={metrics['est_hours_left']}h | Tape={'ON' if desired_on else 'OFF'}"
        )

    def cmd_query(self, command):
        self.evaluate_snow_balance(force_report=True)

    def cmd_seed_snow(self, command):
        val = float(command.get("value", 0.0))
        with self._lock:
            self.state["channel_swe_in"] = max(0.0, round(val, 4))
            self._save_state()
            self.setDriver("GV0", self.state["channel_swe_in"])
        self.evaluate_snow_balance(force_report=True)

    def cmd_reset_swe(self, command):
        with self._lock:
            self.state["channel_swe_in"] = 0.0
            self.state["drain_buffer_remaining_hrs"] = 0.0
            self._save_state()
            self.setDriver("GV0", 0.0)
            self.setDriver("GV3", 0.0)
        self.evaluate_snow_balance(force_report=True)

    commands = {
        "QUERY": cmd_query,
        "SEED_SNOW": cmd_seed_snow,
        "RESET_SWE": cmd_reset_swe,
    }


if __name__ == "__main__":
    try:
        polyglot = Interface([HeatTapeNode])
        polyglot.start({"version": "1.0.0", "requestId": True})
        node = HeatTapeNode(polyglot, "heattape", "heattape", "Roof Heat Tape Controller")
        polyglot.addNode(node)
        polyglot.ready()
        polyglot.runForever()
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
