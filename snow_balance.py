"""
Pure-Python Roof Snow Water Equivalent (SWE) and Heat Tape Thermal Balance Engine.
"""

import json
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

LATENT_HEAT_WH_PER_SQFT_IN = 219.0


@dataclass
class HeatTapeConfig:
    latitude: float = 38.9399
    longitude: float = -119.9772
    cable_watts_per_ft: float = 6.0
    channel_width_ft: float = 0.5
    thermal_efficiency: float = 0.60
    swe_trigger_in: float = 0.05
    temp_min_f: float = 15.0
    temp_max_f: float = 36.0
    drain_buffer_hours: float = 1.5
    natural_melt_factor: float = 0.005

    @classmethod
    def from_params(cls, params: Dict[str, Any]) -> "HeatTapeConfig":
        def _num(key: str, default: float) -> float:
            try:
                return float(params.get(key, default))
            except (TypeError, ValueError):
                return default

        return cls(
            latitude=_num("latitude", 38.9399),
            longitude=_num("longitude", -119.9772),
            cable_watts_per_ft=_num("cable_watts_per_ft", 6.0),
            channel_width_ft=_num("channel_width_ft", 0.5),
            thermal_efficiency=_num("thermal_efficiency", 0.60),
            swe_trigger_in=_num("swe_trigger_in", 0.05),
            temp_min_f=_num("temp_min_f", 15.0),
            temp_max_f=_num("temp_max_f", 36.0),
            drain_buffer_hours=_num("drain_buffer_hours", 1.5),
            natural_melt_factor=_num("natural_melt_factor", 0.005),
        )


def default_state() -> Dict[str, Any]:
    return {
        "channel_swe_in": 0.0,
        "last_processed_hour": None,
        "last_run_utc": None,
        "tape_on": False,
        "drain_buffer_remaining_hrs": 0.0,
    }


def fetch_open_meteo(lat: float, lon: float) -> Dict[str, Any]:
    url = (
        f"https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        f"&hourly=temperature_2m,snowfall_water_equivalent,snow_depth"
        f"&temperature_unit=fahrenheit"
        f"&timezone=UTC"
        f"&past_days=2&forecast_days=1"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "UDI-HeatTape-PG3x/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def hourly_tape_melt_inches(cfg: HeatTapeConfig) -> float:
    wh_per_in = cfg.channel_width_ft * LATENT_HEAT_WH_PER_SQFT_IN
    if wh_per_in <= 0:
        return 0.0
    return (cfg.cable_watts_per_ft * cfg.thermal_efficiency) / wh_per_in


def step_snow_balance(
    state: Dict[str, Any],
    hourly: Dict[str, list],
    cfg: HeatTapeConfig,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Advance the virtual snow balance up to now_utc and return updated metrics."""
    now_utc = now_utc or datetime.now(timezone.utc)
    current_hour_dt = now_utc.replace(minute=0, second=0, microsecond=0)

    elapsed_hrs = 0.5
    if state.get("last_run_utc"):
        last_run = datetime.fromisoformat(state["last_run_utc"])
        elapsed_hrs = max(0.0, (now_utc - last_run).total_seconds() / 3600.0)

    melt_per_hr = hourly_tape_melt_inches(cfg)

    last_processed_str = state.get("last_processed_hour")
    last_processed_dt = (
        datetime.fromisoformat(last_processed_str)
        if last_processed_str
        else current_hour_dt - timedelta(hours=1)
    )

    current_temp_f: Optional[float] = None
    current_ground_depth_in = 0.0

    for ts_str, temp_f, swe_mm, snow_depth_m in zip(
        hourly["time"],
        hourly["temperature_2m"],
        hourly["snowfall_water_equivalent"],
        hourly["snow_depth"],
    ):
        slot_dt = datetime.fromisoformat(ts_str).replace(tzinfo=timezone.utc)

        if slot_dt == current_hour_dt:
            current_temp_f = temp_f
            current_ground_depth_in = round((snow_depth_m or 0.0) * 39.3701, 2)

        if last_processed_dt < slot_dt <= current_hour_dt:
            state["channel_swe_in"] += (swe_mm or 0.0) / 25.4

            if temp_f is not None and temp_f > 33.0:
                state["channel_swe_in"] -= (temp_f - 33.0) * cfg.natural_melt_factor

            if state["tape_on"]:
                state["channel_swe_in"] -= melt_per_hr

            state["channel_swe_in"] = max(0.0, round(state["channel_swe_in"], 4))

            if (snow_depth_m or 0.0) == 0.0 and (temp_f or 0.0) > 35.0:
                state["channel_swe_in"] = 0.0

            state["last_processed_hour"] = slot_dt.isoformat()

    if current_temp_f is None:
        raise ValueError("Current hour temperature missing from weather payload.")

    swe = state["channel_swe_in"]
    in_temp_window = cfg.temp_min_f <= current_temp_f <= cfg.temp_max_f

    if swe >= cfg.swe_trigger_in:
        state["drain_buffer_remaining_hrs"] = cfg.drain_buffer_hours
        desired_on = in_temp_window
    elif swe > 0.0:
        desired_on = bool(state["tape_on"]) and in_temp_window
    else:
        if state["tape_on"] and state["drain_buffer_remaining_hrs"] > 0:
            state["drain_buffer_remaining_hrs"] = max(
                0.0, round(state["drain_buffer_remaining_hrs"] - elapsed_hrs, 2)
            )
            desired_on = state["drain_buffer_remaining_hrs"] > 0 and in_temp_window
        else:
            state["drain_buffer_remaining_hrs"] = 0.0
            desired_on = False

    est_hours_left = round(swe / melt_per_hr, 1) if melt_per_hr > 0 else 0.0
    state["tape_on"] = desired_on
    state["last_run_utc"] = now_utc.isoformat()

    return {
        "desired_on": desired_on,
        "channel_swe_in": round(swe, 3),
        "current_temp_f": round(current_temp_f, 1),
        "est_hours_left": est_hours_left,
        "drain_buffer_left": round(state["drain_buffer_remaining_hrs"], 1),
        "ground_depth_in": current_ground_depth_in,
    }
