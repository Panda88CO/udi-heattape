"""
Pure-Python Roof Snow Water Equivalent (SWE) and Heat Tape Thermal Balance Engine.
"""

import json
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

LATENT_HEAT_WH_PER_SQFT_IN = 219.0
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"

POWER_STATUS_UNMONITORED = 0
POWER_STATUS_OFF = 1
POWER_STATUS_HEATING = 2
POWER_STATUS_FAULT_NO_LOAD = 3
POWER_STATUS_ACTIVE_NO_DEMAND = 4

POWER_STATUS_LABELS: Dict[int, str] = {
    POWER_STATUS_UNMONITORED: "Not Monitored",
    POWER_STATUS_OFF: "Off",
    POWER_STATUS_HEATING: "Heating",
    POWER_STATUS_FAULT_NO_LOAD: "Fault (No Load)",
    POWER_STATUS_ACTIVE_NO_DEMAND: "Active (No Demand)",
}

DEFAULT_PARAM_LOG_FILE = "logs/parameters.jsonl"

DEFAULT_CUSTOM_PARAMS: Dict[str, str] = {
    "zipcode": "",
    "city": "",
    "latitude": "",
    "longitude": "",
    "temp_unit": "F",
    "cable_watts_per_ft": "6.0",
    "channel_width_ft": "0.5",
    "thermal_efficiency": "0.60",
    "swe_trigger_in": "0.05",
    "temp_min_f": "15.0",
    "temp_max_f": "36.0",
    "drain_buffer_hours": "1.5",
    "natural_melt_factor": "0.005",
    "temp_sensor_node": "",
    "power_sensor_node": "",
    "cable_length_ft": "",
    "power_on_threshold_w": "10.0",
    "power_report_delay_sec": "30",
    "param_log_enabled": "true",
    "param_log_file": DEFAULT_PARAM_LOG_FILE,
}

US_STATE_ABBREVS = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine",
    "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
    "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico",
    "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}


def normalize_temp_unit(raw: Any) -> str:
    """Normalize a temperature unit setting to 'C' or 'F' (default 'F')."""
    return "C" if str(raw or "").strip().upper().startswith("C") else "F"


def parse_bool(raw: Any, default: bool = True) -> bool:
    """Parse a boolean-like config value ('true'/'1'/'yes'/'on' vs 'false'/'0'/'no'/'off')."""
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on", "y"):
        return True
    if text in ("0", "false", "no", "off", "n"):
        return False
    return default


@dataclass
class HeatTapeConfig:
    zipcode: str = ""
    city: str = ""
    latitude: Optional[float] = 38.9399
    longitude: Optional[float] = -119.9772
    temp_unit: str = "F"
    cable_watts_per_ft: float = 6.0
    channel_width_ft: float = 0.5
    thermal_efficiency: float = 0.60
    swe_trigger_in: float = 0.05
    temp_min_f: float = 15.0
    temp_max_f: float = 36.0
    drain_buffer_hours: float = 1.5
    natural_melt_factor: float = 0.005
    temp_sensor_node: str = ""
    power_sensor_node: str = ""
    cable_length_ft: Optional[float] = None
    power_on_threshold_w: float = 10.0
    power_report_delay_sec: float = 30.0
    param_log_enabled: bool = True
    param_log_file: str = DEFAULT_PARAM_LOG_FILE

    @classmethod
    def from_params(cls, params: Dict[str, Any]) -> "HeatTapeConfig":
        def _num(key: str, default: float) -> float:
            try:
                return float(params.get(key, default))
            except (TypeError, ValueError):
                return default

        def _opt_num(key: str) -> Optional[float]:
            raw = params.get(key)
            if raw is None:
                return None
            text = str(raw).strip()
            if not text:
                return None
            try:
                return float(text)
            except (TypeError, ValueError):
                return None

        raw_length = _opt_num("cable_length_ft")
        cable_length_ft = raw_length if (raw_length is not None and raw_length > 0) else None

        return cls(
            zipcode=str(params.get("zipcode") or "").strip(),
            city=str(params.get("city") or "").strip(),
            latitude=_opt_num("latitude"),
            longitude=_opt_num("longitude"),
            temp_unit=normalize_temp_unit(params.get("temp_unit")),
            cable_watts_per_ft=_num("cable_watts_per_ft", 6.0),
            channel_width_ft=_num("channel_width_ft", 0.5),
            thermal_efficiency=_num("thermal_efficiency", 0.60),
            swe_trigger_in=_num("swe_trigger_in", 0.05),
            temp_min_f=_num("temp_min_f", 15.0),
            temp_max_f=_num("temp_max_f", 36.0),
            drain_buffer_hours=_num("drain_buffer_hours", 1.5),
            natural_melt_factor=_num("natural_melt_factor", 0.005),
            temp_sensor_node=str(params.get("temp_sensor_node") or "").strip(),
            power_sensor_node=str(params.get("power_sensor_node") or "").strip(),
            cable_length_ft=cable_length_ft,
            power_on_threshold_w=max(0.0, _num("power_on_threshold_w", 10.0)),
            power_report_delay_sec=max(0.0, _num("power_report_delay_sec", 30.0)),
            param_log_enabled=parse_bool(params.get("param_log_enabled"), default=True),
            param_log_file=str(params.get("param_log_file") or "").strip() or DEFAULT_PARAM_LOG_FILE,
        )


