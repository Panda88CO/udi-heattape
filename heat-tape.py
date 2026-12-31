#!/usr/bin/env python3
"""
Universal Devices PG3x Node Server for Roof Heat Tape Snow-Balance Control.
"""

import os
import sys
import threading
import time
from typing import Optional, Tuple
from udi_interface import Custom, Interface, ISY, LOGGER, Node
from dynamic_profile import DEFAULT_DRIVERS, build_dynamic_profile
from iox_sensor import (
    build_iox_status_path,
    parse_iox_node_spec,
    parse_iox_power_xml,
    parse_iox_temperature_xml,
)
from param_logger import (
    ParameterLogger,
    build_config_record,
    build_error_record,
    build_evaluation_record,
    config_to_dict,
)
from param_store import (
    ParamStore,
    is_default_or_empty_params,
    sanitize_saved_params,
)
from snow_balance import (
    DEFAULT_CUSTOM_PARAMS,
    DEPRECATED_CUSTOM_PARAMS,
    POWER_STATUS_FAULT_NO_LOAD,
    POWER_STATUS_LABELS,
    HeatTapeConfig,
    classify_power_status,
    default_state,
    fetch_open_meteo,
    resolve_location,
    step_snow_balance,
)


class HeatTapeNode(Node):
    id = "HEATTAPE"
    _st_publish_delay_sec = 1.0

    drivers = [
        {"driver": "ST", "value": 0, "uom": 25, "name": "Heat Tape Demand"},
        {"driver": "GV0", "value": 0.0, "uom": 105, "name": "Channel SWE"},
        {"driver": "GV1", "value": 32.0, "uom": 17, "name": "Outdoor Temperature"},
        {"driver": "GV2", "value": 0.0, "uom": 20, "name": "Est. Melt Time Left"},
        {"driver": "GV3", "value": 0.0, "uom": 20, "name": "Drain Buffer Left"},
        {"driver": "GV4", "value": 0.0, "uom": 105, "name": "Ground Snow Depth"},
        {"driver": "GV5", "value": 0, "uom": 25, "name": "Power Enable"},
        {"driver": "GV6", "value": 0.0, "uom": 73, "name": "Measured Power"},
        {"driver": "GV7", "value": 0, "uom": 25, "name": "Power Status"},
    ]

    def __init__(self, polyglot, primary, address, name):
        super().__init__(polyglot, primary, address, name)
        default_names = {d["driver"]: d["name"] for d in DEFAULT_DRIVERS}
        for drv in self.drivers:
            if not str(drv.get("name") or "").strip() and drv.get("driver") in default_names:
                drv["name"] = default_names[drv["driver"]]
        self.poly = polyglot
        self.custom_params = Custom(polyglot, "customparams")
        self.custom_data = Custom(polyglot, "customdata")
        self._lock = threading.Lock()
        self._eval_lock = threading.Lock()
        self.isy = None
        self.params = {}
        self.state = default_state()
        self._started = False
        self._profile_loaded = False
        self._profile_temp_unit = None
        self._config_done = False
        self._node_added = False
        self._data_loaded = False
        self._params_loaded = False
        self._initial_sync_done = False
        self._initial_sync_thread: Optional[threading.Thread] = None
        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        self.param_logger = ParameterLogger(base_dir=plugin_dir)
        self.param_store = ParamStore(plugin_dir=plugin_dir)
        self._last_logged_config = None
        self._power_refresh_timer: Optional[threading.Timer] = None

        self.poly.subscribe(self.poly.START, self.start, address)
        self.poly.subscribe(self.poly.ADDNODEDONE, self.handle_addnode_done)
        self.poly.subscribe(self.poly.CONFIGDONE, self.config_done_handler)
        self.poly.subscribe(self.poly.CUSTOMPARAMS, self.parameter_handler)
        self.poly.subscribe(self.poly.CUSTOMDATA, self.data_handler)
        self.poly.subscribe(self.poly.POLL, self.poll)

    def _maybe_load_profile(self, reason: str = ""):
        with self._lock:
            temp_unit = HeatTapeConfig.from_params(self.params).temp_unit
            if self._profile_loaded and self._profile_temp_unit == temp_unit:
                return
            self._profile_loaded = True
            self._profile_temp_unit = temp_unit

        try:
            profile = build_dynamic_profile(
                type(self).drivers or DEFAULT_DRIVERS,
                temp_unit=temp_unit,
            )
            resp = self.poly.updateJsonProfile(profile, {"waitResponse": True})
            if isinstance(resp, dict) and (resp.get("error") or resp.get("success") is False):
                raise RuntimeError(resp.get("message", "Unknown profile error"))
            self._clear_notice("profile")
            LOGGER.info("Dynamic JSON profile updated (%s).", reason)
        except Exception as exc:
            with self._lock:
                self._profile_loaded = False
                self._profile_temp_unit = None
            msg = f"Dynamic JSON profile update failed (requires PG3x 3.4.5+ / IoX 6.0.6+): {exc}"
            LOGGER.error(msg)
            self._set_notice("profile", msg)

    def start(self):
        LOGGER.info("HeatTapeNode start received")
        self._maybe_load_profile("START")
        with self._lock:
            self._started = True
        self._maybe_initial_sync()

    def handle_addnode_done(self, node):
        node_addr = getattr(node, "address", None)
        if node_addr is None and isinstance(node, dict):
            node_addr = node.get("address")
        if node_addr == self.address:
            LOGGER.info("ADDNODEDONE received for controller node")
            with self._lock:
                self._node_added = True
            self._maybe_load_profile("ADDNODEDONE")
            self._maybe_initial_sync()

    def config_done_handler(self):
        LOGGER.info("CONFIGDONE received")
        with self._lock:
            self._config_done = True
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

    def _get_driver_value(self, driver: str):
        getter = getattr(self, "getDriver", None)
        if callable(getter):
            return getter(driver)
        for drv in getattr(self, "drivers", []):
            if drv.get("driver") == driver:
                return drv.get("value")
        return None

    def _publish_driver(
        self,
        driver: str,
        value,
        *,
        force: bool = False,
        uom: Optional[int] = None,
    ) -> bool:
        kwargs = {}
        if force:
            kwargs["force"] = True
        if uom is not None:
            kwargs["uom"] = uom
        try:
            changed = self.setDriver(driver, value, **kwargs)
        except TypeError:
            if uom is not None:
                changed = self.setDriver(driver, value, uom=uom)
            else:
                changed = self.setDriver(driver, value)
        return bool(changed) or force

    def _cancel_power_refresh(self) -> None:
        with self._lock:
            timer = self._power_refresh_timer
            self._power_refresh_timer = None
        if timer is not None:
            timer.cancel()

    def _schedule_power_refresh(self, delay_sec: float) -> None:
        with self._lock:
            old_timer = self._power_refresh_timer
            self._power_refresh_timer = None
        if old_timer is not None:
            old_timer.cancel()
        if delay_sec <= 0:
            return
        timer = threading.Timer(delay_sec, self._refresh_power_status)
        timer.daemon = True
        with self._lock:
            self._power_refresh_timer = timer
        timer.start()

    def _refresh_power_status(self) -> None:
        with self._lock:
            self._power_refresh_timer = None
            cfg = HeatTapeConfig.from_params(self.params)
        if not cfg.power_sensor_node:
            return
        measured_power_w = self._read_external_power(cfg.power_sensor_node)
        if measured_power_w is None:
            LOGGER.warning(
                f"Delayed power refresh failed for '{cfg.power_sensor_node}'; "
                "leaving existing power drivers unchanged."
            )
            return
        with self._lock:
            desired_on = bool(self.state.get("tape_on", False))
            power_w = round(measured_power_w, 1)
            power_status = classify_power_status(
                measured_power_w,
                desired_on,
                cfg.power_on_threshold_w,
                expect_load_now=True,
            )
            self._publish_driver("GV6", power_w, force=True)
            self._publish_driver("GV7", power_status, force=True)
        if power_status == POWER_STATUS_FAULT_NO_LOAD:
            self._set_notice(
                "power_fault",
                "Heat tape demand is ON but measured power is below threshold; "
                "check GFCI breaker or outlet.",
            )
        else:
            self._clear_notice("power_fault")
        status_label = POWER_STATUS_LABELS.get(power_status, str(power_status))
        LOGGER.info(
            f"Delayed power refresh: Power={power_w}W ({status_label})"
        )

    def _write_param_log(self, cfg: HeatTapeConfig, record: dict):
        if not cfg.param_log_enabled:
            return
        try:
            self.param_logger.write_record(
                record,
                log_file=cfg.param_log_file,
                enabled=cfg.param_log_enabled,
            )
        except Exception as exc:
            LOGGER.warning(
                f"Failed to write parameter log '{cfg.param_log_file}': {exc}"
            )

    def _save_params_backup(self, params: dict) -> None:
        try:
            self.param_store.save(params)
        except Exception as exc:
            LOGGER.warning(
                f"Failed to save customParams backup '{self.param_store.backup_path}': {exc}"
            )

    def _load_saved_params_backup(self) -> Tuple[Optional[dict], Optional[str]]:
        with self._lock:
            saved = sanitize_saved_params(self.state.get("saved_custom_params"))
        if saved and not is_default_or_empty_params(saved):
            return saved, "customdata"
        saved = self.param_store.load()
        if saved and not is_default_or_empty_params(saved):
            return saved, self.param_store.backup_path
        return None, None

    def parameter_handler(self, params):
        incoming = dict(params) if isinstance(params, dict) else {}
        with self._lock:
            is_initial = not self._params_loaded

        restored = False
        restore_source = None
        if is_initial and is_default_or_empty_params(incoming):
            saved_backup, restore_source = self._load_saved_params_backup()
            if saved_backup:
                merged = dict(DEFAULT_CUSTOM_PARAMS)
                merged.update(saved_backup)
                restored = True
            else:
                merged = dict(DEFAULT_CUSTOM_PARAMS)
                merged.update(incoming)
        else:
            merged = dict(DEFAULT_CUSTOM_PARAMS)
            merged.update(incoming)

        removed_keys = [k for k in DEPRECATED_CUSTOM_PARAMS if k in incoming]
        for k in DEPRECATED_CUSTOM_PARAMS:
            merged.pop(k, None)

        missing_keys = [k for k in DEFAULT_CUSTOM_PARAMS if k not in incoming]
        needs_pg3_save = (
            bool(missing_keys)
            or bool(removed_keys)
            or (restored and merged != incoming)
        )

        should_log_config = False
        should_save_state = False
        cfg = None
        with self._lock:
            self.custom_params.load(merged, save=needs_pg3_save)
            self.params = merged
            self._params_loaded = True
            already_synced = self._initial_sync_done
            data_loaded = self._data_loaded
            should_persist_backup = (not is_default_or_empty_params(merged)) or (not is_initial)
            if should_persist_backup and data_loaded:
                if self.state.get("saved_custom_params") != merged:
                    self.state["saved_custom_params"] = dict(merged)
                    should_save_state = True
            temp_spec = str(self.params.get("temp_sensor_node") or "").strip()
            power_spec = str(self.params.get("power_sensor_node") or "").strip()
            new_temp_unit = HeatTapeConfig.from_params(merged).temp_unit
            needs_profile_refresh = (
                self._profile_loaded and self._profile_temp_unit != new_temp_unit
            )
            if already_synced and not needs_pg3_save:
                cfg = HeatTapeConfig.from_params(merged)
                cfg_dict = config_to_dict(cfg)
                if cfg_dict != self._last_logged_config:
                    self._last_logged_config = cfg_dict
                    should_log_config = True
            if should_save_state:
                self._save_state()

        if restored:
            LOGGER.info(f"Restored saved customParams from {restore_source}")
        elif missing_keys:
            LOGGER.info(f"Seeding default customParams keys: {', '.join(missing_keys)}")
        if removed_keys:
            LOGGER.info(f"Removing deprecated customParams keys: {', '.join(removed_keys)}")

        if should_persist_backup:
            self._save_params_backup(merged)

        if needs_profile_refresh:
            self._maybe_load_profile("CUSTOMPARAMS")

        if temp_spec or power_spec:
            self._ensure_isy()
        else:
            self._clear_notice("isy_access")
        if already_synced and not needs_pg3_save:
            if should_log_config and cfg is not None:
                self._write_param_log(
                    cfg, build_config_record(cfg, trigger="config_change")
                )
            self._run_evaluate_async(
                force_report=True,
                trigger="config_change",
                name="HeatTapeConfigSync",
            )
        else:
            self._maybe_initial_sync()

    def data_handler(self, data):
        restored_from_data = None
        needs_profile_refresh = False
        temp_spec = ""
        power_spec = ""
        with self._lock:
            if data:
                self.custom_data.load(data)
                self.state.update(data)
            self._data_loaded = True
            saved_from_data = sanitize_saved_params(self.state.get("saved_custom_params"))
            if (
                saved_from_data
                and not is_default_or_empty_params(saved_from_data)
                and self._params_loaded
                and is_default_or_empty_params(self.params)
            ):
                restored_merged = dict(DEFAULT_CUSTOM_PARAMS)
                restored_merged.update(saved_from_data)
                for k in DEPRECATED_CUSTOM_PARAMS:
                    restored_merged.pop(k, None)
                self.custom_params.load(restored_merged, save=True)
                self.params = restored_merged
                temp_spec = str(restored_merged.get("temp_sensor_node") or "").strip()
                power_spec = str(restored_merged.get("power_sensor_node") or "").strip()
                new_temp_unit = HeatTapeConfig.from_params(restored_merged).temp_unit
                needs_profile_refresh = (
                    self._profile_loaded and self._profile_temp_unit != new_temp_unit
                )
                restored_from_data = restored_merged

        if restored_from_data:
            LOGGER.info("Restored saved customParams from customdata")
            self._save_params_backup(restored_from_data)
            if needs_profile_refresh:
                self._maybe_load_profile("CUSTOMDATA")
            if temp_spec or power_spec:
                self._ensure_isy()
            else:
                self._clear_notice("isy_access")
        self._maybe_initial_sync()

    def _save_state(self):
        self.custom_data.load(dict(self.state), save=True)

    def _run_evaluate_async(
        self,
        *,
        force_report: bool,
        trigger: str,
        name: str,
    ) -> threading.Thread:
        thread = threading.Thread(
            target=self.evaluate_snow_balance,
            kwargs={"force_report": force_report, "trigger": trigger},
            name=name,
            daemon=True,
        )
        thread.start()
        return thread

    def _maybe_initial_sync(self):
        with self._lock:
            ready_for_sync = self._started and (
                (self._params_loaded and self._data_loaded) or self._config_done
            )
            if not ready_for_sync or self._initial_sync_done:
                return
            self._initial_sync_done = True
            thread = threading.Thread(
                target=self.evaluate_snow_balance,
                kwargs={"force_report": True, "trigger": "startup"},
                name="HeatTapeInitialSync",
                daemon=True,
            )
            self._initial_sync_thread = thread
        thread.start()

    def poll(self, pollflag):
        if pollflag == "longPoll":
            self.evaluate_snow_balance(force_report=False, trigger="long_poll")

    def _fetch_iox_status_xml(
        self, sensor_spec: str, param_name: str
    ) -> Optional[Tuple[str, Optional[str]]]:
        if not sensor_spec:
            return None

        try:
            node_addr, driver = parse_iox_node_spec(sensor_spec)
            path = build_iox_status_path(node_addr, driver)
        except ValueError as exc:
            LOGGER.warning(
                f"Invalid {param_name} '{sensor_spec}': {exc}; skipping IoX read."
            )
            return None

        isy = self._ensure_isy()
        deadline = time.monotonic() + 5.0
        while not isy.valid and not isy.unauthorized and time.monotonic() < deadline:
            time.sleep(0.1)

        if isy.unauthorized:
            msg = (
                f"{param_name} requires 'Allow Unrestricted ISY Access by Node Server' "
                "in PG3x Configuration."
            )
            LOGGER.warning(msg)
            self._set_notice("isy_access", msg)
            return None

        if not isy.valid:
            LOGGER.warning(
                f"ISY connection info not yet available; skipping {param_name} read."
            )
            return None

        self._clear_notice("isy_access")

        try:
            xml_text = isy.cmd(path)
            if not xml_text:
                LOGGER.warning(f"Empty response from IoX for '{sensor_spec}'.")
                return None
            return xml_text, driver
        except Exception as exc:
            LOGGER.warning(f"Failed to fetch IoX status '{sensor_spec}': {exc}.")
            return None

    def _read_iox_sensor_value(
        self,
        sensor_spec: str,
        param_name: str,
        kind: str,
        parser,
        fallback_desc: str,
    ) -> Optional[float]:
        fetched = self._fetch_iox_status_xml(sensor_spec, param_name)
        node_addr, explicit_driver = parse_iox_node_spec(sensor_spec)
        primary_exc = None
        if fetched is not None:
            xml_text, driver = fetched
            try:
                return parser(xml_text, driver=driver)
            except Exception as exc:
                primary_exc = exc

        if (
            explicit_driver
            and node_addr
            and self.isy is not None
            and self.isy.valid
            and not self.isy.unauthorized
        ):
            fallback_fetched = self._fetch_iox_status_xml(node_addr, param_name)
            if fallback_fetched is not None:
                try:
                    val = parser(fallback_fetched[0], driver=None)
                    LOGGER.info(
                        f"IoX {param_name} '{sensor_spec}' driver '{explicit_driver}' "
                        f"not found; auto-selected from bare node '{node_addr}'."
                    )
                    return val
                except Exception:
                    pass

        if primary_exc is not None:
            LOGGER.warning(
                f"Failed to parse IoX {kind} sensor '{sensor_spec}': {primary_exc}; "
                f"{fallback_desc}"
            )
        return None

    def _read_external_temperature(self, sensor_spec: str) -> Optional[float]:
        return self._read_iox_sensor_value(
            sensor_spec,
            "temp_sensor_node",
            "temperature",
            parse_iox_temperature_xml,
            "falling back to Open-Meteo.",
        )

    def _read_external_power(self, sensor_spec: str) -> Optional[float]:
        return self._read_iox_sensor_value(
            sensor_spec,
            "power_sensor_node",
            "power",
            parse_iox_power_xml,
            "continuing without live power feedback.",
        )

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

    def evaluate_snow_balance(self, force_report: bool = False, trigger: str = "poll"):
        with self._eval_lock:
            return self._evaluate_snow_balance_locked(
                force_report=force_report, trigger=trigger
            )

    def _evaluate_snow_balance_locked(
        self, force_report: bool = False, trigger: str = "poll"
    ):
        with self._lock:
            cfg = HeatTapeConfig.from_params(self.params)

        coords = self._resolve_coordinates(cfg)
        if coords is None:
            self._write_param_log(
                cfg,
                build_error_record(
                    stage="location",
                    message="No location configured or location resolution failed.",
                    trigger=trigger,
                    cfg=cfg,
                ),
            )
            return

        try:
            weather = fetch_open_meteo(coords[0], coords[1])
        except Exception as exc:
            LOGGER.error(f"Open-Meteo fetch failed: {exc}")
            self._write_param_log(
                cfg,
                build_error_record(
                    stage="weather_fetch",
                    message=str(exc),
                    trigger=trigger,
                    cfg=cfg,
                ),
            )
            return

        external_temp_f = None
        if cfg.temp_sensor_node:
            external_temp_f = self._read_external_temperature(cfg.temp_sensor_node)

        measured_power_w = None
        if cfg.power_sensor_node:
            measured_power_w = self._read_external_power(cfg.power_sensor_node)

        st_changed = False
        desired_on = False
        with self._lock:
            prev_on = bool(self.state.get("tape_on", False))
            try:
                metrics = step_snow_balance(
                    self.state,
                    weather["hourly"],
                    cfg,
                    external_temp_f=external_temp_f,
                    measured_power_w=measured_power_w,
                )
            except Exception as exc:
                LOGGER.error(f"Snow balance calculation error: {exc}")
                location_label = None
                metrics = None
                calc_exc = exc
            else:
                calc_exc = None
                if self.params and not is_default_or_empty_params(self.params):
                    self.state["saved_custom_params"] = dict(self.params)
                self._save_state()
                location_label = self.state.get("resolved_label")
                self._last_logged_config = config_to_dict(cfg)

                desired_on = metrics["desired_on"]
                new_st = 1 if desired_on else 0
                current_st = self._get_driver_value("ST")
                try:
                    st_changed = current_st is None or int(float(current_st)) != new_st
                except (TypeError, ValueError):
                    st_changed = True

                metric_updates = (
                    ("GV0", metrics["channel_swe_in"], None),
                    ("GV1", metrics["current_temp_display"], metrics["temp_uom"]),
                    ("GV2", metrics["est_hours_left"], None),
                    ("GV3", metrics["drain_buffer_left"], None),
                    ("GV4", metrics["ground_depth_in"], None),
                    ("GV5", 1 if metrics["power_enable"] else 0, None),
                    ("GV6", metrics["measured_power_w"], None),
                    ("GV7", metrics["power_status"], None),
                )
                reported_any_metric = False
                for drv_id, drv_val, drv_uom in metric_updates:
                    if self._publish_driver(
                        drv_id, drv_val, force=force_report, uom=drv_uom
                    ):
                        reported_any_metric = True

                if (
                    (st_changed or force_report)
                    and reported_any_metric
                    and self._st_publish_delay_sec > 0
                ):
                    time.sleep(self._st_publish_delay_sec)

                self._publish_driver("ST", new_st, force=force_report)

                if desired_on != prev_on or force_report:
                    self.reportCmd("DON" if desired_on else "DOF")

        if metrics is None:
            self._write_param_log(
                cfg,
                build_error_record(
                    stage="snow_balance",
                    message=str(calc_exc),
                    trigger=trigger,
                    cfg=cfg,
                ),
            )
            return

        if metrics["power_status"] == POWER_STATUS_FAULT_NO_LOAD:
            self._set_notice(
                "power_fault",
                "Heat tape demand is ON but measured power is below threshold; "
                "check GFCI breaker or outlet.",
            )
        else:
            self._clear_notice("power_fault")

        if not cfg.power_sensor_node or cfg.power_report_delay_sec <= 0:
            self._cancel_power_refresh()
        elif st_changed or desired_on != prev_on:
            self._schedule_power_refresh(cfg.power_report_delay_sec)

        temp_src = f"IoX:{cfg.temp_sensor_node}" if external_temp_f is not None else "Open-Meteo"
        power_desc = (
            f"{metrics['measured_power_w']}W"
            if measured_power_w is not None
            else "unmonitored"
        )
        LOGGER.info(
            f"Temp={metrics['current_temp_display']}{metrics['temp_unit']} ({temp_src}) | SWE={metrics['channel_swe_in']}in | "
            f"MeltLeft={metrics['est_hours_left']}h | Tape={'ON' if desired_on else 'OFF'} | "
            f"PowerEnable={'Enabled' if metrics['power_enable'] else 'Disabled'} | Power={power_desc}"
        )
        self._write_param_log(
            cfg,
            build_evaluation_record(
                metrics=metrics,
                cfg=cfg,
                trigger=trigger,
                coords=coords,
                location_label=location_label,
                external_temp_f=external_temp_f,
                measured_power_w=measured_power_w,
            ),
        )

    def cmd_query(self, command):
        self._run_evaluate_async(
            force_report=True, trigger="query", name="HeatTapeQuery"
        )

    def cmd_seed_snow(self, command):
        val = float(command.get("value", 0.0))
        with self._lock:
            self.state["channel_swe_in"] = max(0.0, round(val, 4))
            self._save_state()
            self.setDriver("GV0", self.state["channel_swe_in"])
        self._run_evaluate_async(
            force_report=True, trigger="seed_snow", name="HeatTapeSeedSnow"
        )

    def cmd_reset_swe(self, command):
        with self._lock:
            self.state["channel_swe_in"] = 0.0
            self.state["drain_buffer_remaining_hrs"] = 0.0
            self._save_state()
            self.setDriver("GV0", 0.0)
            self.setDriver("GV3", 0.0)
        self._run_evaluate_async(
            force_report=True, trigger="reset_swe", name="HeatTapeResetSwe"
        )

    commands = {
        "QUERY": cmd_query,
        "SEED_SNOW": cmd_seed_snow,
        "RESET_SWE": cmd_reset_swe,
    }


def bootstrap_node(polyglot, node: HeatTapeNode) -> None:
    """Push the dynamic JSON profile before registering the node with PG3x."""
    node._maybe_load_profile("INIT")
    polyglot.ready()
    polyglot.addNode(node, rename=True)


if __name__ == "__main__":
    try:
        polyglot = Interface([])
        polyglot.start({"version": "1.0.1", "requestId": True})
        polyglot.setCustomParamsDoc()
        node = HeatTapeNode(polyglot, "heattape", "heattape", "Roof Heat Tape Controller")
        bootstrap_node(polyglot, node)
        polyglot.runForever()
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
