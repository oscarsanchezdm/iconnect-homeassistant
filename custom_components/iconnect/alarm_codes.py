"""Resolve Domusa boiler alarm codes to human-readable info."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

_ALARMS_DIR = Path(__file__).parent / "alarms"

# Models selectable in config / options
MODEL_NONE = "none"
MODEL_BIOCLASS_IC_DX = "bioclass_ic_dx"
MODEL_HEAT_PUMP_F3 = "heat_pump_f3"

BOILER_MODELS: dict[str, str] = {
    MODEL_NONE: "Cap / genèric (sense textos d'alarma)",
    MODEL_BIOCLASS_IC_DX: "BioClass iC DX (pellets)",
    MODEL_HEAT_PUMP_F3: "Bomba de calor (familia 3)",
}

_MODEL_FILES = {
    MODEL_BIOCLASS_IC_DX: "bioclass_ic_dx.json",
    MODEL_HEAT_PUMP_F3: "heat_pump_f3.json",
}

_MODEL_DEVICE_NAMES = {
    MODEL_NONE: "iConnect",
    MODEL_BIOCLASS_IC_DX: "BioClass iC DX",
    MODEL_HEAT_PUMP_F3: "Bomba de calor iConnect",
}


@lru_cache(maxsize=8)
def _load_catalog(model: str) -> dict[str, Any]:
    filename = _MODEL_FILES.get(model)
    if not filename:
        return {}
    path = _ALARMS_DIR / filename
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        _LOGGER.warning("Could not load alarm catalog %s: %s", path, err)
        return {}


def device_model_name(model: str | None) -> str:
    """Short model string for Home Assistant device registry."""
    if not model:
        return _MODEL_DEVICE_NAMES[MODEL_NONE]
    return _MODEL_DEVICE_NAMES.get(model, _MODEL_DEVICE_NAMES[MODEL_NONE])


def normalize_alarm_code(raw: Any) -> int | None:
    """Parse API error/warning field to an integer code, or None if idle."""
    if raw is None or raw is False:
        return None
    if isinstance(raw, str):
        text = raw.strip().upper().replace(" ", "")
        if not text or text in ("0", "NONE", "NULL", "-"):
            return None
        if text.startswith("E-"):
            text = text[2:]
        elif text.startswith("E"):
            text = text[1:]
        try:
            code = int(text)
        except ValueError:
            return None
        return code if code > 0 else None
    try:
        code = int(raw)
    except (TypeError, ValueError):
        return None
    return code if code > 0 else None


def lookup_alarm(model: str | None, raw_code: Any) -> dict[str, Any] | None:
    """Return display/title/description/action for a code, or None if no alarm."""
    code = normalize_alarm_code(raw_code)
    if code is None:
        return None

    display = f"E-{code:02d}" if code < 100 else f"E-{code}"
    info: dict[str, Any] = {
        "code": code,
        "display": display,
        "title": None,
        "description": None,
        "action": None,
        "model": model or MODEL_NONE,
    }

    if not model or model == MODEL_NONE:
        return info

    catalog = _load_catalog(model)
    entry = (catalog.get("alarms") or {}).get(str(code))
    if isinstance(entry, dict):
        info["display"] = entry.get("display") or display
        info["title"] = entry.get("title")
        info["description"] = entry.get("description")
        info["action"] = entry.get("action")
    return info


def alarm_extra_attributes(model: str | None, raw_code: Any) -> dict[str, Any]:
    """Attributes for error/warning sensors and the alarm binary sensor."""
    info = lookup_alarm(model, raw_code)
    if info is None:
        return {
            "code": None,
            "display": None,
            "title": None,
            "description": None,
            "action": None,
        }
    return {
        "code": info["code"],
        "display": info["display"],
        "title": info["title"],
        "description": info["description"],
        "action": info["action"],
    }