def default_state() -> Dict[str, Any]:
    return {
        "channel_swe_in": 0.0,
        "last_processed_hour": None,
        "last_run_utc": None,
        "tape_on": False,
        "drain_buffer_remaining_hrs": 0.0,
    }


def _split_city_state(city_input: str) -> Tuple[str, Optional[str]]:
    text = (city_input or "").strip()
    if "," not in text:
        return text, None
    city_part, state_part = text.split(",", 1)
    state_clean = state_part.strip()
    return city_part.strip(), (state_clean or None)


def _state_matches(result: Dict[str, Any], state_hint: str) -> bool:
    hint = (state_hint or "").strip()
    if not hint:
        return False
    targets = {hint.lower()}
    expanded = US_STATE_ABBREVS.get(hint.upper())
    if expanded:
        targets.add(expanded.lower())

    for field in ("admin1", "country", "country_code"):
        val = str(result.get(field) or "").strip().lower()
        if val and val in targets:
            return True
    return False


def _city_matches(result: Dict[str, Any], city_name: str) -> int:
    target = (city_name or "").strip().lower()
    if not target:
        return 0
    candidate = str(result.get("name") or "").strip().lower()
    if not candidate:
        return 0
    if candidate == target:
        return 50
    if target in candidate or candidate in target:
        return 25
    return 0


def select_geocoding_result(
    results: list,
    zipcode: str = "",
    city: str = "",
    require_city_match: bool = False,
) -> Optional[Dict[str, Any]]:
    zip_clean = (zipcode or "").strip().lower()
    city_name, state_hint = _split_city_state(city)

    best_score = -1
    best_result = None

    for item in results or []:
        if item.get("latitude") is None or item.get("longitude") is None:
            continue

        city_score = _city_matches(item, city_name) if city_name else 0
        state_match = _state_matches(item, state_hint) if state_hint else False

        if require_city_match:
            if city_name and city_score == 0:
                continue
            if state_hint and not state_match:
                continue

        score = 0
        if zip_clean:
            postcodes = [str(p).strip().lower() for p in (item.get("postcodes") or [])]
            if zip_clean in postcodes:
                score += 100
        score += city_score
        if state_match:
            score += 40

        if score > best_score:
            best_score = score
            best_result = item

    return best_result


def fetch_open_meteo_geocoding(query: str, count: int = 10) -> list:
    params = urlencode(
        {
            "name": query,
            "count": count,
            "language": "en",
            "format": "json",
        }
    )
    url = f"{GEOCODING_URL}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "UDI-HeatTape-PG3x/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return payload.get("results") or []


def _format_geocoded_result(match: Dict[str, Any]) -> Dict[str, Any]:
    label_parts = [
        str(match.get(k)).strip()
        for k in ("name", "admin1", "country_code")
        if match.get(k)
    ]
    return {
        "latitude": float(match["latitude"]),
        "longitude": float(match["longitude"]),
        "label": ", ".join(label_parts),
    }


