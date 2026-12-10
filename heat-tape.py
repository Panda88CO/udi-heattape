#!/usr/bin/env python3
"""
Universal Devices PG3x Node Server for Roof Heat Tape Snow-Balance Control.
"""

import sys
import threading
from udi_interface import Custom, Interface, LOGGER, Node
from snow_balance import (
    HeatTapeConfig,
    default_state,
    fetch_open_meteo,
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
            "Configure latitude, longitude, cable_watts_per_ft, channel_width_ft, "
            "thermal_efficiency, swe_trigger_in, temp_min_f, temp_max_f, "
            "drain_buffer_hours, and natural_melt_factor."
        )
        self._maybe_initial_sync()

    def parameter_handler(self, params):
        with self._lock:
            self.params = params or {}
            self._params_loaded = True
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

    def evaluate_snow_balance(self, force_report: bool = False):
        with self._lock:
            cfg = HeatTapeConfig.from_params(self.params)

        try:
            weather = fetch_open_meteo(cfg.latitude, cfg.longitude)
        except Exception as exc:
            LOGGER.error(f"Open-Meteo fetch failed: {exc}")
            return

        with self._lock:
            prev_on = bool(self.state.get("tape_on", False))
            try:
                metrics = step_snow_balance(self.state, weather["hourly"], cfg)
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

        LOGGER.info(
            f"Temp={metrics['current_temp_f']}F | SWE={metrics['channel_swe_in']}in | "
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
