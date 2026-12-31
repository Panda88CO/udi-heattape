"""
Pure-Python JSON Lines parameter monitor and rotating file logger.
"""

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from snow_balance import DEFAULT_PARAM_LOG_FILE, POWER_STATUS_LABELS, HeatTapeConfig

DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 3


def _iso_utc(now_utc: Optional[datetime] = None) -> str:
    """Return a UTC ISO-8601 timestamp string with second precision."""
    dt = now_utc or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def config_to_dict(cfg: HeatTapeConfig) -> Dict[str, Any]:
    """Serialize active HeatTapeConfig settings into a JSON-safe dictionary."""
    return {
        "temp_unit": cfg.temp_unit,
        "cable_watts_per_ft": cfg.cable_watts_per_ft,
        "channel_width_ft": cfg.channel_width_ft,
        "thermal_efficiency": cfg.thermal_efficiency,
        "swe_trigger_in": cfg.swe_trigger_in,
        "temp_min_f": cfg.temp_min_f,
        "temp_max_f": cfg.temp_max_f,
        "drain_buffer_hours": cfg.drain_buffer_hours,
        "natural_melt_factor": cfg.natural_melt_factor,
        "temp_sensor_node": cfg.temp_sensor_node,
        "power_sensor_node": cfg.power_sensor_node,
        "cable_length_ft": cfg.cable_length_ft,
        "power_on_threshold_w": cfg.power_on_threshold_w,
        "power_report_delay_sec": cfg.power_report_delay_sec,
        "param_log_enabled": cfg.param_log_enabled,
        "param_log_file": cfg.param_log_file,
    }


def build_evaluation_record(
    metrics: Dict[str, Any],
    cfg: HeatTapeConfig,
    trigger: str = "poll",
    coords: Optional[Tuple[float, float]] = None,
    location_label: Optional[str] = None,
    external_temp_f: Optional[float] = None,
    measured_power_w: Optional[float] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a structured JSONL record capturing a snow-balance evaluation."""
    status_code = metrics["power_status"]
    return {
        "timestamp": _iso_utc(now_utc),
        "event": "evaluation",
        "trigger": trigger,
        "location": {
            "latitude": coords[0] if coords else None,
            "longitude": coords[1] if coords else None,
            "label": location_label,
        },
        "temperature": {
            "display": metrics["current_temp_display"],
            "unit": metrics["temp_unit"],
            "effective_f": metrics["current_temp_f"],
            "open_meteo_f": metrics.get("open_meteo_temp_f"),
            "external_f": round(external_temp_f, 2) if external_temp_f is not None else None,
            "source": (
                f"IoX:{cfg.temp_sensor_node}"
                if external_temp_f is not None
                else "Open-Meteo"
            ),
            "in_window": metrics.get("in_temp_window"),
        },
        "snow": {
            "channel_swe_in": metrics["channel_swe_in"],
            "incoming_swe_in": metrics.get("incoming_swe_in", 0.0),
            "current_hour_swe_in": metrics.get("current_hour_swe_in", 0.0),
            "ground_depth_in": metrics["ground_depth_in"],
            "natural_melt_in": metrics.get("natural_melt_in", 0.0),
            "cable_melt_in": metrics.get("cable_melt_in", 0.0),
            "melt_rate_in_hr": metrics.get("melt_rate_in_hr", 0.0),
            "est_hours_left": metrics["est_hours_left"],
            "drain_buffer_left_hrs": metrics["drain_buffer_left"],
            "hours_processed": metrics.get("hours_processed", 0),
            "elapsed_hrs": metrics.get("elapsed_hrs", 0.0),
        },
        "power": {
            "desired_on": metrics["desired_on"],
            "power_enable": metrics["power_enable"],
            "heating_active": metrics.get("heating_active"),
            "measured_w": round(measured_power_w, 1) if measured_power_w is not None else None,
            "status_code": status_code,
            "status": metrics.get("power_status_label")
            or POWER_STATUS_LABELS.get(status_code, str(status_code)),
            "effective_watts_per_ft": metrics["effective_watts_per_ft"],
        },
        "drivers": {
            "ST": 1 if metrics["desired_on"] else 0,
            "GV0": metrics["channel_swe_in"],
            "GV1": metrics["current_temp_display"],
            "GV2": metrics["est_hours_left"],
            "GV3": metrics["drain_buffer_left"],
            "GV4": metrics["ground_depth_in"],
            "GV5": 1 if metrics["power_enable"] else 0,
            "GV6": metrics["measured_power_w"],
            "GV7": status_code,
        },
        "config": config_to_dict(cfg),
    }


def build_config_record(
    cfg: HeatTapeConfig,
    trigger: str = "config_change",
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a structured JSONL record capturing an active configuration change."""
    return {
        "timestamp": _iso_utc(now_utc),
        "event": "config",
        "trigger": trigger,
        "config": config_to_dict(cfg),
    }


def build_error_record(
    stage: str,
    message: str,
    trigger: str = "poll",
    cfg: Optional[HeatTapeConfig] = None,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Build a structured JSONL record capturing an evaluation error."""
    return {
        "timestamp": _iso_utc(now_utc),
        "event": "error",
        "trigger": trigger,
        "stage": stage,
        "message": str(message),
        "config": config_to_dict(cfg) if cfg is not None else None,
    }


class ParameterLogger:
    """Thread-safe size-rotating JSON Lines file writer."""

    def __init__(
        self,
        base_dir: Optional[str] = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
    ):
        self.base_dir = base_dir
        self.max_bytes = max(0, int(max_bytes))
        self.backup_count = max(0, int(backup_count))
        self._lock = threading.Lock()

    def resolve_path(self, log_file: str = DEFAULT_PARAM_LOG_FILE) -> str:
        """Resolve a configured log path relative to base_dir when not absolute."""
        raw = str(log_file or "").strip() or DEFAULT_PARAM_LOG_FILE
        expanded = os.path.expanduser(raw)
        if os.path.isabs(expanded):
            return os.path.normpath(expanded)
        if self.base_dir:
            return os.path.normpath(os.path.join(self.base_dir, expanded))
        return os.path.abspath(expanded)

    def _rotate(self, path: str) -> None:
        if self.backup_count <= 0:
            if os.path.exists(path):
                os.remove(path)
            return

        for idx in range(self.backup_count - 1, 0, -1):
            src = f"{path}.{idx}"
            dst = f"{path}.{idx + 1}"
            if os.path.exists(src):
                os.replace(src, dst)

        if os.path.exists(path):
            os.replace(path, f"{path}.1")

    def write_record(
        self,
        record: Dict[str, Any],
        log_file: str = DEFAULT_PARAM_LOG_FILE,
        enabled: bool = True,
    ) -> Optional[str]:
        """Serialize and append one JSONL record, rotating if size exceeds max_bytes."""
        if not enabled:
            return None

        line_bytes = (
            json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode("utf-8")

        with self._lock:
            path = self.resolve_path(log_file)
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)

            if self.max_bytes > 0 and os.path.exists(path):
                size = os.path.getsize(path)
                if size > 0 and size + len(line_bytes) > self.max_bytes:
                    self._rotate(path)

            with open(path, "ab") as fh:
                fh.write(line_bytes)
                fh.flush()

            return path