def resolve_location(
    zipcode: str = "",
    city: str = "",
    fetcher=fetch_open_meteo_geocoding,
) -> Dict[str, Any]:
    zip_clean = (zipcode or "").strip()
    city_clean = (city or "").strip()
    if not zip_clean and not city_clean:
        raise ValueError("Provide a zipcode, city, or latitude/longitude.")

    zip_results = []
    if zip_clean:
        zip_results = fetcher(zip_clean, 10)
        if city_clean:
            match = select_geocoding_result(
                zip_results, zipcode=zip_clean, city=city_clean, require_city_match=True
            )
            if match is not None:
                return _format_geocoded_result(match)
        else:
            match = select_geocoding_result(zip_results, zipcode=zip_clean)
            if match is not None:
                return _format_geocoded_result(match)

    if city_clean:
        city_part, _ = _split_city_state(city_clean)
        if city_part:
            city_results = fetcher(city_part, 10)
            match = select_geocoding_result(
                city_results, zipcode=zip_clean, city=city_clean, require_city_match=False
            )
            if match is not None:
                return _format_geocoded_result(match)

    if zip_clean and zip_results:
        match = select_geocoding_result(zip_results, zipcode=zip_clean)
        if match is not None:
            return _format_geocoded_result(match)

    raise ValueError(
        f"Could not geocode location (zipcode='{zip_clean}', city='{city_clean}')."
    )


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


def hourly_tape_melt_inches(
    cfg: HeatTapeConfig, watts_per_ft: Optional[float] = None
) -> float:
    wh_per_in = cfg.channel_width_ft * LATENT_HEAT_WH_PER_SQFT_IN
    if wh_per_in <= 0:
        return 0.0
    effective_watts = watts_per_ft if watts_per_ft is not None else cfg.cable_watts_per_ft
    return (effective_watts * cfg.thermal_efficiency) / wh_per_in


def classify_power_status(
    measured_power_w: Optional[float],
    desired_on: bool,
    threshold_w: float,
    *,
    expect_load_now: bool,
) -> int:
    """Classify the heat tape power status code from a live power reading."""
    if measured_power_w is None:
        return POWER_STATUS_UNMONITORED
    if measured_power_w >= threshold_w:
        return POWER_STATUS_HEATING if desired_on else POWER_STATUS_ACTIVE_NO_DEMAND
    return POWER_STATUS_FAULT_NO_LOAD if (expect_load_now and desired_on) else POWER_STATUS_OFF


