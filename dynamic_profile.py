"""
Pure-Python PG3x Dynamic JSON Profile builder and validator for Roof Heat Tape.
"""

from typing import Any, Dict, List, Optional

DRIVER_EDITORS: Dict[str, str] = {
    "ST": "HT_STATE",
    "GV0": "HT_INCHES",
    "GV1": "HT_TEMP_F",
    "GV2": "HT_HOURS",
    "GV3": "HT_HOURS",
    "GV4": "HT_INCHES",
    "GV5": "HT_POWER_ENABLE",
    "GV6": "HT_WATTS",
    "GV7": "HT_POWER_STATUS",
}

DEFAULT_DRIVERS: List[Dict[str, Any]] = [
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


def _build_editors(temp_unit: str = "F") -> List[Dict[str, Any]]:
    temp_f_range = {"uom": "17", "min": -60, "max": 130, "prec": 1}
    temp_c_range = {"uom": "4", "min": -50, "max": 55, "prec": 1}
    temp_ranges = (
        [temp_c_range, temp_f_range]
        if str(temp_unit or "").strip().upper().startswith("C")
        else [temp_f_range, temp_c_range]
    )
    return [
        {
            "id": "HT_STATE",
            "ranges": [
                {
                    "uom": "25",
                    "subset": "0,1",
                    "names": {
                        "0": "Off",
                        "1": "On",
                    },
                }
            ],
        },
        {
            "id": "HT_INCHES",
            "ranges": [
                {
                    "uom": "105",
                    "min": 0,
                    "max": 100,
                    "prec": 3,
                    "step": 0.05,
                }
            ],
        },
        {
            "id": "HT_TEMP_F",
            "ranges": temp_ranges,
        },
        {
            "id": "HT_HOURS",
            "ranges": [
                {
                    "uom": "20",
                    "min": 0,
                    "max": 500,
                    "prec": 1,
                }
            ],
        },
        {
            "id": "HT_POWER_ENABLE",
            "ranges": [
                {
                    "uom": "25",
                    "subset": "0,1",
                    "names": {
                        "0": "Disabled",
                        "1": "Enabled",
                    },
                }
            ],
        },
        {
            "id": "HT_WATTS",
            "ranges": [
                {
                    "uom": "73",
                    "min": 0,
                    "max": 10000,
                    "prec": 1,
                }
            ],
        },
        {
            "id": "HT_POWER_STATUS",
            "ranges": [
                {
                    "uom": "25",
                    "subset": "0,1,2,3,4",
                    "names": {
                        "0": "Not Monitored",
                        "1": "Off",
                        "2": "Heating",
                        "3": "Fault (No Load)",
                        "4": "Active (No Demand)",
                    },
                }
            ],
        },
    ]


def build_dynamic_profile(
    drivers: Optional[List[Dict[str, Any]]] = None,
    temp_unit: str = "F",
) -> Dict[str, Any]:
    """Build a PG3x Dynamic JSON Profile dictionary from driver definitions."""
    source_drivers = drivers if drivers is not None else DEFAULT_DRIVERS
    properties: List[Dict[str, Any]] = []

    for drv in source_drivers:
        drv_id = drv.get("driver")
        if not drv_id or drv_id not in DRIVER_EDITORS:
            raise ValueError(f"Unknown or missing driver id in driver entry: {drv!r}")
        drv_name = str(drv.get("name") or "").strip()
        if not drv_name:
            raise ValueError(f"Driver '{drv_id}' is missing a non-empty 'name'.")
        properties.append(
            {
                "id": drv_id,
                "editor": DRIVER_EDITORS[drv_id],
                "name": drv_name,
            }
        )

    return {
        "delete": {
            "editors": ["*"],
            "nodedefs": ["*"],
            "linkdefs": ["*"],
        },
        "editors": _build_editors(temp_unit=temp_unit),
        "nodedefs": [
            {
                "id": "HEATTAPE",
                "name": "Roof Heat Tape Controller",
                "icon": "Weather",
                "properties": properties,
                "cmds": {
                    "sends": [
                        {"id": "DON", "name": "On"},
                        {"id": "DOF", "name": "Off"},
                    ],
                    "accepts": [
                        {"id": "QUERY", "name": "Update Now"},
                        {
                            "id": "SEED_SNOW",
                            "name": "Set Channel SWE (in)",
                            "parameters": [
                                {
                                    "id": "",
                                    "editor": "HT_INCHES",
                                    "init": "GV0",
                                    "optional": False,
                                }
                            ],
                        },
                        {"id": "RESET_SWE", "name": "Clear SWE to Zero"},
                    ],
                },
                "links": {"ctl": [], "rsp": []},
            }
        ],
        "linkdefs": [],
    }


def validate_dynamic_profile(
    profile: Dict[str, Any],
    drivers: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Validate structure, editor references, and driver consistency of a dynamic profile."""
    if not isinstance(profile, dict):
        raise ValueError("Profile must be a dictionary.")

    valid_sections = ("editors", "nodedefs", "linkdefs")
    if "delete" in profile:
        delete_section = profile["delete"]
        if not isinstance(delete_section, dict):
            raise ValueError("Profile 'delete' section must be a dictionary.")
        invalid_delete_keys = set(delete_section.keys()) - set(valid_sections)
        if invalid_delete_keys:
            raise ValueError(f"Invalid delete keys: {sorted(invalid_delete_keys)}")
        for category, items in delete_section.items():
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise ValueError(
                    f"Delete items for '{category}' must be a list of strings."
                )

    for section in valid_sections:
        if section not in profile or not isinstance(profile[section], list):
            raise ValueError(f"Profile section '{section}' must be a list.")
        for item in profile[section]:
            if not isinstance(item, dict):
                raise ValueError(f"Each item in '{section}' must be a dictionary.")
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id.strip():
                raise ValueError(f"Each item in '{section}' must have a non-empty string 'id'.")

    editor_ids = {item["id"] for item in profile["editors"]}
    nodedefs = profile["nodedefs"]
    if not nodedefs:
        raise ValueError("Profile must contain at least one nodedef.")

    defined_prop_ids = set()
    for nodedef in nodedefs:
        props = nodedef.get("properties")
        if not isinstance(props, list) or not props:
            raise ValueError(f"NodeDef '{nodedef['id']}' must define properties.")
        for prop in props:
            prop_id = prop.get("id")
            prop_name = str(prop.get("name") or "").strip()
            editor_id = prop.get("editor")
            if not prop_id or not prop_name:
                raise ValueError(f"Property {prop!r} must have non-empty 'id' and 'name'.")
            if editor_id not in editor_ids:
                raise ValueError(
                    f"Property '{prop_id}' references unknown editor '{editor_id}'."
                )
            defined_prop_ids.add(prop_id)

        cmds = nodedef.get("cmds") or {}
        for cmd in cmds.get("accepts", []):
            for param in cmd.get("parameters", []):
                if param.get("editor") not in editor_ids:
                    raise ValueError(
                        f"Command '{cmd.get('id')}' parameter references unknown editor "
                        f"'{param.get('editor')}'."
                    )

    if drivers is not None:
        for drv in drivers:
            drv_id = drv.get("driver")
            drv_name = str(drv.get("name") or "").strip()
            if not drv_name:
                raise ValueError(f"Driver '{drv_id}' must have a non-empty 'name'.")
            if drv_id not in defined_prop_ids:
                raise ValueError(f"Driver '{drv_id}' is missing from nodedefs properties.")
