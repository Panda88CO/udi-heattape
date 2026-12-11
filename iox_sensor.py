"""
Pure-Python helpers for parsing IoX temperature sensor node specs and status XML.
"""

import re
import xml.etree.ElementTree as ET
from typing import Optional, Tuple
from urllib.parse import quote

TEMPERATURE_UOMS = {"17", "4", "26", "101"}
ST_TEMP_UOMS = TEMPERATURE_UOMS | {"14", ""}
POWER_UOMS = {"73", "30"}
ST_POWER_UOMS = POWER_UOMS | {""}


def parse_iox_node_spec(spec: str) -> Tuple[str, Optional[str]]:
    """Parse an IoX node reference like 'n005_outside.CLITEMP' into (node_addr, driver)."""
    cleaned = (spec or "").strip()
    if not cleaned:
        return "", None

    if cleaned.startswith("${") and cleaned.endswith("}"):
        cleaned = cleaned[2:-1].strip()
    cleaned = cleaned.strip("{}").strip()

    if cleaned.lower().startswith("sys.node."):
        cleaned = cleaned[9:].strip()

    lowered = cleaned.lower()
    if lowered.startswith("/rest/status/"):
        cleaned = cleaned[len("/rest/status/"):].strip("/")
    elif lowered.startswith("rest/status/"):
        cleaned = cleaned[len("rest/status/"):].strip("/")

    if not cleaned:
        return "", None

    for sep in (":", "/", "."):
        if sep in cleaned:
            node_addr, driver = cleaned.rsplit(sep, 1)
            node_addr = node_addr.strip()
            driver_clean = driver.strip().upper() or None
            return node_addr, driver_clean

    return cleaned, None


def build_iox_status_path(node_addr: str, driver: Optional[str] = None) -> str:
    """Build an IoX /rest/status path with URL-encoded address and optional driver."""
    addr = (node_addr or "").strip()
    if not addr:
        raise ValueError("IoX node address cannot be empty.")

    encoded_addr = quote(addr, safe="")
    if driver:
        encoded_driver = quote(driver.strip().upper(), safe="")
        return f"/rest/status/{encoded_addr}/{encoded_driver}"
    return f"/rest/status/{encoded_addr}"


def _parse_xml_properties(xml_text: str) -> list:
    if not (xml_text or "").strip():
        raise ValueError("Empty IoX status XML.")

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed IoX status XML: {exc}") from exc

    properties = list(root.iter("property"))
    if not properties:
        raise ValueError("No <property> elements found in IoX status XML.")
    return properties


def _select_property(
    properties: list,
    driver: Optional[str],
    primary_id: str,
    st_uoms: set,
    any_uoms: set,
    kind: str,
) -> ET.Element:
    if driver:
        target = driver.strip().upper()
        for prop in properties:
            if (prop.attrib.get("id") or "").strip().upper() == target:
                return prop
        if len(properties) == 1 and not (properties[0].attrib.get("id") or "").strip():
            return properties[0]
        raise ValueError(f"Driver '{target}' not found in IoX status XML.")

    for prop in properties:
        if (prop.attrib.get("id") or "").strip().upper() == primary_id:
            return prop

    for prop in properties:
        if (prop.attrib.get("id") or "").strip().upper() == "ST":
            uom = (prop.attrib.get("uom") or "").strip()
            formatted = (prop.attrib.get("formatted") or "").strip()
            if uom in st_uoms and (not formatted or re.search(r"\d", formatted)):
                return prop

    for prop in properties:
        uom = (prop.attrib.get("uom") or "").strip()
        if uom in any_uoms:
            return prop

    raise ValueError(f"No {kind} property found in IoX status XML.")


def _extract_numeric_property(prop: ET.Element) -> Tuple[float, str, str]:
    formatted = (prop.attrib.get("formatted") or "").strip()
    raw_val = (prop.attrib.get("value") or "").strip()
    uom = (prop.attrib.get("uom") or "").strip()
    prec_str = (prop.attrib.get("prec") or "0").strip()
    try:
        prec = int(prec_str)
    except ValueError as exc:
        raise ValueError(f"Invalid prec value '{prec_str}' in IoX XML.") from exc

    if formatted:
        match = re.search(r"[-+]?\d+(?:\.\d+)?", formatted)
        if not match:
            raise ValueError(
                f"Non-numeric formatted value '{formatted}' in IoX property."
            )
        val = float(match.group(0))
    else:
        if not raw_val:
            raise ValueError("Missing value attribute in IoX property.")
        if "." in raw_val:
            val = float(raw_val)
        else:
            int_val = int(raw_val)
            val = int_val / (10 ** prec) if prec > 0 else float(int_val)
        if uom == "101":
            val = val / 2.0

    return val, uom, formatted


def parse_iox_temperature_xml(xml_text: str, driver: Optional[str] = None) -> float:
    """Extract a temperature from IoX /rest/status XML and return °F."""
    properties = _parse_xml_properties(xml_text)
    prop = _select_property(
        properties,
        driver=driver,
        primary_id="CLITEMP",
        st_uoms=ST_TEMP_UOMS,
        any_uoms=TEMPERATURE_UOMS,
        kind="temperature",
    )
    val, uom, formatted = _extract_numeric_property(prop)

    if uom == "4":
        temp_f = val * 9.0 / 5.0 + 32.0
    elif uom == "26":
        temp_f = (val - 273.15) * 9.0 / 5.0 + 32.0
    elif uom in {"17", "101"}:
        temp_f = val
    else:
        if re.search(r"(?:°\s*C|\bC)\s*$", formatted, re.IGNORECASE):
            temp_f = val * 9.0 / 5.0 + 32.0
        else:
            temp_f = val

    return round(temp_f, 2)


def parse_iox_power_xml(xml_text: str, driver: Optional[str] = None) -> float:
    """Extract instantaneous power from IoX /rest/status XML and return Watts."""
    properties = _parse_xml_properties(xml_text)
    prop = _select_property(
        properties,
        driver=driver,
        primary_id="CPW",
        st_uoms=ST_POWER_UOMS,
        any_uoms=POWER_UOMS,
        kind="power",
    )
    val, uom, formatted = _extract_numeric_property(prop)

    if uom == "30":
        watts = val * 1000.0
    elif uom == "73":
        watts = val
    elif re.search(r"\bkW\b", formatted, re.IGNORECASE):
        watts = val * 1000.0
    else:
        watts = val

    return max(0.0, round(watts, 2))