def step_snow_balance(
    state: Dict[str, Any],
    hourly: Dict[str, list],
    cfg: HeatTapeConfig,
    now_utc: Optional[datetime] = None,
    external_temp_f: Optional[float] = None,
    measured_power_w: Optional[float] = None,
) -> Dict[str, Any]:
    """Advance the virtual snow balance up to now_utc and return updated metrics."""
    now_utc = now_utc or datetime.now(timezone.utc)
    current_hour_dt = now_utc.replace(minute=0, second=0, microsecond=0)

    elapsed_hrs = 0.5
    if state.get("last_run_utc"):
        last_run = datetime.fromisoformat(state["last_run_utc"])
        elapsed_hrs = max(0.0, (now_utc - last_run).total_seconds() / 3600.0)

    prev_tape_on = bool(state.get("tape_on", False))

    if measured_power_w is not None:
        power_detected = measured_power_w >= cfg.power_on_threshold_w
        heating_active = power_detected
        if power_detected and cfg.cable_length_ft and cfg.cable_length_ft > 0:
            active_watts_per_ft = measured_power_w / cfg.cable_length_ft
            melt_per_hr = hourly_tape_melt_inches(cfg, watts_per_ft=active_watts_per_ft)
        else:
            active_watts_per_ft = cfg.cable_watts_per_ft
            melt_per_hr = hourly_tape_melt_inches(cfg)
    else:
        power_detected = None
        heating_active = prev_tape_on
        active_watts_per_ft = cfg.cable_watts_per_ft
        melt_per_hr = hourly_tape_melt_inches(cfg)

    last_processed_str = state.get("last_processed_hour")
    last_processed_dt = (
        datetime.fromisoformat(last_processed_str)
        if last_processed_str
        else current_hour_dt - timedelta(hours=1)
    )

    current_temp_f: Optional[float] = None
    open_meteo_temp_f: Optional[float] = None
    current_hour_swe_in = 0.0
    current_ground_depth_in = 0.0
    incoming_swe_in = 0.0
    natural_melt_in = 0.0
    cable_melt_in = 0.0
    hours_processed = 0

    for ts_str, temp_f, swe_mm, snow_depth_m in zip(
        hourly["time"],
        hourly["temperature_2m"],
        hourly["snowfall_water_equivalent"],
        hourly["snow_depth"],
    ):
        slot_dt = datetime.fromisoformat(ts_str).replace(tzinfo=timezone.utc)
        effective_temp_f = (
            external_temp_f
            if (slot_dt == current_hour_dt and external_temp_f is not None)
            else temp_f
        )

        if slot_dt == current_hour_dt:
            current_temp_f = effective_temp_f
            open_meteo_temp_f = temp_f
            current_hour_swe_in = round((swe_mm or 0.0) / 25.4, 4)
            current_ground_depth_in = round((snow_depth_m or 0.0) * 39.3701, 2)

        if last_processed_dt < slot_dt <= current_hour_dt:
            hours_processed += 1
            slot_swe_in = (swe_mm or 0.0) / 25.4
            incoming_swe_in += slot_swe_in
            state["channel_swe_in"] += slot_swe_in

            if effective_temp_f is not None and effective_temp_f > 33.0:
                slot_natural_melt = (effective_temp_f - 33.0) * cfg.natural_melt_factor
                natural_melt_in += slot_natural_melt
                state["channel_swe_in"] -= slot_natural_melt

            if heating_active:
                cable_melt_in += melt_per_hr
                state["channel_swe_in"] -= melt_per_hr

            state["channel_swe_in"] = max(0.0, round(state["channel_swe_in"], 4))

            if (snow_depth_m or 0.0) == 0.0 and (effective_temp_f or 0.0) > 35.0:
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
        desired_on = prev_tape_on and in_temp_window
    else:
        if prev_tape_on and state["drain_buffer_remaining_hrs"] > 0:
            if heating_active:
                state["drain_buffer_remaining_hrs"] = max(
                    0.0, round(state["drain_buffer_remaining_hrs"] - elapsed_hrs, 2)
                )
            desired_on = state["drain_buffer_remaining_hrs"] > 0 and in_temp_window
        else:
            state["drain_buffer_remaining_hrs"] = 0.0
            desired_on = False

    power_enable = desired_on

    power_status = classify_power_status(
        measured_power_w,
        desired_on,
        cfg.power_on_threshold_w,
        expect_load_now=prev_tape_on,
    )

    est_hours_left = round(swe / melt_per_hr, 1) if melt_per_hr > 0 else 0.0
    state["tape_on"] = desired_on
    state["last_run_utc"] = now_utc.isoformat()

    temp_unit = normalize_temp_unit(cfg.temp_unit)
    temp_uom = 4 if temp_unit == "C" else 17
    display_temp = (
        round((current_temp_f - 32.0) * 5.0 / 9.0, 1)
        if temp_unit == "C"
        else round(current_temp_f, 1)
    )

    return {
        "desired_on": desired_on,
        "power_enable": power_enable,
        "channel_swe_in": round(swe, 3),
        "current_temp_f": round(current_temp_f, 1),
        "current_temp_display": display_temp,
        "temp_uom": temp_uom,
        "temp_unit": temp_unit,
        "est_hours_left": est_hours_left,
        "drain_buffer_left": round(state["drain_buffer_remaining_hrs"], 1),
        "ground_depth_in": current_ground_depth_in,
        "measured_power_w": round(measured_power_w, 1) if measured_power_w is not None else 0.0,
        "power_status": power_status,
        "power_status_label": POWER_STATUS_LABELS.get(power_status, str(power_status)),
        "effective_watts_per_ft": round(active_watts_per_ft, 2),
        "open_meteo_temp_f": round(open_meteo_temp_f, 1) if open_meteo_temp_f is not None else None,
        "in_temp_window": in_temp_window,
        "heating_active": heating_active,
        "incoming_swe_in": round(incoming_swe_in, 4),
        "current_hour_swe_in": current_hour_swe_in,
        "natural_melt_in": round(natural_melt_in, 4),
        "cable_melt_in": round(cable_melt_in, 4),
        "melt_rate_in_hr": round(melt_per_hr, 4),
        "hours_processed": hours_processed,
        "elapsed_hrs": round(elapsed_hrs, 3),
    }
