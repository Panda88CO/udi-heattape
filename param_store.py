"""
Pure-Python persistent backup and restore helper for PG3x customParams.
"""

import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from snow_balance import DEFAULT_CUSTOM_PARAMS, DEPRECATED_CUSTOM_PARAMS

DEFAULT_BACKUP_DIR_NAME = ".udi-heattape"
ENV_BACKUP_FILE = "HEATTAPE_PARAM_BACKUP_FILE"


def sanitize_slot_id(plugin_dir: str) -> str:
    """Derive a safe filename identifier from a plugin directory path."""
    base = os.path.basename(os.path.abspath(plugin_dir)) if plugin_dir else "default"
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("_.")
    return cleaned or "default"


def default_backup_path(
    plugin_dir: Optional[str] = None,
    home_dir: Optional[str] = None,
) -> str:
    """Return the persistent per-slot parameter backup path outside the plugin folder."""
    env_override = os.environ.get(ENV_BACKUP_FILE, "").strip()
    if env_override:
        return os.path.normpath(os.path.expanduser(env_override))
    root = home_dir or os.path.expanduser("~")
    slot_id = sanitize_slot_id(plugin_dir or os.getcwd())
    return os.path.normpath(os.path.join(root, DEFAULT_BACKUP_DIR_NAME, f"{slot_id}_params.json"))


def sanitize_saved_params(raw: Any) -> Optional[Dict[str, str]]:
    """Normalize a raw params dict into string keys/values, or None if invalid/empty."""
    if not isinstance(raw, dict) or not raw:
        return None
    cleaned: Dict[str, str] = {}
    for key, val in raw.items():
        key_str = str(key).strip()
        if not key_str or key_str in DEPRECATED_CUSTOM_PARAMS:
            continue
        cleaned[key_str] = "" if val is None else str(val)
    return cleaned or None


def is_default_or_empty_params(params: Optional[Dict[str, Any]]) -> bool:
    """Return True if params is empty or matches DEFAULT_CUSTOM_PARAMS with no extra non-empty keys."""
    if not params:
        return True
    for key, val in params.items():
        if key in DEPRECATED_CUSTOM_PARAMS:
            continue
        if key not in DEFAULT_CUSTOM_PARAMS:
            if str(val or "").strip():
                return False
            continue
        val_str = "" if val is None else str(val)
        if val_str != str(DEFAULT_CUSTOM_PARAMS[key]):
            return False
    return True


class ParamStore:
    """Thread-safe atomic JSON backup store for PG3x customParams."""

    def __init__(
        self,
        plugin_dir: Optional[str] = None,
        backup_path: Optional[str] = None,
    ):
        if backup_path:
            self.backup_path = os.path.normpath(os.path.expanduser(backup_path))
        else:
            self.backup_path = default_backup_path(plugin_dir)
        self._lock = threading.Lock()

    def load(self) -> Optional[Dict[str, str]]:
        """Load saved parameters from disk, returning None if missing or invalid."""
        with self._lock:
            if not os.path.exists(self.backup_path):
                return None
            try:
                with open(self.backup_path, "r", encoding="utf-8") as fh:
                    payload = json.load(fh)
            except (OSError, ValueError, TypeError):
                return None

        if not isinstance(payload, dict):
            return None
        raw_params = payload["params"] if isinstance(payload.get("params"), dict) else payload
        return sanitize_saved_params(raw_params)

    def save(self, params: Dict[str, Any]) -> str:
        """Atomically persist sanitized parameters to the backup file."""
        clean = sanitize_saved_params(params) or {}
        payload = {
            "version": 1,
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "params": clean,
        }
        with self._lock:
            parent = os.path.dirname(self.backup_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = f"{self.backup_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
            os.replace(tmp_path, self.backup_path)
        return self.backup_path
